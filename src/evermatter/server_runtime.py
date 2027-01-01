"""Server startup wiring for Evermatter.

This module owns process-local runtime setup: environment loading, vault
resolution, warmup/model policy, media extraction, and file watching. It is kept
separate from transport route registration so ``server.build_server`` stays a
small composition root.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio

from . import (
    env_compat,
    fastmcp_env,
    folder_settings,
    foreground_priority,
    media_engines,
    media_jobs,
    media_processing,
    metrics,
    privacy_log,
    schema,
    vocabulary_recovery,
)
from .dotenv_guard import working_directory_dotenv
from .governance import projection_runtime
from .vault import resolve_vault

log = logging.getLogger(__name__)

# The production Windows seed has measured about 49 seconds under pressure.
# Give it substantial headroom, but never let one blocked watcher prevent the
# background catalogue warm/repair path from starting indefinitely.
RECALL_SEED_WAIT_SECONDS = 120.0
# How soon a seed that outlasted that wait notices a shutdown while it keeps waiting.
RECALL_SEED_FOLLOW_POLL_SECONDS = 1.0
#: The release line the first-start refusal names. The release that enables
#: vault-store-first-start-v1 must update it to the final release that serves file mode.
LAST_FILE_MODE_RELEASE = "0.229.0"
STORE_MIGRATION_OWNER_ENV = "EVERMATTER_STORE_MIGRATION_OWNER"

# Failed catalogue publication can require another whole-vault build. Back off
# to limit repeated I/O under persistent failure, with a cap for quiet recovery.
CATALOGUE_RECOVERY_FIRST_BACKOFF_SECONDS = 1.0
CATALOGUE_RECOVERY_MAX_BACKOFF_SECONDS = 60.0


def _migrate_file_mode_at_first_start(vault_root: Path) -> None:
    """Run the default migration before a post-file-mode build serves, or refuse the start.

    A Cloud cell serves the mode that it has. Only its cell-init changes that mode (``cell_store``), on a key inside
    an admitted upgrade hold, after cellctl has taken the restore point.
    """
    from . import cloud_cell
    from .collection_store import capability
    from .vault_store import default_migration, mode

    if cloud_cell.cloud_mode_enabled():
        # Prevents a cell's serving start from migrating, or refusing to start, outside an upgrade hold.
        return
    if not capability.vault_store_first_start_enabled() or mode.store_mode_active(vault_root):
        return
    from . import serving_vault

    if serving_vault.read_only(vault_root):
        # A vault set read-only for a move restarts to drain its work; a migration then would change it mid-move.
        log.warning("this vault serves read-only, so its first start leaves it file mode until the mode is lifted")
        return
    if os.environ.get(STORE_MIGRATION_OWNER_ENV) == "supervisor":
        # The supervisor that started this worker runs the migration after verifying it; ingress stays paused until then.
        log.warning("the managed upgrade owns this vault's store migration; first start leaves it file mode")
        return
    try:
        plan = default_migration.migration_plan(vault_root)
        log.warning(
            "migrating the vault to store mode before serving; estimated %.1f seconds of downtime, "
            "an estimate that is not a measurement of this vault (a slow backup target adds to it)",
            plan["downtime"]["expected_seconds"],
        )
        default_migration.migrate_by_default(vault_root, why="first start after file mode retired")
    except Exception as error:
        refusal = default_migration.journal_refusal(error).rstrip(".")
        raise RuntimeError(
            "this release no longer serves file mode, and the vault could not migrate: "
            f"{refusal}. The last release that serves file mode is "
            f"{LAST_FILE_MODE_RELEASE}."
        ) from None


#: How long the projector refresh waits before it asks for a held vault again.
PROJECTOR_REFRESH_RETRY_SECONDS = 5.0


@dataclass(frozen=True)
class ServerRuntime:
    vault_root: Path
    source_schema: Any
    base_url: str
    media_worker: Any | None = None
    file_watcher: Any | None = None
    derived_drain: Any | None = None


def resolve_managed_placement() -> tuple[Path, Path]:
    """Resolve launch placement from this managed process's environment."""
    from . import state_paths

    env_compat.refuse_process_conflicts()
    return resolve_vault().resolve(), state_paths.state_store_root().resolve()


def checked_managed_placement(paths: tuple[Path, Path], expected: str | None, *, before: str) -> str:
    from . import managed_stop

    placement = managed_stop.worker_placement(*paths)
    if expected is not None and placement != expected:
        raise ValueError(f"managed replacement placement changed before {before}")
    return placement


def initialize_runtime(
    *, load_dotenv_func: Callable[..., object], managed_socket: Path | None = None,
) -> ServerRuntime:
    """Initialize process-local server runtime state.

    ``load_dotenv_func`` is injected from ``server.py`` so tests that monkeypatch
    ``evermatter.server.load_dotenv`` still neutralize dotenv loading exactly as they
    did before this extraction. The server passes ``env_compat.load_dotenv``, which
    renames the file's ``EVERMATTER_*`` and ``KB_MCP_*`` names before the override.
    A placement setting that the process environment or the file sets under two
    names refuses the start.
    """
    from . import cloud_cell, managed_runtime, managed_stop, read_door

    env_compat.refuse_process_conflicts()
    # For the processes this one starts: the file's settings reach them through the environment.
    fastmcp_env.ignore_working_folder()
    cloud_cell.resource_policy()
    launch_placement = None
    if managed_socket is not None:
        if managed_stop.exact_cleanup_armed(managed_stop.read_intent(managed_socket.parent)):
            raise RuntimeError("an exact cleanup is armed for the managed unit")
        launch_placement = resolve_managed_placement()
        refresh_placement = managed_runtime.launcher_expected_placement(managed_socket.parent)
        if refresh_placement is not None and launch_placement != refresh_placement:
            raise ValueError("managed launcher recovery uses a different vault or state directory")
        expected = os.environ.pop(managed_stop.EXPECTED_PLACEMENT_ENV, None)
        placement = checked_managed_placement(launch_placement, expected, before="startup")

    if cloud_cell.cloud_mode_enabled():
        # A cloud cell reads no `.env` file: configuration comes only from the
        # pod environment (design D1.6). Everything else below this branch is
        # the standalone path, unmodified.
        privacy_log.install_hosted_log_redaction()
        # query_log itself fails closed on content-private logging (D1.2), but
        # usage boost and the relevance check both read those journals -- with
        # them off, both features would otherwise loop forever finding nothing.
        os.environ["EVERMATTER_DISABLE_USAGE_BOOST"] = "1"
        os.environ["EVERMATTER_DISABLE_RELEVANCE_CHECK"] = "1"
    else:
        # An installed package lives under site-packages, so python-dotenv's
        # implicit caller-relative search misses the service working
        # directory. The documented repo-root .env is explicitly cwd-relative
        # for both checkout and wheel installs. It is never read from inside a
        # vault, whose files remote writers can plant.
        dotenv_path = working_directory_dotenv(takes=folder_settings.SERVER_TAKES)
        for left_out in folder_settings.reported():
            # stderr reaches only the app that started a stdio server; the person looks in this log.
            log.warning("%s", left_out)
        if dotenv_path is not None:
            if managed_socket is None:
                load_dotenv_func(dotenv_path=dotenv_path, override=True)
            else:
                load_dotenv_func(dotenv_path=dotenv_path, override=True, use_placement=False)
    env_compat.promote_legacy()
    if read_door.in_door():
        read_door.forget_secrets()
    from .writer_lease import refuse_unsupported_settings

    # The first point where the `.env` settings are in place, and before any vault work: a standby starts no
    # lease lifecycle, and nothing later reads the lease settings for it in a fixed order.
    refuse_unsupported_settings()

    if managed_socket is None:
        vault_root = resolve_vault()
    else:
        vault_root, state_root = launch_placement
        os.environ["EVERMATTER_VAULT_PATH"] = str(vault_root)
        os.environ["EVERMATTER_STATE_ROOT"] = str(state_root)
        managed_stop.configure_worker(managed_socket, vault_root, placement=placement)
    from . import state_migration
    from .vault_store import availability

    state_migration.require_vault_state_ready(vault_root)
    _migrate_file_mode_at_first_start(vault_root)
    if cloud_cell.cloud_mode_enabled():
        from . import cell_store

        # `require_servable` below refuses a lost store; only the record knows of an unfinished creation.
        cell_store.require_finished_creation(vault_root)
        cell_store.embed_for_serving(vault_root)
    availability.require_servable(vault_root)
    from . import runtime_readiness

    runtime_readiness.measure_vault_store_at_start(vault_root)
    source_schema = schema.load_source_schema(vault_root)
    log.info("vault=%s source_types=%s", vault_root, source_schema.source_types)

    try:
        projection_runtime.preactivate_projection_runtime(vault_root)
    except projection_runtime.ProjectionRuntimeUnavailable:
        # The projected content boundary stays closed while owner repair serves.
        log.warning("governed projected retrieval is unavailable")
    _start_metrics_persistence()
    base_url = os.environ.get("EVERMATTER_BASE_URL", "").strip().rstrip("/")
    return ServerRuntime(
        vault_root=vault_root,
        source_schema=source_schema,
        base_url=base_url,
    )


class LocalRuntimeActivation:
    """Start local background workers after transport liveness is observable."""

    def __init__(
        self,
        vault_root: Path,
        *,
        fallback_seconds: float = 5.0,
        deferred: bool = False,
    ) -> None:
        from . import readiness, warmup

        # A standby owns nothing until promotion, so it neither claims request
        # admission nor arms the liveness fallback that would start schedulers
        # beside the worker still serving (`seamless-managed-worker-handoff` D7).
        self._deferred = deferred
        self._needs_cold_graph_proof = not deferred
        if warmup.warmup_enabled() and not deferred:
            readiness.manage_runtime()
        self.vault_root = vault_root
        self.fallback_seconds = fallback_seconds
        self._lock = threading.Lock()
        self._started = False
        self._shutdown = foreground_priority.StopEvent()
        self._timer: threading.Timer | None = None
        self._thread: threading.Thread | None = None
        self.media_worker: Any | None = None
        self._media_worker_absence_proven = True
        self.file_watcher: Any | None = None
        self._retired_file_watcher_stopped = True
        self.vault_projector: Any | None = None
        self.derived_drain: Any | None = None
        self.write_intake: Any | None = None
        self.import_filer: Any | None = None
        self.semantic_drain: Any | None = None
        self.vocabulary_recovery: Any | None = None
        self.catalogue_recovery: threading.Thread | None = None
        self._catalogue_stop = threading.Event()
        # The recovery watcher runs until told to stop, so it has its own stop
        # event: every path that stops the other workers stops it too.
        self._vocabulary_stop = foreground_priority.StopEvent()
        self.recall_reembed: Any | None = None
        self.retrieval_warmup: threading.Thread | None = None
        self.recall_seed_follower: threading.Thread | None = None
        self.matrix_warmup: threading.Thread | None = None
        #: The look for media that still owe work. It reads every page, so nothing in the start waits for it.
        self.media_discovery: threading.Thread | None = None
        self.dreamer: Any | None = None
        self.graph_drain: threading.Thread | None = None
        self.original_fixity: threading.Thread | None = None
        self.media_replicas: threading.Thread | None = None
        self.review_pass: threading.Thread | None = None
        self.vault_backup: threading.Thread | None = None
        self.receipt_warmup: threading.Thread | None = None
        self.save_audit: threading.Thread | None = None
        self.save_check: threading.Thread | None = None
        self.upload_session_sweeper: threading.Thread | None = None
        self.claim_sweeper: threading.Thread | None = None
        self.projector_refresh: threading.Thread | None = None
        self.latency_judge: threading.Thread | None = None
        self.graph_cleanup_attempted = False
        # Set when this process builds an HTTP app, the only thing that serves
        # `/upload/sessions`; a stdio server never resumes their commits.
        self.serves_upload_sessions = False
        if not deferred:
            self._bind_graph_rebuild_lifetime()
            self._commit_recall_reembed()

    def enable_http(self) -> None:
        """Protect existing write claims before asynchronous HTTP activation starts."""
        from . import write_intake

        self.serves_upload_sessions = True
        self.write_intake = write_intake.prepare(self.vault_root)

    def _fence_cold_graph_origin(self) -> None:
        if self._needs_cold_graph_proof:
            from . import epistemic_graph

            if epistemic_graph.sidecar_path(self.vault_root).exists():
                epistemic_graph.require_startup_source_proof(self.vault_root)
            self._needs_cold_graph_proof = False

    def _bind_graph_rebuild_lifetime(self) -> None:
        from . import graph_sync, working_set_runtime
        from .writer_lease import active_manager

        state = active_manager()._mutation_coordinator_for(self.vault_root).state_root
        graph_sync.rebuild_coordinator(self.vault_root, state_root=state).bind_shutdown(self._shutdown)
        working_set_runtime.bind_shutdown(self.vault_root, self._shutdown)

    def release(self) -> None:
        """Hand this process the ownership a standby refused, then activate."""
        from . import readiness, warmup

        with self._lock:
            was_deferred = self._deferred
            if was_deferred:
                self._bind_graph_rebuild_lifetime()
                self._commit_recall_reembed()
            self._deferred = False
        if was_deferred and warmup.warmup_enabled():
            readiness.manage_runtime()
        self.start()

    def start(self) -> None:
        """Launch local workers once; safe from health and timer races."""
        with self._lock:
            if self._started or self._shutdown.is_set() or self._deferred:
                return
            self._fence_cold_graph_origin()
            self._started = True
            timer = self._timer
            thread = threading.Thread(
                target=self._activate,
                name="exomem-local-activation",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        if timer is not None:
            timer.cancel()

    def _activate(self) -> None:
        if self._shutdown.is_set():
            return
        from . import readiness
        from .cloud_cell import cloud_mode_enabled

        # From here until `_warm_embedding_matrix` ends, readiness reports the matrix warm as running:
        # a reader that finds no state knows the worker predates the field, not that it is idle.
        readiness.set_matrix_warm("running")

        if cloud_mode_enabled():
            from .catalogue_prewarm import adopt_at_boot

            self._start_component("staged catalogue", adopt_at_boot)
        # Before the waits below: HTTP serves saves before activation ends, and these waits can
        # last minutes after an upgrade. A busy save is queued only while the drainer runs.
        self._start_component("write intake", self._start_write_intake)
        self._start_component("dead-claim sweep", self._start_claim_sweep)
        self._start_component("latency judge", self._start_latency_judge)
        self._start_component("read engine", self._start_read_engine_tries)
        self._start_component("derived drain", self._start_derived_drain)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component("file watcher", self._start_file_watcher)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component("listing cache", _serve_listing_cache)
        self._start_component("vault projector", self._start_vault_projector)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        if self.file_watcher is None:
            # A maintained projection is authoritative only while something is
            # actually maintaining it.  The explicit watcher-off mode and a
            # watcher startup failure retain the supported walk-backed path.
            self._downgrade_recall_runtime()
        self._wait_for_recall_seed()
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component("retrieval", self._start_compute_runtime)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component("projector refresh", self._start_projector_refresh)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component("catalogue recovery", self._start_catalogue_recovery)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._wait_for_required_admission()
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        # Before the warm-ups and the drain below, which can last long after an upgrade: without its index no recall
        # finds a row by name. The first build gives way to requests, and a later start reads only what changed.
        self._start_component("Records row names", self._start_row_names)
        self._start_component("file census", self._start_file_census)
        self._start_component("semantic drain", self._start_semantic_drain)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        # The request path, warmed by one internal turn before the startup
        # drain: a quiet-mode standby skips its cache warm, so without this the
        # first real turn after a promotion pays the cold resolver, page and
        # index handles itself.
        self._start_component("request-path warm", _warm_request_path)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        # Required admission is complete. Media and upload recovery own their
        # guards and must not wait for optional graph recovery.
        self._start_component("media", self._start_media_worker)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component("upload sessions", self._resume_upload_sessions)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component("maintenance jobs", self._recover_maintenance_jobs)
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        self._start_component(
            "file watcher recovery",
            self._finish_file_watcher_startup,
        )
        if self._shutdown.is_set():
            self._stop_background_workers()
            return
        # Lazily, once the drain is done and off this thread: nothing below
        # waits on a matrix load, and the reaper still frees it when idle.
        self._start_matrix_warmup(self.vault_root)
        starters = (
            ("graph drain", self._start_graph_drain),
            ("vocabulary recovery", self._start_vocabulary_recovery),
            ("recall re-embed", self._start_recall_reembed),
            ("original fixity", self._start_original_fixity),
            ("media replicas", self._start_media_replicas),
            ("review pass", self._start_review_pass),
            ("vault backup", self._start_vault_backup),
            ("receipt history", self._start_receipt_warmup),
            ("save audit", self._start_save_audit),
            ("import filer", self._start_import_filer),
            ("link acquirer", self._start_link_acquirer),
            ("source schedule", self._start_source_schedule),
            ("Records word index", self._start_record_word_index),
            # Last: upkeep is the least important background work and must
            # never contend with admission, the watcher or graph convergence.
            ("dreamer", self._start_dreamer),
        )
        for label, starter in starters:
            if self._shutdown.is_set():
                break
            self._start_component(label, starter)
        # Read once: a slow seed's follower can retire the watcher from its own thread.
        watcher = self.file_watcher
        if not self._shutdown.is_set() and watcher is not None:
            watcher.arm_optional_recovery()
        if self._shutdown.is_set():
            self._stop_background_workers()

    def _wait_for_recall_seed(self) -> None:
        """Order maintained-catalog verification behind watcher authority."""
        from . import freshness

        watcher = self.file_watcher
        if watcher is None or not freshness.event_indexes_enabled():
            return
        if not watcher.seeds_recall_projections:
            # A store-mode watcher's first pass is the importer's whole-vault sweep, which outlasts the
            # wait on a large vault. A downgrade would then stop the importer for the life of the
            # process, and readers answer from the store whether or not it has seeded.
            return
        try:
            # A False wait also answers a seed that is still running; only a finished one downgrades.
            seeded = watcher.wait_until_seeded(
                timeout=RECALL_SEED_WAIT_SECONDS
            ) or watcher.seed_outcome(timeout=0)
        except Exception:  # noqa: BLE001 - retrieval fallback stays background-only
            log.warning("file watcher seed wait failed", exc_info=True)
            self._downgrade_recall_runtime()
            return
        if seeded is None:
            self._follow_recall_seed(watcher)
        elif not seeded:
            log.warning(
                "file watcher did not establish both recall projections; "
                "switching this process to exact walk-backed recall"
            )
            self._downgrade_recall_runtime()

    def _follow_recall_seed(self, watcher: Any) -> None:
        """Serve walk-backed recall while a slow seed finishes, keeping its watcher and registry.

        The seed's catch-up flush can queue behind the catalogue barrier past
        the wait. Retiring the registry then would leave every repair a walk
        that a write refuses or that cannot prove itself live, for the life of
        the process. Activation continues unmanaged meanwhile, and admission
        returns through the warm's proof and heal once the seed finishes.
        """
        from . import readiness

        log.warning(
            "file watcher seed still running after %.0f s; serving exact walk-backed "
            "recall until it finishes",
            RECALL_SEED_WAIT_SECONDS,
        )
        managed = readiness.runtime_managed()
        readiness.unmanage_runtime()
        thread = threading.Thread(
            target=self._await_recall_seed,
            args=(watcher, managed),
            name="exomem-recall-seed-follower",
            daemon=True,
        )
        self.recall_seed_follower = thread
        thread.start()

    def _await_recall_seed(self, watcher: Any, managed: bool) -> None:
        from . import readiness, warmup

        seeded: bool | None = None
        try:
            while seeded is None and not self._shutdown.is_set():
                seeded = watcher.seed_outcome(timeout=RECALL_SEED_FOLLOW_POLL_SECONDS)
        except Exception:  # noqa: BLE001 - a wait that cannot answer is a failed seed
            log.warning("file watcher seed wait failed", exc_info=True)
            seeded = False
        # A shutdown stops the watcher, which ends its seed unsuccessfully; that is not a downgrade.
        if self._shutdown.is_set() or self.file_watcher is not watcher:
            return
        if not seeded:
            log.warning(
                "file watcher did not establish both recall projections; "
                "switching this process to exact walk-backed recall"
            )
            self._downgrade_recall_runtime()
            return
        if not managed:
            return
        readiness.manage_runtime()
        try:
            admitted = warmup.warm_retrieval_catalog(self.vault_root)
        except Exception:  # noqa: BLE001 - the catalogue repair still owns admission
            log.warning("retrieval catalogue verification after the seed failed", exc_info=True)
            return
        log.info("file watcher seed finished; retrieval admitted=%s", admitted)

    def _downgrade_recall_runtime(self) -> None:
        """Revoke an unavailable watcher generation and retain exact fallback."""
        from . import freshness, lexstore, readiness

        watcher = self.file_watcher
        # Invalidation cancels any replacement walk that is still in flight;
        # if it eventually returns it cannot re-publish an unmaintained map.
        # Its heal needs both scopes live; forget it before they stop being live,
        # so no lag repair waits for it.
        lexstore.forget_adopted_catalog(self.vault_root)
        freshness.invalidate(self.vault_root)
        readiness.unmanage_runtime()
        if watcher is not None:
            self._retired_file_watcher_stopped = False
        self.file_watcher = None
        stop = getattr(watcher, "stop", None)
        if callable(stop):
            try:
                self._retired_file_watcher_stopped = stop() is True
            except Exception:  # noqa: BLE001 - fallback is already authoritative
                log.warning(
                    "file watcher shutdown after recall downgrade failed",
                    exc_info=True,
                )

    def _wait_for_required_admission(self) -> None:
        """Keep reconcilers out until retrieval and mutation state are admitted."""
        from . import readiness, warmup

        if not warmup.warmup_enabled():
            return
        while not self._shutdown.is_set():
            catalog_ready = readiness.is_ready("retrieval_catalog")
            semantic_ready = readiness.is_ready("semantic_corpus")
            if catalog_ready and (semantic_ready or not readiness.is_warming()):
                # Semantic corpus has no independent post-warm repair signal.
                # Let it serialize behind retrieval while the one-shot warm is
                # active, then preserve the historical soft-failure behavior
                # instead of stranding graph/media recovery forever.
                return
            if not readiness.warm_started():
                # A custom/hosted starter elected not to open a managed warm.
                return
            missing = "retrieval_catalog" if not catalog_ready else "semantic_corpus"
            readiness.wait(missing, timeout=0.1)

    def _stop_background_workers(self) -> bool:
        """Stop owned workers and report whether timed joins left a repair producer alive."""
        from . import (
            import_filing,
            lexstore,
            link_acquisition,
            maintenance_jobs,
            record_word_index,
            row_name_index,
            source_schedule,
            working_set_runtime,
            write_intake,
        )

        # Before the save queue stops, so no scheduled refresh starts a save that the queue no longer takes; a run in
        # flight stops at its next yield and its slot runs once after the restart.
        source_schedule.stop(self.vault_root)
        # Then, so no queued save starts a replay while the workers below stop; a replay in
        # flight is claimed by this process and re-claimed after the restart.
        if self.write_intake is not None:
            write_intake.stop(self.vault_root, worker=self.write_intake)
        # Next, so no new filing call starts; a call in flight finishes and is repeated under its identity after a restart.
        import_filing.stop(self.vault_root)
        # Likewise: a fetch in flight stops at its next read and its open record resumes after the restart.
        link_acquisition.stop(self.vault_root)
        working_set_runtime.stop_builds(self.vault_root)
        record_word_index.stop(self.vault_root)
        row_name_index.stop(self.vault_root)
        # Jobs commit in chunks, so each stops at its next checkpoint and a restart can plan the rest again.
        producers_stopped = maintenance_jobs.stop_all(self.vault_root) is True
        with self._lock:
            # The retry lock prevents any later repair scheduling after stop.
            self._catalogue_stop.set()
            lexstore.wake_managed_repair_recovery()
        if self.graph_drain is not None:
            from . import graph_drain

            graph_drain.stop(worker=self.graph_drain)
        if self.original_fixity is not None:
            from . import original_fixity

            original_fixity.stop(worker=self.original_fixity)
        if self.media_replicas is not None:
            from . import media_replicas

            media_replicas.stop(worker=self.media_replicas)
        if self.review_pass is not None:
            from . import review_pass

            review_pass.stop(worker=self.review_pass)
        if self.vault_backup is not None:
            from . import vault_backup

            vault_backup.stop(worker=self.vault_backup)
        if self.save_audit is not None:
            from . import save_audit

            save_audit.stop(worker=self.save_audit)
        if self.save_check is not None:
            from . import save_check

            save_check.stop(worker=self.save_check)
        if self.media_discovery is not None:  # `_shutdown` ends it between two files
            self.media_discovery.join(timeout=MEDIA_DISCOVERY_JOIN_SECONDS)
            if self.media_discovery.is_alive():
                producers_stopped = False
                log.warning("the look for media did not stop before its deadline")
        if self.media_worker is not None:
            from . import face_scan

            face_scan.stop_backfill(self.vault_root, timeout=5)
        watcher = self.file_watcher
        if watcher is None and not self._retired_file_watcher_stopped:
            producers_stopped = False
        if self.media_worker is None and not self._media_worker_absence_proven:
            producers_stopped = False
        semantic_failure = None
        for label, worker in (
            ("semantic drain", self.semantic_drain),
            ("derived drain", self.derived_drain),
            ("media", self.media_worker),
            ("file watcher", watcher),
            ("vault projector", self.vault_projector),
        ):
            stop = getattr(worker, "stop", None)
            if not callable(stop):
                producers_stopped = producers_stopped and worker is None
                continue
            try:
                if worker is self.vault_projector:
                    from . import embedded_lease
                    from .vault_store import projector

                    # A chat client can terminate the server shortly after EOF. Leave time for the lease
                    # flush. Any projection beyond this pass is durable and resumes on the next start.
                    drain = projector.DRAIN_ON_STOP_SECONDS
                    if not self.serves_upload_sessions and embedded_lease.shares_lease():
                        drain = min(drain, projector.POLL_SECONDS)
                    stop(drain=drain)
                else:
                    result = stop()
                    if label in {"media", "file watcher"} and result is not True:
                        producers_stopped = False
            except Exception as error:  # noqa: BLE001 - shutdown still has to join activation
                producers_stopped = False
                if label == "semantic drain":
                    semantic_failure = error
                log.warning("%s runtime shutdown failed", label, exc_info=True)
        lexstore.preserve_pending_managed_repair(self.vault_root)
        from . import dreamer

        # Hosting covers a worker the setting started after this activation.
        if self.dreamer is not None or dreamer.hosting():
            try:
                _stop_dreamer()
            except Exception:  # noqa: BLE001 - shutdown still has to join activation
                producers_stopped = False
                log.warning("dreamer runtime shutdown failed", exc_info=True)
        self._vocabulary_stop.set()
        self._join_vocabulary_recovery()
        if self.receipt_warmup is not None:  # ends at its next checkpoint, and can hold the receipt lock until then
            self.receipt_warmup.join(timeout=VOCABULARY_WATCHER_JOIN_SECONDS)
        if self.graph_drain is not None and self.graph_drain.is_alive():
            raise RuntimeError("graph drain is still running during shutdown")
        if self.write_intake is not None and self.write_intake.alive:
            # A replay still running may commit, so the lease stays with this process.
            raise RuntimeError("write intake is still running during shutdown")
        if self.import_filer is not None and self.import_filer.alive:
            # A filing call still running may commit, so the lease stays with this process.
            raise RuntimeError("import filer is still running during shutdown")
        if semantic_failure is not None:
            raise RuntimeError("semantic drain is still running during shutdown") from semantic_failure
        return producers_stopped and all(
            worker is None or (isinstance(worker, threading.Thread) and not worker.is_alive())
            for worker in (self.original_fixity, self.media_replicas, self.review_pass,
                           self.vault_backup, self.save_audit, self.save_check, self.vocabulary_recovery, self.dreamer,
                           self.receipt_warmup)
        )

    def _join_vocabulary_recovery(self) -> None:
        """Join the recovery watcher, bounded; it exits within one poll."""
        thread = self.vocabulary_recovery
        if not isinstance(thread, threading.Thread) or thread is threading.current_thread():
            return
        thread.join(timeout=VOCABULARY_WATCHER_JOIN_SECONDS)
        if thread.is_alive():
            log.warning("vocabulary recovery watcher did not stop before its deadline")

    def _start_component(self, label: str, starter: Callable[[Path], Any]) -> None:
        try:
            starter(self.vault_root)
        except Exception:  # noqa: BLE001 - workers cannot deny transport liveness
            log.warning(
                "%s runtime startup failed; transport continuing",
                label,
                exc_info=True,
            )

    def _start_media_worker(self, vault_root: Path) -> None:
        self._media_worker_absence_proven = bool(os.environ.get(media_engines.RUNTIME_DISABLE_ENV))
        self.media_worker = _start_media_worker(
            vault_root, stop=self._shutdown, discover_apart=self._start_media_discovery
        )
        if self.media_worker is not None:
            from . import face_scan

            try:
                # Resumes a face backfill that a stop interrupted; nothing runs while faces are off.
                face_scan.start_backfill(vault_root)
            except Exception:  # noqa: BLE001 - faces must never deny the core service
                log.warning("face backfill startup failed", exc_info=True)

    def _start_media_discovery(self, discover: Callable[[], None]) -> None:
        thread = threading.Thread(target=discover, name="media-discovery", daemon=True)
        thread.start()  # first: a stop cannot join a thread that never started
        self.media_discovery = thread

    def _start_compute_runtime(self, vault_root: Path) -> None:
        _start_compute_runtime(vault_root, owner=self)

    def _start_matrix_warmup(self, vault_root: Path) -> None:
        from . import managed_stop, readiness

        readiness.set_matrix_warm("running")
        try:
            self.matrix_warmup = managed_stop.start_work_thread(
                lambda: _warm_embedding_matrix(vault_root), name="exomem-matrix-warm",
            )
        except (OSError, ValueError):
            log.warning("could not verify the matrix warm reservation", exc_info=True)
            readiness.set_matrix_warm("failed")
            return
        if self.matrix_warmup is None:
            readiness.set_matrix_warm("deferred")

    def _join_native_workers(self) -> None:
        """Finish owned native work after activation can no longer assign workers."""
        from . import working_set_runtime

        for thread in (
            self.retrieval_warmup, self.recall_seed_follower, self.matrix_warmup, self.recall_reembed,
            self.upload_session_sweeper, self.claim_sweeper, self.projector_refresh, self.latency_judge,
            self.media_discovery,
        ):
            if isinstance(thread, threading.Thread) and thread is not threading.current_thread():
                thread.join()
        working_set_runtime.join_builds(self.vault_root)
        join = getattr(self.semantic_drain, "join", None)
        if callable(join):
            join()

    def _start_graph_drain(self, vault_root: Path) -> None:
        self.graph_drain = _start_graph_drain(vault_root)

    def _start_original_fixity(self, vault_root: Path) -> None:
        """Its own thread, not the media worker's: `EVERMATTER_DISABLE_MEDIA_EXTRACTION`
        removes that worker, and originals still need verifying. `_start_component`
        logs a failed start and the transport carries on."""
        from . import original_fixity

        self.original_fixity = original_fixity.start(vault_root)

    def _start_vault_backup(self, vault_root: Path) -> None:
        """Keep the owner's backup current when a backup config names this vault, in the serving HTTP runtime only."""
        if not self.serves_upload_sessions:
            return
        from . import vault_backup

        self.vault_backup = vault_backup.start(vault_root)

    def _start_save_audit(self, vault_root: Path) -> None:
        """Check the save core's saves, each one right after its commit and all of them once a day, when the owner asks for
        it, in the serving HTTP runtime only."""
        if not self.serves_upload_sessions:
            return
        from . import save_audit, save_check

        self.save_audit = save_audit.start(vault_root)
        self.save_check = save_check.start(vault_root)

    def _start_media_replicas(self, vault_root: Path) -> None:
        """Its own thread: copying to a replica store is long bulk work that fixity and extraction must not wait on."""
        from . import media_replicas

        self.media_replicas = media_replicas.start(vault_root)

    def _start_review_pass(self, vault_root: Path) -> None:
        """Keep the owner's review passes current, in the serving HTTP runtime only.

        A stdio server serves one client for a short session, so its listings compute in the
        request. `serves_upload_sessions` is the flag that marks the HTTP runtime.
        """
        if not self.serves_upload_sessions:
            return
        from . import review_pass

        self.review_pass = review_pass.start(vault_root)

    def _start_receipt_warmup(self, vault_root: Path) -> None:
        """Verify the receipt history ahead of the first delete or recovery, in the serving HTTP runtime only."""
        if not self.serves_upload_sessions:
            return
        from .governance import receipts

        thread = threading.Thread(
            target=receipts.warm_kept_files, args=(vault_root, self._shutdown),
            name="exomem-receipt-warmup", daemon=True,
        )
        thread.start()
        self.receipt_warmup = thread

    def _resume_upload_sessions(self, vault_root: Path) -> None:
        """Resume interrupted uploads and own their expiry while serving HTTP."""
        if not self.serves_upload_sessions:
            return
        from .server_transfer import resume_upload_sessions
        from .upload_sessions import run_expiry_sweep

        sweeper = threading.Thread(
            target=run_expiry_sweep, args=(vault_root, self._shutdown),
            name="upload-session-expiry", daemon=True,
        )
        sweeper.start()
        self.upload_session_sweeper = sweeper
        resume_upload_sessions(vault_root)

    def _start_write_intake(self, vault_root: Path) -> None:
        """Apply queued saves, in the serving HTTP runtime only.

        Acceptance needs this drainer, so a stdio server or the CLI keeps the busy refusal: a
        process that may exit with the client must not take custody of a save.
        """
        if not self.serves_upload_sessions:
            return
        from . import write_intake

        self.write_intake = write_intake.start(vault_root)

    def _start_latency_judge(self, vault_root: Path) -> None:
        """Judge the sub-second commands from the call ledger, in the serving HTTP runtime only."""
        if not self.serves_upload_sessions:
            return
        from . import latency_watch

        judge = threading.Thread(
            target=latency_watch.run_judge, args=(self._shutdown,), name="latency-judge", daemon=True
        )
        judge.start()
        self.latency_judge = judge

    def _start_read_engine_tries(self, vault_root: Path) -> None:
        """Fetch the read engine that the service manager waits for, in the serving HTTP runtime only."""
        from . import read_engine_client

        if not self.serves_upload_sessions or not read_engine_client.awaited():
            return
        from . import read_engine_install

        threading.Thread(
            target=read_engine_install.try_later, args=(self._shutdown,), name="read-engine-tries", daemon=True
        ).start()

    def _start_projector_refresh(self, vault_root: Path) -> None:
        """Refresh an obsolete projector now, or as soon as the writer that holds the vault has finished.

        The takeover of a store can hold the vault longer than one try waits. An obsolete projector refuses every
        content save of its owner, so the refresh never waits for the next start.
        """
        try:
            refresh_obsolete_projector(vault_root)
            return
        except Exception as error:  # noqa: BLE001 - only a held vault is tried again
            if getattr(error, "code", None) != "MUTATION_BUSY":
                raise
        log.info("projector refresh waits for the writer that holds the vault")

        def retry() -> None:
            while not self._shutdown.wait(PROJECTOR_REFRESH_RETRY_SECONDS):
                try:
                    log.info("projector refresh after a held vault: %s", refresh_obsolete_projector(vault_root))
                    return
                except Exception as error:  # noqa: BLE001 - a worker cannot deny transport liveness
                    if getattr(error, "code", None) != "MUTATION_BUSY":
                        log.warning("projector refresh failed; the next start tries it again", exc_info=True)
                        return

        self.projector_refresh = threading.Thread(target=retry, name="projector-refresh", daemon=True)
        self.projector_refresh.start()

    def _start_claim_sweep(self, vault_root: Path) -> None:
        """Keep the input of a keyed save whose process died mid-call.

        The serving HTTP runtime sweeps at start and on its timer; a stdio writer sweeps once at
        start. Two sweepers on one vault are safe: the row write finds the claim's row, and the
        claim's transition re-reads the claim under the store's write lock.
        """
        from . import write_intake_sweep

        if self.serves_upload_sessions:
            target, args = write_intake_sweep.run, (vault_root, self._shutdown)
        else:
            target, args = write_intake_sweep.sweep, (vault_root,)
        sweeper = threading.Thread(target=target, args=args, name="dead-claim-sweep", daemon=True)
        sweeper.start()
        self.claim_sweeper = sweeper

    def _start_import_filer(self, vault_root: Path) -> None:
        """Finish the import stages that the cell was asked to file, in the serving HTTP runtime only.

        A local agent session drives `file` itself, and two serving processes never share one vault.
        """
        if not self.serves_upload_sessions:
            return
        from . import import_filing

        self.import_filer = import_filing.start(vault_root)

    def _start_link_acquirer(self, vault_root: Path) -> None:
        """Run again the link fetches that a restart left open, in the serving HTTP runtime only (as the import filer)."""
        if not self.serves_upload_sessions:
            return
        from . import link_acquisition

        link_acquisition.start(vault_root)

    def _start_source_schedule(self, vault_root: Path) -> None:
        """Run the connected sources' scheduled refreshes, in the serving HTTP runtime only (as the import filer)."""
        if not self.serves_upload_sessions:
            return
        from . import source_schedule

        source_schedule.start(vault_root)

    def _start_row_names(self, vault_root: Path) -> None:
        from . import row_name_index, row_names

        if row_names.enabled():
            row_name_index.start(vault_root)

    def _start_record_word_index(self, vault_root: Path) -> None:
        """Bring the word index over Records rows to the store. The pass runs only while this process holds the lease."""
        from . import record_word_index, record_word_recall

        if record_word_recall.enabled():
            record_word_index.start(vault_root)

    def _recover_maintenance_jobs(self, vault_root: Path) -> None:
        """Record the jobs that a previous process left running as interrupted."""
        from . import maintenance_jobs

        maintenance_jobs.sweep_dead(vault_root)
        from . import brief_watermarks, served_context

        served_context.sweep(vault_root)
        brief_watermarks.sweep(vault_root)

    def _start_derived_drain(self, vault_root: Path) -> None:
        self.derived_drain = _start_derived_drain(vault_root)

    def _start_semantic_drain(self, vault_root: Path) -> None:
        from . import semantic_drain

        self.semantic_drain = semantic_drain.start(vault_root)

    def _start_catalogue_recovery(self, vault_root: Path) -> None:
        """Own pending catalogue retries before admission and throughout serving."""
        with self._lock:
            if (
                self.catalogue_recovery is not None
                or self._shutdown.is_set()
                or self._catalogue_stop.is_set()
            ):
                return
            thread = threading.Thread(
                target=self._recover_catalogue,
                args=(vault_root.resolve(),),
                name="exomem-catalogue-recovery",
                daemon=True,
            )
            thread.start()
            self.catalogue_recovery = thread

    def _recover_catalogue(self, vault_key: Path) -> None:
        from . import find_corpus, lexstore, readiness, warmup

        backoff = CATALOGUE_RECOVERY_FIRST_BACKOFF_SECONDS
        restored_stop_repair = False
        while lexstore.wait_for_repair_request(self._catalogue_stop, backoff):
            with self._lock:
                if self._shutdown.is_set() or self._catalogue_stop.is_set():
                    return
                try:
                    matrix_deferred = readiness.matrix_warm_state() == "deferred"
                    if matrix_deferred:
                        self._start_matrix_warmup(vault_key)
                    if find_corpus.store_serves(vault_key):
                        pending = (
                            readiness.warm_started()
                            and not readiness.is_ready("retrieval_catalog")
                            and not warmup.prove_store_retrieval(vault_key)
                        )
                    else:
                        if not restored_stop_repair:
                            restored_stop_repair = lexstore.restore_managed_stop_repair(vault_key)
                        pending = lexstore.retry_pending_repair(vault_key)
                    pending = pending or matrix_deferred
                except Exception:  # noqa: BLE001 - retry ownership must survive transient failure
                    log.warning("catalogue recovery retry failed", exc_info=True)
                    pending = True
            backoff = (
                min(backoff * 2, CATALOGUE_RECOVERY_MAX_BACKOFF_SECONDS)
                if pending
                else CATALOGUE_RECOVERY_FIRST_BACKOFF_SECONDS
            )

    def _start_vocabulary_recovery(self, vault_root: Path) -> None:
        """Drain queued recovery in the background, not on a client review call."""
        thread = threading.Thread(
            target=watch_vocabulary_recovery,
            args=(vault_root, self._vocabulary_stop),
            name="exomem-vocabulary-recovery",
            daemon=True,
        )
        thread.start()
        self.vocabulary_recovery = thread

    def _commit_recall_reembed(self) -> None:
        """The re-embed job starts last of the workers; until it plans, recall
        on a vault no build has covered is marked warming."""
        from . import recall_migration

        recall_migration.will_start(self.vault_root)

    def _start_recall_reembed(self, vault_root: Path) -> None:
        """Bring the recall sidecar into the recall encoder's space, off-request.

        Stops between batches when the process shuts down; a restart resumes.
        """
        from . import recall_migration

        self.recall_reembed = recall_migration.start(vault_root, self._shutdown)

    def arm_promotion_observation(self, *, deadline: float) -> Any | None:
        """Arm this activation's own observer before standby proof replay."""
        with self._lock:
            if self._shutdown.is_set() or not self._deferred or self._started:
                return None
            if self.file_watcher is None:
                self.file_watcher = _create_file_watcher(self.vault_root)
            watcher = self.file_watcher
        if watcher is None or not watcher.arm_promotion_observation(deadline=deadline):
            return None
        return watcher

    def _start_file_watcher(self, vault_root: Path) -> None:
        watcher = self.file_watcher
        if watcher is None:
            self._retired_file_watcher_stopped = bool(os.environ.get("EVERMATTER_DISABLE_FILE_WATCHER"))
            self.file_watcher = _start_file_watcher(vault_root)
        elif not watcher.start():
            self._retired_file_watcher_stopped = watcher.stop() is True
            self.file_watcher = None

    def _start_vault_projector(self, vault_root: Path) -> None:
        self.vault_projector = _start_vault_projector(vault_root)

    def _start_file_census(self, _vault_root: Path) -> None:
        start = getattr(self.file_watcher, "start_census_publisher", None)
        if start is not None:
            start()

    def _start_projector_for_the_stop_drain(self) -> None:
        """Start the vault projector at the stop when activation has not, if it has work.

        HTTP accepts a write before activation starts the projector, so a stop then had no
        projector to drain and left that write's projections queued. The next stop of the workers
        drains this one, bounded, before the lease hand-back. Activation has ended by now, so no
        second projector can start beside it. A standby owns no writes; a file-mode vault and a
        store-mode vault with an empty queue start nothing.
        """
        if self.vault_projector is not None or self._deferred:
            return
        from .vault_store import mode

        try:
            queued = mode.projections_queued(self.vault_root)
        except Exception:  # noqa: BLE001 - an unreadable store leaves its queue to the next start
            log.warning("the stop could not read the vault projection queue", exc_info=True)
            return
        if queued:
            self._start_component("vault projector", self._start_vault_projector)

    def _start_dreamer(self, vault_root: Path) -> None:
        self.dreamer = _start_dreamer(vault_root)

    def _finish_file_watcher_startup(self, vault_root: Path) -> None:
        watcher = self.file_watcher
        finish = getattr(watcher, "finish_startup_recovery", None)
        if callable(finish):
            finish()
            return

        from . import epistemic_graph

        if not epistemic_graph.graph_enabled() or not epistemic_graph.startup_source_proof_pending(vault_root):
            return
        graph = epistemic_graph.EpistemicGraphIndex(vault_root)
        try:
            with foreground_priority.bulk(stop=self._shutdown):
                while True:
                    foreground_priority.check_cancelled()
                    admission = graph.validate_startup_snapshot()
                    if admission is not None:
                        graph.recover_startup_graph(admission)
                        return
                    foreground_priority.wait_for_retry(0.25)
        except foreground_priority.BulkCancelled:
            # The shutdown's stop, as the watcher's own recovery handles it.
            log.info("startup graph recovery cancelled")

    async def _finish_shutdown(self, *, server: Any = None) -> None:
        """Finish the tracked shutdown before process teardown."""
        with self._lock:
            self._shutdown.set()
            timer = self._timer
            self._timer = None
            thread = self._thread
        if timer is not None:
            timer.cancel()
        from . import writer_lease

        try:
            await anyio.to_thread.run_sync(writer_lease.end_store_copies)
        except Exception:  # noqa: BLE001 - the copy then runs on until the lease goes back; shutdown goes on
            log.warning("the store's background copy was not told to end", exc_info=True)
        shutdown_error = None
        try:
            await anyio.to_thread.run_sync(self._stop_background_workers)
        except RuntimeError as error:
            shutdown_error = error
        if thread is not None and thread is not threading.current_thread():
            await anyio.to_thread.run_sync(thread.join)
        await anyio.to_thread.run_sync(self._start_projector_for_the_stop_drain)
        # A starter may have assigned its worker after the first stop.
        try:
            await anyio.to_thread.run_sync(self._stop_background_workers)
        except RuntimeError as error:
            shutdown_error = error
        # The supervisor owns the outer deadline; Python cannot tear down
        # while a daemon still owns a native forward or its model handle.
        await anyio.to_thread.run_sync(self._join_native_workers)
        # Recheck the stopped owners after the final join: a timed stop
        # that subsequently finished is no longer a shutdown failure.
        producers_stopped = False
        try:
            producers_stopped = await anyio.to_thread.run_sync(self._stop_background_workers)
        except RuntimeError as error:
            shutdown_error = error
        else:
            shutdown_error = None
        # Activation may have started the watcher after the stop above;
        # it saw the stop event already set, so this join is short.
        self._vocabulary_stop.set()
        await anyio.to_thread.run_sync(self._join_vocabulary_recovery)
        from . import graph_sync

        if not self._deferred:
            self.graph_cleanup_attempted = True
            drained = await anyio.to_thread.run_sync(
                lambda: graph_sync.drain_active_rebuilds(timeout=5.0)
            )
            if not drained:
                shutdown_error = RuntimeError("graph rebuilds are still running during shutdown")
        from . import managed_stop, service_standby

        if not self._deferred and shutdown_error is None:
            # Only after every worker that writes has stopped, so the final flush cannot move the head.
            # A writer still running keeps the lease until this process exits; it then expires on its TTL.
            try:
                await anyio.to_thread.run_sync(writer_lease.stop_server_lifecycle)
            except Exception:  # noqa: BLE001 - an unreleased lease expires on its TTL; the rest of shutdown goes on
                producers_stopped = False
                log.warning("writer lease handback at stop failed", exc_info=True)
        # A discarded standby must not leave the catalogue it built
        # behind; a no-op for any worker that is not an unpromoted one.
        # Off the loop: it may wait, bounded, for a build to stop, and
        # shielded so a cancelled shutdown still finishes the removal.
        await anyio.to_thread.run_sync(service_standby.discard)
        if shutdown_error is not None:
            raise shutdown_error
        if not self._deferred and producers_stopped and managed_stop.worker_directory() is not None:
            from . import file_watcher, find, foreground_activity, lexstore, upload_sessions

            recovery = self.catalogue_recovery
            if recovery is not None:
                await anyio.to_thread.run_sync(lambda: recovery.join(timeout=CATALOGUE_RECOVERY_FIRST_BACKOFF_SECONDS))
                if recovery.is_alive():
                    return
            if (
                getattr(server, "_closing_app_lifespan", None) is False
                and not foreground_priority.in_flight()
                and not foreground_activity.foreground_active(self.vault_root)
                and upload_sessions.publications_idle()
                and file_watcher.self_write_publications_idle()
                and find.await_recall_resolver_warm(timeout=0)
            ):
                await anyio.to_thread.run_sync(lexstore.settle_pending_managed_repair, self.vault_root)

    @contextmanager
    def _finish_chat(self):
        """Let an already closing local stdio server finish handing back its lease on SIGTERM.

        The client closes stdin, sends SIGTERM after its grace period and can still kill a stuck process.
        Leave the signal alone during service, on HTTP and wherever the host installed its own handler.
        """
        from . import embedded_lease

        if (self.serves_upload_sessions or not embedded_lease.shares_lease()
                or threading.current_thread() is not threading.main_thread()
                or signal.getsignal(signal.SIGTERM) != signal.SIG_DFL):
            yield
            return
        previous = signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            yield
        finally:
            signal.signal(signal.SIGTERM, previous)

    def lifespan(self):
        """Arm a fallback for clients that never call the liveness endpoint."""
        from fastmcp.server.lifespan import lifespan

        @lifespan
        async def _lifespan(_server):
            timer = threading.Timer(self.fallback_seconds, self.start)
            timer.daemon = True
            with self._lock:
                if not self._started and not self._deferred:
                    # HTTP can serve before the liveness endpoint starts workers.
                    self._fence_cold_graph_origin()
                    self._timer = timer
                    timer.start()
            try:
                yield {}
            finally:
                with self._finish_chat(), anyio.CancelScope(shield=True):
                    # Retain cleanup through repeated parent cancellation until owned workers finish.
                    cleanup = asyncio.create_task(self._finish_shutdown(server=_server))
                    cancellation = None
                    while True:
                        try:
                            await asyncio.shield(cleanup)
                            break
                        except asyncio.CancelledError as error:
                            if cancellation is None:
                                cancellation = error
                            if cleanup.done():
                                cleanup.result()
                                break
                    if cancellation is not None:
                        raise cancellation

        return _lifespan


#: How long the activation sequence waits for the graph projection to become
#: current before giving up on this pass, and how many bounded recovery passes
#: it will run (`seamless-managed-worker-handoff` D12).
VOCABULARY_DRAIN_WAIT_SECONDS = 120.0
VOCABULARY_DRAIN_PASSES = 256
#: How long a publication-triggered drain waits for the projection to report
#: current once the published snapshot is readable.
VOCABULARY_REDRAIN_READY_SECONDS = 10.0
#: The signal fires after the commit or swap, but a snapshot can still be slow
#: to prove readable. Each readiness probe can walk the vault, so one
#: publication probes at most `VOCABULARY_REDRAIN_MAX_POLLS` times, backing off
#: from one second, doubling to a one-minute cap: about two minutes, eight
#: probes. After that only the next publication wakes the watcher.
VOCABULARY_REDRAIN_MAX_POLLS = 8
VOCABULARY_REDRAIN_FIRST_BACKOFF_SECONDS = 1.0
VOCABULARY_REDRAIN_MAX_BACKOFF_SECONDS = 60.0
#: How long shutdown waits for the watcher. It polls its stop event every
#: quarter second, so this bounds only a recovery pass already in flight.
VOCABULARY_WATCHER_JOIN_SECONDS = 5.0
#: The look for media ends between two files, and one file can be long to hash.
MEDIA_DISCOVERY_JOIN_SECONDS = 10.0


def drain_vocabulary_recovery(
    vault_root: Path,
    shutdown: threading.Event,
    *,
    wait_seconds: float = VOCABULARY_DRAIN_WAIT_SECONDS,
    max_passes: int = VOCABULARY_DRAIN_PASSES,
) -> int:
    """Drain queued vocabulary recovery once the graph projection is current.

    Rows queue while the projection warms, and until now only an explicit client
    review call emptied them — on the personal service thirty accumulated across
    one upgrade. Each pass is the existing bounded four-job window; the loop
    stops as soon as a pass processes nothing, when the projection never becomes
    current, or when the runtime shuts down. Returns the number of jobs drained.
    """
    from . import foreground_priority, vocabulary_delivery
    from .governance.principal import library_scope
    from .vault_store import graph_state

    deadline = time.monotonic() + wait_seconds
    while not shutdown.is_set():
        try:
            current = graph_state.is_current(vault_root)
        except Exception:  # noqa: BLE001 - a background drain never breaks activation
            current = False
        if current:
            break
        if time.monotonic() >= deadline:
            log.info("vocabulary recovery drain skipped; graph projection is not current")
            return 0
        shutdown.wait(0.25)
    drained = 0
    # Bulk work: each job waits for a request in flight. Shutdown ends the loop between jobs, as before.
    with foreground_priority.bulk():
        for _ in range(max_passes):
            if shutdown.is_set():
                break
            try:
                with library_scope():
                    result = vocabulary_delivery.recover(vault_root)
            except Exception:  # noqa: BLE001 - recovery retries on the next activation
                log.warning("vocabulary recovery pass failed", exc_info=True)
                break
            processed = result.get("processed")
            processed = processed if isinstance(processed, int) and processed > 0 else 0
            drained += processed
            if not processed:
                break
    if drained:
        log.info("drained %d queued vocabulary recovery job(s)", drained)
    return drained


#: The internal warm turn. Plain words the lexical, semantic and recent
#: stages all see; it names nothing, so no anchor resolves and no heat is kept.
_REQUEST_PATH_WARM_TURN = "what changed recently and what is still open"


def _warm_request_path(vault_root: Path) -> None:
    """Run one activation for its caches only: no log, no session, no heat.

    Calls the activation body directly, so the activation log, the upkeep
    carrier and the continuity carry-through never see it; with no session,
    anchor or caller it records no heat and no episode nudge. Never raises.
    """
    from . import warmup

    if not warmup.warmup_enabled():
        return
    started = time.perf_counter()
    try:
        from . import commands, state_paths, working_set
        from .vault_store import read as store_read

        # The two scopes that the activation door holds around this body. Without them, each
        # page that a rebuilt index reads resolves the state directory and opens its own reader.
        with (
            state_paths.resolution_scope(),
            store_read.request_snapshot(Path(vault_root), holder="warmup"),
        ):
            commands._op_activate_context_body(  # noqa: SLF001 - deliberately log-free
                vault_root,
                _REQUEST_PATH_WARM_TURN,
                working_set.DEFAULT_BUDGET_CHARS,
                purpose=None,
                continuity=None,
                anchor=None,
                include_timings=False,
                client=None,
                session=None,
                workspace=None,
            )
    except Exception:  # noqa: BLE001 - a warm is never load-bearing
        log.info("request-path warm skipped", exc_info=True)
        return
    log.info("request-path warm done in %.0f ms", (time.perf_counter() - started) * 1000.0)


def _warm_embedding_matrix(vault_root: Path) -> None:
    """Warm a retained corpus matrix without scanning the disk-only profile.

    Readiness gives unattended installs the outcome. A stop can defer the start of this work.
    """
    from . import readiness, warmup

    if not warmup.warmup_enabled() or os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        readiness.set_matrix_warm("skipped")
        return
    started = time.perf_counter()
    try:
        from . import cloud_cell

        # Passage preparation applies only after published metadata identifies passages:
        # the lexical terms always, and the resident matrix when its budget allows one.
        if cloud_cell.resource_policy() == "service-v1":
            from . import embeddings, passage_evidence, semantic_contract

            publication = semantic_contract.borrow_published_corpus(vault_root)
            if publication is None or not passage_evidence.declared_sources(vault_root, publication):
                readiness.set_matrix_warm("skipped")
                return
            from . import managed_stop

            index = embeddings.get_embedding_index(vault_root)
            # Either load starts nothing while a stop holds the reservation, as when it has nothing to load. A claim
            # held while they start keeps a stop out, so a start that returns nothing had nothing to load.
            permit = managed_stop.claim_work()
            if permit is None:
                readiness.set_matrix_warm("deferred")
                return
            try:
                loads = (index.prepare_passage_terms(), index.prepare_passage_matrix())
            finally:
                permit.close()
            for loading in loads:
                if loading is not None:
                    loading.join()
            held = index.passage_terms_held() or index.matrix_load_held()
        else:
            from . import embeddings

            # The load a cold recall starts: it reads off the index lock, so a
            # recall meanwhile reports the dense lane warming and never waits.
            index = embeddings.get_embedding_index(vault_root)
            loading = index.start_corpus_matrix_load()
            if loading is None:
                readiness.set_matrix_warm("deferred")
                return
            loading.join()
            held = index.matrix_load_held()  # this warm starts no terms backfill, so an older hold of one says nothing
        # The load logs its own failure and records it on the index; joining it proves it ended, not that it worked.
        failed = index.matrix_load_failed()
    except Exception:  # noqa: BLE001 - a warm is never load-bearing
        log.info("embedding matrix warm failed", exc_info=True)
        readiness.set_matrix_warm("failed")
        return
    if held:
        # The recovery owner starts the warm again when the stop is withdrawn.
        log.info("embedding matrix warm deferred: a managed stop waits")
        readiness.set_matrix_warm("deferred")
        return
    if failed:
        log.warning("embedding matrix warm failed")
        readiness.set_matrix_warm("failed")
        return
    log.info("embedding matrix warm finished in %.0f ms", (time.perf_counter() - started) * 1000.0)
    readiness.set_matrix_warm("finished")


def redrain_backoffs(
    *,
    first_backoff: float = VOCABULARY_REDRAIN_FIRST_BACKOFF_SECONDS,
    max_backoff: float = VOCABULARY_REDRAIN_MAX_BACKOFF_SECONDS,
    max_polls: int = VOCABULARY_REDRAIN_MAX_POLLS,
) -> tuple[float, ...]:
    """The waits between one publication's readiness probes."""
    delays: list[float] = []
    delay = first_backoff
    for _ in range(max(0, max_polls - 1)):
        delays.append(min(delay, max_backoff))
        delay *= 2
    return tuple(delays)


def redrain_after_publish(
    vault_root: Path,
    shutdown: threading.Event,
    *,
    ready_seconds: float = VOCABULARY_REDRAIN_READY_SECONDS,
    wake: threading.Event | None = None,
    first_backoff: float = VOCABULARY_REDRAIN_FIRST_BACKOFF_SECONDS,
    max_backoff: float = VOCABULARY_REDRAIN_MAX_BACKOFF_SECONDS,
    max_polls: int = VOCABULARY_REDRAIN_MAX_POLLS,
) -> int | None:
    """Drain once after a graph publication, when there is work and it can land.

    Returns None when nothing is queued. Otherwise probes, with backoff and a
    bounded count, for the read snapshot the publication made, then runs the
    same bounded drain activation runs. A later publication (`wake`) ends the
    current backoff and restarts the schedule, since it is a new snapshot to
    wait for. Claims are compare-and-set, so this never repeats a job the
    activation drain or an explicit review already completed.
    """
    from . import epistemic_graph

    if not vocabulary_recovery.page(vault_root, limit=1):
        return None
    graph = epistemic_graph.EpistemicGraphIndex(vault_root)
    schedule = redrain_backoffs(
        first_backoff=first_backoff, max_backoff=max_backoff, max_polls=max_polls
    )
    step = 0
    while not shutdown.is_set():
        try:
            readable = graph.available()
        except Exception:  # noqa: BLE001 - a background drain never breaks the runtime
            readable = False
        if readable:
            return drain_vocabulary_recovery(vault_root, shutdown, wait_seconds=ready_seconds)
        if step >= len(schedule):
            return 0
        if _wait_for_backoff(schedule[step], shutdown, wake):
            step = 0
        else:
            step += 1
    return 0


def _wait_for_backoff(
    seconds: float, shutdown: threading.Event, wake: threading.Event | None
) -> bool:
    """Wait out one backoff; True when a new publication ended it early."""
    deadline = time.monotonic() + seconds
    while not shutdown.is_set():
        if wake is not None and wake.is_set():
            wake.clear()
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        shutdown.wait(min(0.25, remaining))
    return False


def watch_vocabulary_recovery(vault_root: Path, shutdown: threading.Event) -> None:
    """Drain at activation, then again after every graph publication.

    Graph churn withdraws the read snapshot a write's guidance needs, which
    strands its recovery job until something drains the queue. Publications
    only set an event, so many coalesce into one drain and none waits for it.
    """
    published = vocabulary_recovery.publication_signal(vault_root)
    try:
        drain_vocabulary_recovery(vault_root, shutdown)
        while not shutdown.is_set():
            if not published.wait(timeout=0.5):
                continue
            published.clear()
            try:
                redrain_after_publish(vault_root, shutdown, wake=published)
            except Exception:  # noqa: BLE001 - the next publication retries
                log.warning("vocabulary recovery redrain failed", exc_info=True)
    finally:
        vocabulary_recovery.release_publication_signal(vault_root, published)


def refresh_obsolete_projector(vault_root: Path) -> str:
    """Refresh an obsolete projector namespace as the owner, under the writer lease."""
    from .governance import projector_refresh
    from .writer_lease import get_manager

    with get_manager().mutation_guard(
        vault_root, operation="projector_refresh", holder_kind="background"
    ):
        return projector_refresh.converge(vault_root)


def _start_metrics_persistence() -> None:
    """Restore the metrics registry from its prior snapshot and start the
    background snapshotter against the writer-lease state directory.

    Best-effort: metrics persistence is not part of server readiness, so any
    failure here (an unreadable snapshot, a lease-config error) is logged and
    swallowed rather than blocking startup.
    """
    from . import service_standby

    if service_standby.in_standby():
        # A standby publishes nothing, not even its own metrics snapshots, while
        # the worker that owns the state directory is still serving.
        return
    try:
        from .writer_lease import get_manager

        state_dir = get_manager().config.state_dir
        metrics.load_snapshot_once(state_dir)
        metrics.start_snapshotter(state_dir, metrics.snapshot_interval_seconds_from_env())
    except Exception as exc:  # noqa: BLE001 - metrics startup must never break the server
        log.warning("metrics persistence unavailable at startup: %s", exc)


def _start_retrieval_runtime(
    vault_root: Path, *, stop: threading.Event | None = None,
) -> threading.Thread | None:
    """Start core catalog/cache warm-up independently of optional models."""
    from . import warmup

    if warmup.warmup_enabled():
        if os.environ.get("EVERMATTER_EAGER_BOOT"):
            from . import foreground_priority, readiness, runtime_resources

            readiness.begin_warm()
            try:
                with (
                    foreground_priority.cancellable(stop),
                    runtime_resources.model_work("bulk", cancel_event=stop),
                ):
                    warmup.warm_all(vault_root)
            except foreground_priority.BulkCancelled:
                pass
            finally:
                readiness.finish_warm()
        else:
            return warmup.start_background(vault_root, stop)
    return None


def _start_compute_runtime(
    vault_root: Path, *, owner: LocalRuntimeActivation | None = None,
) -> None:
    """Start retrieval warm-up, model unloading, and live compute-mode watching."""
    from . import mode

    log.info("compute policy: %s", mode.resolved())
    warm_thread = _start_retrieval_runtime(
        vault_root, stop=owner._shutdown if owner is not None else None,
    )
    # Ownership lands before optional compute setup can fail or another warm can start.
    if owner is not None:
        owner.retrieval_warmup = warm_thread

    if mode.release_when_idle():
        from . import model_reaper

        model_reaper.start()

    mode.start_config_watch()

    from . import auto_quiet

    auto_quiet.start_if_enabled()


def _start_media_worker(
    vault_root: Path, *, stop: threading.Event | None = None,
    discover_apart: Callable[[Callable[[], None]], None] | None = None,
) -> Any | None:
    """Start the optional off-request media extraction worker, then look for the media that still owe work.

    ``stop`` is the runtime's shutdown. It ends the look for media between two files, or two batches of pages,
    and nothing else: the worker, once started, is returned on every path.
    ``discover_apart`` takes that look, which grows with the vault, for the caller to run on another thread.
    """
    from . import media_store

    try:
        # A stop leaves each hydration's reservation row and temporary file (D12, choice 3).
        media_store.clear_dead_reservations(vault_root)
    except Exception:  # noqa: BLE001 - media must never deny the core service
        log.warning("media reservations not cleared at start; the next reservation clears them", exc_info=True)
    try:
        # A zero from an earlier turn-off must not outlive the turn-on (D12).
        media_store.clear_served_drain(vault_root)
    except Exception:  # noqa: BLE001 - media must never deny the core service
        log.warning("media drain record not cleared at start; the next drain tick clears it", exc_info=True)
    worker = _create_media_worker(vault_root)
    unavailable_reason: str | None = None
    unavailable_action: str | None = None
    if worker is None:
        if os.environ.get(media_engines.RUNTIME_DISABLE_ENV):
            unavailable_reason, unavailable_action = media_jobs.runtime_block(
                media_jobs.EXTRACTION_DISABLED_CODE, f"{media_engines.RUNTIME_DISABLE_ENV} is set"
            )
        else:
            unavailable_reason, unavailable_action = media_jobs.runtime_block(
                media_jobs.RUNTIME_UNAVAILABLE_CODE, "media worker construction failed"
            )
    if worker is not None:
        try:
            worker.start()
        except Exception as exc:  # noqa: BLE001 - media must never deny the core service
            try:
                worker.stop()
            except Exception:  # noqa: BLE001 - startup degradation must remain soft
                pass
            log.warning("media runtime unavailable; core service continuing: %s", exc)
            worker = None
            unavailable_reason, unavailable_action = media_jobs.runtime_block(
                media_jobs.RUNTIME_UNAVAILABLE_CODE, f"{type(exc).__name__}: {exc}"
            )
    if unavailable_reason is not None and unavailable_action is not None:
        media_processing.set_media_runtime_unavailable(
            vault_root,
            reason=unavailable_reason,
            next_action=unavailable_action,
        )
    else:
        media_processing.set_media_runtime_available(vault_root)

    def discover() -> None:
        _discover_media(vault_root, worker, unavailable_reason, unavailable_action, stop=stop)

    if discover_apart is not None:
        discover_apart(discover)
    else:
        discover()
    return worker


def _discover_media(
    vault_root: Path, worker: Any | None, unavailable_reason: str | None, unavailable_action: str | None,
    *, stop: threading.Event | None,
) -> None:
    """Find the media that still owe work: new files, work that a start without a runtime blocked, pending pages."""
    try:
        from .writer_lease import get_manager

        manager = get_manager()

        def reconcile_commit_guard():
            return manager.mutation_guard(
                vault_root,
                operation="startup_media_reconcile_commit",
                holder_kind="background",
            )

        # A bulk pass: its yields park for a recall in flight, which they do not outside `bulk()`. A
        # stretch that holds a mutation guard never parks (`foreground_priority._holds_a_boundary`).
        with foreground_priority.bulk(stop=stop):
            media_processing.reconcile_all_media(
                vault_root,
                limit=media_processing.DEFAULT_RECONCILE_LIMIT,
                reconcile_one=lambda binary: media_processing.reconcile_media(
                    vault_root,
                    binary,
                    explicit=False,
                    commit_guard=reconcile_commit_guard,
                    enqueue_preview=False,
                ),
            )
        if unavailable_reason is not None and unavailable_action is not None:

            def unavailable_commit_guard():
                return manager.mutation_guard(
                    vault_root,
                    operation="startup_media_unavailable_commit",
                    holder_kind="background",
                )

            with foreground_priority.cancellable(stop):
                media_processing.mark_processing_unavailable(
                    vault_root,
                    reason=unavailable_reason,
                    next_action=unavailable_action,
                    commit_guard=unavailable_commit_guard,
                )
    except foreground_priority.BulkCancelled:
        # A shutdown ended the reconcile between two files; the next start finishes it. The worker
        # started above still belongs to the runtime, which stops it.
        log.info("media worker startup discovery stopped by shutdown")
        return
    except Exception as exc:  # noqa: BLE001 - startup discovery is best-effort
        log.warning("media worker startup discovery failed: %s", exc)
    if worker is None:
        return
    try:
        # This start has a runtime, so the work a start without one blocked is owed again. The
        # reconcile above skips that work: each artifact already has a job. A blocked row cannot
        # be claimed, so its sidecar is shown as pending first, before a child could extract it
        # and find the sidecar rewritten under it. One row at a time, on the supervisor: a stop
        # leaves at most the page of the row in hand ahead of its row, and the next start with a
        # runtime heals it.
        worker.requeue_runtime_blocks()
    except Exception as exc:  # noqa: BLE001 - media must never deny the core service
        log.warning("media worker startup requeue failed: %s", exc)
    try:
        worker.scan_pending(stop=stop)
    except foreground_priority.BulkCancelled:
        log.info("media worker startup scan stopped by shutdown; the next start finishes it")
    except Exception as exc:  # noqa: BLE001 - startup scan is best-effort
        log.warning("media worker startup scan failed: %s", exc)


def _create_media_worker(vault_root: Path) -> Any | None:
    """Construct a media worker without starting background execution."""
    if os.environ.get(media_engines.RUNTIME_DISABLE_ENV):
        return None

    from . import media_worker as media_worker_module

    try:
        return media_worker_module.MediaWorker(vault_root)
    except Exception as exc:  # noqa: BLE001 - media must never deny the core service
        log.warning("media runtime unavailable; core service continuing: %s", exc)
        return None


def _start_graph_drain(vault_root: Path) -> Any | None:
    """Start the drain that settles queued epistemic-graph repair.

    Deliberately not folded into the file watcher, even though the watcher is
    where the only existing drain call sites live. The watcher is optional -- it
    no-ops without `watchdog` and is skipped entirely under
    `EVERMATTER_DISABLE_FILE_WATCHER` -- and graph convergence must not be optional
    with it. Where the watcher was absent, nothing drained the queue at all and
    the graph stayed `recovery_required` indefinitely with the repair already
    queued and admissible.

    A store-mode vault starts no drain (design D9). Each commit writes its graph rows in the store,
    and every graph reader reads them there, so the queue, barrier and marker this drain pays
    describe file mode's sidecar. In store mode its whole-vault pass could not publish, left its
    marker and retried for the life of the process. Rollback rebuilds the sidecar.
    """
    from . import graph_drain
    from .vault_store import mode

    if mode.store_mode_active(vault_root):
        log.info("graph drain not started: a store-mode vault keeps its graph rows in the store")
        return None
    try:
        return graph_drain.start(vault_root)
    except Exception as exc:  # noqa: BLE001 - convergence must not break startup
        log.warning("graph drain start failed: %s", exc)
        return None


def _start_dreamer(vault_root: Path) -> Any | None:
    """Start the default-off upkeep worker, or nothing.

    The local service and a cloud cell start it the same way, when the setting
    (`EVERMATTER_DREAMER`) is on. The worker writes only its own sidecar under the
    process's state root, so a cell's worker stays inside that cell.
    """
    from . import dreamer

    try:
        return dreamer.start(vault_root)
    except Exception as exc:  # noqa: BLE001 - upkeep must never break startup
        log.warning("dreamer start failed: %s", exc)
        return None


def _stop_dreamer() -> None:
    from . import dreamer

    dreamer.stop(timeout=2.0)


def _start_derived_drain(vault_root: Path) -> Any | None:
    """Start exact component convergence independently of the file watcher.

    The three production callbacks the drain needs -- the component router, the
    canonical-generation observer and Lane 2's pending publisher -- are the
    drain module's own defaults, so the server keeps naming only the cell it is
    starting and there is exactly one place that knows what production wiring
    is.
    """
    from . import derived_drain

    try:
        return derived_drain.start(vault_root)
    except Exception as exc:  # noqa: BLE001 - custody survives startup failure
        log.warning("derived component drain start failed: %s", exc)
        return None


def _start_file_watcher(vault_root: Path) -> Any | None:
    """Start the optional live file watcher."""
    watcher = _create_file_watcher(vault_root)
    if watcher is None:
        return None
    try:
        if not watcher.start():
            return None
    except Exception as exc:  # noqa: BLE001 - watcher must not break startup
        log.warning("file watcher start failed: %s", exc)
        return None
    return watcher


def _start_vault_projector(vault_root: Path) -> Any | None:
    """Start the projector that writes a store-mode vault's committed pages to disk.

    A file-mode vault, and a vault whose mode records disagree, starts nothing: its files stand.
    """
    from .vault_store import mode

    if not mode.store_mode_active(vault_root):
        return None
    from .vault_store import projector

    worker = projector.Projector(vault_root)
    worker.start()
    return worker


def _create_file_watcher(vault_root: Path) -> Any | None:
    """Construct a file watcher without starting background execution."""
    if os.environ.get("EVERMATTER_DISABLE_FILE_WATCHER"):
        return None

    from . import file_watcher as file_watcher_module

    try:
        from .vault_store import importer, mode

        # A store-mode vault's files are the store's projection: the watcher hands what it sees to
        # the importer. A file-mode vault, and one whose mode records disagree, keeps its own path.
        store_mode = mode.store_mode_active(vault_root)
        store_importer = importer.Importer(vault_root) if store_mode else None
        return file_watcher_module.FileWatcher(vault_root, importer=store_importer)
    except Exception as exc:  # noqa: BLE001 - watcher must not break startup
        log.warning("file watcher unavailable; core service continuing: %s", exc)
        return None


def _serve_listing_cache(vault_root: Path) -> None:
    """Make this process a server process of the listing cache for a store-mode vault (`listing_cache.serve`).

    The HTTP runtime and each stdio server activate here, so each probes and compares on its own; a CLI command
    never does, and its reads take no cache.
    """
    from . import listing_cache
    from .vault_store import mode

    if mode.store_mode_for_reads(vault_root):
        listing_cache.serve(vault_root)
