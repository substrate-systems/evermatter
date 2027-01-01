"""Keep verified Source originals in private intake custody before acceptance."""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from filelock import FileLock

from . import private_state, request_budget, reserved_paths, upload_stage
from .cli_ops import OpError
from .client_artifacts import MAX_FILES, StagedArtifact, stage_source_inputs
from .speech_tracks import Track

_MANIFEST_VERSION = 1
_MAX_ALIASES_PER_RECEIPT = 128
_BORROWED_SOURCE_SLOTS = threading.BoundedSemaphore(2)
#: The per-file outcomes of a Source reply that confirm Source storage owns the original.
STORED_OUTCOMES = frozenset({"stored", "replayed"})  # nosemgrep: ep-word-set -- closed per-file states of the Source reply protocol.
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Preparation:
    """Private bytes whose owner lock stays held through receipt publication."""

    key: str
    files: Mapping[int, StagedArtifact]

    def manifest(self, outcomes: Sequence[dict | None] = ()) -> dict[str, Any]:
        files = []
        for index, artifact in sorted(self.files.items()):
            metadata = asdict(artifact)
            del metadata["path"], metadata["held"]
            files.append({"index": index, **metadata})
        refused = [{"index": index, **outcome} for index, outcome in enumerate(outcomes) if outcome is not None]
        return {"version": _MANIFEST_VERSION, "key": self.key, "files": files, "refused": refused}


@dataclass(frozen=True)
class SourceReplay:
    arguments: dict[str, Any]
    content_identity: dict[str, Any]


@dataclass(frozen=True)
class BorrowedSource:
    files: Mapping[int, StagedArtifact]
    refusals: list[dict | None]
    #: Puts the file at a position, with a title of its own, to the save core. Gives the core's leaf result once the file
    #: is stored and has its outcome in ``refusals``, or None where this process saves it. None where no core is asked.
    part: Callable[[int, str | None], dict[str, Any] | None] | None = None


def saved_by_core(root: Path, index: int, title: str | None) -> dict[str, Any] | None:
    """What `BorrowedSource.part` of this call answers for the file at ``index``."""
    borrowed = current_source_attempt(root)
    part = borrowed.part if isinstance(borrowed, BorrowedSource) else None
    return None if part is None else part(index, title)


_SOURCE_ATTEMPT: contextvars.ContextVar[tuple[Path, Mapping[str, Any] | BorrowedSource] | None] = contextvars.ContextVar(
    "intake_source_attempt", default=None,
)


def fetched_source_request(arguments: Mapping[str, Any]) -> bool:
    """The first producer owns fetched originals for ordinary Source creation."""
    files = arguments.get("files")
    # capture_source's own fields, fixed by its schema, that select another execution protocol or input kind;
    # only a plain fetched capture keeps its originals with the receipt, so each of these stays out.
    specialized = ("adoption", "source_identity", "correction", "passages", "capture_reservation", "import_identity")
    return bool(isinstance(files, list) and 1 <= len(files) <= MAX_FILES and not arguments.get("content")
                and all(arguments.get(field) is None for field in specialized)
                and all(isinstance(file, Mapping) and _fetched(file.get("download_url"))
                        for file in files))


def _fetched(reference: object) -> bool:
    """A file the call fetches: neither a held upload nor a kept save's pinned file."""
    from . import write_intake_pins
    from .held_uploads import is_held_reference

    return not is_held_reference(reference) and not write_intake_pins.is_handle(reference)


def source_replay(arguments: Mapping[str, Any], manifest: Mapping[str, Any]) -> SourceReplay:
    """Derive replay arguments and byte identity without retaining download handles."""
    acquired = {file["index"]: file for file in manifest["files"]}
    refused = {file["index"]: file for file in manifest["refused"]}
    originals = arguments["files"]
    if acquired.keys() & refused.keys() or (acquired.keys() | refused.keys()) != set(range(len(originals))):
        raise ValueError("the intake attachment manifest does not cover this Source")
    replay_files = []
    identity_files = []
    for index, original in enumerate(originals):
        if index in acquired:
            file = acquired[index]
            identity_files.append({key: value for key, value in file.items() if key != "index"})
        else:
            file = refused[index]
            # Failure reasons do not identify a file. Keep only a digest of its exact handle and metadata.
            encoded = json.dumps(original, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            identity_files.append({"unavailable_handle": hashlib.sha256(encoded.encode("utf-8")).hexdigest()})
        replay_files.append({"file_id": file["file_id"]})
    return SourceReplay({**arguments, "files": replay_files}, {**arguments, "files": identity_files})


def without_download_links(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments with each file kept by its id alone, as `source_replay` keeps them; no signed link stays."""
    files = arguments.get("files")
    if not isinstance(files, list):
        return dict(arguments)
    return {**arguments, "files": [{"file_id": file.get("file_id")} if isinstance(file, Mapping) else {} for file in files]}


def compact_source_outcome(result: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the outcome for each supplied file when optional Source details exceed the receipt budget."""
    files = []
    for file in result["files"][:MAX_FILES]:
        if not isinstance(file, Mapping):
            continue
        row = {key: file[key] for key in ("outcome", "state", "size", "hash", "hash_algorithm", "ref", "code")
               if key in file and (type(file[key]) is int or isinstance(file[key], str) and len(file[key]) <= 128)}
        row["file_id"] = str(file.get("file_id") or "")[:256]
        if isinstance(reason := file.get("reason"), str):
            row["reason"] = reason[:120]
        files.append(row)
    compact = {"files": files, "details_omitted": True}
    if type(result.get("mutated")) is bool:
        compact["mutated"] = result["mutated"]
    from .mutation_terminal import omitted_input, unapplied_projection

    if (unapplied := unapplied_projection(result.get("unapplied"))) is not None:
        compact["unapplied"] = unapplied
    if omitted := omitted_input(result):
        compact["input_omitted"] = omitted
    return compact


def install_capacity(conn: sqlite3.Connection) -> None:
    """Create private custody accounting in the intake's existing database."""
    conn.execute("CREATE TABLE IF NOT EXISTS intake_input_totals (id INTEGER PRIMARY KEY CHECK(id = 1), "
                 "bytes INTEGER NOT NULL CHECK(bytes >= 0), preparations INTEGER NOT NULL CHECK(preparations >= 0))")
    conn.execute("INSERT OR IGNORE INTO intake_input_totals VALUES (1, 0, 0)")
    conn.execute("CREATE TABLE IF NOT EXISTS intake_input_preparations (key TEXT PRIMARY KEY, "
                 "bytes INTEGER NOT NULL CHECK(bytes >= 0), receipt_id TEXT UNIQUE, created_at REAL NOT NULL, "
                 "done INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_input_reclaim ON intake_input_preparations(created_at) WHERE done=1")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_input_abandoned ON intake_input_preparations(created_at) "
                 "WHERE receipt_id IS NULL")
    conn.execute("CREATE TABLE IF NOT EXISTS intake_input_aliases (kind INTEGER NOT NULL, origin TEXT NOT NULL, "
                 "receipt_id TEXT NOT NULL, PRIMARY KEY (kind, origin)) WITHOUT ROWID")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_input_alias_receipt ON intake_input_aliases(receipt_id)")
    conn.execute("CREATE TRIGGER IF NOT EXISTS intake_input_drop_aliases AFTER DELETE ON intake FOR EACH ROW "
                 "BEGIN DELETE FROM intake_input_aliases WHERE receipt_id=OLD.id; END")
    install_release(conn)


def install_release(conn: sqlite3.Connection) -> None:
    """Make a removed receipt's kept originals reclaimable, so they stop counting against the byte cap.

    A failed save's originals count until the owner dismisses it (operator decision, 2026-11-30); a re-send of
    a failed Source returns that receipt through its alias until then.
    """
    conn.execute("CREATE TRIGGER IF NOT EXISTS intake_input_release_removed AFTER DELETE ON intake FOR EACH ROW "
                 "BEGIN UPDATE intake_input_preparations SET done = 1 WHERE receipt_id = OLD.id; END")


def begin_preparation(conn: sqlite3.Connection, key: str, *, now: float, max_preparations: int) -> None:
    """Claim one preparation slot before acquiring transfer bytes."""
    total = conn.execute("UPDATE intake_input_totals SET preparations = preparations + 1 "
                         "WHERE id = 1 AND preparations < ?", (max_preparations,))
    if total.rowcount != 1:
        raise _capacity_busy()
    conn.execute("INSERT INTO intake_input_preparations (key, bytes, receipt_id, created_at) VALUES (?, 0, NULL, ?)",
                 (key, now))


def reserve_bytes(conn: sqlite3.Connection, key: str, size: int, *, max_bytes: int) -> None:
    """Charge bytes before allocation, inside a caller-owned intake write transaction."""
    if size < 1:
        raise ValueError("an intake attachment reservation must add bytes")
    total = conn.execute("UPDATE intake_input_totals SET bytes = bytes + ? WHERE id = 1 AND bytes <= ?",
                         (size, max_bytes - size))
    if total.rowcount != 1:
        raise _capacity_busy()
    owned = conn.execute("UPDATE intake_input_preparations SET bytes = bytes + ? "
                         "WHERE key = ? AND receipt_id IS NULL", (size, key))
    if owned.rowcount != 1:
        raise RuntimeError("intake attachment preparation is unavailable")


def transfer_preparation(conn: sqlite3.Connection, key: str, receipt_id: str, *, retained_bytes: int) -> None:
    """Bind a reservation in the same transaction that creates its intake receipt."""
    owned = conn.execute("SELECT bytes FROM intake_input_preparations WHERE key = ? AND receipt_id IS NULL",
                         (key,)).fetchone()
    if owned is None or not 0 <= retained_bytes <= owned[0]:
        raise RuntimeError("intake attachment bytes are not reserved")
    conn.execute("UPDATE intake_input_preparations SET receipt_id = ?, bytes = ? WHERE key = ?",
                 (receipt_id, retained_bytes, key))
    conn.execute("UPDATE intake_input_totals SET preparations = preparations - 1, bytes = bytes - ? WHERE id = 1",
                 (owned[0] - retained_bytes,))


def preparation_is_unclaimed(conn: sqlite3.Connection, key: str) -> bool:
    return conn.execute("SELECT 1 FROM intake_input_preparations WHERE key = ? AND receipt_id IS NULL",
                        (key,)).fetchone() is not None


def release_preparation(conn: sqlite3.Connection, key: str) -> None:
    """Release capacity after removing bytes under a proved unclaimed preparation's file lock."""
    removed = conn.execute("DELETE FROM intake_input_preparations WHERE key = ? AND receipt_id IS NULL RETURNING bytes",
                           (key,)).fetchone()
    if removed is not None:
        conn.execute("UPDATE intake_input_totals SET preparations = preparations - 1, bytes = bytes - ? WHERE id = 1",
                     (removed[0],))


def mark_inputs_committed(conn: sqlite3.Connection, intake_id: str, manifest: Mapping[str, Any], outcome: Any) -> None:
    """Make originals reclaimable only when the applied terminal confirms each one was stored."""
    if not isinstance(outcome, Mapping) or not isinstance(files := outcome.get("files"), list):
        return
    retained = manifest.get("files")
    if not isinstance(retained, list) or not 1 <= len(retained) <= MAX_FILES:
        return
    for item in retained:
        if (not isinstance(item, Mapping) or type(index := item.get("index")) is not int
                or not 0 <= index < len(files) or not isinstance(file := files[index], Mapping)
                or file.get("file_id") != item.get("file_id") or file.get("outcome") not in STORED_OUTCOMES):
            return
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'intake_input_preparations'").fetchone() is not None:
        conn.execute("UPDATE intake_input_preparations SET done = 1 WHERE key = ? AND receipt_id = ?",
                     (manifest.get("key"), intake_id))


def remaining_attempt(manifest: Mapping[str, Any], progress: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The manifest of a retry that leaves out the files an earlier replay stored and carries their outcomes.

    `progress` is the earlier replay's reply, one file outcome per position of the request.
    """
    files = progress.get("files") if isinstance(progress, Mapping) else None
    if not isinstance(files, list):
        return manifest
    stored = {index: file for index, file in enumerate(files[:MAX_FILES])
              if isinstance(file, Mapping) and file.get("outcome") in STORED_OUTCOMES}
    if not stored:
        return manifest
    return {**manifest, "files": [item for item in manifest["files"] if item.get("index") not in stored],
            "settled": [{**file, "index": index} for index, file in sorted(stored.items())]}


def retried_positions(manifest: Mapping[str, Any], progress: Mapping[str, Any] | None) -> list[int]:
    """The request positions that a retry of a partly stored batch sends again: every kept file not yet stored."""
    return [item["index"] for item in remaining_attempt(manifest, progress)["files"]]


def release_committed_preparation(conn: sqlite3.Connection, key: str) -> None:
    removed = conn.execute("DELETE FROM intake_input_preparations WHERE key = ? AND done = 1 RETURNING bytes",
                           (key,)).fetchone()
    if removed is not None:
        conn.execute("UPDATE intake_input_totals SET bytes = bytes - ? WHERE id = 1", (removed[0],))


def reclaimable_preparations(conn: sqlite3.Connection, *, abandoned_before: float, limit: int) -> list[str]:
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'intake_input_preparations'").fetchone() is None:
        return []
    committed = [row[0] for row in conn.execute("SELECT key FROM intake_input_preparations WHERE done = 1 "
                                               "ORDER BY created_at LIMIT ?", (limit,))]
    abandoned = conn.execute("SELECT key FROM intake_input_preparations WHERE receipt_id IS NULL AND created_at < ? "
                             "ORDER BY created_at LIMIT ?", (abandoned_before, limit - len(committed)))
    return committed + [row[0] for row in abandoned]


def reclaimable_preparation(conn: sqlite3.Connection, key: str) -> bool:
    return conn.execute("SELECT 1 FROM intake_input_preparations WHERE key = ? AND (receipt_id IS NULL OR done = 1)",
                        (key,)).fetchone() is not None


def exact_source_receipt(conn: sqlite3.Connection, origin: str) -> str | None:
    """Resolve an exact alias before the caller borrows any input bytes."""
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'intake_input_aliases'").fetchone() is None:
        return None
    row = conn.execute("SELECT receipt_id FROM intake_input_aliases WHERE kind = 0 AND origin = ?", (origin,)).fetchone()
    return row[0] if row is not None else None


def has_source_receipts(conn: sqlite3.Connection) -> bool:
    """An older store or an untouched installation has no attachment aliases to reverify."""
    return (conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'intake_input_aliases'").fetchone() is not None
            and conn.execute("SELECT 1 FROM intake_input_aliases LIMIT 1").fetchone() is not None)


def preparation_bytes(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT bytes FROM intake_input_totals WHERE id = 1").fetchone()[0]


def bind_source_receipt(conn: sqlite3.Connection, exact: str, content: str, new_receipt: str | None) -> str | None:
    """Preserve the winning receipt and record a verified handle alias in the same transaction."""
    if (receipt := exact_source_receipt(conn, exact)) is not None:
        return receipt
    row = conn.execute("SELECT receipt_id FROM intake_input_aliases WHERE kind = 1 AND origin = ?", (content,)).fetchone()
    receipt = row[0] if row is not None else new_receipt
    if receipt is None:
        return None
    if row is None:
        conn.execute("INSERT INTO intake_input_aliases VALUES (1, ?, ?)", (content, receipt))
    elif conn.execute("SELECT 1 FROM intake_input_aliases WHERE receipt_id = ? LIMIT 1 OFFSET ?",
                      (receipt, _MAX_ALIASES_PER_RECEIPT - 1)).fetchone() is not None:
        # The existing claim stands. A new alias is optional for execution and bounded for each receipt.
        raise OpError("QUEUED_WRITE_STATUS_UNAVAILABLE", "this save already has too many retry handles",
                      "Check the original receipt reference.", details={"status": "retryable", "committed": None})
    conn.execute("INSERT INTO intake_input_aliases VALUES (0, ?, ?)", (exact, receipt))
    return receipt


def _capacity_busy() -> OpError:
    return OpError("WRITE_INTAKE_INPUTS_BUSY", "the service has no room to keep these originals yet",
                   "Retry after the service finishes its earlier saves.",
                   details={"status": "retryable", "committed": False})


@contextmanager
def prepare(
    root: Path,
    acquire: Callable[[Path], Mapping[int, StagedArtifact]],
    *,
    reserve: Callable[[str, int], None],
    begin: Callable[[str], None] | None = None,
    discard: Callable[[Path], None] | None = None,
) -> Iterator[Preparation]:
    """Acquire files into the private directory, then make their names and bytes durable."""
    request_budget.checkpoint()
    store = private_state.store(root, reserved_paths.WRITE_INTAKE_INPUTS_DIRNAME)
    key = uuid.uuid4().hex
    directory = store / key
    with preparation_lock(store, key):
        if begin is not None:
            begin(key)
        try:
            directory.mkdir(mode=0o700)
            files = acquire(directory)
            if any(not 0 <= index < MAX_FILES for index in files):
                raise ValueError("invalid intake attachment positions")
            if any(artifact.held is not None for artifact in files.values()):
                raise ValueError("held uploads need an exclusive custody handoff")
            kept = {
                index: _persist(root, artifact, directory / f"{index}.original", reserve=lambda size: reserve(key, size))
                for index, artifact in files.items()
            }
            private_state.sync_directory(directory)
            private_state.sync_directory(store)
            private_state.sync_directory(store.parent)
            request_budget.checkpoint()
            yield Preparation(key, kept)
        finally:
            if discard is not None:
                try:
                    discard(directory)
                except (OSError, TimeoutError, sqlite3.Error, OpError):
                    # The receipt may have committed even when its response fails. Leave unreadable custody for recovery.
                    log.debug("could not discard an intake attachment preparation", exc_info=True)


@contextmanager
def prepare_source(
    root: Path,
    files: list[Mapping[str, object]],
    *,
    reserve: Callable[[str, int], None],
    begin: Callable[[str], None] | None = None,
    discard: Callable[[Path], None] | None = None,
) -> Iterator[tuple[Preparation, list[dict | None]]]:
    """Fetch into intake custody with the same Source limits and per-file refusals."""
    if not 1 <= len(files) <= MAX_FILES:
        raise ValueError("invalid intake attachment count")
    outcomes: list[dict | None] = []

    def acquire(directory: Path) -> Mapping[int, StagedArtifact]:
        staged, refused = stage_source_inputs(root, files, directory=directory,
                                              reserve_bytes=lambda size: reserve(directory.name, size))
        outcomes.extend(refused)
        return staged

    with prepare(root, acquire, reserve=reserve, begin=begin, discard=discard) as prepared:
        yield prepared, outcomes


def remove_preparation_files(directory: Path) -> None:
    """Remove the private original directory and persist the removal before returning its quota."""
    if directory.exists():
        shutil.rmtree(directory)
    private_state.sync_directory(directory.parent)


def preparation_lock(store: Path, key: str, *, timeout: float = 0.25) -> FileLock:
    """Share a bounded set of local lock files between preparers and reclamation."""
    if key != uuid.UUID(hex=key).hex:
        raise ValueError("invalid intake preparation identity")
    return FileLock(store / f"{key[:2]}.lock", timeout=timeout)


@contextmanager
def borrow_source(
    root: Path, files: list[Mapping[str, object]], *, slots: threading.BoundedSemaphore = _BORROWED_SOURCE_SLOTS,
    lane: str = "source",
    batch_key: str | None = None,
    settled: Mapping[int, StagedArtifact] | None = None,
) -> Iterator[BorrowedSource]:
    """Borrow inputs for a producer-off lookup or an ordinary inline save.

    ``slots`` bounds how many are borrowed at once. A caller that borrows for longer brings its own. ``lane`` is the
    lane that a held upload has to be held for. A pending batch keeps its holds for the same key's retry. ``settled``
    holds the files that an earlier attempt of that batch stored.
    """
    from . import save_settle
    from .client_artifacts import _release_staged

    if not slots.acquire(blocking=False):
        raise OpError("QUEUED_WRITE_STATUS_UNAVAILABLE", "the service is verifying earlier originals",
                      "Retry shortly using the same request.", details={"status": "retryable", "committed": None})
    try:
        staged, refusals = stage_source_inputs(
            root, files, lane=lane, **({"batch_key": batch_key, "settled": settled} if batch_key else {}))
        release = True
        try:
            yield BorrowedSource(staged, refusals)
        except save_settle.Pending:
            release = batch_key is None
            raise
        finally:
            if release:
                _release_staged(root, staged, refusals, **({"release_batch": True} if batch_key else {}))
    finally:
        slots.release()


@contextmanager
def attempt(
    root: Path, manifest: Mapping[str, Any],
) -> Iterator[dict[int, StagedArtifact]]:
    """Rebuild attempt copies, so ordinary Source cleanup leaves custody intact."""
    key, files = manifest["key"], manifest["files"]
    if (manifest["version"] != _MANIFEST_VERSION or key != uuid.UUID(hex=key).hex
            or not isinstance(files, list) or len(files) > MAX_FILES):
        raise ValueError("invalid intake attachment manifest")
    directory = private_state.store(root, reserved_paths.WRITE_INTAKE_INPUTS_DIRNAME) / key
    with ExitStack() as held:
        prepared = {}
        for entry in files:
            metadata = dict(entry)
            index = metadata.pop("index")
            if type(index) is not int or not 0 <= index < MAX_FILES or index in prepared:
                raise ValueError("invalid intake attachment position")
            original = directory / f"{index}.original"
            if (tracks := metadata.get("tracks")) is not None:
                metadata["tracks"] = tuple(Track(**track) for track in tracks)
            artifact = StagedArtifact(path=original, **metadata)
            source = held.enter_context(_open_original(original))
            stage = held.enter_context(upload_stage.stage(
                root, source, limit=artifact.size, too_large=_changed,
            ))
            _verify(stage, artifact)
            prepared[index] = replace(artifact, path=stage.path, held=None)
        yield prepared


@contextmanager
def source_attempt(root: Path, manifest: Mapping[str, Any] | BorrowedSource) -> Iterator[None]:
    """Bind a private manifest without opening files before the canonical replay check."""
    token = _SOURCE_ATTEMPT.set((root.resolve(), manifest))
    try:
        yield
    finally:
        _SOURCE_ATTEMPT.reset(token)


def current_source_attempt(root: Path) -> Mapping[str, Any] | BorrowedSource | None:
    current = _SOURCE_ATTEMPT.get()
    if current is None:
        return None
    if current[0] != root.resolve():
        raise ValueError("the intake attachments belong to another vault")
    return current[1]


def _persist(root: Path, artifact: StagedArtifact, destination: Path, *, reserve: Callable[[int], None]) -> StagedArtifact:
    request_budget.checkpoint()
    if artifact.path.parent == destination.parent:
        # The downloader already charged and verified this private file.
        with _open_original(artifact.path) as source:
            if os.fstat(source.fileno()).st_size != artifact.size:
                raise _changed()
            os.fsync(source.fileno())
        os.rename(artifact.path, destination)
        return replace(artifact, path=destination)
    if artifact.size:
        reserve(artifact.size)
    with _open_original(artifact.path) as source:
        stage = upload_stage._copy(root, destination, source, limit=artifact.size, too_large=_changed)  # noqa: SLF001
    _verify(stage, artifact)
    return replace(artifact, path=destination)


def _open_original(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise _changed()
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not os.path.samestat(info, os.fstat(descriptor)):
            raise _changed()
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _verify(stage: upload_stage.StagedUpload, original: StagedArtifact) -> None:
    if stage.size != original.size or stage.sha256 != original.sha256:
        raise _changed()


def _changed() -> OSError:
    return OSError("an intake original does not match its verified size and digest")
