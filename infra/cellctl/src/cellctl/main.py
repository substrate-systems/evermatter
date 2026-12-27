"""cellctl's process entrypoint: reads configuration from the pod
environment (no .env file, matching the cloud-mode convention) and runs the
D4 reconcile loop against a real cluster."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import logging
import os
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_private_key
from keycustodian.storage.b2 import B2Config, B2ObjectStorage
from kubernetes import client as k8s
from kubernetes import config as k8s_config

from .alerts import AlertThresholds
from .backup_window import DEFAULT_BACKUP_WINDOW, parse_backup_window
from .barriers import load_barriers
from .break_glass import BreakGlassSettings, run_reaper
from .capacity import CapacityConfig, SharedWorkerPolicy
from .decide import ReconcileConfig
from .k8s_client import ClusterClient
from .manifests import ResourceSettings, check_model_env
from .media_edge import MediaEdgeConfig
from .reconcile import ClusterConfig, SecretsConfig, run_loop
from .restic_verification import VerificationConfig
from .setting_alias import setting
from .storage.hetzner import HetznerVolumeProvider
from .storage_config import StorageConfig, parse_storage_config
from .upgrade_window import WindowConfig, check_default_range

# cellctl's own cell resources when CELLCTL_CELL_* is unset (the chart always
# sets them); manifests.py owns the values.
DEFAULT_RESOURCES = ResourceSettings()


def _versioned_keys_env(name: str) -> dict[int, bytes]:
    """`name` holds JSON: {"1": "<base64>", "2": "<base64>", ...}."""

    raw = json.loads(os.environ[name])
    return {int(version): base64.b64decode(value) for version, value in raw.items()}


_CELL_TOKEN_KEY_RE = re.compile(r"[0-9a-fA-F]{64}")


def _cell_token_key(name: str, raw: str) -> bytes:
    """D7: the cell token key is 32 bytes as 64 hex characters, the encoding
    the Substrate gateway reads from the same Secret entry. Refused at
    settings load otherwise, never silently re-encoded."""

    value = raw.strip()
    if not _CELL_TOKEN_KEY_RE.fullmatch(value):
        raise ValueError(f"{name} must be 64 hex characters (a 32-byte key)")
    return bytes.fromhex(value)


def build_secrets_config() -> SecretsConfig:
    previous_raw = os.environ.get("CELLCTL_CELL_TOKEN_KEY_PREVIOUS")
    previous_version_raw = os.environ.get("CELLCTL_CELL_TOKEN_KEY_PREVIOUS_VERSION")
    return SecretsConfig(
        cell_token_key_current=_cell_token_key(
            "CELLCTL_CELL_TOKEN_KEY_CURRENT", os.environ["CELLCTL_CELL_TOKEN_KEY_CURRENT"]
        ),
        cell_token_key_previous=(
            _cell_token_key("CELLCTL_CELL_TOKEN_KEY_PREVIOUS", previous_raw) if previous_raw else None
        ),
        cell_token_key_version=int(os.environ["CELLCTL_CELL_TOKEN_KEY_VERSION"]),
        cell_token_key_previous_version=int(previous_version_raw) if previous_version_raw else None,
        backup_master_keys=_versioned_keys_env("CELLCTL_BACKUP_MASTER_KEYS"),
        backup_master_key_current_version=int(os.environ["CELLCTL_BACKUP_MASTER_KEY_CURRENT_VERSION"]),
        staging_key_id=os.environ["CELLCTL_CELL_DATA_STAGING_KEY_ID"],
        staging_application_key=os.environ["CELLCTL_CELL_DATA_STAGING_APPLICATION_KEY"],
    )


def build_reconcile_config() -> ReconcileConfig:
    # D6 step 4: the upgrade-readiness deadline is required configuration, rendered by the
    # chart (cellctl.upgradeReadyDeadlineMinutes). A first start that rebuilds a large
    # vault's catalogue can answer "warming" for many minutes, and a deadline missed
    # restores the cell and pauses the rollout, so a guessed value would do harm. The
    # chart owns the number and its bounds; cellctl refuses to start without it.
    ready_deadline = timedelta(minutes=_positive_integer_env("CELLCTL_UPGRADE_READY_DEADLINE_MINUTES"))
    # automate-cloud-releases D10: the cap on a wait that a catalogue rebuild extends, from the chart too. A cap
    # below the readiness deadline would end every attempt at the cap and never extend one.
    rebuild_deadline = timedelta(minutes=_positive_integer_env("CELLCTL_UPGRADE_REBUILD_DEADLINE_MINUTES"))
    if rebuild_deadline < ready_deadline:
        raise SystemExit("cellctl: CELLCTL_UPGRADE_REBUILD_DEADLINE_MINUTES is below CELLCTL_UPGRADE_READY_DEADLINE_MINUTES")
    kwargs: dict[str, object] = {"upgrade_ready_deadline": ready_deadline, "upgrade_rebuild_deadline": rebuild_deadline}
    # D3: the init deadline stays a 10-minute default (not pinned exactly by the
    # design), but is configurable per the coordinator's ruling rather than hardcoded.
    minutes_raw = os.environ.get("CELLCTL_INIT_DEADLINE_MINUTES")
    if minutes_raw is not None:
        kwargs["init_deadline"] = timedelta(minutes=int(minutes_raw))
    window_raw = os.environ.get("CELLCTL_BACKUP_WINDOW")  # "2-5"
    if window_raw is not None:
        kwargs["backup_window"] = parse_backup_window(window_raw)
    concurrency_raw = os.environ.get("CELLCTL_BACKUP_CONCURRENCY")
    if concurrency_raw is not None:
        kwargs["backup_concurrency"] = int(concurrency_raw)
    for field, variable in (("export_pause_copy_floor_mib", "CELLCTL_EXPORT_PAUSE_COPY_FLOOR_MIB"),
                            ("export_readback_floor_mib", "CELLCTL_EXPORT_READBACK_FLOOR_MIB"),
                            ("export_concurrency_per_node", "CELLCTL_EXPORT_CONCURRENCY_PER_NODE")):
        raw = os.environ.get(variable)
        if raw is None:
            continue
        # Digits only, as `_positive_integer_env`: Helm prints a large number from JSON as 1.073741824e+09,
        # which must not pass as a guess.
        if not (raw.isascii() and raw.isdecimal()) or int(raw) <= 0:
            raise ValueError(f"{variable} must be a positive whole number, not {raw!r}")
        kwargs[field] = int(raw)
    for field, variable, unit in (
        ("import_deadline", "CELLCTL_IMPORT_DEADLINE_MINUTES", "minutes"),
        ("import_growth_deadline", "CELLCTL_IMPORT_GROWTH_DEADLINE_MINUTES", "minutes"),
        ("import_cleanup_deadline", "CELLCTL_IMPORT_CLEANUP_DEADLINE_MINUTES", "minutes"),
        ("import_cleanup_retry", "CELLCTL_IMPORT_CLEANUP_RETRY_MINUTES", "minutes"),
        ("import_cleanup_owner_retry", "CELLCTL_IMPORT_CLEANUP_OWNER_RETRY_MINUTES", "minutes"),
        ("export_deadline", "CELLCTL_EXPORT_DEADLINE_MINUTES", "minutes"),
        # C6 names this setting. Substrate reads the same variable to state the time limit, so set both alike.
        ("export_ttl", "EXOMEM_EXPORT_TTL_HOURS", "hours"),
    ):
        raw = setting(variable)
        if raw is not None:
            amount = int(raw)
            if amount <= 0:
                raise ValueError(f"{variable} must be positive")
            kwargs[field] = timedelta(**{unit: amount})
    # automate-cloud-releases D4: required, like the readiness deadline. The
    # chart renders cellctl.upgradeConcurrencyPerNode and bounds it; without
    # it cellctl refuses to start rather than guess a rollout pace.
    kwargs["upgrade_concurrency_per_node"] = _positive_integer_env("CELLCTL_UPGRADE_CONCURRENCY_PER_NODE")
    # automate-cloud-releases D9: the chart's off switch for the prepare Job.
    kwargs["upgrade_prepare_enabled"] = _required_env("CELLCTL_UPGRADE_PREPARE_ENABLED") == "true"
    kwargs["upgrade_window"] = build_upgrade_window(kwargs.get("backup_window", DEFAULT_BACKUP_WINDOW))
    # automate-cloud-releases D3: the chart's copy of the barrier file. An entry cellctl
    # cannot read stops it here, rather than letting an attempt cross it unseen.
    kwargs["upgrade_barriers"] = load_barriers(_required_env("CELLCTL_UPGRADE_BARRIERS"))
    return ReconcileConfig(**kwargs)


def _required_env(name: str) -> str:
    raw = os.environ.get(name)
    if raw is None:
        raise ValueError(f"{name} is required: the chart renders it")
    return raw


def _bounded_integer_env(name: str, low: int, high: int) -> int:
    raw = _required_env(name)
    if not (raw.isascii() and raw.isdecimal()) or not low <= int(raw) <= high:
        raise ValueError(f"{name} must be a whole number from {low} to {high}, not {raw!r}")
    return int(raw)


def build_upgrade_window(backup_window: tuple[int, int]) -> WindowConfig:
    """automate-cloud-releases D4: the chart's `cellctl.upgradeWindow.*` values. Every
    one is required and bounded as the chart schema bounds it, and a default range that
    overlaps the nightly backup window stops cellctl: those cells would roll during
    stopped backups."""

    enabled = _required_env("CELLCTL_UPGRADE_WINDOW_ENABLED")
    if enabled not in ("true", "false"):
        raise ValueError(f"CELLCTL_UPGRADE_WINDOW_ENABLED must be true or false, not {enabled!r}")
    coverage_raw = _required_env("CELLCTL_UPGRADE_WINDOW_MIN_COVERAGE")
    try:
        coverage = float(coverage_raw)
    except ValueError:
        coverage = -1.0
    if not 0.0 <= coverage <= 1.0:
        raise ValueError(f"CELLCTL_UPGRADE_WINDOW_MIN_COVERAGE must be from 0 to 1, not {coverage_raw!r}")
    config = WindowConfig(
        enabled=enabled == "true",
        lookback_days=_bounded_integer_env("CELLCTL_UPGRADE_WINDOW_LOOKBACK_DAYS", 1, 28),
        min_coverage=coverage,
        default_hour_start=_bounded_integer_env("CELLCTL_UPGRADE_WINDOW_DEFAULT_HOUR_START", 0, 23),
        default_hour_end=_bounded_integer_env("CELLCTL_UPGRADE_WINDOW_DEFAULT_HOUR_END", 0, 23),
        idle_minutes=_bounded_integer_env("CELLCTL_UPGRADE_WINDOW_IDLE_MINUTES", 1, 30),
        force_minutes=_bounded_integer_env("CELLCTL_UPGRADE_WINDOW_FORCE_MINUTES", 1, 30),
    )
    check_default_range(config, backup_window)
    return config


def _retention_sources() -> tuple[object, ...]:
    raw = os.environ.get("CELLCTL_KEY_RETENTION_SOURCES", "[]")
    try:
        parsed = json.loads(raw)
        json.dumps(parsed, allow_nan=False)
    except ValueError:
        return (raw,)
    return tuple(parsed) if isinstance(parsed, list) else (parsed,)


def _retention_max_age() -> int | None:
    """The longest a retention source may have been observed before a cell's last live key, in whole seconds.
    A value that is missing or not above zero leaves no source fresh, so a deleted cell's date stays unknown;
    it never stops cellctl, because deleting a cell must not wait on a bad chart value."""
    raw = os.environ.get("CELLCTL_KEY_RETENTION_MAX_AGE", "")
    try:
        seconds = int(raw)
    except ValueError:
        seconds = 0
    if seconds <= 0:
        logging.getLogger("cellctl").error("cellctl: CELLCTL_KEY_RETENTION_MAX_AGE is not whole seconds above zero; "
                     "no retention source counts as fresh")
        return None
    return seconds


def build_storage_config() -> StorageConfig:
    """Read the shared cap and optional local class; accept the earlier nested cap."""

    return parse_storage_config(os.environ.get("CELLCTL_CELL_STORAGE"))


def build_alert_delivery_secret() -> tuple[str, str, str] | None:
    """CELLCTL_ALERT_DELIVERY_SECRET is `namespace/name/key` of the platform's
    alert-delivery Secret (task 2.8); unset leaves the backup-age alert to the log."""

    raw = os.environ.get("CELLCTL_ALERT_DELIVERY_SECRET")
    if not raw:
        return None
    parts = tuple(raw.split("/"))
    if len(parts) != 3 or not all(parts):
        raise ValueError("the alert delivery secret must be namespace/name/key")
    return parts


def _positive_integer_env(name: str) -> int:
    raw = os.environ.get(name)
    if raw is None:
        raise ValueError(f"{name} is required: the chart renders it")
    # Digits only: Helm prints a large number from JSON as 1.073741824e+09, which must not pass as a guess.
    if not (raw.isascii() and raw.isdecimal()) or int(raw) <= 0:
        raise ValueError(f"{name} must be a positive whole number, not {raw!r}")
    return int(raw)


def build_alert_thresholds() -> AlertThresholds:
    """The cell and rollout alerts' thresholds, which the chart renders from the
    observability contract (`alerts.pending_operation_warn_seconds`,
    `alerts.pvc_reserved_free_bytes`, `alerts.recall_lag_warn_seconds`,
    `alerts.rollout_held_warn_seconds`, `alerts.rollout_stalled_warn_seconds`,
    `alerts.canary_wait_warn_seconds`, `alerts.etcd_snapshot_warn_age_seconds`). A missing or invalid value fails cellctl at
    startup: with no default in code, the contract is the only place each number
    lives, and a guessed one would alert wrongly."""

    return AlertThresholds(
        unavailable_after=timedelta(seconds=_positive_integer_env("CELLCTL_PENDING_OPERATION_WARN_SECONDS")),
        disk_free_floor_bytes=_positive_integer_env("CELLCTL_PVC_RESERVED_FREE_BYTES"),
        recall_lag_after=timedelta(seconds=_positive_integer_env("CELLCTL_RECALL_LAG_WARN_SECONDS")),
        # automate-cloud-releases D8: the rollout alerts' thresholds, from the same contract.
        rollout_held_after=timedelta(seconds=_positive_integer_env("CELLCTL_ROLLOUT_HELD_WARN_SECONDS")),
        rollout_stalled_after=timedelta(seconds=_positive_integer_env("CELLCTL_ROLLOUT_STALLED_WARN_SECONDS")),
        canary_wait_after=timedelta(seconds=_positive_integer_env("CELLCTL_CANARY_WAIT_WARN_SECONDS")),
        etcd_snapshot_stale_after=timedelta(seconds=_positive_integer_env("CELLCTL_ETCD_SNAPSHOT_WARN_AGE_SECONDS")),
    )


def build_break_glass_settings(*, overdue_check: bool) -> BreakGlassSettings:
    """The break-glass role, TTL label, the label's format and bounds, which the chart renders from `breakGlass` in values.yaml
    for the reaper and for cellctl's overdue check alike. A missing value fails the process at startup:
    with no default in code, the chart is the one place each lives. Only the check reads the grace."""

    return BreakGlassSettings(
        role=_required_env("CELLCTL_BREAK_GLASS_ROLE"),
        ttl_label=_required_env("CELLCTL_BREAK_GLASS_TTL_LABEL"),
        ttl_pattern=re.compile(_required_env("CELLCTL_BREAK_GLASS_TTL_PATTERN")),
        max_ttl=timedelta(seconds=_positive_integer_env("CELLCTL_BREAK_GLASS_MAX_TTL_SECONDS")),
        overdue_after=(
            timedelta(seconds=_positive_integer_env("CELLCTL_BREAK_GLASS_OVERDUE_SECONDS")) if overdue_check else None
        ),
    )


def _json_env(name: str, default: str, kind: type, what: str):
    value = json.loads(os.environ.get(name, default))
    if not isinstance(value, kind):
        raise ValueError(f"{what} must be a JSON {kind.__name__}")
    return value


def build_media_edge_config() -> MediaEdgeConfig | None:
    """add-cloud-media-store: None while the chart leaves the media edge off. A half-set
    configuration refuses at startup, so a cell never renders without the keys it needs."""

    url = os.environ.get("CELLCTL_MEDIA_EDGE_URL", "")
    if not url:
        return None
    with open(os.environ["CELLCTL_MEDIA_EDGE_SIGNING_KEY_FILE"], "rb") as handle:
        signing_key = load_pem_private_key(handle.read(), password=None)
    return MediaEdgeConfig(
        url=url,
        max_object_bytes=int(os.environ["CELLCTL_MEDIA_EDGE_MAX_OBJECT_BYTES"]),
        signing_key=signing_key,
        bucket=os.environ["CELLCTL_MEDIA_EDGE_BUCKET"],
        cell_ids=tuple(_json_env("CELLCTL_MEDIA_EDGE_CELL_IDS", "[]", list, "media edge cell IDs")),
        all_cells=_json_env("CELLCTL_MEDIA_EDGE_ALL_CELLS", "false", bool, "media edge all-cells switch"),
        collect_cell_ids=tuple(_json_env("CELLCTL_MEDIA_EDGE_COLLECT_CELL_IDS", "[]", list, "media edge collect list")),
        credential_epochs=_json_env("CELLCTL_MEDIA_EDGE_CREDENTIAL_EPOCHS", "{}", dict, "media edge credential epochs"),
        store_policy=_json_env("CELLCTL_MEDIA_EDGE_STORE_POLICY", "{}", dict, "media store policy"),
        physical_headroom=float(os.environ["CELLCTL_MEDIA_PHYSICAL_HEADROOM"]),
    )


def build_media_listing() -> B2ObjectStorage | None:
    """add-cloud-media-store D7, D10: the list-only key for the media bucket, which cellctl uses for the
    physical meter and for the deletion grant relay (automate-cell-storage-deletion D1). None while the
    media edge is off, and None with one log line while the key is missing: the meter is a report, not a
    gate, and the relay then keeps every grant, so a release that reaches the cluster before its list-key
    Secret must still start."""

    if not os.environ.get("CELLCTL_MEDIA_EDGE_URL"):
        return None
    key_id, application_key = (os.environ.get("CELLCTL_MEDIA_LIST_KEY_ID"),
                               os.environ.get("CELLCTL_MEDIA_LIST_APPLICATION_KEY"))
    if not key_id or not application_key:
        logging.getLogger("cellctl").warning(
            "cellctl: the media list key is missing, so every cell's physical media figure is unknown and "
            "its hide and over-allowance alerts are off until the key's Secret exists and cellctl restarts")
        return None
    return B2ObjectStorage(
        B2Config(key_id=key_id, application_key=application_key, bucket_id=os.environ["CELLCTL_MEDIA_BUCKET_ID"])
    )


def build_catalogue_prewarm():
    """The chart owns the measured build profile and bounded timeout; absent selects the old path."""
    from .catalogue_build import BuildConfig

    if os.environ.get("CELLCTL_CATALOGUE_PREWARM", "false") != "true":
        return None
    profile = json.loads(_required_env("CELLCTL_CATALOGUE_BUILD_RESOURCES"))
    return BuildConfig(ResourceSettings(
        cpu_request=profile["requests"]["cpu"], cpu_limit=profile["limits"]["cpu"],
        memory_request=profile["requests"]["memory"], memory_limit=profile["limits"]["memory"],
    ), _positive_integer_env("CELLCTL_CATALOGUE_BUILD_TIMEOUT_SECONDS"))


def build_restic_verification() -> VerificationConfig:
    cell_ids = json.loads(os.environ.get("CELLCTL_RESTIC_VERIFICATION_CELL_IDS", "[]"))
    if not isinstance(cell_ids, list):
        raise ValueError("restic verification cell IDs must be a JSON array")
    return VerificationConfig(cell_ids=tuple(cell_ids))


def build_cluster_config() -> ClusterConfig:
    model_env_raw = os.environ.get("CELLCTL_CELL_MODEL_ENV")
    job_egress_except_raw = os.environ.get("CELLCTL_JOB_EGRESS_EXCEPT")
    attachments_limit_fallback_raw = os.environ.get("CELLCTL_ATTACHMENTS_LIMIT_FALLBACK")
    model_env = json.loads(model_env_raw) if model_env_raw else {}
    artifact_cell_ids = json.loads(os.environ.get("CELLCTL_ARTIFACT_BROKER_CELL_IDS", "[]"))
    if not isinstance(artifact_cell_ids, list):
        raise ValueError("artifact broker cell IDs must be a JSON array")
    artifact_all_cells = json.loads(os.environ.get("CELLCTL_ARTIFACT_BROKER_ALL_CELLS", "false"))
    if not isinstance(artifact_all_cells, bool):
        raise ValueError("artifact broker all-cells switch must be a JSON boolean")
    media_slot_cell_ids = json.loads(os.environ.get("CELLCTL_MEDIA_SLOT_CELL_IDS", "[]"))
    if not isinstance(media_slot_cell_ids, list):
        raise ValueError("media slot cell IDs must be a JSON array")
    media_slot_all_cells = json.loads(os.environ.get("CELLCTL_MEDIA_SLOT_ALL_CELLS", "false"))
    if not isinstance(media_slot_all_cells, bool):
        raise ValueError("media slot all-cells switch must be a JSON boolean")
    upload_cell_ids = json.loads(os.environ.get("CELLCTL_UPLOAD_CELL_IDS", "[]"))
    if not isinstance(upload_cell_ids, list):
        raise ValueError("upload cell IDs must be a JSON array")
    upload_all_cells = json.loads(os.environ.get("CELLCTL_UPLOAD_ALL_CELLS", "false"))
    if not isinstance(upload_all_cells, bool):
        raise ValueError("upload all-cells switch must be a JSON boolean")
    upload_session_cell_ids = json.loads(os.environ.get("CELLCTL_UPLOAD_SESSION_CELL_IDS", "[]"))
    if not isinstance(upload_session_cell_ids, list):
        raise ValueError("upload session cell IDs must be a JSON array")
    session_bytes_raw = os.environ.get("CELLCTL_UPLOAD_SESSION_MAX_BYTES", "").strip()
    upload_session_max_bytes = 0
    if session_bytes_raw:
        if not session_bytes_raw.isdigit() or not int(session_bytes_raw) > 0:
            raise ValueError("upload session max bytes must be a positive integer")
        upload_session_max_bytes = int(session_bytes_raw)
    dedicated_cell_ids = json.loads(os.environ.get("CELLCTL_DEDICATED_CELL_IDS", "[]"))
    if not isinstance(dedicated_cell_ids, list):
        raise ValueError("dedicated cell IDs must be a JSON array")
    media_raw = json.loads(os.environ.get("CELLCTL_MEDIA_ENGINE_CELL_IDS", "{}"))
    if not isinstance(media_raw, dict) or not all(isinstance(ids, list) for ids in media_raw.values()):
        raise ValueError("media engine cell IDs must be a JSON object of engine to cell ID array")
    media_engine_cell_ids = {engine: tuple(ids) for engine, ids in media_raw.items()}
    media_default_raw = json.loads(os.environ.get("CELLCTL_MEDIA_ENGINE_FLEET_DEFAULT", "[]"))
    if not isinstance(media_default_raw, list):
        raise ValueError("media engine fleet default must be a JSON array of engine names")
    link_default = json.loads(os.environ.get("CELLCTL_LINK_ACQUISITION_FLEET_DEFAULT", "{}"))
    link_cells = json.loads(os.environ.get("CELLCTL_LINK_ACQUISITION_CELL_SETTINGS", "{}"))
    if not isinstance(link_default, dict) or not isinstance(link_cells, dict):
        raise ValueError("link acquisition settings must be JSON objects")
    serving_vault_cells = json.loads(os.environ.get("CELLCTL_SERVING_VAULT_CELL_SETTINGS", "{}"))
    if not isinstance(serving_vault_cells, dict):
        raise ValueError("serving vault cell settings must be a JSON object")
    erasure_raw = json.loads(os.environ.get("CELLCTL_SOURCE_ERASURE_CELL_IDS", "{}"))
    if not isinstance(erasure_raw, dict) or not all(isinstance(ids, list) for ids in erasure_raw.values()):
        raise ValueError("Source erasure cell IDs must be a JSON object of identity system to cell ID array")
    faces_raw = json.loads(os.environ.get("CELLCTL_FACES_HOSTED_CELL_IDS", "[]"))
    if not isinstance(faces_raw, list):
        raise ValueError("face search cell IDs must be a JSON array of cell IDs")
    page_read_raw = json.loads(os.environ.get("CELLCTL_PAGE_READ_CELL_IDS", "[]"))
    if not isinstance(page_read_raw, list):
        raise ValueError("page read cell IDs must be a JSON array of cell IDs")
    page_read_all_cells = json.loads(os.environ.get("CELLCTL_PAGE_READ_ALL_CELLS", "false"))
    if not isinstance(page_read_all_cells, bool):
        raise ValueError("page read all-cells switch must be a JSON boolean")
    creation_images = json.loads(os.environ.get("CELLCTL_STORE_CREATION_IMAGES", "[]"))
    if not isinstance(creation_images, list):
        raise ValueError("store creation images must be a list")
    store_migration_raw = json.loads(os.environ.get("CELLCTL_STORE_MIGRATION_CELL_IDS", "[]"))
    store_rollback_raw = json.loads(os.environ.get("CELLCTL_STORE_MIGRATION_ROLLBACK_CELL_IDS", "[]"))
    if not isinstance(store_migration_raw, list) or not isinstance(store_rollback_raw, list):
        raise ValueError("store migration cell IDs must be a JSON array of cell IDs")
    store_migration_default = json.loads(os.environ.get("CELLCTL_STORE_MIGRATION_FLEET_DEFAULT", "false"))
    resources = ResourceSettings(
        cpu_request=os.environ.get("CELLCTL_CELL_CPU_REQUEST", DEFAULT_RESOURCES.cpu_request),
        cpu_limit=os.environ.get("CELLCTL_CELL_CPU_LIMIT", DEFAULT_RESOURCES.cpu_limit),
        memory_request=os.environ.get("CELLCTL_CELL_MEMORY_REQUEST", DEFAULT_RESOURCES.memory_request),
        memory_limit=os.environ.get("CELLCTL_CELL_MEMORY_LIMIT", DEFAULT_RESOURCES.memory_limit),
        passage_matrix_budget=os.environ.get(
            "CELLCTL_CELL_PASSAGE_MATRIX_BUDGET", DEFAULT_RESOURCES.passage_matrix_budget
        ),
    )
    shared_raw = json.loads(os.environ.get("CELLCTL_SHARED_WORKER", '{"mode":"off"}'))
    if not isinstance(shared_raw, dict):
        raise ValueError("shared worker policy must be a JSON object")
    shared = None
    if shared_raw.get("mode") != "off":
        if not isinstance(shared_raw.get("cell_ids", []), list):
            raise ValueError("shared worker cell IDs must be a JSON array")
        # The chart's shared-worker resources hold no budget; a shared cell has the same 3Gi limit,
        # so it takes the cell budget.
        shared_raw["resources"] = dataclasses.replace(
            ResourceSettings(**shared_raw["resources"]),
            passage_matrix_budget=resources.passage_matrix_budget,
        )
        shared_raw["cell_ids"] = tuple(shared_raw.get("cell_ids", []))
        shared = SharedWorkerPolicy(**shared_raw)
    elif set(shared_raw) != {"mode"}:
        raise ValueError("off shared worker policy accepts only mode")
    # A bad chart value fails cellctl at startup, not on every render.
    check_model_env(model_env)
    return ClusterConfig(
        catalogue_prewarm=build_catalogue_prewarm(),
        restic_verification=build_restic_verification(),
        object_storage_bucket=os.environ["CELLCTL_B2_BUCKET_NAME"],
        object_storage_endpoint=os.environ["CELLCTL_B2_ENDPOINT"],
        cell_data_backup_bucket=os.environ["CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME"],
        cell_data_staging_bucket=os.environ["CELLCTL_CELL_DATA_STAGING_BUCKET_NAME"],
        cell_data_endpoint=os.environ["CELLCTL_CELL_DATA_ENDPOINT"],
        key_retention_sources=_retention_sources(),
        key_retention_max_age=_retention_max_age(),
        access_record_enabled=os.environ.get("CELLCTL_ACCESS_RECORD_ENABLED") == "true",
        resources=resources,
        model_env=model_env,
        dedicated_cell_ids=tuple(dedicated_cell_ids),
        shared_worker=shared,
        artifact_broker_url=os.environ.get("CELLCTL_ARTIFACT_BROKER_URL", ""),
        artifact_broker_cell_ids=tuple(artifact_cell_ids),
        artifact_broker_all_cells=artifact_all_cells,
        page_read_cell_ids=tuple(page_read_raw),
        page_read_all_cells=page_read_all_cells,
        media_edge=build_media_edge_config(),
        media_slot_url=os.environ.get("CELLCTL_MEDIA_SLOT_URL", ""),
        media_slot_cell_ids=tuple(media_slot_cell_ids),
        media_slot_all_cells=media_slot_all_cells,
        upload_cell_ids=tuple(upload_cell_ids),
        upload_all_cells=upload_all_cells,
        upload_session_cell_ids=tuple(upload_session_cell_ids),
        upload_session_max_bytes=upload_session_max_bytes,
        upload_public_key=os.environ.get("CELLCTL_UPLOAD_PUBLIC_KEY", ""),
        proof_next_public_key=os.environ.get("CELLCTL_PROOF_NEXT_PUBLIC_KEY", ""),
        grant_public_key=os.environ.get("CELLCTL_GRANT_PUBLIC_KEY", ""),
        grant_next_public_key=os.environ.get("CELLCTL_GRANT_NEXT_PUBLIC_KEY", ""),
        enforce_pod_templates=os.environ.get("CELLCTL_ENFORCE_POD_TEMPLATES") == "true",
        require_qualified_images=os.environ.get("CELLCTL_REQUIRE_QUALIFIED_IMAGES") == "true",
        import_registration_url=os.environ.get("CELLCTL_IMPORT_REGISTRATION_URL", ""),
        export_executor_url=os.environ.get("CELLCTL_EXPORT_EXECUTOR_URL", ""),
        protected_executor_namespace=os.environ.get("CELLCTL_PROTECTED_EXECUTOR_NAMESPACE", ""),
        media_engine_cell_ids=media_engine_cell_ids,
        media_engine_fleet_default=tuple(media_default_raw),
        artifact_broker_metrics_namespace=os.environ.get("CELLCTL_ARTIFACT_BROKER_METRICS_NAMESPACE", ""),
        link_acquisition_fleet_default=link_default,
        link_acquisition_cell_settings=link_cells,
        serving_vault_cell_settings=serving_vault_cells,
        source_erasure_cell_ids={system: tuple(ids) for system, ids in erasure_raw.items()},
        faces_hosted_cell_ids=tuple(faces_raw),
        store_backup_checks=os.environ.get("CELLCTL_STORE_BACKUP_CHECKS") == "true",
        store_migration_estimates=json.loads(os.environ.get("CELLCTL_STORE_MIGRATION_ESTIMATES", "{}")),
        store_creation_images=tuple(creation_images),
        store_migration_retry_after=json.loads(os.environ.get("CELLCTL_STORE_MIGRATION_RETRY_AFTER", "{}")),
        store_migration_cell_ids=tuple(store_migration_raw),
        store_migration_fleet_default=store_migration_default,
        store_migration_rollback_cell_ids=tuple(store_rollback_raw),
        job_egress_except=tuple(job_egress_except_raw.split(",")) if job_egress_except_raw else (),
        storage=build_storage_config(),
        alert_delivery_secret=build_alert_delivery_secret(),
        alert_thresholds=build_alert_thresholds(),
        break_glass=build_break_glass_settings(overdue_check=True),
        capacity=CapacityConfig(
            csi_driver=os.environ.get("CELLCTL_CSI_DRIVER", "csi.hetzner.cloud"),
            headroom=int(os.environ.get("CELLCTL_ATTACHMENTS_HEADROOM", "5")),
            attachments_limit_fallback=(
                int(attachments_limit_fallback_raw) if attachments_limit_fallback_raw else None
            ),
        ),
    )


def run() -> None:
    logging.basicConfig(level=os.environ.get("CELLCTL_LOG_LEVEL", "INFO"))
    # SR-L6: at DEBUG, the kubernetes client logs full response bodies,
    # including the server-side apply response for a cell Secret -- which
    # carries that cell's bearer, restic password and B2 secret. Pinned to
    # WARNING regardless of the root level.
    logging.getLogger("kubernetes.client.rest").setLevel(logging.WARNING)

    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        k8s_config.load_incluster_config()
    else:
        k8s_config.load_kube_config()

    cluster_config = build_cluster_config()
    cluster = ClusterClient(k8s.ApiClient(), storage_config=cluster_config.storage)
    # D9: cellctl holds no key that creates, lists or deletes an application key, and no bucket-wide
    # founder credential; a pre-switch cell's stored prefix key stays until it migrates. The cell-data
    # key only lists the locked backup bucket.
    backup_listing = B2ObjectStorage(
        B2Config(
            key_id=os.environ["CELLCTL_CELL_DATA_BACKUP_LIST_KEY_ID"],
            application_key=os.environ["CELLCTL_CELL_DATA_BACKUP_LIST_APPLICATION_KEY"],
            bucket_id=os.environ["CELLCTL_CELL_DATA_BACKUP_BUCKET_ID"],
        )
    )
    media_listing = build_media_listing()
    volume_provider = HetznerVolumeProvider(read_only_token=os.environ["CELLCTL_HETZNER_READ_TOKEN"])

    async def serve():
        from .access_record import AccessRecordConfig, run_access_record_loop

        stop = asyncio.Event()
        access_task = None
        if cluster_config.access_record_enabled:
            try:
                access_task = asyncio.create_task(
                    run_access_record_loop(
                        os.environ["CELLCTL_DATABASE_DSN"],
                        AccessRecordConfig(**{
                            **json.loads(os.environ["CELLCTL_ACCESS_RECORD_READER"]),
                            # The chart supplies the deployed identity, not a reader credential default.
                            "platform_namespace": os.environ["CELLCTL_ACCESS_RECORD_PLATFORM_NAMESPACE"],
                            "platform_workload": os.environ["CELLCTL_ACCESS_RECORD_PLATFORM_WORKLOAD"],
                        }),
                        stop,
                        cluster,
                        cluster_config,
                    )
                )
            except Exception:  # noqa: BLE001 - optional recording must never gate cell reconciliation
                # Log no reader values: they include the read credential.
                logging.getLogger("cellctl").error(
                    "cellctl: configure CELLCTL_ACCESS_RECORD_READER and its rendered controller identity; access recording is unavailable"
                )
        try:
            await run_loop(
                os.environ["CELLCTL_DATABASE_DSN"],
                cluster,
                volume_provider,
                build_secrets_config(),
                cluster_config,
                config=build_reconcile_config(),
                heartbeat_path=os.environ.get("CELLCTL_HEARTBEAT_PATH", "/tmp/cellctl-heartbeat"),
                backup_listing=backup_listing,
                media_listing=media_listing,
            )
        finally:
            stop.set()
            if access_task is not None:
                access_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await access_task

    asyncio.run(serve())


def reap() -> None:
    """The break-glass reaper (D6 amendment, task 4.8): the chart's small Deployment runs this under its
    own ServiceAccount. It needs no database and no Secret, only the Kubernetes API, and every pass is
    safe to repeat."""

    logging.basicConfig(level=os.environ.get("CELLCTL_LOG_LEVEL", "INFO"))
    logging.getLogger("kubernetes.client.rest").setLevel(logging.WARNING)
    settings = build_break_glass_settings(overdue_check=False)
    period = timedelta(seconds=_positive_integer_env("CELLCTL_BREAK_GLASS_REAP_PERIOD_SECONDS"))
    heartbeat_path = _required_env("CELLCTL_HEARTBEAT_PATH")
    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        k8s_config.load_incluster_config()
    else:
        k8s_config.load_kube_config()

    def heartbeat() -> None:
        try:
            Path(heartbeat_path).touch()
        except OSError as error:
            logging.getLogger("cellctl").error("break-glass reaper could not touch %s: %s", heartbeat_path, error)

    run_reaper(
        ClusterClient(k8s.ApiClient()),
        settings,
        period,
        heartbeat=heartbeat,
        clock=lambda: datetime.now(UTC),
        sleep=time.sleep,
    )


def main(argv: list[str]) -> None:
    """No argument runs the controller. `reap` runs the break-glass reaper, which shares the image."""

    if not argv:
        run()
    elif argv == ["reap"]:
        reap()
    else:
        raise SystemExit("usage: python3 -m cellctl.main [reap]")


if __name__ == "__main__":
    main(sys.argv[1:])
