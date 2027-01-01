"""Whether a vault is in store mode: read from the records, fresh for a write and by stat for a read."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

from .. import request_budget, semantic_index, state_migration, state_paths
from ..collection_store import capability, connection, schema
from . import resident_catalogue

#: The values of ``store_mode.mode``: a closed set that the CHECK of schema 15 fixes.
FILE_MODE = "file"
STORE_MODE = "store"
#: The id sits in the vault state while the store says otherwise: a crash between the two records of an
#: activation or of a rollback. The vault serves from its files, and the interrupted command runs again.
INTERRUPTED_ACTIVATION = "interrupted-activation"
INTERRUPTED_ROLLBACK = "interrupted-rollback"


def state(vault_root: Path) -> str:
    """The mode, or the interrupted command that the two records show: one of the four constants above.

    The vault state manifest records ``vault-store-v1`` and the store's ``store_mode`` row says ``store`` or
    ``file``. Activation records the id before its store commit and rollback drops it after its own, so
    the records disagree only in a crash window: the id with no mode row is an activation that died before
    its commit, and the id with a ``file`` row is a rollback that committed and died before dropping the id.
    The manifest is read first, so a file-mode vault never opens the store. A manifest or a store that
    cannot be read raises, because an unknown mode must never pass for file mode.
    """
    if not state_migration.vault_store_recorded(vault_root):
        return FILE_MODE
    recorded = _stored_mode(vault_root)
    if recorded is None:
        return INTERRUPTED_ACTIVATION
    return STORE_MODE if recorded == STORE_MODE else INTERRUPTED_ROLLBACK


def store_mode_active(vault_root: Path) -> bool:
    """Whether this vault's pages live in the collection store, so a service reads and writes the store.

    Both records must agree: the manifest records the id and the store's mode row says ``store``. Any other
    state, a crash window included, is file mode for a service.

    It reads the records each time and keeps no cache: it prevents a service from writing Markdown
    into a vault that the store owns, so a stale answer would cost more than the read.
    A manifest that is absent, a store that is absent and a store older than schema 15 are file mode:
    none of them holds pages. A byte reader calls ``store_mode_for_reads`` instead.
    """
    return state(vault_root) == STORE_MODE


#: One entry per vault and placement environment: the manifest path, its stat signature when the answer
#: was read, and the answer. A small bound keeps a process that sees many vaults from holding them all.
_READ_MODES: dict[tuple[str, tuple[str, ...]], tuple[Path, tuple[int, ...] | None, bool]] = {}
_READ_MODES_MAX = 64


def _manifest_signature(manifest: Path) -> tuple[int, ...] | None:
    """The manifest's identity and change marks, or None when it is absent: one stat, no read.

    An atomic replace changes the inode and an in-place rewrite changes ``st_ctime_ns``, which no caller can
    set back, so an unchanged signature means the same bytes. On Windows ``st_ctime_ns`` is the
    creation time, so only the file ID covers a rewrite there; Evermatter writes the manifest by
    ``os.replace``, which gives it a new ID, and only a hand edit that restores the mtime would go
    unseen.
    """
    try:
        found = manifest.stat()
    except FileNotFoundError:
        return None
    return (found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns)


#: The answer that a request holds for one vault on its own thread (``read_mode_scope``): the vault, the
#: thread and the answer.
_REQUEST_MODE: ContextVar[tuple[str, int, bool] | None] = ContextVar("vault_store_request_mode", default=None)


@contextmanager
def read_mode_scope(vault_root: Path) -> Iterator[bool]:
    """Read the mode once for a request: until the scope ends, ``store_mode_for_reads`` on this thread
    answers for this vault without a stat.

    A vault changes mode only offline, so no request sees a change while it runs. Without the scope a
    file-mode request pays a manifest stat at each byte chokepoint that it passes. A scope inside one
    for the same vault joins it, and ``forget_read_mode`` drops the held answer.
    """
    held = _held_mode(vault_root)
    if held is not None:
        yield held
        return
    answer = store_mode_for_reads(vault_root)
    token = _REQUEST_MODE.set((os.fspath(vault_root), threading.get_ident(), answer))
    try:
        yield answer
    finally:
        _REQUEST_MODE.reset(token)


def _held_mode(vault_root: Path) -> bool | None:
    """The answer that this thread's request holds for ``vault_root``, or None outside a scope."""
    held = _REQUEST_MODE.get()
    if held is None or held[0] != os.fspath(vault_root) or held[1] != threading.get_ident():
        return None
    return held[2]


def store_mode_for_reads(vault_root: Path) -> bool:
    """``store_mode_active`` for a byte reader: it re-reads the records only when the manifest changes.

    Activation and rollback run offline, and each changes the manifest, so a reader may keep its answer
    while the manifest's stat signature holds: a stat and the placement lookup per read (20 to 45
    microseconds) in place of a parse. A crash window is never kept, and a manifest or store that
    cannot be read raises as ``state`` does. A rollback
    commits the store's file mode before it changes the manifest; ``read.snapshot`` meets that
    window when it opens the store, and ``forget_read_mode`` drops the kept answer there. The write
    refusal in ``availability`` does not use this: it asks ``store_mode_active`` every time.
    Inside ``read_mode_scope`` the request's answer holds.
    """
    held = _held_mode(vault_root)
    if held is not None:
        return held
    key = (os.fspath(vault_root), state_paths._placement_environment())
    cached = _READ_MODES.get(key)
    if cached is not None and _manifest_signature(cached[0]) == cached[1]:
        return cached[2]
    manifest = state_migration._manifest_path(state_paths.vault_state_dir(vault_root))
    # The signature comes before the read, so a manifest replaced between them is read again next call.
    signature = _manifest_signature(manifest)
    current = state(vault_root)
    if current in (FILE_MODE, STORE_MODE):
        if len(_READ_MODES) >= _READ_MODES_MAX:
            _READ_MODES.clear()
        _READ_MODES[key] = (manifest, signature, current == STORE_MODE)
    return current == STORE_MODE


def store_mode_or_unreadable(vault_root: Path) -> tuple[bool, str | None]:
    """``store_mode_for_reads`` for a report: (in store mode, why the records could not be read).

    A report on an unreadable store says ``unknown`` with the error's code, as ``status`` does: a crash is
    no report, and a guess of file mode would describe a vault that the store may own. The first value is
    False when the second is set.
    """
    try:
        return store_mode_for_reads(vault_root), None
    except Exception as error:  # noqa: BLE001 - an unreadable store is unknown, never a mode
        return False, _reason(error)


def forget_read_mode(vault_root: Path) -> None:
    """Drop the kept answer of ``store_mode_for_reads``, so the next read re-reads the records.

    The vault has left store mode, so the commit's resident catalogue resolver goes with the answer.
    """
    _READ_MODES.pop((os.fspath(vault_root), state_paths._placement_environment()), None)
    resident_catalogue.forget(vault_root)
    from ..governance import admitted_view

    admitted_view.forget_cuts(vault_root)
    if _held_mode(vault_root) is not None:
        _REQUEST_MODE.set(None)


def _stored_mode(vault_root: Path) -> str | None:
    """The store's ``store_mode.mode``, or None when the store, its schema 15 or its mode row is absent."""
    row = _stored_row(vault_root, "SELECT mode FROM store_mode WHERE id = 1")
    return None if row is None else row[0]


def file_store_records(vault_root: Path, key: str) -> bool:
    """Whether a store that a rollback set back to ``file`` has ``key`` in its ``store_meta``."""
    return _stored_row(
        vault_root,
        "SELECT 1 FROM store_mode, store_meta WHERE store_mode.id = 1 AND store_mode.mode = 'file' AND key = ?",
        (key,),
    ) is not None


def rolled_back(vault_root: Path) -> bool:
    """Whether the vault's last mode change was a rollback, so no default step moves it again.

    Only a rollback writes ``file`` into the store's mode row, and the next activation overwrites it. A later
    `collections export` renames the store beside itself, so the newest such store that has a row still answers.
    """
    from ..collection_store.export import EXPORTED

    recorded = _stored_mode(vault_root)
    if recorded is None:
        live = connection.store_path(vault_root)
        for aside in sorted(live.parent.glob(f"{live.name}{EXPORTED}*"), reverse=True):
            reader, found = connection._open_read_only(aside, connection.BUSY_TIMEOUT_MS)
            with closing(reader):
                row = (reader.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone()
                       if found >= schema.VAULT_STORE_SCHEMA_VERSION else None)
            if row is not None:
                recorded = row[0]
                break
    return recorded == FILE_MODE


def projections_queued(vault_root: Path) -> bool:
    """Whether the vault is in store mode, as ``state`` reads it, and its queue holds an intent.

    A stop asks it before it starts a projector only to drain. A file-mode vault answers from its
    manifest and never opens the store; a store-mode vault answers with one statement.
    """
    if not state_migration.vault_store_recorded(vault_root):
        return False
    row = _stored_row(
        vault_root,
        "SELECT mode FROM store_mode "
        "WHERE id = 1 AND EXISTS (SELECT 1 FROM store_projection_queue)",
    )
    return row is not None and row[0] == STORE_MODE


def _stored_row(vault_root: Path, statement: str, values: tuple = ()) -> tuple | None:
    """The statement's first row, or None when the store, its schema 15 or the row is absent."""
    path = connection.store_path(vault_root)
    if not path.is_file():
        return None
    if request_budget.store_read_checkpoint() is not None:
        # A cold mode read must use the same deadline as the store read it guards.
        try:
            with connection.store_reader(path, oldest=schema.VAULT_STORE_SCHEMA_VERSION) as reader:
                return reader.execute(statement, values).fetchone()
        except connection.CollectionStoreError as error:
            if error.code == "COLLECTION_STORE_SCHEMA_PENDING":
                return None
            raise
    from . import readonly

    # A clone's store that cannot be read is unknown (readonly.UNKNOWN), never file mode. A live store keeps its
    # sqlite error, which callers report as their own unreadable state (graph_state.STORE_UNREADABLE).
    if readonly.in_clone():
        reader, found = readonly.open_reader(path)
    else:
        reader, found = connection._open_read_only(path, connection.BUSY_TIMEOUT_MS)
    with closing(reader):
        if found < schema.VAULT_STORE_SCHEMA_VERSION:
            return None
        return reader.execute(statement, values).fetchone()


#: The projector acts on a queued intent only while no hold sits on its path or on a move's old
#: path. The projector's listing and the status age both read this rule, over the queue as ``q``.
UNHELD_INTENT = (
    "NOT EXISTS (SELECT 1 FROM store_held h WHERE h.path = q.path OR h.path = q.from_path)"
)


def queued_projections(vault_root: Path) -> tuple[int | None, int | None]:
    """Queued intents as `(pending, held)` for the read-only drain counts; `(0, 0)` outside store mode.

    `(None, None)` when the vault records the store but its queue cannot be read yet (store file absent, schema
    pending, mode row absent): unknown never reads as 0.

    An intent under a hold waits for keep-mine or keep-store, so it is held. The projector releases a case-twin
    hold by itself on its next pass, so such an intent shows as held for at most that pass.
    """
    if not state_migration.vault_store_recorded(vault_root):
        return 0, 0
    row = _stored_row(
        vault_root,
        "SELECT (SELECT mode FROM store_mode WHERE id = 1), "
        f"(SELECT COUNT(*) FROM store_projection_queue q WHERE {UNHELD_INTENT}), "
        f"(SELECT COUNT(*) FROM store_projection_queue q WHERE NOT {UNHELD_INTENT})",
    )
    if row is None:
        return None, None
    return (int(row[1]), int(row[2])) if row[0] == STORE_MODE else (0, 0)


#: What ``status`` reports for a record it cannot read: never a zero, which would pass for empty.
UNKNOWN = "unknown"
#: The report's own field names for a store-mode vault: the figures that it adds to mode and gate.
STORE_FIGURES = (
    "revision",
    "release",
    "changed_at",
    "pages",
    "binaries",
    "queued_projections",
    "oldest_projection_age_seconds",
    "held",
    "held_by_kind",
    "audit_rows",
    "registry",
    "registry_revision",
    "registry_target_revision",
    "registry_waiting_on_paths",
    "owner_schema",
    "parser_version",
    "required_parser_version",
    "admission_version",
    "required_admission_version",
    "parser_pass",
    "unowned_rows_as_of",
    "derived",
    "derived_pending",
    "derived_failed",
    "derived_failed_by_code",
    "oldest_derivation_age_seconds",
    "name_changes_pending",
    "name_changes_failed",
    "unit_anchors",
    "case_twins",
    "sensitivity_lineage",
    "source_removals",
    "wal",
    "collection_import",
    "listing_cache",
)

#: The case twins that a status, the doctor or the migration preflight names; the count says how many more there are.
CASE_TWINS_SHOWN = 5


def status(vault_root: Path) -> dict:
    """What the records say about this vault, read-only and without a lease.

    A file-mode vault reports the mode, migration gate and vault-side marker. The gate says
    whether this build and platform allow migration. ``migration_refusal`` names a platform refusal
    when present. Migration preflight checks the vault. A crash
    window reports its own state. A store-mode vault adds the figures that an operator checks before
    a rollback: stored pages and binaries, queued projections, the age in seconds of the oldest
    queued projection that no hold sits on (None when none waits, "unknown" when the clock says it
    is in the future), and held items in total and by kind. A projection that the projector
    deferred, such as one on a linked file, stays queued and keeps ageing. The registry figures say
    whether the derived rows reflect the schema overlay (``current``), are being derived again
    toward ``registry_target_revision`` (``rebuilding``) or have no record (``unknown``).
    ``registry_waiting_on_paths`` counts the overlay paths that the projector has not put on disk or
    that a person's edit holds: the job waits for each, so a held path keeps a vault ``rebuilding``.
    ``owner_schema`` is ``behind`` while the store lacks derived objects that this build adds, which
    the registry pass creates and fills (``registry`` is then ``unknown``), else ``current``.
    ``parser_version`` names the completed full-pass parser input; ``required_parser_version``
    names this build's parser input. ``parser_pass`` reports ``running`` during a compatible upgrade,
    ``current`` when the versions match, and ``unknown`` otherwise. A running pass reports
    ``pages_done`` and ``pages_total`` when the last batch covers this revision.
    ``admission_version`` and ``required_admission_version`` say the same of the page admission rules, which carry
    the project membership rule: an admission change starts a pass with the parser versions equal, and a project
    filter refuses as warming until the pass records this build's version.
    ``unowned_rows_as_of`` is when the importer's last complete sweep began to read the files that
    the store does not own, whose rows are as fresh as that sweep (None when no sweep is recorded).
    ``derived`` says whether the search, identity and graph rows follow every committed page
    (``current``), wait for the store thread (``behind``), or hold an intent that failed its retries
    (``failed``), with ``derived_pending``, ``derived_failed`` by reason code and the age of the
    oldest intent; a store that has no queue yet reports ``unknown``.
    ``wal`` is the store thread's last record of the write-ahead log frames that a reader's snapshot
    kept it from copying: ``pending_frames`` against ``limit_frames`` at ``at``, and the ``oldest_pin``
    (a tool's name, or the code location that asked for a read beside the store thread) with its age in seconds among the read snapshots that the service holds. It is
    written while frames wait past the limit and once more when they are back under it, so
    ``pending_frames`` at or below the limit says the log is clear and None says the service never recorded
    one. A store thread that starts after a stop that left frames waiting writes the clear record on its
    first turns. A null ``oldest_pin`` beside waiting frames means a reader outside the service holds
    them, or a records query reader of the service, which the registry of read snapshots does not name.
    ``listing_cache`` is this process's listing cache (``listing_cache.status``): a server process's state,
    probe, lease and counts, each "unknown" before its first measurement, or a statement that this process's
    reads take no cache; and the vault's mismatch record, which every process shows.
    ``collection_import`` is the service's import of file collections (``served_import.status``): the
    ``pending`` import that has not finished, with the code and reason it waits on, and the ``gaps``, the
    held files that an import did not take, until the owner acknowledges them.
    ``vault_marker`` is what the replica under the vault says: ``store`` makes a file-mode start
    on another state root refuse. ``vault_decision`` is the newest store-mode decision that this
    root's store or the replica carries (``n``, ``mode``, ``id``, ``at`` and its ``source``), and
    ``vault_claim`` says whether this root ``holds`` the claim, is ``displaced`` from it or is
    refused because another root holds it (``elsewhere``). A store that cannot be read gives
    "unknown", for the mode or for each figure, with the error's name in ``unreadable``: an
    unreadable store never reports zeros. A damaged state manifest raises instead, so that the
    command refuses and names it.
    """
    from . import marker

    platform_refusal = capability.vault_store_migration_platform_refusal()
    can_migrate = capability.vault_store_enabled() and platform_refusal is None
    report: dict = {"gate": "on" if can_migrate else "off"}
    if platform_refusal:
        report["migration_refusal"] = platform_refusal
    # A damaged manifest raises here, so the command refuses and names it.
    recorded = state_migration.vault_store_recorded(vault_root)
    try:
        current = state(vault_root) if recorded else FILE_MODE
    except Exception as error:  # noqa: BLE001 - an unreadable store is unknown, never a mode
        unknown = {"mode": UNKNOWN, "unreadable": _reason(error)}
        return {**report, **marker.report(vault_root), **unknown}
    report.update(marker.report(vault_root, in_store_mode=current == STORE_MODE))
    if current != STORE_MODE:
        return {**report, "mode": current}
    try:
        figures = _store_figures(vault_root)
    except Exception as error:  # noqa: BLE001 - an unreadable store is unknown, never zeros
        figures = {**dict.fromkeys(STORE_FIGURES, UNKNOWN), "unreadable": _reason(error)}
    return {**report, "mode": STORE_MODE, **figures}


def _reason(error: Exception) -> str:
    """The error's own code, or its type: a name that never carries a path or a page's content."""
    return str(getattr(error, "code", type(error).__name__))


def _store_figures(vault_root: Path) -> dict:
    from .. import listing_cache
    from ..collection_store import served_import
    from ..governance import page_admission
    from . import derivation, read, rederive, removal, sensitivity_lineage, unit_anchors, wal_record

    reader, _ = connection._open_read_only(
        connection.store_path(vault_root), connection.BUSY_TIMEOUT_MS
    )
    with closing(reader):
        registry = rederive.read(reader, include_link_proof=True)
        waiting = rederive.waiting_on(reader, vault_root)
        revision, release, changed_at = reader.execute(
            "SELECT revision, release, changed_at FROM store_mode WHERE id = 1"
        ).fetchone()
        present = {
            name for (name,) in reader.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        # A store that an earlier release wrote lacks the tables of a later schema until the service
        # opens it; their figures are unknown, never zero.
        counts = {
            table: reader.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in schema.VAULT_STORE_TABLES
            if table in present
        }
        derived = (
            derivation.figures(reader)
            if "store_derivation_queue" in present
            else {"derived": UNKNOWN}
        )
        # The queue stamps whole seconds in UTC, which SQLite's own clock reads: no format here.
        # The age counts what the projector can still act on: a held path waits for a person. An
        # intent that the projector deferred is counted, so that it never hides as a quiet queue.
        (age,) = reader.execute(
            "SELECT CAST(strftime('%s', 'now') AS INTEGER) "
            "- CAST(strftime('%s', MIN(queued_at)) AS INTEGER) "
            f"FROM store_projection_queue q WHERE {UNHELD_INTENT}"
        ).fetchone()
        held_by_kind = dict(
            reader.execute("SELECT kind, COUNT(*) FROM store_held GROUP BY kind").fetchall()
        )
        unowned = read.unowned_sweep(reader)
        mismatch = listing_cache.record_from(read.listing_mismatch_value(reader))
        wal = wal_record.read(reader)
        anchors = (
            unit_anchors.figures(vault_root, reader)
            if "store_unit_anchor_requests" in present else UNKNOWN
        )
        # Counted at this call, from the stored case keys, as of their last refresh (``case_twin_figure``).
        twins = case_twin_figure(reader) if "store_path_keys" in present else UNKNOWN
        lineage = sensitivity_lineage.figures(reader)
        markers = removal.markers(reader) if removal.MARKERS in present else None
        # Status already reports the two parser versions at the top level.
        parser_pass = {
            key: value
            for key, value in read.ParserPass.of(registry, reader, revision).figures().items()
            if key in ("state", "pages_done", "pages_total")
        }
    return {
        "revision": revision,
        "release": release,
        "changed_at": changed_at,
        "pages": counts["store_pages"],
        "binaries": counts["store_binaries"],
        "queued_projections": counts["store_projection_queue"],
        # A negative age is a clock that went backwards: it is not known, and it is never a zero.
        "oldest_projection_age_seconds": UNKNOWN if age is not None and age < 0 else age,
        "held": counts["store_held"],
        "held_by_kind": held_by_kind,
        "audit_rows": counts["store_audit"],
        # Whether the search, identity and graph rows follow every committed page (``derivation``).
        **derived,
        "registry": registry.state,
        "registry_revision": registry.revision if registry.revision is not None else UNKNOWN,
        "registry_target_revision": registry.target if registry.target is not None else UNKNOWN,
        "registry_waiting_on_paths": waiting,
        # Whether the store holds the derived objects of this build, or a pass still creates them.
        "owner_schema": "behind" if registry.owner_schema_behind else "current",
        "parser_version": registry.parser_version if registry.parser_version is not None else UNKNOWN,
        "required_parser_version": semantic_index.PARSER_VERSION,
        "admission_version": registry.admission_version if registry.admission_version is not None else UNKNOWN,
        "required_admission_version": page_admission.FACTS_VERSION,
        "parser_pass": parser_pass,
        "unowned_rows_as_of": unowned.get("at"),
        "unit_anchors": anchors,
        "case_twins": twins,
        # Whether the store can prove each item's sensitivity classes, and what it cannot prove, by cause.
        "sensitivity_lineage": lineage,
        # `sources.remove` with the old reference of the Source says what is left and opens the page for it.
        "source_removals": UNKNOWN if markers is None else {
            "cleaning": sum(marker.state == removal.PURGING for marker in markers),
            "with_a_returned_file": sum(marker.returned for marker in markers),
        },
        "wal": wal,
        "collection_import": served_import.status(vault_root),
        # This process's own listing cache, and the vault's mismatch record that every server process honours.
        "listing_cache": listing_cache.status(vault_root, mismatch),
    }


def case_twins_now(vault_root: Path) -> dict | str:
    """``case_twin_figure`` for the store of ``vault_root``, read on a read-only connection at the call.

    ``UNKNOWN`` when the store has no case keys yet: a store that no build with them has opened.
    """
    reader, _ = connection._open_read_only(
        connection.store_path(vault_root), connection.BUSY_TIMEOUT_MS
    )
    with closing(reader):
        keyed = reader.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_path_keys'"
        ).fetchone()
        return case_twin_figure(reader) if keyed else UNKNOWN


def case_twin_figure(reader: sqlite3.Connection) -> dict:
    """The case twins that the store's case keys show: their count, the first few as lists of spellings, and the fix.

    The count is taken at the call from the keys, as of their last refresh: a write by a build with keys
    and the start of one both refresh them, and a build without keys leaves them as they were until the
    next start. A store that holds none reports a count of zero.
    """
    from ..vault_portability import case_twins

    twins = case_twins(path for (path,) in reader.execute("SELECT path FROM store_path_keys"))
    return {
        "count": len(twins),
        "shown": [list(twin.spellings) for twin in twins[:CASE_TWINS_SHOWN]],
        "as_of": "the last key refresh",
        "fix": (
            "Preview and apply the path-variants merge for folders. Rename files by hand. "
            "A partial merge can leave more matching subfolders until it finishes."
            if twins else None
        ),
    }
