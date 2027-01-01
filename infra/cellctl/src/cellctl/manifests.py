"""Renders the D5 per-cell Kubernetes manifests as plain dicts.

cellctl applies these with server-side apply (see reconcile.py). This module
has no I/O: every function is a pure render from a `CellManifestSpec` to one
or more manifest dicts, which is what makes task 3.2's tests exercisable
without a cluster.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import math
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# The key custodian package defines a cell's namespace name and the Secret that holds its
# object-store key. cellctl reads them from there, so the two cannot drift.
from keycustodian.cells import (
    OBJECT_STORE_KEY_ID_FIELD,
    OBJECT_STORE_KEY_SECRET,
    OBJECT_STORE_KEY_SECRET_FIELD,
    namespace_name,
)

from .backup_source import (
    MEDIA_COLLECT_START,
    MEDIA_MANIFEST_PATH,
    VAULT_CHECK_COMMAND,
    media_census_command,
    media_collect_command,
    media_manifest_command,
    media_storage_command,
)
from .backup_source import SNAPSHOT_ID_RE as SNAPSHOT_ID_RE
from .barriers import image_release
from .cell_readiness import CELL_HEALTH_PORT, CELL_HEALTH_PORT_ENV, CELL_READINESS_PATH
from .export_layout import (
    ARCHIVE_BOUND,
    PACK,
    PAUSE,
    SPOOL_SUBPATH,
    UPLOAD,
    VERIFY,
    job_name,
    staging_bound_gib,
    staging_claim_name,
    verification_secret_name,
)
from .setting_alias import canonical_name, emitted_name, emitted_prefix
from .storage.topolvm import FamilyRequest
from .storage_config import GROWTH_THRESHOLD_PERCENT, LEGACY_CLASS

logger = logging.getLogger("cellctl")

# D4: part of every cell's render digest. Bump it whenever the manifests this
# module renders change, so a new cellctl release reaches cells that have
# already converged. A bump restarts them, so a change that can wait for each
# cell's next restart keeps the live value instead (LIVENESS_TIMING).
RENDER_VERSION = 5

GATEWAY_NAMESPACE = "exomem-cloud"
# D5: one long native call can hold a server's interpreter, and so /health, for a while. That stall ends by itself and
# one successful answer resets the count, so only about three minutes of failed probes restart the server. A 503 is a
# failed probe too. Readiness takes such a cell out of the gateway within seconds either way.
LIVENESS_TIMING = {"periodSeconds": 10, "timeoutSeconds": 10, "failureThreshold": 18}
# The protected executor serves the import registration from its own namespace, which the chart passes in
# (spec.protected_executor_namespace); the name and port are fixed by the chart's executor Service.
IMPORT_EXECUTOR_NAME = "exomem-protected-executor"
IMPORT_EXECUTOR_PORT = 8770
IMPORT_EXECUTOR_CA_CONFIGMAP = "exomem-protected-executor-ca"
IMPORT_REGISTRATION_LABEL = "exomem.io/import-registration"
# A protected export's three Jobs reach the same executor through the platform's own account and one projected
# volume. cellctl imports no Evermatter runtime, so these literals repeat src/evermatter/cloud_export_protocol.py;
# a test in tests/test_manifests.py fails when either side moves.
PROTECTED_EXPORTS_LABEL = "exomem.io/protected-exports"
# The namespace labels that only the platform sets on a cell's namespace, to select a feature for the cell:
# cellctl reads them (ClusterObservation) and never renders them, and its admission refuses its own writes of
# them. `cell_labels` enumerates the namespace shapes that carry each.
# The platform chart's admission guards name the same labels; a chart test fails when the two disagree.
PLATFORM_NAMESPACE_LABELS = (IMPORT_REGISTRATION_LABEL, PROTECTED_EXPORTS_LABEL)
EXPORT_WORKER_ACCOUNT = "exomem-export-worker"
EXPORT_AUTHORITY_VOLUME = "export-authority"
EXPORT_AUTHORITY_DIR = "/run/exomem/export-authority"
EXPORT_EXECUTOR_URL_ENV = "EXOMEM_CLOUD_EXPORT_EXECUTOR_URL"
GATEWAY_POD_LABEL = "app.kubernetes.io/name"
GATEWAY_POD_LABEL_VALUE = "exomem-cloud-gateway"
CELL_PORT = 8765
# cellctl runs in GATEWAY_NAMESPACE; the chart schema pins that namespace.
CELLCTL_POD_LABEL_VALUE = "cellctl"
ARTIFACT_BROKER_PORT = 8767
# The broker's /metrics port, apart from the cells' port: the chart opens it to cellctl alone.
ARTIFACT_BROKER_METRICS_PORT = 8771
ARTIFACT_BROKER_POD_LABEL_VALUE = "exomem-artifact-broker"
MEDIA_EDGE_PORT = 8769
MEDIA_EDGE_POD_LABEL_VALUE = "exomem-media-edge"
# D12, decided by the operator on 2026-10-31: the namespace label that opens the network to the edge while a
# cell's store is served or draining. The chart's edge ingress and cellctl admission select on it, and
# test_media_edge_chart imports it to keep them in step.
MEDIA_EDGE_ACCESS_LABEL = "exomem.io/media-edge-access"
# A cell's namespace carries CLOUD_CELL_LABEL, which cellctl reconciles on; the restore tooling's scratch
# namespace carries SCRATCH_OF_LABEL instead (`render_scratch_namespace`), so cellctl never treats it as a cell.
CLOUD_CELL_LABEL = "exomem.io/cloud-cell"
SCRATCH_OF_LABEL = "exomem.io/scratch-of"
# The Pods the operator restore tooling starts in a cell or scratch namespace to exec into its volume
# (infra/scripts/cloud_restore_manifests.py `helper_pod`). `cell_labels` enumerates them for admission checks.
RESTORE_HELPER_LABELS = {"app.kubernetes.io/name": "cloud-restore-helper"}
MEDIA_SLOT_PORT = 8768
MEDIA_SLOT_POD_LABEL_VALUE = "exomem-media-slot-lease"
STORAGE_CLASS = LEGACY_CLASS
CELL_VAULT_PATH = "/data/vault"
# add-cloud-media-store D4-D6: a media edge cell's Secret keys, the files its runtime reads
# them from, and the names the runtime looks them up by. The first two names are the
# interface to the media edge adapter; the store config file is the one #2140's runtime reads.
MEDIA_DIR = "/run/exomem/media"
MEDIA_VOLUME = "media"
MEDIA_CREDENTIAL_KEY = "media-edge-credential"
MEDIA_IDENTITY_KEY = "media-age-identity"
MEDIA_NAME_KEY_KEY = "media-name-key"
MEDIA_STORE_CONFIG_KEY = "media-store.json"
MEDIA_FILES = {
    MEDIA_CREDENTIAL_KEY: "edge-credential",
    MEDIA_IDENTITY_KEY: "age-identity",
    MEDIA_NAME_KEY_KEY: "name-key",
    MEDIA_STORE_CONFIG_KEY: "store.json",
}
MEDIA_ADAPTER = "media-edge"
# The store settings cellctl renders itself. The chart's policy may add to them and never replace one.
MEDIA_STORE_OWNED_KEYS = frozenset(
    {"store", "enabled", "adapter", "key_version", "name_key_path", "identity_path", "recipient",
     "max_object_bytes", "root", "growth_threshold"}
)
# D12: the hydration capacity the cell reads from the policy, a pair the store protocol fixes. The cell's
# copy is `_HYDRATION_KEYS` in src/evermatter/media_capacity.py; cellctl cannot import the cell, so change both.
# tests/test_media_capacity.py fails when they differ.
MEDIA_HYDRATION_KEYS = ("max_temporary_bytes", "max_hydrations")
MEDIA_STORE_CONFIG_ENV = "EXOMEM_MEDIA_STORE_CONFIG"
MEDIA_EDGE_URL_ENV = "EXOMEM_MEDIA_EDGE_URL"
MEDIA_EDGE_CREDENTIAL_ENV = "EXOMEM_MEDIA_EDGE_CREDENTIAL_FILE"
# collect-released-media D3: the backup Job's collector credential, a Secret key that only that Job mounts.
# The environment name is COLLECTOR_CREDENTIAL_FILE_ENV in src/evermatter/media_collect.py; cellctl cannot import
# the cell, so tests/test_media_collection.py fails when they differ.
MEDIA_COLLECTOR_CREDENTIAL_KEY = "media-edge-collector-credential"
MEDIA_COLLECTOR_DIR = "/run/exomem/media-collector"
MEDIA_COLLECTOR_VOLUME = "media-collector"
MEDIA_COLLECTOR_FILE = "collector-credential"
MEDIA_COLLECTOR_CREDENTIAL_ENV = "EXOMEM_MEDIA_EDGE_COLLECTOR_CREDENTIAL_FILE"
RUNTIME_UID = 10001
RUNTIME_GID = 10001
# The exomem.io/ label domain is kept on purpose (rename-stored-identifiers-to-evermatter D7); do not search-and-replace it.
JOB_KIND_LABEL = "exomem.io/cell-job"
# add-cloud-media-store D8: the export's three steps. The upload and the
# verification keep the plain export kind and its egress.
JOB_KIND_EXPORT = "export"
JOB_KIND_EXPORT_PAUSE = "export-pause"
JOB_KIND_EXPORT_PACK = "export-pack"
JOB_KIND_IMPORT = "import"
# Closed Job kind and name protocol for warm-cell-catalogue.
JOB_KIND_CATALOGUE_BUILD = "catalogue-build"
CATALOGUE_BUILD_APP_LABEL = "exomem-catalogue-build"
CATALOGUE_BUILD_PREFIX = "catalogue-build-"
CATALOGUE_BUILD_NAME_RE = re.compile(re.escape(CATALOGUE_BUILD_PREFIX) + r"[0-9a-f]{16}")
CATALOGUE_BUILD_NODE_ANNOTATION = "exomem.io/catalogue-build-node"
CATALOGUE_BUILD_CANCELLED_ANNOTATION = "exomem.io/catalogue-build-cancelled"
CATALOGUE_BUILD_OUTCOME_ANNOTATION = "exomem.io/catalogue-build-outcome"
CATALOGUE_BUILD_JOB_ANNOTATION = "exomem.io/catalogue-build-job"
# restore-original-from-operator-offer D7: the operator's offer Job, whose Secret-backed request and name are one
# closed protocol with `exomem cell-original-offer` (src/evermatter/cell_original_offer.py); a test pins the two equal.
JOB_KIND_ORIGINAL_OFFER = "original-offer"
ORIGINAL_OFFER_NAME = "original-offer"
ORIGINAL_OFFER_REQUEST_DIR = "/run/exomem/original-offer"
ORIGINAL_OFFER_REQUEST_FIELDS = ("snapshot", "path", "kind", "sha256")
ORIGINAL_OFFER_DEADLINE_SECONDS = 3600
# automate-cloud-releases D9: the kubelet pulls the image; the pod needs no
# egress of its own.
JOB_KIND_PREPARE = "prepare"

# require-attested-cloud-deploys task 4.9: the one label that asks the deploy tier's Job policy to verify
# a Job's image. The chart's image-admission profile holds this row (`jobImageCheck`); cellctl's image does
# not carry the chart's files, so a test pins the two equal. Only the Jobs that run a target release's
# image carry it: the prepare Job and the catalogue build Job.
JOB_IMAGE_CHECK_LABEL = "exomem.io/image-check"
JOB_IMAGE_CHECK_RELEASE = "release"
NO_PUBLIC_EGRESS_JOB_KINDS = (JOB_KIND_EXPORT_PACK, JOB_KIND_EXPORT_PAUSE, JOB_KIND_PREPARE)
JOB_EGRESS_POLICY = "job-egress"
EXPORT_STAGING_DIR = "/staging"
INIT_CONTAINER_NAME = "cell-init"
CELL_CONTAINER_NAME = "exomem"
POD_SECURITY_VERSION = "v1.35"

# D5: the Secret key that tells cell-init the cell has a recorded backup.
BACKED_UP_KEY = "backed-up"
STORE_CREATE_KEY = "store-create"
# Only cell-init reads "<action>:[<failure reference>:]<restic id>".
# The variable renders under the cell image's prefix (CellManifestSpec.env_name). src/evermatter/cell_store.py
# reads it, and tests/test_cell_store.py parses this render with it so the two copies cannot drift.
STORE_MIGRATION_KEY = "store-migration"
STORE_MIGRATION_ENV = "EXOMEM_CLOUD_STORE_MIGRATION"
# The store migration actions a hold can pin: the closed set that cell-init's key protocol fixes.
STORE_MIGRATE = "migrate"
STORE_ROLLBACK = "rollback"
# The restic tag of a store migration's restore point. src/evermatter/cell_backup.py owns it, and
# tests/test_cell_backup.py keeps this copy equal.
RESTORE_POINT_TAG = "store-migration-restore-point"

HOLD_ANNOTATION = "exomem.io/hold"
HOLD_STARTED_ANNOTATION = "exomem.io/hold-started-at"
PREVIOUS_IMAGE_ANNOTATION = "exomem.io/previous-image"
PRE_UPGRADE_SNAPSHOT_ANNOTATION = "exomem.io/pre-upgrade-snapshot"
# automate-cloud-releases D6: a local cell's pre-upgrade VolumeSnapshot name.
PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION = "exomem.io/pre-upgrade-volume-snapshot"
TARGET_APPLIED_ANNOTATION = "exomem.io/target-applied-at"
# automate-cloud-releases D10: when the waiting target last showed catalogue rebuild progress.
REBUILD_SEEN_ANNOTATION = "exomem.io/upgrade-rebuild-seen-at"
RESTORED_SNAPSHOT_ANNOTATION = "exomem.io/restored-snapshot"
# Not in D6's own annotation list: bookkeeping so the D6/D8 backoff can
# double per consecutive failure and reset on success, without a DB column.
BACKUP_RETRY_AFTER_ANNOTATION = "exomem.io/backup-retry-after"
BACKUP_RETRY_MINUTES_ANNOTATION = "exomem.io/backup-retry-minutes"
# D3 (move-cloud-cells-to-local-storage): an hourly hold's outcome, kept on the
# StatefulSet while the hold removes its clone and snapshot.
BACKUP_OUTCOME_ANNOTATION = "exomem.io/backup-outcome"
# D4: a restore hold that relocates the cell, naming the volume it leaves.
RELOCATION_ANNOTATION = "exomem.io/relocation-volume"
# D10: the size an hourly hold grows its cell to once its clone is gone.
BACKUP_FAMILY_ANNOTATION = "exomem.io/backup-family-request"
GROW_STORAGE_ANNOTATION = "exomem.io/grow-storage-gib"
# D4: the render digest, compared against on every pass so a change that is
# not a row change (bearer rotation, chart-level cell settings) still
# reaches a converged cell.
RENDER_DIGEST_ANNOTATION = "exomem.io/render-digest"
# D4: when a digest-only re-apply last landed. The next digest candidate waits
# only while a cell re-applied less than 10 minutes ago is not yet Ready.
RENDER_DIGEST_APPLIED_AT_ANNOTATION = "exomem.io/render-digest-applied-at"
# D4: the row generation this StatefulSet was rendered for. A pass changes
# the live StatefulSet when this or the render digest differs from the row,
# and such a pass never also records convergence.
ROW_GENERATION_ANNOTATION = "exomem.io/row-generation"
# automate-cloud-releases D4: an attempt's pinned target and its phase, inside the
# upgrade hold.
UPGRADE_TARGET_ANNOTATION = "exomem.io/upgrade-target"
UPGRADE_PHASE_ANNOTATION = "exomem.io/upgrade-phase"
# hosted-tenant-cell: the store migration action an upgrade hold pinned at its start, and the restic id of the
# restore point that its restore-point backup recorded. cell-init's key renders only while both are set.
STORE_MIGRATION_ANNOTATION = "exomem.io/store-migration"
STORE_RESTORE_POINT_ANNOTATION = "exomem.io/store-restore-point"
# hosted-tenant-cell: marks an upgrade hold that changes no image and exists for its store action alone. Equal images
# do not say so: an ordinary recovery can also end on the image that the cell ran before.
STORE_MOVE_ANNOTATION = "exomem.io/store-move"
# hosted-tenant-cell: this attempt's store action ended and the cell served, so its restore point may be behind saves.
STORE_SERVED_ANNOTATION = "exomem.io/store-served"
# D4: the cell's upgrade window ("<hour> history" or "<hour> default"), its UTC
# day, and when the cell first fell behind its target. They sit on the
# StatefulSet's metadata, never its pod template, so writing them restarts no
# pod, and the render digest leaves them out.
UPGRADE_WINDOW_ANNOTATION = "exomem.io/upgrade-window"
UPGRADE_WINDOW_AT_ANNOTATION = "exomem.io/upgrade-window-at"
CANDIDATE_SINCE_ANNOTATION = "exomem.io/candidate-since"
ROLLOUT_ANNOTATIONS = (UPGRADE_WINDOW_ANNOTATION, UPGRADE_WINDOW_AT_ANNOTATION, CANDIDATE_SINCE_ANNOTATION)


def upgrade_start_annotations(
    started_at: str, previous_image: str, target: str, store_migration: str | None = None, store_move: bool = False,
) -> dict[str, str]:
    """warm-cell-catalogue: the hold that an upgrade start writes by patch, not by
    server-side apply, in the pass that cancels the cell's catalogue builds."""

    annotations = {HOLD_ANNOTATION: "upgrade", HOLD_STARTED_ANNOTATION: started_at,
                   PREVIOUS_IMAGE_ANNOTATION: previous_image, UPGRADE_TARGET_ANNOTATION: target}
    if store_migration is not None:
        annotations[STORE_MIGRATION_ANNOTATION] = store_migration
    if store_move:
        annotations[STORE_MOVE_ANNOTATION] = "true"
    return annotations


# The keys that patch writes, read from the function itself so the ownership
# check in ClusterClient.observe_cells cannot drift from what the patch writes.
UPGRADE_START_ANNOTATION_KEYS = frozenset(upgrade_start_annotations("", "", "", store_migration="", store_move=True))


def _check_literal_service_url(endpoint: str, port: int, name: str) -> None:
    """The preflighted Service IPv4 address needs neither runtime DNS nor discovery."""
    if not endpoint:
        return
    try:
        parsed = urlsplit(endpoint)
        address = ipaddress.IPv4Address(parsed.hostname or "")
        private = any(address in ipaddress.IPv4Network(cidr) for cidr in (
            "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
        ))
        valid = private and endpoint in (f"http://{address}:{port}", f"http://{address}:{port}/")
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{name} endpoint must be literal RFC1918 IPv4 HTTP on port {port}")


def check_artifact_broker_url(endpoint: str) -> None:
    _check_literal_service_url(endpoint, ARTIFACT_BROKER_PORT, "artifact broker")


def check_media_edge_url(endpoint: str) -> None:
    _check_literal_service_url(endpoint, MEDIA_EDGE_PORT, "media edge")


def check_media_slot_url(endpoint: str) -> None:
    _check_literal_service_url(endpoint, MEDIA_SLOT_PORT, "media slot")


def _check_ed25519_public_key(pem: str, name: str) -> Ed25519PublicKey | None:
    """Like the cell, accept only an Ed25519 public key PEM, and never echo the value."""
    if not pem:
        return None
    try:
        key = serialization.load_pem_public_key(pem.strip().encode("ascii"))
    except (ValueError, TypeError, UnicodeError):
        key = None
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError(f"{name} must be an Ed25519 public key PEM")
    return key


def check_upload_public_key(pem: str) -> None:
    """The cell refuses to start on a malformed upload key, so refuse it here first."""
    _check_ed25519_public_key(pem, "cell upload public key")


def check_operation_key_rotation(*, proof: str, proof_next: str, grant: str, grant_next: str) -> None:
    """Keep the proof and grant signers separate, even when the proof key comes from a Secret."""
    if (proof_next and not proof) or (grant_next and not grant):
        raise ValueError("a next operation key requires a current key of the same kind")
    keys = (
        _check_ed25519_public_key(proof, "cell proof public key"),
        _check_ed25519_public_key(proof_next, "cell next proof public key"),
        _check_ed25519_public_key(grant, "cell grant public key"),
        _check_ed25519_public_key(grant_next, "cell next grant public key"),
    )
    identities = [key.public_bytes_raw() for key in keys if key is not None]
    if len(set(identities)) != len(identities):
        raise ValueError("cell proof and grant keys must all be distinct")



def setting_prefix(image: str | None, image_releases: Mapping[str, str]) -> str:
    """The prefix of the setting names a cell on `image` reads, from the image history's release for it."""
    return emitted_prefix(image_release(image, image_releases))

@dataclass(frozen=True)
class ResourceSettings:
    cpu_request: str = "125m"
    cpu_limit: str = "2"
    memory_request: str = "512Mi"
    memory_limit: str = "3Gi"
    # The resident passage matrix ceiling of the serving pod, rendered as
    # EXOMEM_PASSAGE_MATRIX_BYTES. It sits with the memory limit because it is a share of it:
    # 512Mi is the budget the 2026-11-14 qualification measured in the default 3Gi cell.
    passage_matrix_budget: str = "512Mi"


# limits.memory of one backup/restore/init Job pod (`_job_pod_spec` and the
# cell-init container). The quota counts every non-terminal pod, so limits.memory
# carries this much headroom over the serving pod's own limit. Only that key has
# it: requests.cpu, requests.memory and limits.cpu still equal the serving pod's
# values, so a Job next to the serving pod is bounded by those.
JOB_MEMORY_LIMIT_MIB = 1024
# The decode budget of a cell pod that selects the `images` engine (spec
# preserved-image-access, "Agents see stored images as image content": a Cloud
# cell decodes each image in a bounded child): the child's
# whole cap, measured against the image pixel ceiling with margin. It must
# equal the runtime's image-view budget (media_brakes.IMAGES_VMDATA_MIB),
# which the child's VmData limit enforces. The scheduler sees the raised
# value below, not this number.
IMAGE_VIEW_MEMORY_MIB = 1024
# The fraction of the pod's cgroup limit the media brakes admit work under —
# media_brakes' default admission fraction, tied to it by test.
MEDIA_ADMISSION_FRACTION = 0.8
# The raise the scheduler sees. cgroup memory.max grows by the raise, but
# admission takes only MEDIA_ADMISSION_FRACTION of it, so the raise is the
# budget divided by the fraction: less, and ingestion loses headroom to the
# image reserve the budget subtracts whole.
IMAGE_VIEW_RAISE_MIB = math.ceil(IMAGE_VIEW_MEMORY_MIB / MEDIA_ADMISSION_FRACTION)
# Requests of one backup/restore Job pod.
JOB_CPU_REQUEST = "100m"
JOB_MEMORY_REQUEST = "256Mi"
JOB_CPU_LIMIT = "1"


def _memory_mib(quantity: str) -> int:
    """A Gi/Mi memory quantity in MiB; anything else is a chart-value error."""
    for suffix, factor in (("Gi", 1024), ("Mi", 1)):
        if quantity.endswith(suffix) and quantity.removesuffix(suffix).isdigit():
            return int(quantity.removesuffix(suffix)) * factor
    raise ValueError(f"memory quantity must be a whole number of Gi or Mi, got {quantity!r}")


def _quota_memory_limit(memory_limit: str, jobs: int) -> str:
    return _memory(_memory_mib(memory_limit) + jobs * JOB_MEMORY_LIMIT_MIB)


def raise_memory(quantity: str, mib: int) -> str:
    """A Gi/Mi quantity raised by `mib` MiB."""
    return _memory(_memory_mib(quantity) + mib)


def memory_mib(quantity: str) -> int:
    """A Gi/Mi memory quantity in MiB; anything else is a chart-value error."""
    return _memory_mib(quantity)


@dataclass(frozen=True)
class CellManifestSpec:
    """Everything the D5 renderers need for one cell, for one reconcile pass."""

    cell_id: str
    image: str
    replicas: int
    read_only: bool
    # The size the claim and quota render at: CellRow.size_gib for a local
    # claim, storage_gib for a Hetzner one (reconcile.py).
    storage_gib: int = 10
    resources: ResourceSettings = field(default_factory=ResourceSettings)
    catalogue_build_resources: ResourceSettings | None = None
    model_env: dict[str, str] = field(default_factory=dict)
    dedicated_node: bool = False
    placement: dict = field(default_factory=dict)
    # D7: the class of the cell's claim, kept until the cell migrates.
    storage_class: str = STORAGE_CLASS
    # A cell on a node-local volume (move-cloud-cells-to-local-storage): its
    # cell-init carries the empty-vault guard (D5) and its quota admits the
    # hourly backup's clone and Job (D3). Cells on Hetzner volumes render as
    # before.
    local_volume: bool = False
    # D5: the cell has a recorded backup. Written into the Secret only, so
    # the first backup changes neither the pod template nor the digest.
    backed_up: bool = False

    # Secret material (D7). cellctl renders these from the row and its master
    # keys on every pass; it never reads the Secret back.
    bearer_current: str = ""
    bearer_previous: str | None = None
    backup_password: str = ""
    volume_passphrase: str = ""
    # An old cell's own stored key, rendered into its Secret. A new cell has none: its Jobs
    # read the key the custodian wrote (OBJECT_STORE_KEY_SECRET).
    b2_key_id: str = ""
    b2_key_secret: str = ""

    # D4/D6 hold and rollout-attempt annotations, or None outside a hold.
    hold_kind: str | None = None
    hold_started_at: str | None = None
    previous_image: str | None = None
    pre_upgrade_snapshot: str | None = None
    pre_upgrade_volume_snapshot: str | None = None
    target_applied_at: str | None = None
    rebuild_seen_at: str | None = None
    restored_snapshot: str | None = None
    backup_outcome: str | None = None
    relocation_volume: str | None = None
    grow_storage_gib: int | None = None
    backup_family_request: str | None = None
    backup_family_size_bytes: int | None = None
    upgrade_target: str | None = None
    upgrade_phase: str | None = None
    store_backup_checks: bool = False
    store_create: bool = False
    # Keep the optional reference stable after consuming the key. Its removal would restart the pod.
    store_create_ref: bool = False
    store_migration: str | None = None
    store_restore_point: str | None = None
    store_move: bool = False
    store_served: bool = False
    # D4: the window and candidate-since annotations, copied from the live
    # object (or this pass's new values) into every render, because server-side
    # apply drops an annotation its manager stops sending.
    rollout_annotations: tuple[tuple[str, str], ...] = ()

    # D6/D8: the backup-retry-after backoff. Unlike the hold annotations
    # above, these must survive a hold ending, so render_statefulset writes
    # them unconditionally rather than only while spec.hold_kind is set.
    backup_retry_after: str | None = None
    backup_retry_minutes: int | None = None

    # D4: the render digest for this pass's non-secret inputs, always
    # written so the next pass can detect drift even outside a hold.
    render_digest: str | None = None
    render_digest_applied_at: str | None = None
    row_generation: int | None = None
    # The live StatefulSet's liveness timing, set only while its serving pod stays; None renders LIVENESS_TIMING.
    liveness_timing: Mapping[str, int] | None = None

    # D5: CIDR ranges the job-egress NetworkPolicy excepts from its
    # otherwise-0.0.0.0/0 rule to object storage on 443.
    job_egress_except: tuple[str, ...] = ()
    artifact_broker_url: str = ""
    # cloud-multimodal-processing D10: the node media-slot lease a cell asks before a media child.
    media_slot_url: str = ""
    # The PEM public half of the gateway's artifact signing pair, or "" for a cell
    # that does not serve the upload handoff. Public material, so it renders as a value.
    upload_public_key: str = ""
    # add-cloud-upload-sessions D4: the session cap in bytes, or 0 for a cell that serves no
    # session routes. Renders as the switch and UPLOAD_SESSION_MAX_BYTES together, under spec.env_name().
    upload_session_max_bytes: int = 0
    # contain-cloud-controller-compromise D1: the same public key, for the proof the gateway signs for every
    # cell. It selects no feature, so every cell receives it and the upload key still marks the upload cells.
    proof_public_key: str = ""
    proof_next_public_key: str = ""
    # contain-cloud-controller-compromise D2/D4: the anchors an import or export Job checks its grant and
    # presigned URLs against. Only those Jobs receive them. The endpoint and the bucket are the ones
    # cellctl itself presigns for; the grant key is "" until Substrate signs grants.
    object_store_endpoint: str = ""
    object_store_bucket: str = ""
    grant_public_key: str = ""
    grant_next_public_key: str = ""
    enforce_pod_templates: bool = False
    import_registration_url: str = ""
    # The executor's export URL (its origin plus the protocol's export path), which is also the audience of the
    # export Jobs' token. "" renders no protected export Job and no policy for one.
    export_executor_url: str = ""
    protected_executor_namespace: str = ""
    # cloud-multimodal-processing D7: the media engines switched on in this cell,
    # comma-separated, or "" to leave the image's default (every engine off).
    media_engines: str = ""
    # acquire-sources-from-links: the cell's link-acquisition setting JSON, or "" to keep the cell's own column.
    link_acquisition: str = ""
    # name-the-serving-vault D4: the cell's serving-vault settings as (EXOMEM_ name, value) pairs, and the
    # operator's read-only switch, which holds the cell read-only whatever its desired_state says.
    serving_vault: tuple[tuple[str, str], ...] = ()
    operator_read_only: bool = False
    # erase-captured-source: the cell's Source erasure policy JSON, or "" to keep erasure off.
    source_erasure_policy: str = ""
    # add-face-search D9a: whether the operator enabled face search for this cell.
    faces_hosted: bool = False
    # add-cloud-media-store D4-D6: a cell the media edge serves. The URL selects the
    # cell; the rest is its standard-mode key bundle and edge credential, all or none.
    media_edge_url: str = ""
    media_edge_credential: str = ""
    media_age_identity: str = ""
    media_recipient: str = ""
    media_name_key: bytes = b""
    media_key_version: int = 0
    media_max_object_bytes: int = 0
    # Operator-set eviction and hydration settings the runtime reads from the same file.
    media_store_policy: dict[str, bool | int | float] = field(default_factory=dict)
    # D12: False for a turned-off cell that keeps its key, credential and egress until it drains.
    # Its runtime offloads nothing new and still hydrates its evicted originals.
    media_store_enabled: bool = True
    # A cell that holds a media key bundle but that the edge does not serve. It keeps its store
    # identity, disabled, so its evicted originals still read as evicted, never as deleted. It
    # gets no credential, no key and no egress to the edge.
    media_store_retained: bool = False
    # collect-released-media D3: a cell whose backup Job condemns its released names through the edge, served,
    # draining or retained. Only the backup Job receives the URL, the credential and egress to the edge.
    media_collector_url: str = ""
    media_collector_credential: str = ""
    # The image history's release tags by digest (db.read_image_releases). They choose the prefix of the
    # setting names rendered for `image`, so a spec copied onto another image renders that image's names.
    image_releases: Mapping[str, str] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        check_artifact_broker_url(self.artifact_broker_url)
        check_media_edge_url(self.media_edge_url)
        check_media_slot_url(self.media_slot_url)
        check_upload_public_key(self.upload_public_key)
        check_operation_key_rotation(
            proof=self.proof_public_key, proof_next=self.proof_next_public_key,
            grant=self.grant_public_key, grant_next=self.grant_next_public_key,
        )
        if self.media_edge_url and not (
            self.media_edge_credential and self.media_age_identity and self.media_recipient
            and len(self.media_name_key) == 32 and self.media_key_version > 0 and self.media_max_object_bytes > 0
        ):
            raise ValueError("a media edge cell needs its credential, key bundle, key version and object bound")
        if self.media_edge_url and self.media_store_retained:
            raise ValueError("a cell the media edge serves does not also retain a disabled store")
        if self.media_edge_url:
            check_media_store_policy(self.media_store_policy)
        check_media_edge_url(self.media_collector_url)
        if bool(self.media_collector_url) != bool(self.media_collector_credential):
            raise ValueError("a collecting cell needs both the media edge URL and its collector credential")

    @property
    def media_store(self) -> bool:
        """Whether the cell's runtime gets a media store configuration, served or retained."""
        return bool(self.media_edge_url) or self.media_store_retained

    def env_name(self, name: str) -> str:
        """`name`, a setting name, as the cell's image reads it: EVERMATTER_ from release S1, else EXOMEM_."""
        return emitted_name(name, setting_prefix(self.image, self.image_releases))

    @property
    def namespace(self) -> str:
        return namespace_name(self.cell_id)

    @property
    def secret_name(self) -> str:
        return "cell-credentials"

    @property
    def pvc_name(self) -> str:
        return "cell-data"

    @property
    def statefulset_name(self) -> str:
        return "cell"


def _labels(spec: CellManifestSpec) -> dict[str, str]:
    return _cell_labels(spec.cell_id)


def _cell_labels(cell_id: str) -> dict[str, str]:
    return {
        "app.kubernetes.io/name": "exomem-cell",
        "app.kubernetes.io/part-of": "exomem-cloud",
        "exomem.io/cell": cell_id,
    }


def _selector_labels(spec: CellManifestSpec) -> dict[str, str]:
    return {
        "app.kubernetes.io/name": "exomem-cell",
        "exomem.io/cell": spec.cell_id,
    }


def render_namespace(spec: CellManifestSpec) -> dict:
    return render_cell_namespace(spec.cell_id, media_edge_access=bool(spec.media_edge_url))


def render_cell_namespace(cell_id: str, *, media_edge_access: bool) -> dict:
    """A cell's namespace with every label cellctl owns on it, so an apply of it alone drops none."""
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": namespace_name(cell_id),
            "labels": {
                **_cell_labels(cell_id),
                CLOUD_CELL_LABEL: cell_id,
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": POD_SECURITY_VERSION,
                "pod-security.kubernetes.io/audit": "restricted",
                "pod-security.kubernetes.io/audit-version": POD_SECURITY_VERSION,
                "pod-security.kubernetes.io/warn": "restricted",
                "pod-security.kubernetes.io/warn-version": POD_SECURITY_VERSION,
                # D12: the label follows the credential. In the render that drops the credential the namespace
                # applies before the Secret, so the label leaves first and the credential next; the active-set
                # entry leaves at the next pass's start.
                **({MEDIA_EDGE_ACCESS_LABEL: "true"} if media_edge_access else {}),
            },
        },
    }


def render_scratch_namespace(cell_namespace: dict, name: str, cell_id: str) -> dict:
    """The scratch restore namespace for a rendered cell namespace: renamed, without the cell label that
    cellctl reconciles on, and labelled as the scratch copy of the cell. The restore tooling and the admission
    label render both call it, so both see the same labels. A namespace without the cell label raises."""
    labels = dict(cell_namespace["metadata"]["labels"])
    labels.pop(CLOUD_CELL_LABEL)
    labels[SCRATCH_OF_LABEL] = cell_id
    return {**cell_namespace, "metadata": {**cell_namespace["metadata"], "name": name, "labels": labels}}


def _cpu_millicores(quantity: str) -> int:
    """A whole-millicore CPU quantity; anything else is a chart-value error."""
    if quantity.endswith("m") and quantity.removesuffix("m").isdigit():
        return int(quantity.removesuffix("m"))
    if quantity.isdigit():
        return int(quantity) * 1000
    raise ValueError(f"cpu quantity must be whole cores or millicores, got {quantity!r}")


def _cpu(millicores: int) -> str:
    return str(millicores // 1000) if millicores % 1000 == 0 else f"{millicores}m"


def _memory(mib: int) -> str:
    return f"{mib // 1024}Gi" if mib % 1024 == 0 else f"{mib}Mi"


def render_resource_quota(spec: CellManifestSpec) -> dict:
    r = spec.resources
    # add-cloud-media-store D8: an export's staging claim, and its upload and
    # pack Jobs, which run beside the serving pod after the pause.
    staging_gib = staging_bound_gib(spec.storage_gib)
    jobs = 2
    hard = {
        "persistentvolumeclaims": "2",
        "requests.storage": f"{spec.storage_gib + staging_gib}Gi",
        # The serving pod, the export's upload and pack, and one slot for a
        # backup/restore Job that briefly overlaps it during a hold transition.
        "pods": "4",
    }
    if spec.local_volume:
        # D3: the hourly backup runs beside the serving pod too, so the quota
        # also admits its clone claim (a claim of the cell's size), its Job
        # and that Job's requests and CPU limit.
        jobs = 3
        hard.update({
            "persistentvolumeclaims": "3",
            "requests.storage": f"{2 * spec.storage_gib + staging_gib}Gi",
            "pods": "5",
        })
    hard.update({
        "requests.cpu": _cpu(_cpu_millicores(r.cpu_request) + jobs * _cpu_millicores(JOB_CPU_REQUEST)),
        "requests.memory": _memory(_memory_mib(r.memory_request) + jobs * _memory_mib(JOB_MEMORY_REQUEST)),
        "limits.cpu": _cpu(_cpu_millicores(r.cpu_limit) + jobs * _cpu_millicores(JOB_CPU_LIMIT)),
        "limits.memory": _quota_memory_limit(r.memory_limit, jobs),
    })
    if spec.catalogue_build_resources is not None:
        build = spec.catalogue_build_resources
        hard["pods"] = str(int(hard["pods"]) + 1)
        hard["requests.cpu"] = _cpu(_cpu_millicores(hard["requests.cpu"]) + _cpu_millicores(build.cpu_request))
        hard["limits.cpu"] = _cpu(_cpu_millicores(hard["limits.cpu"]) + _cpu_millicores(build.cpu_limit))
        hard["requests.memory"] = _memory(_memory_mib(hard["requests.memory"]) + _memory_mib(build.memory_request))
        hard["limits.memory"] = _memory(_memory_mib(hard["limits.memory"]) + _memory_mib(build.memory_limit))
    return {
        "apiVersion": "v1",
        "kind": "ResourceQuota",
        "metadata": {"name": "cell-quota", "namespace": spec.namespace, "labels": _labels(spec)},
        "spec": {"hard": hard},
    }


def render_network_policies(spec: CellManifestSpec) -> list[dict]:
    """Default deny, runtime ingress from the gateway to the cell port and from
    cellctl to the health-only port, optional broker and media edge egress, and
    backup/restore Jobs limited to TCP 443 plus DNS (D5, D11)."""

    default_deny = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": "default-deny",
            "namespace": spec.namespace,
            "labels": _labels(spec),
        },
        "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
    }
    runtime_ingress = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": "runtime-ingress",
            "namespace": spec.namespace,
            "labels": _labels(spec),
        },
        "spec": {
            "podSelector": {"matchLabels": _selector_labels(spec)},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": GATEWAY_NAMESPACE
                                }
                            },
                            "podSelector": {
                                "matchLabels": {GATEWAY_POD_LABEL: GATEWAY_POD_LABEL_VALUE}
                            },
                        }
                    ],
                    "ports": [{"protocol": "TCP", "port": CELL_PORT}],
                },
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": GATEWAY_NAMESPACE
                                }
                            },
                            "podSelector": {
                                "matchLabels": {GATEWAY_POD_LABEL: CELLCTL_POD_LABEL_VALUE}
                            },
                        }
                    ],
                    "ports": [{"protocol": "TCP", "port": CELL_HEALTH_PORT}],
                },
            ],
            "egress": [],
        },
    }
    # These peers and ports are the closed services implemented by the platform schema.
    for url, pod_label_value, port in (
        (spec.artifact_broker_url, ARTIFACT_BROKER_POD_LABEL_VALUE, ARTIFACT_BROKER_PORT),
        (spec.media_edge_url, MEDIA_EDGE_POD_LABEL_VALUE, MEDIA_EDGE_PORT),
        (spec.media_slot_url, MEDIA_SLOT_POD_LABEL_VALUE, MEDIA_SLOT_PORT),
    ):
        if url:
            runtime_ingress["spec"]["egress"].append({
                "to": [{
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": GATEWAY_NAMESPACE}},
                    "podSelector": {"matchLabels": {GATEWAY_POD_LABEL: pod_label_value}},
                }],
                "ports": [{"protocol": "TCP", "port": port}],
            })
    # L4: a bare `ports: [443]` rule with no `to:` reaches any in-cluster
    # listener and the node's hostPort on 443, not just object storage. An
    # ipBlock of 0.0.0.0/0 that excepts the cluster/private/CGNAT/link-local
    # ranges (chart value cells.jobEgressExcept) keeps the intended "object
    # storage on the public internet" scope while blocking in-cluster and
    # metadata-service targets. The local rehearsal overrides the value so
    # its in-cluster S3 double stays reachable.
    egress_443_to: list[dict] = [{"ipBlock": {"cidr": "0.0.0.0/0", "except": list(spec.job_egress_except)}}]
    dns_egress = {
        "to": [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
        }],
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
    }
    job_egress = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": JOB_EGRESS_POLICY,
            "namespace": spec.namespace,
            "labels": _labels(spec),
        },
        "spec": {
            # add-cloud-media-store D8: the export's pause and its pack, which holds
            # the media key, get no public egress. Like every cell pod, they reach
            # only the peers runtime-ingress names, the media edge among them.
            "podSelector": {"matchExpressions": [
                {"key": JOB_KIND_LABEL, "operator": "Exists"},
                {"key": JOB_KIND_LABEL, "operator": "NotIn", "values": [*NO_PUBLIC_EGRESS_JOB_KINDS, *([JOB_KIND_CATALOGUE_BUILD] if spec.catalogue_build_resources else [])]},
            ]},
            "policyTypes": ["Egress"],
            "egress": [
                {"to": egress_443_to, "ports": [{"protocol": "TCP", "port": 443}]},
                dns_egress,
            ],
        },
    }
    if spec.media_collector_url:
        # collect-released-media D3: the policy selects every Job, and the edge's own ingress admits only the
        # backup Job's pods, which alone mount the collector credential.
        job_egress["spec"]["egress"].append({
            "to": [{
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": GATEWAY_NAMESPACE}},
                "podSelector": {"matchLabels": {GATEWAY_POD_LABEL: MEDIA_EDGE_POD_LABEL_VALUE}},
            }],
            "ports": [{"protocol": "TCP", "port": MEDIA_EDGE_PORT}],
        })
    policies = [default_deny, runtime_ingress, job_egress]
    if spec.import_registration_url:
        if not spec.protected_executor_namespace:
            raise ValueError("import registration requires the protected executor namespace")
        policies.append(_executor_egress_policy(
            spec, "import-registration", {
                "matchLabels": {**_selector_labels(spec), IMPORT_REGISTRATION_LABEL: "true"},
                "matchExpressions": [{"key": JOB_KIND_LABEL, "operator": "DoesNotExist"}],
            }, dns_egress))
    if spec.export_executor_url:
        if not spec.protected_executor_namespace:
            raise ValueError("protected exports require the protected executor namespace")
        policies.append(_executor_egress_policy(
            spec, "export-executor", {
                # Additive to job-egress and runtime-ingress: the pause and the pack gain only this one peer.
                "matchExpressions": [
                    {"key": JOB_KIND_LABEL, "operator": "In",
                     "values": [JOB_KIND_EXPORT_PAUSE, JOB_KIND_EXPORT, JOB_KIND_EXPORT_PACK]},
                ],
            }, dns_egress))
    return policies


def _executor_egress_policy(spec: CellManifestSpec, name: str, pod_selector: dict, dns_egress: dict) -> dict:
    """One egress NetworkPolicy whose only peers are the protected executor and cluster DNS."""
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": spec.namespace, "labels": _labels(spec)},
        "spec": {
            "podSelector": pod_selector,
            "policyTypes": ["Egress"],
            "egress": [
                {"to": [{
                    "namespaceSelector": {"matchLabels": {
                        "kubernetes.io/metadata.name": spec.protected_executor_namespace,
                    }},
                    "podSelector": {"matchLabels": {GATEWAY_POD_LABEL: IMPORT_EXECUTOR_NAME}},
                }], "ports": [{"protocol": "TCP", "port": IMPORT_EXECUTOR_PORT}]},
                dns_egress,
            ],
        },
    }


def _b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def check_media_store_policy(policy: dict[str, bool | int | float]) -> None:
    """D12: the hydration capacity is both keys or neither, each a positive whole number.

    The cell reads any other shape as no capacity and refuses every hydration, so a render
    refuses it here (decided 2026-10-31). `type(...) is int` refuses booleans, fractions and infinity."""
    present = [key for key in MEDIA_HYDRATION_KEYS if key in policy]
    if present and (len(present) != len(MEDIA_HYDRATION_KEYS)
                    or not all(type(policy[key]) is int and policy[key] > 0 for key in present)):
        raise ValueError("the media store policy needs max_temporary_bytes and max_hydrations together, "
                         "each a positive whole number, for its hydration capacity")


def media_store_identity(cell_id: str) -> str:
    """The store identity is per cell, so a reference restored into another cell counts as none."""
    return f"media-edge:{cell_id}"


def _media_store_config(spec: CellManifestSpec) -> str:
    """The file #2140's runtime reads: one store per vault, keyed by the vault's path.
    The store identity is per cell, so a reference restored into another cell counts as none."""
    if spec.media_store_retained:
        # Offload, eviction and hydration are off; the identity alone keeps evicted originals evicted.
        store: dict[str, object] = {"store": media_store_identity(spec.cell_id), "enabled": False, "adapter": MEDIA_ADAPTER}
        return json.dumps({"vaults": {CELL_VAULT_PATH: store}}, sort_keys=True, separators=(",", ":"))
    store = {
        **spec.media_store_policy,
        "store": media_store_identity(spec.cell_id),
        "enabled": spec.media_store_enabled,
        "adapter": MEDIA_ADAPTER,
        "key_version": str(spec.media_key_version),
        "name_key_path": f"{MEDIA_DIR}/{MEDIA_FILES[MEDIA_NAME_KEY_KEY]}",
        "identity_path": f"{MEDIA_DIR}/{MEDIA_FILES[MEDIA_IDENTITY_KEY]}",
        "recipient": spec.media_recipient,
        "max_object_bytes": spec.media_max_object_bytes,
        # D12: the one threshold cellctl grows the volume at; the cell sizes import windows below it.
        "growth_threshold": GROWTH_THRESHOLD_PERCENT / 100,
    }
    return json.dumps({"vaults": {CELL_VAULT_PATH: store}}, sort_keys=True, separators=(",", ":"))


def render_secret(spec: CellManifestSpec) -> dict:
    # D1: every class except the shared legacy one and local storage reads this Secret's
    # passphrase at node publish, and the pinned hcloud CSI driver formats a blank volume
    # as plain ext4 when it is empty. Fail closed, so an unknown class is covered too.
    if not spec.volume_passphrase and spec.storage_class != LEGACY_CLASS and not spec.local_volume:
        raise ValueError(f"refusing an empty volume passphrase for storage class {spec.storage_class!r}")
    data = {
        "cell-token": _b64(spec.bearer_current),
        "backup-password": _b64(spec.backup_password),
        "encryption-passphrase": _b64(spec.volume_passphrase),
    }
    if spec.b2_key_id:
        data.update({"b2-key-id": _b64(spec.b2_key_id), "b2-key-secret": _b64(spec.b2_key_secret)})
    if spec.bearer_previous:
        data["cell-token-previous"] = _b64(spec.bearer_previous)
    if spec.local_volume and spec.backed_up:
        data[BACKED_UP_KEY] = _b64("true")
    if spec.store_create:
        if spec.store_migration or spec.hold_kind or spec.replicas != 1:
            raise ValueError("only a first start can create the store")
        data[STORE_CREATE_KEY] = _b64("1")
    if spec.store_migration and spec.store_restore_point:
        # Only a hold that pinned an action and recorded its tagged restore point hands cell-init the key.
        data[STORE_MIGRATION_KEY] = _b64(f"{spec.store_migration}:{spec.store_restore_point}")
    if spec.media_edge_url:
        data.update({
            MEDIA_CREDENTIAL_KEY: _b64(spec.media_edge_credential),
            MEDIA_IDENTITY_KEY: _b64(spec.media_age_identity),
            MEDIA_NAME_KEY_KEY: base64.b64encode(spec.media_name_key).decode("ascii"),
            MEDIA_STORE_CONFIG_KEY: _b64(_media_store_config(spec)),
        })
    elif spec.media_store_retained:
        data[MEDIA_STORE_CONFIG_KEY] = _b64(_media_store_config(spec))
    if spec.media_collector_credential:
        data[MEDIA_COLLECTOR_CREDENTIAL_KEY] = _b64(spec.media_collector_credential)
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": spec.secret_name,
            "namespace": spec.namespace,
            "labels": _labels(spec),
        },
        "type": "Opaque",
        "data": data,
    }


def render_pvc(spec: CellManifestSpec) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {
            "name": spec.pvc_name,
            "namespace": spec.namespace,
            "labels": _labels(spec),
            "annotations": {"helm.sh/resource-policy": "keep"},
        },
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": spec.storage_class,
            "resources": {"requests": {"storage": f"{spec.storage_gib}Gi"}},
        },
    }


def render_service(spec: CellManifestSpec) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "cell", "namespace": spec.namespace, "labels": _labels(spec)},
        "spec": {
            "type": "ClusterIP",
            "selector": _selector_labels(spec),
            "ports": [{"name": "http", "port": CELL_PORT, "targetPort": "http", "protocol": "TCP"}],
        },
    }


def _pod_security_fields() -> dict:
    return {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": RUNTIME_UID,
            "runAsGroup": RUNTIME_GID,
            "fsGroup": RUNTIME_GID,
            "fsGroupChangePolicy": "OnRootMismatch",
            "seccompProfile": {"type": "RuntimeDefault"},
        },
    }


def _container_security_context() -> dict:
    return {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }


# The per-cell media engine switch (cloud-multimodal-processing D7). It is the
# variable the runtime's media_engines module reads.
MEDIA_ENGINES_ENV = "EXOMEM_MEDIA_ENGINES"
# The per-cell link-acquisition setting, the variable the runtime's acquisition_policy module reads.
LINK_ACQUISITION_ENV = "EVERMATTER_LINK_ACQUISITION"
# The per-cell Source erasure policy, the variable the runtime's source_erasure module reads.
SOURCE_ERASURE_POLICY_ENV = "EXOMEM_SOURCE_ERASURE_POLICY"
# The per-cell face search switch, the variable the runtime's face_store module reads.
FACES_HOSTED_ENV = "EXOMEM_FACES_HOSTED"
DISABLE_CLIP_ENV = "EVERMATTER_DISABLE_CLIP"
# The resident passage matrix ceiling, the variable the runtime's passage_matrix module
# reads. The platform chart sets it for every cell in cellctl.cellResources.passageMatrixBudget,
# next to the cell memory limit. The runtime still admits it against the pod's memory headroom
# and scores from disk when it does not fit. A model_env entry for the same variable replaces
# it in every cell, because model_env is cluster-wide.
PASSAGE_MATRIX_BYTES_ENV = "EXOMEM_PASSAGE_MATRIX_BYTES"


# The fixed runtime options exposed to Cloud operators through model_env.
# Each name selects a model/backend, a recall view or a memory ceiling.
MODEL_ENV_KEYS = frozenset({
    "EXOMEM_ACTIVATION_PACKET",
    "EXOMEM_ACTIVATION_TURN_SLICE",
    "EXOMEM_EMBED_BACKEND",
    "EXOMEM_WHISPER_MODEL",
    canonical_name(DISABLE_CLIP_ENV),
    PASSAGE_MATRIX_BYTES_ENV,
})
_MODEL_ENV_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]*")


def check_model_env(model_env: object) -> None:
    """Raises ValueError naming the first model_env entry cellctl refuses.
    It must be a map of upper-case names to strings. Checked when cellctl
    loads its settings, and again on every render."""

    if not isinstance(model_env, dict):
        raise ValueError("cell model environment must be a JSON object")
    validated: set[str] = set()
    for key in sorted(model_env, key=str):
        if not isinstance(key, str) or not _MODEL_ENV_NAME_RE.fullmatch(key):
            raise ValueError(f"cell model environment has an invalid name: {key!r}")
        if not isinstance(model_env[key], str):
            raise ValueError(f"cell model environment value for {key} must be a string")
        internal = canonical_name(key)
        if internal not in MODEL_ENV_KEYS:
            raise ValueError(f"cell model environment may not set {key}")
        if internal in validated:
            raise ValueError(f"cell model environment repeats {internal} under an alias")
        validated.add(internal)


# The longest signed object the cell reads (src/evermatter/cloud_origin.py MAX_TOKEN_CHARS). cellctl is a separate
# package and cannot import it; a longer value is no grant the cell would accept.
MAX_GRANT_CHARS = 8 * 1024


def _grant_args(grant: str | None, *, kind: str, operation_id: str) -> list[str]:
    """The argument that hands a Job the grant Substrate signed for its operation, or none.

    The grant is an opaque string: the Job verifies it, cellctl does not. A value that is no printable
    ASCII token within the cell's length limit is dropped with a log line that names the operation but never
    the value, and the Job then reports or refuses a missing grant. It travels as one argument and
    `_cell_command` runs it as a positional of `exec "$@"`, so no shell parses it.
    """
    if grant is None:
        return []
    if not (0 < len(grant) <= MAX_GRANT_CHARS and grant.isascii() and grant.isprintable()):
        logger.warning("%s %s has an operation grant that is not a printable ASCII token of at most %d characters; "
                       "the Job runs without it", kind, operation_id, MAX_GRANT_CHARS)
        return []
    # The joined form keeps a value that begins with "-" from reading as an option.
    return [f"--grant={grant}"]


def _cell_command(
    command: list[str], *, scratch: bool = True, fallback: str | None = None,
) -> list[str]:
    """Disable core files before any cell process; content scratch stays outside backup roots."""
    setup = "ulimit -c 0 && "
    if fallback is not None:
        # Task 4.2 removes this probe once admission excludes images that lack the subcommands.
        probe = ("from importlib.util import find_spec; "
                 "raise SystemExit(find_spec('exomem') is None or find_spec('exomem.cell_backup') is None)")
        setup += f"{{ python3 -c {shlex.quote(probe)} || {{ {fallback}; exit $?; }}; }} && "
    if scratch:
        setup += "mkdir -p /data/scratch/tmp /data/scratch/cache /data/scratch/export && "
    return ["sh", "-c", setup + 'exec "$@"', "cell-process", *command]


def _runtime_env(spec: CellManifestSpec) -> list[dict]:
    env = [
        {"name": spec.env_name("EXOMEM_CLOUD_CELL"), "value": "1"},
        {"name": spec.env_name("EXOMEM_CLOUD_CELL_ID"), "value": spec.cell_id},
        {
            "name": spec.env_name("EXOMEM_CLOUD_CELL_TOKEN"),
            "valueFrom": {"secretKeyRef": {"name": spec.secret_name, "key": "cell-token"}},
        },
        {"name": spec.env_name(CELL_HEALTH_PORT_ENV), "value": str(CELL_HEALTH_PORT)},
    ]
    if spec.bearer_previous:
        # Optional: inside a hold the StatefulSet is applied even when this
        # pass's Secret was refused, and a required reference to a key the
        # live Secret lacks would keep the pod from starting at all.
        env.append(
            {
                "name": spec.env_name("EXOMEM_CLOUD_CELL_TOKEN_PREVIOUS"),
                "valueFrom": {
                    "secretKeyRef": {
                        "name": spec.secret_name,
                        "key": "cell-token-previous",
                        "optional": True,
                    }
                },
            }
        )
    if spec.read_only or spec.operator_read_only:
        # The operator's switch renders the setting that every cell image reads: an image older than the
        # serving-vault settings ignores EXOMEM_VAULT_READ_ONLY and would take writes during a move.
        env.append({"name": spec.env_name("EXOMEM_CLOUD_READ_ONLY"), "value": "1"})
    for name, value in spec.serving_vault:
        env.append({"name": spec.env_name(name), "value": value})
    if spec.artifact_broker_url:
        env.append({"name": spec.env_name("EXOMEM_CLOUD_ARTIFACT_BROKER_URL"), "value": spec.artifact_broker_url})
    if spec.media_store:
        env.append({"name": spec.env_name(MEDIA_STORE_CONFIG_ENV), "value": f"{MEDIA_DIR}/{MEDIA_FILES[MEDIA_STORE_CONFIG_KEY]}"})
    if spec.media_edge_url:
        env.extend([
            {"name": spec.env_name(MEDIA_EDGE_URL_ENV), "value": spec.media_edge_url},
            {"name": spec.env_name(MEDIA_EDGE_CREDENTIAL_ENV), "value": f"{MEDIA_DIR}/{MEDIA_FILES[MEDIA_CREDENTIAL_KEY]}"},
        ])
    if spec.media_slot_url:
        env.append({"name": spec.env_name("EXOMEM_CLOUD_MEDIA_SLOT_URL"), "value": spec.media_slot_url})
    if spec.upload_public_key:
        env.append({"name": spec.env_name("EXOMEM_CLOUD_UPLOAD_PUBLIC_KEY"), "value": spec.upload_public_key})
    if spec.upload_session_max_bytes:
        # The two settings render together: a cap without the switch serves nothing.
        env.append({"name": spec.env_name("EXOMEM_CLOUD_UPLOAD_SESSIONS"), "value": "1"})
        env.append(
            {"name": spec.env_name("EXOMEM_UPLOAD_SESSION_MAX_BYTES"), "value": str(spec.upload_session_max_bytes)}
        )
    if spec.proof_public_key:
        env.append({"name": spec.env_name("EXOMEM_CLOUD_PROOF_PUBLIC_KEY"), "value": spec.proof_public_key})
    if spec.proof_next_public_key:
        env.append({"name": spec.env_name("EXOMEM_CLOUD_PROOF_NEXT_PUBLIC_KEY"), "value": spec.proof_next_public_key})
    env.extend(
        [
            {"name": spec.env_name("EXOMEM_VAULT_PATH"), "value": CELL_VAULT_PATH},
            {"name": "TMPDIR", "value": "/data/scratch/tmp"},
            {"name": spec.env_name("EXOMEM_LOG_DIR"), "value": "/tmp/exomem-logs"},
        ]
    )
    # Defence in depth: settings load already refused these (main.py).
    check_model_env(spec.model_env)
    # A model_env entry that names the budget under an alias reaches the cell as this name, so it
    # replaces the default as well; two entries would leave the value to the order of the list.
    if not any(canonical_name(key) == PASSAGE_MATRIX_BYTES_ENV for key in spec.model_env):
        budget_mib = _memory_mib(spec.resources.passage_matrix_budget)
        env.append({"name": spec.env_name(PASSAGE_MATRIX_BYTES_ENV), "value": str(budget_mib * 1024 * 1024)})
    for key, value in sorted(spec.model_env.items()):
        if spec.faces_hosted and canonical_name(key) == canonical_name(DISABLE_CLIP_ENV):
            continue
        env.append({"name": key, "value": value})
    if spec.media_engines:
        env.append({"name": spec.env_name(MEDIA_ENGINES_ENV), "value": spec.media_engines})
    if spec.link_acquisition:
        # Written as is, like DISABLE_CLIP_ENV: the cell reads this setting only under its Evermatter name.
        env.append({"name": LINK_ACQUISITION_ENV, "value": spec.link_acquisition})
    if spec.source_erasure_policy:
        env.append({"name": spec.env_name(SOURCE_ERASURE_POLICY_ENV), "value": spec.source_erasure_policy})
    if spec.faces_hosted:
        env.extend([
            {"name": spec.env_name(FACES_HOSTED_ENV), "value": "1"},
            # The face step runs alongside CLIP. An empty value overrides the image default.
            {"name": DISABLE_CLIP_ENV, "value": ""},
        ])
    return env


def _init_env(spec: CellManifestSpec) -> list[dict]:
    env = [
        # Cloud mode makes cell-init create the /data/host
        # custody root and redact its own output.
        {"name": spec.env_name("EXOMEM_CLOUD_CELL"), "value": "1"},
        {"name": spec.env_name("EXOMEM_CLOUD_CELL_ID"), "value": spec.cell_id},
        {"name": "TMPDIR", "value": "/data/scratch/tmp"},
    ]
    if spec.local_volume:
        # D5: optional, and present from the cell's first render, so the key
        # appearing after the first backup changes nothing here.
        env.append({
            "name": spec.env_name("EXOMEM_CLOUD_CELL_BACKED_UP"),
            "valueFrom": {"secretKeyRef": {"name": spec.secret_name, "key": BACKED_UP_KEY, "optional": True}},
        })
    return env


def _cell_init_env(spec: CellManifestSpec) -> list[dict]:
    # The import, export and pause Jobs share _init_env. Only cell-init receives store authority.
    env = _init_env(spec)
    if spec.store_create or spec.store_create_ref:
        env.append({
            "name": spec.env_name("EXOMEM_CLOUD_STORE_CREATE"),
            "valueFrom": {"secretKeyRef": {"name": spec.secret_name, "key": STORE_CREATE_KEY, "optional": True}},
        })
    env.append({
        "name": spec.env_name(STORE_MIGRATION_ENV),
        "valueFrom": {"secretKeyRef": {"name": spec.secret_name, "key": STORE_MIGRATION_KEY, "optional": True}},
    })
    return env


def _containment_env(spec: CellManifestSpec) -> list[dict]:
    """The anchors a Job that moves a cell's data checks its grant and presigned URLs against
    (src/evermatter/cloud_grant.py names them). An anchor that is not configured is not rendered."""
    anchors = {
        "EXOMEM_CLOUD_OBJECT_STORE_ENDPOINT": spec.object_store_endpoint,
        "EXOMEM_CLOUD_OBJECT_STORE_BUCKET": spec.object_store_bucket,
        "EXOMEM_CLOUD_GRANT_PUBLIC_KEY": spec.grant_public_key,
        "EXOMEM_CLOUD_GRANT_NEXT_PUBLIC_KEY": spec.grant_next_public_key,
    }
    return [{"name": spec.env_name(name), "value": value} for name, value in anchors.items() if value]


def _media_mounts(spec: CellManifestSpec) -> list[dict]:
    return [{"name": MEDIA_VOLUME, "mountPath": MEDIA_DIR, "readOnly": True}] if spec.media_store else []


def _media_volumes(spec: CellManifestSpec) -> list[dict]:
    """Only the media keys of the cell's Secret, never its bearer or backup keys. The keys are
    required: a cell that has lost its store identity must not start and read evicted originals as deleted.
    A retained store mounts its configuration alone."""
    if not spec.media_store:
        return []
    files = MEDIA_FILES if spec.media_edge_url else {MEDIA_STORE_CONFIG_KEY: MEDIA_FILES[MEDIA_STORE_CONFIG_KEY]}
    return [{
        "name": MEDIA_VOLUME,
        "secret": {
            "secretName": spec.secret_name,
            "defaultMode": 0o440,
            "items": [{"key": key, "path": path} for key, path in files.items()],
        },
    }]


def dedicated_placement(cell_id: str) -> dict:
    return {
        "nodeSelector": {"exomem.io/dedicated-cell": cell_id},
        "tolerations": [{"key": "exomem.io/dedicated-cell", "operator": "Equal",
                         "value": cell_id, "effect": "NoSchedule"}],
    }


def _dedicated_placement(spec: CellManifestSpec) -> dict:
    return spec.placement or (dedicated_placement(spec.cell_id) if spec.dedicated_node else {})


def render_statefulset(spec: CellManifestSpec) -> dict:
    r = spec.resources
    annotations: dict[str, str] = {}
    serving_labels = _selector_labels(spec)
    registration_account: dict = {}
    registration_env: list[dict] = []
    registration_mounts: list[dict] = []
    registration_volumes: list[dict] = []
    if spec.import_registration_url:
        if not spec.enforce_pod_templates:
            raise ValueError("import registration requires closed pod templates")
        # The platform owns the serving account and the CA ConfigMap.
        registration_account = {"serviceAccountName": "exomem-import-serving"}
        serving_labels[IMPORT_REGISTRATION_LABEL] = "true"
        registration_env = [
            {"name": spec.env_name("EXOMEM_CLOUD_SERVING_POD_UID"),
             "valueFrom": {"fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.uid"}}},
            {"name": spec.env_name("EXOMEM_CLOUD_IMPORT_REGISTRATION_URL"), "value": spec.import_registration_url},
        ]
        registration_mounts = [
            {"name": "import-recipient", "mountPath": "/run/exomem/import-recipient", "readOnly": True},
            {"name": "import-reply", "mountPath": "/run/exomem/import-reply"},
        ]
        registration_volumes = [
            {
                "name": "import-recipient",
                "projected": {
                    "defaultMode": 0o440,
                    "sources": [
                        {"serviceAccountToken": {
                            "audience": spec.import_registration_url,
                            "expirationSeconds": 600,
                            "path": "token",
                        }},
                        {"configMap": {
                            "name": IMPORT_EXECUTOR_CA_CONFIGMAP,
                            "items": [{"key": "ca.pem", "path": "ca.pem"}],
                        }},
                    ],
                },
            },
            {"name": "import-reply", "emptyDir": {"medium": "Memory", "sizeLimit": "64Ki"}},
        ]
    if spec.hold_kind:
        annotations[HOLD_ANNOTATION] = spec.hold_kind
        if spec.hold_started_at:
            annotations[HOLD_STARTED_ANNOTATION] = spec.hold_started_at
        if spec.previous_image:
            annotations[PREVIOUS_IMAGE_ANNOTATION] = spec.previous_image
        if spec.pre_upgrade_snapshot:
            annotations[PRE_UPGRADE_SNAPSHOT_ANNOTATION] = spec.pre_upgrade_snapshot
        if spec.pre_upgrade_volume_snapshot:
            annotations[PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION] = spec.pre_upgrade_volume_snapshot
        if spec.target_applied_at:
            annotations[TARGET_APPLIED_ANNOTATION] = spec.target_applied_at
        if spec.rebuild_seen_at:
            annotations[REBUILD_SEEN_ANNOTATION] = spec.rebuild_seen_at
        if spec.restored_snapshot:
            annotations[RESTORED_SNAPSHOT_ANNOTATION] = spec.restored_snapshot
        if spec.backup_outcome:
            annotations[BACKUP_OUTCOME_ANNOTATION] = spec.backup_outcome
        if spec.relocation_volume:
            annotations[RELOCATION_ANNOTATION] = spec.relocation_volume
        if spec.upgrade_target:
            annotations[UPGRADE_TARGET_ANNOTATION] = spec.upgrade_target
        if spec.upgrade_phase:
            annotations[UPGRADE_PHASE_ANNOTATION] = spec.upgrade_phase
        if spec.store_migration:
            annotations[STORE_MIGRATION_ANNOTATION] = spec.store_migration
        if spec.store_restore_point:
            annotations[STORE_RESTORE_POINT_ANNOTATION] = spec.store_restore_point
        if spec.store_move:
            annotations[STORE_MOVE_ANNOTATION] = "true"
        if spec.store_served:
            annotations[STORE_SERVED_ANNOTATION] = "true"
    annotations.update(spec.rollout_annotations)

    # D6/D8: the backup-retry-after backoff must survive a hold ending, so
    # it is written unconditionally rather than only inside the `if
    # spec.hold_kind` block above.
    if spec.grow_storage_gib is not None:
        annotations[GROW_STORAGE_ANNOTATION] = str(spec.grow_storage_gib)
    if spec.backup_family_request:
        annotations[BACKUP_FAMILY_ANNOTATION] = spec.backup_family_request
    if spec.backup_retry_after:
        annotations[BACKUP_RETRY_AFTER_ANNOTATION] = spec.backup_retry_after
    if spec.backup_retry_minutes is not None:
        annotations[BACKUP_RETRY_MINUTES_ANNOTATION] = str(spec.backup_retry_minutes)
    # D4: the render digest is always current for this pass's inputs.
    if spec.render_digest:
        annotations[RENDER_DIGEST_ANNOTATION] = spec.render_digest
    if spec.render_digest_applied_at:
        annotations[RENDER_DIGEST_APPLIED_AT_ANNOTATION] = spec.render_digest_applied_at
    if spec.row_generation is not None:
        annotations[ROW_GENERATION_ANNOTATION] = str(spec.row_generation)

    return {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {
            "name": spec.statefulset_name,
            "namespace": spec.namespace,
            "labels": _labels(spec),
            "annotations": annotations,
        },
        "spec": {
            "replicas": spec.replicas,
            "serviceName": "cell",
            "podManagementPolicy": "OrderedReady",
            "updateStrategy": {"type": "RollingUpdate"},
            "selector": {"matchLabels": _selector_labels(spec)},
            "template": {
                # D4: the digest is also a pod-template annotation, so a digest
                # change restarts the pod and the new environment reaches it.
                "metadata": {
                    "labels": serving_labels,
                    "annotations": {RENDER_DIGEST_ANNOTATION: spec.render_digest} if spec.render_digest else {},
                },
                "spec": {
                    **_dedicated_placement(spec),
                    **_pod_security_fields(),
                    **registration_account,
                    "restartPolicy": "Always",
                    "terminationGracePeriodSeconds": 30,
                    "initContainers": [
                        {
                            "name": INIT_CONTAINER_NAME,
                            "image": spec.image,
                            "imagePullPolicy": "IfNotPresent",
                            "command": _cell_command(["exomem", "cell-init"]),
                            "args": ["--vault", "/data/vault", "--json"],
                            "env": _cell_init_env(spec),
                            # A store migration or rollback runs here at serving size. Init and serving
                            # containers run one after the other, so the pod's request does not grow.
                            "resources": {
                                "requests": {"cpu": r.cpu_request, "memory": r.memory_request},
                                "limits": {"cpu": r.cpu_limit, "memory": r.memory_limit},
                            },
                            "securityContext": {
                                "runAsNonRoot": True,
                                "runAsUser": RUNTIME_UID,
                                "runAsGroup": RUNTIME_GID,
                                **_container_security_context(),
                            },
                            "volumeMounts": [
                                {"name": "data", "mountPath": "/data"},
                                {"name": "tmp", "mountPath": "/tmp"},
                            ],
                        }
                    ],
                    "containers": [
                        {
                            "name": CELL_CONTAINER_NAME,
                            "image": spec.image,
                            "imagePullPolicy": "IfNotPresent",
                            "command": _cell_command([
                                "exomem",
                                "--transport",
                                "http",
                                "--host",
                                "0.0.0.0",
                                "--port",
                                str(CELL_PORT),
                            ]),
                            "ports": [
                                {"name": "http", "containerPort": CELL_PORT, "protocol": "TCP"},
                                {"name": "health", "containerPort": CELL_HEALTH_PORT, "protocol": "TCP"},
                            ],
                            "env": [*_runtime_env(spec), *registration_env],
                            "resources": {
                                "requests": {
                                    "cpu": r.cpu_request,
                                    "memory": r.memory_request,
                                },
                                "limits": {
                                    "cpu": r.cpu_limit,
                                    "memory": r.memory_limit,
                                },
                            },
                            "securityContext": {
                                "runAsNonRoot": True,
                                "runAsUser": RUNTIME_UID,
                                "runAsGroup": RUNTIME_GID,
                                **_container_security_context(),
                            },
                            "readinessProbe": {
                                "httpGet": {"path": CELL_READINESS_PATH, "port": "http"},
                                "periodSeconds": 5,
                                "timeoutSeconds": 2,
                                "failureThreshold": 2,
                            },
                            "livenessProbe": {
                                "httpGet": {"path": "/health", "port": "http"},
                                **(spec.liveness_timing or LIVENESS_TIMING),
                            },
                            # D5: 5 minutes (period 10s x failure threshold
                            # 30) before liveness applies, so a slow cold
                            # start is not killed and misread as a failed
                            # canary.
                            "startupProbe": {
                                "httpGet": {"path": "/health", "port": "http"},
                                "periodSeconds": 10,
                                "timeoutSeconds": 2,
                                "failureThreshold": 30,
                            },
                            "volumeMounts": [
                                {"name": "data", "mountPath": "/data"},
                                {"name": "tmp", "mountPath": "/tmp"},
                                *_media_mounts(spec),
                                *registration_mounts,
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": "data",
                            "persistentVolumeClaim": {"claimName": spec.pvc_name},
                        },
                        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}},
                        *_media_volumes(spec),
                        *registration_volumes,
                    ],
                },
            },
        },
    }


def render_cell_manifests(spec: CellManifestSpec) -> list[dict]:
    """All D5 manifests for one cell, in an apply-safe order (namespace first)."""

    return [
        render_namespace(spec),
        render_resource_quota(spec),
        *render_network_policies(spec),
        render_secret(spec),
        render_pvc(spec),
        render_statefulset(spec),
        render_service(spec),
    ]


# --- D8 backup and restore Jobs ---------------------------------------------

JOB_KIND_BACKUP = "backup"
JOB_KIND_RESTORE = "restore"
JOB_KIND_RESTIC_VERIFY = "restic-verify"

# The closed registry of every Job kind cellctl or the operator restore tooling renders under this label.
# Admission, egress and label tooling read this one set; a renderer added without its constant fails its test.
CELL_JOB_KINDS = (
    JOB_KIND_BACKUP, JOB_KIND_RESTORE, JOB_KIND_RESTIC_VERIFY, JOB_KIND_PREPARE, JOB_KIND_CATALOGUE_BUILD,
    JOB_KIND_ORIGINAL_OFFER, JOB_KIND_IMPORT, JOB_KIND_EXPORT, JOB_KIND_EXPORT_PAUSE, JOB_KIND_EXPORT_PACK,
)
BACKUP_JOB_NAME = "cell-backup"
RESTORE_JOB_NAME = "cell-restore"
# The closed Job attempt name and annotations shared by the renderer and observer.
RESTIC_VERIFICATION_JOB_NAME_RE = re.compile(re.escape(JOB_KIND_RESTIC_VERIFY) + r"-[0-9a-f]{32}")
RESTIC_VERIFICATION_MAX_DEADLINE_SECONDS = 300
# The verifier's fixed restic environment excludes executable and shell overrides.
RESTIC_VERIFICATION_ENV_NAMES = frozenset({
    "RESTIC_REPOSITORY", "RESTIC_PASSWORD", "RESTIC_CACHE_DIR", "TMPDIR", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
})
RESTIC_VERIFICATION_ANNOTATION = "exomem.io/restic-verification"
RESTIC_VERIFICATION_MAX_PARTS = 256  # restic 0.19.1 bounds n/N by the first pack-ID byte.
RESTIC_VERIFICATION_GRACE_SECONDS = 30
# D3: an hourly hold's VolumeSnapshot and the read-only clone claim made from it.
SNAPSHOT_NAME = "cell-snapshot"
CLONE_CLAIM_NAME = "cell-clone"
# Task 4.2 removes these copies once the old-image fallback and the restore tools no longer read them.
RETENTION_ARGS = ["--keep-daily", "7", "--keep-weekly", "4"]
# "restore-point" tags its snapshot for a store migration and does not prune (src/evermatter/cell_backup.py).
BackupRetention = Literal["daily", "hourly", "none", "restore-point"]
RESTORE_POINT_RETENTION: BackupRetention = "restore-point"
# D3: cells backed up hourly also keep the last day's hourly snapshots.
HOURLY_RETENTION_ARGS = ["--keep-hourly", "24", *RETENTION_ARGS]
# D8: what a backup covers and a restore rewrites. The volume root, including
# lost+found, is never in scope.
BACKUP_PATHS = ("/data/vault", "/data/host")
# A cell keeps its state under the old or the new name until its state moves, so every backup
# exclude covers both homes; each state-relative name is written once and composes onto each.
_OLD_STATE_HOME, _NEW_STATE_HOME = "/data/host/.local/state/exomem/", "/data/host/.local/state/evermatter/"
# Closed SQLite runtime names, anchored outside the vault; no note can match them.
# Mirrors reserved_paths' families: cellctl is a separate package; test_catalogue_build pins this boundary.
_CATALOGUE_STATE_NAMES = tuple(
    f"state/*/{name}{suffix}"
    for name in (".lexical-staged-*.sqlite", ".lexical.sqlite.rebuild-*.tmp")
    for suffix in ("", "-wal", "-shm", "-journal")
)
CATALOGUE_BACKUP_EXCLUDES = tuple(_OLD_STATE_HOME + name for name in _CATALOGUE_STATE_NAMES)
# The face index holds face vectors, which a re-scan rebuilds and no backup may keep. Mirrors the rebuildable
# `face-index` family; tests/test_face_store.py pins this mirror to the registry.
_FACE_INDEX_STATE_NAMES = tuple(
    f"state/*/faces/index.sqlite{suffix}"
    for suffix in ("", "-wal", "-shm", "-journal")
)
FACE_INDEX_BACKUP_EXCLUDES = tuple(_OLD_STATE_HOME + name for name in _FACE_INDEX_STATE_NAMES)
# restore-original-from-operator-offer D8: a pending kept copy holds an original's full bytes, which the backup already
# holds in their place. Mirrors `reserved_paths.ORIGINAL_KEPT_COPY_NAMES`; tests/test_cell_original_offer.py pins it.
_KEPT_COPY_STATE_NAMES = ("state/*/original-fixity/*.kept",)
ORIGINAL_KEPT_COPY_BACKUP_EXCLUDES = tuple(_OLD_STATE_HOME + name for name in _KEPT_COPY_STATE_NAMES)
# The comparison of both read programs holds digests of the owner's requests, which a deletion must reach. Mirrors
# `reserved_paths.READ_COMPARISON_NAMES`; tests/test_cell_backup.py pins it.
_READ_COMPARISON_STATE_NAMES = tuple(
    f"state/*/.read-door-shadow.sqlite{suffix}"
    for suffix in ("", "-wal", "-shm", "-journal")
)
READ_COMPARISON_BACKUP_EXCLUDES = tuple(_OLD_STATE_HOME + name for name in _READ_COMPARISON_STATE_NAMES)
# Mirrors `cell_backup`, which excludes under `machine_paths.NAME` and `LEGACY_NAME`; cellctl cannot import it.
STATE_BACKUP_EXCLUDES = tuple(
    home + name
    for home in (_NEW_STATE_HOME, _OLD_STATE_HOME)
    for name in (*_CATALOGUE_STATE_NAMES, *_FACE_INDEX_STATE_NAMES, *_KEPT_COPY_STATE_NAMES, *_READ_COMPARISON_STATE_NAMES)
)


# move-cloud-cells-to-local-storage D10: the backed-up filesystem's used and
# total bytes, appended to the termination message after the snapshot id. Every
# cell image is a Python image; statvfs needs no privilege and no tool whose
# output format differs between images.
FILESYSTEM_USE_COMMAND = (
    "python3 -c 'import os; s = os.statvfs(\"/data\"); "
    "print(\" %d %d\" % ((s.f_blocks - s.f_bfree) * s.f_frsize, s.f_blocks * s.f_frsize), end=\"\")'"
)


def hold_job_name(base: str, hold_started_at: str) -> str:
    """The backup/restore Job name for one hold: `base` plus a short hash of
    the hold's start time.

    A finished Job lingers for `ttlSecondsAfterFinished`, so under one fixed
    name a new hold's apply landed on the previous hold's finished Job (a
    no-op) and observe() read that stale result back -- a "successful"
    backup or restore that never ran. `hold_started_at` is constant for the
    life of one hold and new for every hold, so each hold gets its own Job.
    It is hashed rather than embedded so the name stays DNS-1123-safe.
    """

    digest = hashlib.sha256(hold_started_at.encode("utf-8")).hexdigest()[:10]
    return f"{base}-{digest}"


def snapshot_backup_name(base: str, cell_id: str, hold_started_at: str | None,
                         request: FamilyRequest | None = None) -> str:
    """Snapshot/clone identity is global for guarded requests, and hold-based for legacy backups."""
    if request is not None:
        return f"{base}-{cell_id}-{request.request_id}"
    if hold_started_at is None:
        raise ValueError("a legacy snapshot backup needs its hold start")
    return hold_job_name(base, hold_started_at)


def clone_claim_name(volume_snapshot_name: str) -> str:
    """automate-cloud-releases D6: the read-only clone claim an upgrade hold's
    VolumeSnapshot feeds. The claim shares the snapshot's hold digest, so the
    one name answers everywhere the pair is created, observed, mounted or
    deleted."""

    return (CLONE_CLAIM_NAME + volume_snapshot_name[len(SNAPSHOT_NAME):]
            if volume_snapshot_name.startswith(f"{SNAPSHOT_NAME}-") else volume_snapshot_name)


def _job_name_for_hold(spec: CellManifestSpec, base: str) -> str:
    # decide() only ever asks for a Job inside a hold, so a missing start
    # time is a caller bug; falling back to a bare name would bring back
    # stale-Job reuse.
    if not spec.hold_started_at:
        raise ValueError(f"{base} Job rendered outside a hold")
    # Snapshot and clone bases are the closed backup resource naming protocol.
    if base in (SNAPSHOT_NAME, CLONE_CLAIM_NAME):
        request = FamilyRequest.parse(spec.backup_family_request) if spec.backup_family_request else None
        return snapshot_backup_name(base, spec.cell_id, spec.hold_started_at, request)
    return hold_job_name(base, spec.hold_started_at)


def _restic_repo(cell_id: str, bucket_name: str, endpoint: str, *, generation: int | None = None) -> str:
    # D8 amendment: restic reaches B2 through its S3-compatible endpoint, not
    # its native "b2:" backend, so a local S3 server (MinIO in 3.10) is a
    # faithful test double for the real thing.
    base = f"s3:{endpoint}/{bucket_name}/cells/{cell_id}"
    return base if generation is None else f"{base}/repo-{generation}"


def restic_verification_repository(cell_id: str, *, bucket_name: str, endpoint: str) -> str:
    """Identify the checked repository without copying its URL into the receipt."""
    return hashlib.sha256(_restic_repo(cell_id, bucket_name, endpoint).encode()).hexdigest()


def restic_verification_command(part: int, total: int, download_kib_per_second: int, start_before: int) -> list[str]:
    """A delayed Job cannot start restic after its issuing controller's launch window."""
    return [
        "sh", "-c", 'ulimit -c 0 && [ "$(date -u +%s)" -lt "$1" ] && shift && exec "$@"',
        "cell-process", str(start_before), "restic", "check", "--no-lock",
        f"--read-data-subset={part}/{total}", f"--limit-download={download_kib_per_second}",
    ]


def is_restic_verification_command(command: object) -> bool:
    """Parse only the exact argv format emitted for a read-only verifier."""
    if not isinstance(command, list) or len(command) != 10:
        return False
    if not all(isinstance(arg, str) for arg in command):
        return False
    part, slash, total = command[-2].removeprefix("--read-data-subset=").partition("/")
    rate = command[-1].removeprefix("--limit-download=")
    deadline = command[4]
    if not (slash and all(0 < len(s) <= 19 and s.isascii() and s.isdecimal() for s in (part, total, rate, deadline))):
        return False
    n, count, kib, start_before = map(int, (part, total, rate, deadline))
    return (1 <= n <= count <= RESTIC_VERIFICATION_MAX_PARTS and 0 < kib and 0 < start_before
            and command == restic_verification_command(n, count, kib, start_before))


def is_restic_verification_pod_spec(pod: dict) -> bool:
    """Check the admitted command and scratch-only access before trusting a verifier Pod."""
    if (pod.get("automountServiceAccountToken") is not False or pod.get("initContainers")
            or pod.get("ephemeralContainers") or pod.get("hostNetwork") or pod.get("hostPID") or pod.get("hostIPC")):
        return False
    containers = pod.get("containers") or []
    if len(containers) != 1:
        return False
    container, = containers
    security = container.get("securityContext") or {}
    env = container.get("env") or []
    if (container.get("name") != JOB_KIND_RESTIC_VERIFY
            or not is_restic_verification_command(container.get("command")) or container.get("args")
            or container.get("envFrom") or len(env) != len(RESTIC_VERIFICATION_ENV_NAMES)
            or {entry["name"] for entry in env} != RESTIC_VERIFICATION_ENV_NAMES
            or any(container.get(key) for key in ("volumeDevices", "lifecycle", "livenessProbe", "readinessProbe", "startupProbe"))
            or security.get("privileged")
            or any(security.get(key) != value for key, value in _container_security_context().items())):
        return False
    volumes = pod.get("volumes") or []
    mounts = container.get("volumeMounts") or []
    return (len(volumes) == len(mounts) == 2
            and {v["name"] for v in volumes if v.keys() == {"name", "emptyDir"}} == {"cache", "tmp"}
            and {m["name"] for m in mounts if m == {"name": m["name"], "mountPath": "/" + m["name"]}}
            == {"cache", "tmp"})


def restic_verification_invocation(image: str, command: list[str], repository: str) -> str:
    """Bind the exact executable arguments, image, and repository fingerprint."""
    return hashlib.sha256(json.dumps([image, command, repository], separators=(",", ":")).encode()).hexdigest()


def restic_verification_job_name(attempt_id: str) -> str:
    return JOB_KIND_RESTIC_VERIFY + "-" + hashlib.sha256(attempt_id.encode()).hexdigest()[:32]


def _restic_env(spec: CellManifestSpec, repo: str) -> list[dict]:
    # The key id and secret double as the S3 access key id and secret against B2's
    # S3-compatible endpoint. An old cell reads its own stored key from its Secret; a new
    # cell reads the key the custodian minted for it.
    if spec.b2_key_id:
        key_secret, key_id_field, key_secret_field = spec.secret_name, "b2-key-id", "b2-key-secret"
    else:
        key_secret, key_id_field, key_secret_field = (
            OBJECT_STORE_KEY_SECRET, OBJECT_STORE_KEY_ID_FIELD, OBJECT_STORE_KEY_SECRET_FIELD)
    key = [] if not repo else [
        # A clone restore reads no object store, so it gets no bucket key.
        {
            "name": "AWS_ACCESS_KEY_ID",
            "valueFrom": {"secretKeyRef": {"name": key_secret, "key": key_id_field}},
        },
        {
            "name": "AWS_SECRET_ACCESS_KEY",
            "valueFrom": {"secretKeyRef": {"name": key_secret, "key": key_secret_field}},
        },
    ]
    return [
        # The repository carries chart values (endpoint, bucket); it reaches
        # restic through its environment, never through the `sh -c` string.
        {"name": "RESTIC_REPOSITORY", "value": repo},
        *key,
        {
            "name": "RESTIC_PASSWORD",
            "valueFrom": {"secretKeyRef": {"name": spec.secret_name, "key": "backup-password"}},
        },
        {"name": "RESTIC_CACHE_DIR", "value": "/cache"},
        {"name": "TMPDIR", "value": "/data/scratch/tmp"},
    ]


def render_volume_snapshot(spec: CellManifestSpec, *, snapshot_name: str, snapshot_class: str) -> dict:
    """D3: snapshot the cell's volume under the caller's recorded name."""

    return {
        "apiVersion": "snapshot.storage.k8s.io/v1",
        "kind": "VolumeSnapshot",
        "metadata": {"name": snapshot_name, "namespace": spec.namespace, "labels": _labels(spec)},
        "spec": {"volumeSnapshotClassName": snapshot_class, "source": {"persistentVolumeClaimName": spec.pvc_name}},
    }


def render_clone_claim(spec: CellManifestSpec, *, snapshot_name: str, clone_name: str, clone_class: str) -> dict:
    """D3: the claim the backup Job reads, cloned from this hold's snapshot.
    Its class binds at once, and TopoLVM pins the clone's PV to the source's
    node, so the Job lands there with no node selector of its own."""

    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": clone_name, "namespace": spec.namespace, "labels": _labels(spec)},
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": clone_class,
            "resources": {"requests": {"storage": str(spec.backup_family_size_bytes) if spec.backup_family_size_bytes is not None else f"{spec.storage_gib}Gi"}},
            "dataSourceRef": {
                "apiGroup": "snapshot.storage.k8s.io",
                "kind": "VolumeSnapshot",
                "name": snapshot_name,
            },
        },
    }


def _job_volumes(*, data_read_only: bool, pvc_name: str) -> list[dict]:
    return [
        {"name": "data", "persistentVolumeClaim": {"claimName": pvc_name, "readOnly": data_read_only}},
        {"name": "cache", "emptyDir": {"medium": "Memory", "sizeLimit": _memory(JOB_MEMORY_LIMIT_MIB) if data_read_only else "64Mi"}},
        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": _memory(JOB_MEMORY_LIMIT_MIB) if data_read_only else "64Mi"}},
    ]


def _job_volume_mounts(*, data_read_only: bool) -> list[dict]:
    return [
        {"name": "data", "mountPath": "/data", "readOnly": data_read_only},
        {"name": "cache", "mountPath": "/cache"},
        {"name": "tmp", "mountPath": "/tmp"},
    ]


# Tasks 6.4 and 7.3: what a backup of a local volume tolerates. The volume's
# PV pins the Job to its node; this lets it run there while the node is
# cordoned, as remove-agent.yml does before it moves the node's cells off.
# The restore never carries it, so a moved cell's new claim, which binds on
# the node its restore Job schedules to, never lands on a cordoned node.
# Admission (the platform chart's rule 4c) admits exactly this toleration.
CORDON_TOLERATION = {"key": "node.kubernetes.io/unschedulable", "operator": "Exists", "effect": "NoSchedule"}


def _job_pod_spec(
    spec: CellManifestSpec, *, job_kind: str, command: list[str], data_read_only: bool, repo: str,
    claim_name: str | None = None, tolerate_cordon: bool = False,
    snapshot_claim: str | None = None,
) -> dict:
    placement = _dedicated_placement(spec)
    if tolerate_cordon and not placement:
        placement = {"tolerations": [dict(CORDON_TOLERATION)]}
    volume_mounts = _job_volume_mounts(data_read_only=data_read_only)
    volumes = _job_volumes(data_read_only=data_read_only, pvc_name=claim_name or spec.pvc_name)
    if snapshot_claim is not None:
        # automate-cloud-releases D6: the attempt's clone, mounted read-only
        # beside the cell's read-write volume for a snapshot restore.
        volumes.append({"name": "snapshot",
                        "persistentVolumeClaim": {"claimName": snapshot_claim, "readOnly": True}})
        volume_mounts.append({"name": "snapshot", "mountPath": "/snapshot", "readOnly": True})
    return {
        **placement,
        "restartPolicy": "Never",
        **_pod_security_fields(),
        "containers": [
            {
                "name": job_kind,
                "image": spec.image,
                "imagePullPolicy": "IfNotPresent",
                "command": command,
                "env": [({"name": entry["name"], "value": "/tmp"} if data_read_only and entry["name"] == "TMPDIR"
                         else {"name": entry["name"], "value": "/data/scratch/cache"}
                         if not data_read_only and entry["name"] == "RESTIC_CACHE_DIR" else entry)
                        for entry in _restic_env(spec, repo)],
                "resources": {
                    "requests": {"cpu": JOB_CPU_REQUEST, "memory": JOB_MEMORY_REQUEST},
                    "limits": {"cpu": JOB_CPU_LIMIT, "memory": _memory(JOB_MEMORY_LIMIT_MIB)},
                },
                "securityContext": {
                    "runAsNonRoot": True,
                    "runAsUser": RUNTIME_UID,
                    "runAsGroup": RUNTIME_GID,
                    **_container_security_context(),
                },
                "volumeMounts": volume_mounts,
            }
        ],
        "volumes": volumes,
    }


def _with_media_collector(pod_spec: dict, spec: CellManifestSpec) -> dict:
    """collect-released-media D3: the backup Job's edge URL and its collector credential, the one key of the
    cell's Secret that it mounts. The key is optional: a Secret that does not hold it yet leaves the backup
    running and collecting nothing, where a required key would keep the pod from starting."""
    container = pod_spec["containers"][0]
    container["env"] = [*container["env"],
                        {"name": spec.env_name(MEDIA_EDGE_URL_ENV), "value": spec.media_collector_url},
                        {"name": spec.env_name(MEDIA_COLLECTOR_CREDENTIAL_ENV), "value": f"{MEDIA_COLLECTOR_DIR}/{MEDIA_COLLECTOR_FILE}"}]
    container["volumeMounts"] = [*container["volumeMounts"],
                                 {"name": MEDIA_COLLECTOR_VOLUME, "mountPath": MEDIA_COLLECTOR_DIR, "readOnly": True}]
    pod_spec["volumes"] = [*pod_spec["volumes"], {
        "name": MEDIA_COLLECTOR_VOLUME,
        "secret": {
            "secretName": spec.secret_name,
            "defaultMode": 0o440,
            "optional": True,
            "items": [{"key": MEDIA_COLLECTOR_CREDENTIAL_KEY, "path": MEDIA_COLLECTOR_FILE}],
        },
    }]
    return pod_spec


def _beside_serving_pod() -> dict:
    """Place a Job on the node of the serving pod, which holds the cell's one claim. The admission policy admits
    this exact affinity for the catalogue build."""
    return {"podAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [{
        "labelSelector": {"matchLabels": {"statefulset.kubernetes.io/pod-name": "cell-0"}},
        "topologyKey": "kubernetes.io/hostname",
    }]}}


def catalogue_build_name(image: str) -> str:
    return CATALOGUE_BUILD_PREFIX + hashlib.sha256(image.encode()).hexdigest()[:16]


def render_catalogue_build_job(spec: CellManifestSpec, *, deadline_seconds: int, node: str) -> dict:
    """Run only the narrow builder, beside this cell's serving pod, without credentials or egress."""
    resources = spec.catalogue_build_resources
    if resources is None:
        raise ValueError("catalogue build resources are required when prewarm is enabled")
    labels = {**_labels(spec), "app.kubernetes.io/name": CATALOGUE_BUILD_APP_LABEL,
              JOB_KIND_LABEL: JOB_KIND_CATALOGUE_BUILD}
    pod = {
        **_dedicated_placement(spec),
        "restartPolicy": "Never",
        **_pod_security_fields(),
        "affinity": _beside_serving_pod(),
        "containers": [{
            "name": JOB_KIND_CATALOGUE_BUILD,
            "image": spec.image,
            "imagePullPolicy": "IfNotPresent",
            "command": _cell_command(["python", "-m", "exomem.catalogue_prewarm", "--vault", CELL_VAULT_PATH], scratch=False),
            "env": [{"name": "TMPDIR", "value": "/data/scratch/tmp"}],
            "securityContext": _container_security_context(),
            "resources": {
                "requests": {"cpu": resources.cpu_request, "memory": resources.memory_request},
                "limits": {"cpu": resources.cpu_limit, "memory": resources.memory_limit},
            },
            "volumeMounts": [{"name": "data", "mountPath": "/data", "readOnly": False},
                             {"name": "tmp", "mountPath": "/tmp"}],
        }],
        "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": spec.pvc_name, "readOnly": False}},
                    {"name": "tmp", "emptyDir": {}}],
    }
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": catalogue_build_name(spec.image), "namespace": spec.namespace,
                         "labels": {**labels, JOB_IMAGE_CHECK_LABEL: JOB_IMAGE_CHECK_RELEASE},
                         "annotations": {CATALOGUE_BUILD_NODE_ANNOTATION: node}},
            "spec": {"backoffLimit": 0, "activeDeadlineSeconds": deadline_seconds,
                     "template": {"metadata": {"labels": labels}, "spec": pod}}}


def _with_backup_anchors(pod: dict, spec: CellManifestSpec, backup_endpoint: str, backup_bucket: str) -> None:
    """The cell id and the independent report-mode anchors that `exomem.cloud_grant.check_repository` reads."""
    env = pod["containers"][0]["env"]
    env.append({"name": spec.env_name("EXOMEM_CLOUD_CELL_ID"), "value": spec.cell_id})
    if backup_endpoint:
        env.append({"name": spec.env_name("EXOMEM_CLOUD_BACKUP_ENDPOINT"), "value": backup_endpoint})
    if backup_bucket:
        env.append({"name": spec.env_name("EXOMEM_CLOUD_BACKUP_BUCKET"), "value": backup_bucket})


def render_original_offer_job(
    spec: CellManifestSpec, *, bucket_name: str, endpoint: str, backup_endpoint: str = "", backup_bucket: str = "",
) -> dict:
    """The operator's offer Job (restore-original-from-operator-offer D7), applied beside the serving pod.

    It mounts only the volume's host root, so it cannot write the vault, and it reads its request from the Secret that
    `ORIGINAL_OFFER_NAME` names. Its restic cache and temp are emptyDir volumes, since a host-only mount has no
    `/data/scratch`. The operator applies it, so the cellctl scope policy, which binds cellctl's account alone, does not
    gate it; the image qualification policy, the pod security profile and the job-egress policy do.
    """
    # `data_read_only` here selects the emptyDir cache and /tmp that the mounts below use, as the restic verify Job does.
    pod = _job_pod_spec(
        spec, job_kind=JOB_KIND_ORIGINAL_OFFER, data_read_only=True,
        repo=_restic_repo(spec.cell_id, bucket_name, endpoint),
        command=_cell_command(["exomem", "cell-original-offer"], scratch=False),
    )
    _with_backup_anchors(pod, spec, backup_endpoint, backup_bucket)
    pod["affinity"] = _beside_serving_pod()
    pod["containers"][0]["volumeMounts"] = [
        {"name": "data", "mountPath": "/data/host", "subPath": "host"},
        {"name": "cache", "mountPath": "/cache"},
        {"name": "tmp", "mountPath": "/tmp"},
        {"name": "request", "mountPath": ORIGINAL_OFFER_REQUEST_DIR, "readOnly": True},
    ]
    pod["volumes"] = [
        {"name": "data", "persistentVolumeClaim": {"claimName": spec.pvc_name, "readOnly": False}},
        {"name": "cache", "emptyDir": {"sizeLimit": _memory(JOB_MEMORY_LIMIT_MIB)}},
        {"name": "tmp", "emptyDir": {"sizeLimit": _memory(JOB_MEMORY_LIMIT_MIB)}},
        {"name": "request", "secret": {"secretName": ORIGINAL_OFFER_NAME, "defaultMode": 0o440}},
    ]
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": ORIGINAL_OFFER_NAME, "namespace": spec.namespace,
            "labels": {**_labels(spec), JOB_KIND_LABEL: JOB_KIND_ORIGINAL_OFFER},
        },
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": ORIGINAL_OFFER_DEADLINE_SECONDS,
            "template": {"metadata": {"labels": {**_selector_labels(spec), JOB_KIND_LABEL: JOB_KIND_ORIGINAL_OFFER}},
                         "spec": pod},
        },
    }


def _render_backup_restore_job(
    spec: CellManifestSpec, *, kind: str, arguments: list[str], legacy_commands: list[str], repo: str,
    backup_endpoint: str, backup_bucket: str, claim_name: str | None = None, snapshot_claim: str | None = None,
) -> dict:
    backup = kind == JOB_KIND_BACKUP
    base = BACKUP_JOB_NAME if backup else RESTORE_JOB_NAME
    pod = _job_pod_spec(
        spec, job_kind=kind, data_read_only=backup, repo=repo, claim_name=claim_name,
        tolerate_cordon=backup and spec.local_volume, snapshot_claim=snapshot_claim,
        command=_cell_command(["exomem", base, *arguments], scratch=not backup and snapshot_claim is None,
                              fallback=None if spec.enforce_pod_templates else " && ".join(legacy_commands)),
    )
    _with_backup_anchors(pod, spec, backup_endpoint, backup_bucket)
    if spec.store_backup_checks:
        pod["containers"][0]["env"].append({"name": spec.env_name("EXOMEM_CLOUD_STORE_BACKUP_CHECKS"), "value": "1"})
    if backup and spec.media_collector_url:
        _with_media_collector(pod, spec)
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": _job_name_for_hold(spec, base),
            "namespace": spec.namespace,
            "labels": {**_labels(spec), JOB_KIND_LABEL: kind},
        },
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": 900,  # D6/D8's 15-minute deadline
            "ttlSecondsAfterFinished": 300,
            "template": {"metadata": {"labels": {**_selector_labels(spec), JOB_KIND_LABEL: kind}}, "spec": pod},
        },
    }


def render_backup_job(
    spec: CellManifestSpec,
    *,
    bucket_name: str,
    endpoint: str,
    claim_name: str | None = None,
    retention: BackupRetention = "daily",
    backup_endpoint: str = "",
    backup_bucket: str = "",
) -> dict:
    """`claim_name` is the hourly hold's clone; by default the Job reads the
    stopped cell's own claim. Retention `none` skips `forget --prune`, the
    expensive call that needs restic's exclusive lock (D3).

    A collecting cell's backup also stores the media manifest of its source in
    the snapshot, and its pruning backup then collects (collect-released-media D5)."""

    legacy_retention = {"daily": RETENTION_ARGS, "hourly": HOURLY_RETENTION_ARGS, "none": None,
                        RESTORE_POINT_RETENTION: None}[retention]
    restore_point_tag = f" --tag {RESTORE_POINT_TAG}" if retention == RESTORE_POINT_RETENTION else ""
    # D8 amendment: the Job has no ServiceAccount token and cannot call back
    # to the API to report the snapshot id it produced, so it writes the id
    # restic's own `--json` summary line reports to its termination message
    # (the default /dev/termination-log path, writable even under
    # readOnlyRootFilesystem), and cellctl reads it from
    # containerStatuses[].state.terminated.message (k8s_client.py). This is
    # a real snapshot id, never the literal string "latest".
    #
    # M1/M2: `SNAPSHOT_ID=$(... | grep | tail | cut)` takes its exit status
    # from `cut`, so a failed `restic backup` still let the Job exit 0 with
    # an empty termination message -- decide() then recorded a "successful"
    # backup with no real snapshot. The backup now fails the shell (and the
    # Job) directly on either a non-zero `restic backup` or an id that does
    # not match a real 64-hex-character snapshot id.
    collects = bool(spec.media_collector_url)
    # collect-released-media D5: the manifest comes from the source restic backs up, so a reference the owner
    # deletes after the capture is still in it. The shell creates the file before the command runs, so the
    # backup path always exists; a failed or cut-off manifest is unknown, never a guess.
    backed_up = (*BACKUP_PATHS, MEDIA_MANIFEST_PATH) if collects else BACKUP_PATHS
    commands = [
        *([MEDIA_COLLECT_START] if collects else []),
        # D5: no backup of a source that holds no vault (backup_source.py).
        # The Job fails, the hold records BACKUP_FAILED, and cellctl logs the
        # Job's code. An emptied volume's cell then leaves serving, and its
        # row shows cell-init's refusal.
        VAULT_CHECK_COMMAND,
        *([media_manifest_command()] if collects else []),
        "restic snapshots || restic init",
        # Without --host restic records the Job pod's random hostname.
        f"restic backup --json --host {shlex.quote(spec.cell_id)}{restore_point_tag}"
        f"{''.join(' --exclude ' + shlex.quote(pattern) for pattern in STATE_BACKUP_EXCLUDES)} {' '.join(backed_up)} "
        "> /tmp/backup.json || exit 1",
        (
            "SNAPSHOT_ID=$(grep -o '\"snapshot_id\":\"[a-f0-9]\\{64\\}\"' /tmp/backup.json "
            "| tail -n 1 | cut -d'\"' -f4)"
        ),
        '[ -n "$SNAPSHOT_ID" ] || exit 1',
        # One repository holds one cell, so retention applies across all its
        # snapshots. restic's default grouping (host, paths) put each earlier
        # snapshot, taken under a random pod hostname, in a group of its own,
        # and the policy then never forgot any of them.
        *([f"restic forget --group-by '' {' '.join(legacy_retention)} --keep-tag {RESTORE_POINT_TAG} --prune"]
          if legacy_retention is not None else []),
        "printf '%s' \"$SNAPSHOT_ID\" > /dev/termination-log",
        # D10: "<id> <used bytes> <total bytes>". A failed measurement leaves
        # the id alone and the Job successful: the backup itself succeeded.
        f"{{ {FILESYSTEM_USE_COMMAND} >> /dev/termination-log || true; }}",
        # D12: the cell's drain record, "<evicted count> <evicted bytes> <census time>", on a line of its own.
        # The census time is the cell's. A record that the Job cannot read reports unknown at the hold start.
        media_census_command(spec.hold_started_at),
        # add-cloud-media-store D10: the cell's storage record, a JSON line of its own after the census. A record that
        # the Job cannot read reports both figures null at the hold start.
        media_storage_command(spec.hold_started_at),
        # collect-released-media D5: only after the prune succeeded, and last, once the termination message is whole. Its
        # result is the fourth line (k8s_client._media_collection).
        *([media_collect_command()] if collects and legacy_retention is not None else []),
    ]
    return _render_backup_restore_job(
        spec, kind=JOB_KIND_BACKUP, arguments=["--retention", retention, "--captured-at", spec.hold_started_at],
        legacy_commands=commands, repo=_restic_repo(spec.cell_id, bucket_name, endpoint), claim_name=claim_name,
        backup_endpoint=backup_endpoint, backup_bucket=backup_bucket,
    )


def render_restic_verify_job(
    spec: CellManifestSpec, *, bucket_name: str, endpoint: str, attempt_id: str, part: int, total: int,
    download_kib_per_second: int, deadline_seconds: int, start_before: int, statefulset_uid: str,
) -> dict:
    """Check the repository in a bounded Job that needs no cell volume."""
    if not 1 <= part <= total <= RESTIC_VERIFICATION_MAX_PARTS:
        raise ValueError("invalid restic verification slice")
    if download_kib_per_second <= 0 or not 1 <= deadline_seconds <= RESTIC_VERIFICATION_MAX_DEADLINE_SECONDS:
        raise ValueError("restic verification needs a positive rate and a bounded time limit")

    repo = _restic_repo(spec.cell_id, bucket_name, endpoint)
    pod = _job_pod_spec(spec, job_kind=JOB_KIND_RESTIC_VERIFY, command=[], data_read_only=True, repo=repo)
    container = pod["containers"][0]
    container["command"] = restic_verification_command(part, total, download_kib_per_second, start_before)
    container["volumeMounts"] = [{"name": "cache", "mountPath": "/cache"}, {"name": "tmp", "mountPath": "/tmp"}]
    pod["volumes"] = [{"name": mount["name"], "emptyDir": {"sizeLimit": _memory(JOB_MEMORY_LIMIT_MIB)}}
                      for mount in container["volumeMounts"]]
    pod["terminationGracePeriodSeconds"] = RESTIC_VERIFICATION_GRACE_SECONDS
    # An orphaned Pod keeps its process deadline if its Job has disappeared.
    pod["activeDeadlineSeconds"] = deadline_seconds
    labels = {**_selector_labels(spec), JOB_KIND_LABEL: JOB_KIND_RESTIC_VERIFY}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": restic_verification_job_name(attempt_id), "namespace": spec.namespace,
            "labels": {**_labels(spec), JOB_KIND_LABEL: JOB_KIND_RESTIC_VERIFY},
            "ownerReferences": [{"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "cell", "uid": statefulset_uid}],
        },
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": deadline_seconds,
            # Kubernetes can clean up a terminal Job whose create acknowledgement was lost.
            "ttlSecondsAfterFinished": 300,
            "template": {"metadata": {"labels": labels}, "spec": pod},
        },
    }


class BackupStores(Protocol):
    """The two object stores cellctl's configuration names for cell backups."""

    @property
    def object_storage_bucket(self) -> str: ...
    @property
    def object_storage_endpoint(self) -> str: ...
    @property
    def cell_data_backup_bucket(self) -> str: ...
    @property
    def cell_data_endpoint(self) -> str: ...


def backup_store(stores: BackupStores, *, stored_key: bool) -> dict[str, str]:
    """The bucket and S3 endpoint a cell's backup and restore Jobs reach. An old cell keeps the
    founder-account bucket its stored key was minted for; a new cell reads the custodian's key,
    which only the locked cell-data bucket accepts (D9). The operator restore tools use this rule too."""

    if stored_key:
        return {"bucket_name": stores.object_storage_bucket, "endpoint": stores.object_storage_endpoint}
    return {"bucket_name": stores.cell_data_backup_bucket, "endpoint": stores.cell_data_endpoint}


def backup_job_store(stores: BackupStores, *, stored_key: bool) -> dict[str, str]:
    """The Job's repository location and the independent report-mode anchors."""
    return {**backup_store(stores, stored_key=stored_key),
            "backup_endpoint": stores.cell_data_endpoint, "backup_bucket": stores.cell_data_backup_bucket}


def render_restore_job(
    spec: CellManifestSpec,
    *,
    bucket_name: str,
    endpoint: str,
    snapshot_id: str,
    backup_endpoint: str = "",
    backup_bucket: str = "",
) -> dict:
    if not SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        # SR-L12: validated before it ever reaches the shell string below,
        # not merely by the Job's own arguments -- a tenant file name can
        # never forge this, since it never becomes the snapshot id, but a
        # caller bug must not get the chance to build an injectable command.
        raise ValueError(f"not a restic snapshot id: {snapshot_id!r}")
    # restic (0.17+) rejects `--delete` without a scoping filter -- "must be
    # combined with an include or exclude filter" -- since without one it
    # would consider deleting anything under the target root. The filter is
    # exactly the backup's own paths, not /data: `--include /data` let
    # `--delete` reach the root-owned lost+found, which restic running as
    # UID 10001 cannot remove (exit 1, measured with restic 0.19.1).
    includes = " ".join(f"--include {path}" for path in BACKUP_PATHS)
    return _render_backup_restore_job(
        spec, kind=JOB_KIND_RESTORE, arguments=["--snapshot", snapshot_id],
        legacy_commands=["mkdir -p /data/scratch/tmp /data/scratch/cache",
                         f"restic restore {snapshot_id} --target / --delete {includes}"],
        repo=_restic_repo(spec.cell_id, bucket_name, endpoint), backup_endpoint=backup_endpoint, backup_bucket=backup_bucket,
    )


def render_clone_restore_job(
    spec: CellManifestSpec, *, snapshot_claim: str, backup_endpoint: str = "", backup_bucket: str = "",
) -> dict:
    """automate-cloud-releases D6: restore from the attempt's own clone instead
    of restic. The Job mounts the clone read-only at /snapshot beside the
    cell's read-write volume at /data, then replaces the two backup paths
    wholesale: files the target created under them go with the directories,
    and the volume root -- including lost+found -- is never touched. It runs
    as the runtime UID on the cell's node, which both claims pin it to. It
    shares the restic restore's Job name and labels, so one restore hold
    still has one Job and one observation."""

    commands = [
        *[f"test -d /snapshot/{path.rsplit('/', 1)[-1]}" for path in BACKUP_PATHS],
        # Empty each backed-up path and refill it from the clone: the
        # directories themselves stay, so the runtime UID needs write
        # permission under them, not on the volume root. Files the target
        # created under them still go; the root, including lost+found, is
        # never touched.
        *[f"find {path} -mindepth 1 -delete" for path in BACKUP_PATHS],
        *[f"cp -a /snapshot/{path.rsplit('/', 1)[-1]}/. {path}/" for path in BACKUP_PATHS],
    ]
    return _render_backup_restore_job(
        spec, kind=JOB_KIND_RESTORE, arguments=["--from-clone"], legacy_commands=commands, repo="",
        snapshot_claim=snapshot_claim, backup_endpoint=backup_endpoint, backup_bucket=backup_bucket,
    )


def render_prepare_job(spec: CellManifestSpec, *, node: str, image: str) -> dict:
    """automate-cloud-releases D9: one pull-only Job per node per target image,
    started before the node's first upgrade window so the node's first attempt
    finds the image already pulled. It runs `true` under the target image on
    that node alone, holds no volume, finishes at once, and its TTL removes it.
    The name derives from node and image, so re-applying it is a no-op and a
    new target renders a new Job."""

    name = "cell-prepare-" + hashlib.sha256(f"{node}|{image}".encode()).hexdigest()[:16]
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": name,
            "namespace": spec.namespace,
            "labels": {**_labels(spec), JOB_KIND_LABEL: JOB_KIND_PREPARE,
                       JOB_IMAGE_CHECK_LABEL: JOB_IMAGE_CHECK_RELEASE},
        },
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": 900,
            # Outlasts every window hour plus a day: while the Job exists a
            # re-apply is a no-op, so one Job really is one per node per
            # target, not one per pass after a short TTL removes it.
            "ttlSecondsAfterFinished": 93600,
            "template": {
                "metadata": {"labels": {**_selector_labels(spec), JOB_KIND_LABEL: JOB_KIND_PREPARE}},
                "spec": {
                    "nodeName": node,
                    "restartPolicy": "Never",
                    **_pod_security_fields(),
                    "containers": [
                        {
                            "name": JOB_KIND_PREPARE,
                            "image": image,
                            "imagePullPolicy": "IfNotPresent",
                            "command": ["true"],
                            "resources": {
                                "requests": {"cpu": "10m", "memory": "16Mi"},
                                "limits": {"cpu": "100m", "memory": "64Mi"},
                            },
                            "securityContext": {
                                "runAsNonRoot": True,
                                "runAsUser": RUNTIME_UID,
                                "runAsGroup": RUNTIME_GID,
                                **_container_security_context(),
                            },
                        }
                    ],
                },
            },
        },
    }


def render_import_job(spec: CellManifestSpec, item, phase: str, *, deadline_seconds: int, url: str | None = None) -> dict:
    """A controller-authored immutable Job request, never reconstructed bearer claims."""
    import json

    from .imports import MAX_MEMBERS, RESERVE_BYTES, job_name

    command = ["exomem", "cell-import", "discard" if phase == "cleanup" else phase,
               "--import-id", item.import_id]
    if phase == "cleanup":
        command.append("--keep-adoption")
    if phase == "import":
        command += ["--request", json.dumps(item.request(), separators=(",", ":")), "--url", url]
        if item.protected:
            command.append("--require-recipient-grant")
        command += _grant_args(item.operation_grant, kind="import", operation_id=item.import_id)
    pod = _job_pod_spec(spec, job_kind="import", command=[], data_read_only=False, repo="")
    container = pod["containers"][0]
    container["command"] = _cell_command(command)
    # A closed workload uses the image's import defaults. Older installations keep their render contract.
    limits = [] if spec.enforce_pod_templates else [
        {"name": spec.env_name("EXOMEM_IMPORT_MAX_MEMBERS"), "value": str(MAX_MEMBERS)},
        {"name": spec.env_name("EXOMEM_IMPORT_RESERVE_BYTES"), "value": str(RESERVE_BYTES)},
    ]
    container["env"] = _init_env(spec) + limits + _containment_env(spec)
    labels = {**_selector_labels(spec), JOB_KIND_LABEL: JOB_KIND_IMPORT}
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job_name(item.import_id, phase), "namespace": spec.namespace,
                     "labels": {**_labels(spec), JOB_KIND_LABEL: "import"}},
        "spec": {"backoffLimit": 0, "activeDeadlineSeconds": deadline_seconds,
                 # Completion observations must survive a controller outage until C5 is terminal.
                 "template": {"metadata": {"labels": labels}, "spec": pod}},
    }


def render_export_verification_secret(spec: CellManifestSpec, item, url: str) -> dict:
    """Keep the short-lived content-read capability out of routine-readable workload metadata."""
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": verification_secret_name(item.export_id), "namespace": spec.namespace,
                         "labels": _labels(spec)}, "data": {"get-url": _b64(url)}}


def render_export_staging_claim(spec: CellManifestSpec, item, *, size_gib: int, storage_class: str) -> dict:
    """add-cloud-media-store D8: the export's own claim, on the cell's class, which deletes its volumes."""
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": staging_claim_name(item.export_id), "namespace": spec.namespace, "labels": _labels(spec)},
        "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": storage_class,
                 "resources": {"requests": {"storage": f"{size_gib}Gi"}}},
    }


def _media_key_volume(spec: CellManifestSpec, keys: tuple[str, ...]) -> list[dict]:
    """The named media keys of the cell's Secret and nothing else, required like the runtime's."""
    return [{"name": MEDIA_VOLUME, "secret": {"secretName": spec.secret_name, "defaultMode": 0o440,
                                             "items": [{"key": key, "path": MEDIA_FILES[key]} for key in keys]}}]


def _protect_export_pod(spec: CellManifestSpec, pod: dict, container: dict) -> None:
    """A protected export's Job holds no storage credential and no part URL: it calls the protected executor
    with a projected token for the platform's export account, and the executor checks the Pod before it answers."""
    if not spec.enforce_pod_templates:
        raise ValueError("a protected export requires closed pod templates")
    if not spec.export_executor_url:
        raise ValueError("a protected export requires the protected executor URL")
    pod["serviceAccountName"] = EXPORT_WORKER_ACCOUNT
    container["env"] = [*container["env"], {"name": spec.env_name(EXPORT_EXECUTOR_URL_ENV), "value": spec.export_executor_url}]
    container["volumeMounts"] = [*container["volumeMounts"],
                                 {"name": EXPORT_AUTHORITY_VOLUME, "mountPath": EXPORT_AUTHORITY_DIR, "readOnly": True}]
    pod["volumes"] = [*pod["volumes"], {
        "name": EXPORT_AUTHORITY_VOLUME,
        "projected": {"defaultMode": 0o440, "sources": [
            {"serviceAccountToken": {"audience": spec.export_executor_url, "expirationSeconds": 600, "path": "token"}},
            {"configMap": {"name": IMPORT_EXECUTOR_CA_CONFIGMAP, "items": [{"key": "ca.pem", "path": "ca.pem"}]}},
        ]},
    }]


def render_export_job(spec: CellManifestSpec, item, step: str, *, deadline_seconds: int, size=None,
                      part_urls: list[str] = (), media_mode: str | None = None) -> dict:
    """add-cloud-media-store D8: one step of the export.

    - The pause copies the cell volume's present members into staging under
      the hold. It mounts the media store configuration and no key.
    - The pack mounts only staging, at /data, and holds the media key and the
      edge credential.
    - Neither has public egress: job-egress excludes both, so they reach only
      the in-cluster peers runtime-ingress gives every cell pod, the edge among them.
    - The upload mounts only the spool directory of staging and no media key, and sends the parts.
    - The verification sees only its signed object version, never a cell volume or a cell key Secret.

    A protected row (`item.protected`) has no verification and no part URL: its pause, upload and pack each run
    with `--protected` and the executor credential of `_protect_export_pod`, and the pack carries the grant.
    """
    staging = staging_claim_name(item.export_id)
    protected = item.protected
    command = ["exomem", "cell-export", "--export-id", item.export_id]
    log_env = {"name": spec.env_name("EXOMEM_LOG_DIR"), "value": "/tmp/exomem-logs"}
    config_env = {"name": spec.env_name(MEDIA_STORE_CONFIG_ENV), "value": f"{MEDIA_DIR}/{MEDIA_FILES[MEDIA_STORE_CONFIG_KEY]}"}
    if step == VERIFY:
        if protected:
            raise ValueError("a protected export is read back by its pack, not by a verification Job")
        command += ["--part-bytes", str(size.part_bytes), "--max-bytes", str(size.max_bytes), "--verify",
                    "--archive-bytes", str(item.archive_bytes), "--archive-sha256", item.archive_sha256,
                    "--archive-version-id", item.archive_version_id]
        command += _grant_args(item.operation_grant, kind="export", operation_id=item.export_id)
        pod = _job_pod_spec(spec, job_kind=JOB_KIND_EXPORT, command=[], data_read_only=False, repo="")
        container = pod["containers"][0]
        container["command"] = _cell_command(command, scratch=False)
        container["env"] = [{"name": spec.env_name("EXOMEM_CLOUD_CELL"), "value": "1"},
                            {"name": spec.env_name("EXOMEM_CLOUD_CELL_ID"), "value": spec.cell_id},
                            {"name": "TMPDIR", "value": "/tmp"},
                            {"name": spec.env_name("EXOMEM_EXPORT_VERIFY_URL"), "valueFrom": {"secretKeyRef": {
                                "name": verification_secret_name(item.export_id), "key": "get-url"}}},
                            *_containment_env(spec)]
        container["volumeMounts"] = [{"name": "tmp", "mountPath": "/tmp"}]
        pod["volumes"] = [{"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}}]
        kind = JOB_KIND_EXPORT
    elif step == PAUSE:
        command += ["--phase", PAUSE, "--staging", EXPORT_STAGING_DIR, "--max-bytes", str(ARCHIVE_BOUND)]
        if protected:
            command.append("--protected")
        if media_mode is not None:
            command += ["--media-mode", media_mode]
        # Read-write like the import Jobs, not read-only like a backup: SQLite cannot
        # read a WAL-mode store on a read-only mount once its -shm file is gone, and
        # the pause reads the collection store. The hold keeps the runtime stopped.
        # Like the backup Job: a local volume pins this Job to a node that a move may have cordoned.
        pod = _job_pod_spec(spec, job_kind=JOB_KIND_EXPORT_PAUSE, command=[], data_read_only=False, repo="",
                            tolerate_cordon=spec.local_volume)
        container = pod["containers"][0]
        container["command"] = _cell_command(command)
        container["env"] = [*_init_env(spec), log_env, *([config_env] if spec.media_store else [])]
        container["volumeMounts"] = [*container["volumeMounts"], {"name": "staging", "mountPath": EXPORT_STAGING_DIR},
                                     *_media_mounts(spec)]
        pod["volumes"] = [*pod["volumes"], {"name": "staging", "persistentVolumeClaim": {"claimName": staging}},
                          *(_media_key_volume(spec, (MEDIA_STORE_CONFIG_KEY,)) if spec.media_store else [])]
        kind = JOB_KIND_EXPORT_PAUSE
    elif step == PACK:
        command += ["--phase", PACK, "--staging", "/data", "--part-bytes", str(size.part_bytes),
                    "--max-parts", str(size.parts), "--max-bytes", str(size.max_bytes)]
        if protected:
            # The pack ends by its own deadline, which covers the readback, and checks the signed recipient itself.
            command += ["--protected", "--deadline-seconds", str(deadline_seconds)]
            command += _grant_args(item.operation_grant, kind="export", operation_id=item.export_id)
        pod = _job_pod_spec(spec, job_kind=JOB_KIND_EXPORT_PACK, command=[], data_read_only=False, repo="",
                            claim_name=staging, tolerate_cordon=spec.local_volume)
        container = pod["containers"][0]
        container["command"] = _cell_command(command)
        env = [*_init_env(spec), log_env]
        keys: tuple[str, ...] = ()
        if spec.media_edge_url:
            # The key bundle reads evicted originals and the credential admits the
            # edge; the name key, which names new objects, stays with the runtime.
            keys = (MEDIA_STORE_CONFIG_KEY, MEDIA_IDENTITY_KEY, MEDIA_CREDENTIAL_KEY)
            env += [config_env, {"name": spec.env_name(MEDIA_EDGE_URL_ENV), "value": spec.media_edge_url},
                    {"name": spec.env_name(MEDIA_EDGE_CREDENTIAL_ENV), "value": f"{MEDIA_DIR}/{MEDIA_FILES[MEDIA_CREDENTIAL_KEY]}"}]
        elif spec.media_store:
            # A retained store's pause already refused an evicted original; its pack reads only staging.
            keys = (MEDIA_STORE_CONFIG_KEY,)
            env.append(config_env)
        container["env"] = [*env, *_containment_env(spec)] if protected else env
        if keys:
            container["volumeMounts"] = [*container["volumeMounts"], *_media_mounts(spec)]
            pod["volumes"] = [*pod["volumes"], *_media_key_volume(spec, keys)]
        if not spec.local_volume:
            # A Hetzner volume attaches to one node, so the pack joins the upload,
            # which cellctl creates first. TopoLVM pins both to the volume's node.
            pod["affinity"] = {"podAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [{
                "labelSelector": {"matchLabels": {"batch.kubernetes.io/job-name": job_name(item.export_id, UPLOAD)}},
                "topologyKey": "kubernetes.io/hostname"}]}}
        kind = JOB_KIND_EXPORT_PACK
    elif step == UPLOAD:
        command += ["--phase", UPLOAD, "--staging", "/data", "--max-bytes", str(size.max_bytes)]
        if protected:
            command.append("--protected")
        else:
            for url in part_urls:
                command += ["--part-url", url]
            command += _grant_args(item.operation_grant, kind="export", operation_id=item.export_id)
        pod = _job_pod_spec(spec, job_kind=JOB_KIND_EXPORT, command=[], data_read_only=False, repo="",
                            claim_name=staging, tolerate_cordon=spec.local_volume)
        container = pod["containers"][0]
        # Only the spool is mounted below /data, so the upload keeps its scratch in the pod's own /tmp.
        container["command"] = _cell_command(command, scratch=False)
        container["env"] = [*({**entry, "value": "/tmp"} if entry["name"] == "TMPDIR" else entry
                              for entry in _init_env(spec)), log_env, *_containment_env(spec)]
        # Read-write, because the upload deletes each part that it sent.
        container["volumeMounts"] = [{"name": "data", "mountPath": f"/data/{SPOOL_SUBPATH}", "subPath": SPOOL_SUBPATH}
                                     if mount["name"] == "data" else mount for mount in container["volumeMounts"]]
        kind = JOB_KIND_EXPORT
    else:
        raise ValueError(f"unknown export step {step!r}")
    if protected:
        _protect_export_pod(spec, pod, container)
    labels = {**_selector_labels(spec), JOB_KIND_LABEL: kind}
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job_name(item.export_id, step), "namespace": spec.namespace,
                     "labels": {**_labels(spec), JOB_KIND_LABEL: kind}},
        # No TTL: cellctl deletes the Job once C6 records its outcome.
        "spec": {"backoffLimit": 0, "activeDeadlineSeconds": deadline_seconds,
                 "template": {"metadata": {"labels": labels}, "spec": pod}},
    }


def render_backup_family_secret(spec: CellManifestSpec, *, namespace: str, token: str, physical_uuid: str) -> dict:
    """The provider reads only immutable family capabilities in its dedicated namespace."""
    # Secret data keys allow only [-._a-zA-Z0-9], so the provider's keys carry no domain prefix.
    request = FamilyRequest.parse(spec.backup_family_request)
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "immutable": True,
            "metadata": {"name": _job_name_for_hold(spec, SNAPSHOT_NAME), "namespace": namespace,
                         "labels": {"exomem.io/cell": spec.cell_id, BACKUP_FAMILY_ANNOTATION: request.request_id}},
            "data": {"backup-family-token": _b64(token),
                     "immediate-source-uuid": _b64(physical_uuid)}}
