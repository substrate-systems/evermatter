"""Pinned files: a kept save's staged bytes, held with its row until it is applied or dismissed.

A covered save that staged a fetched or held file and then did not land keeps the file with its
kept row (OpenSpec keep-every-write-attempt, design decision 13). The bytes move into this private
store, outside the session holds' quota, binding and sweep, and the row's stored call names each
file by a `pinned:<id>` handle. Only a redeem of that row resolves the handle, after the row's
scope check. The row's redeem, its landing or its dismissal releases the files.

A covered save's unstored staged files wait for its exit (`deferral`). The keeper places the
pins before committing its row. A pending record lets the sweep check whether a pin's row committed
before it removes any files. Deferral releases each original as the command would, so a held upload
returns to its hold and a plain retry finds it.

The exit also knows each staged file's bytes, stored or not, so the same files sent twice are one
attempt (`identity`): a retry that lands closes the row that its refused attempt kept.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, Literal

from filelock import Timeout

from . import private_state

log = logging.getLogger(__name__)

#: The `download_url` scheme of a pinned file. Never fetched.
SCHEME = "pinned:"
STORE_DIRNAME = "kept-files"
#: The shape of the ids this module draws, checked before a handle names a path.
_ID = re.compile(r"[0-9a-f]{32}")
#: The file handle field that names where a file's bytes come from (the file handle protocol of
#: `client_artifacts`), so a stored call's handles are found in either argument form.
_REFERENCE = "download_url"
_FILE_ID = "file_id"
_SELECTED = "selected_file_id"
_FILE_PARAMETERS = "openai/fileParams"
_CHUNK = 1024 * 1024


def is_handle(value: object) -> bool:
    return isinstance(value, str) and value.startswith(SCHEME)


# --------------------------------------------------------------------------- a save's staged files


@dataclass(frozen=True, slots=True)
class Waiting:
    """One unstored staged file of a save, waiting for the save's exit to keep or release it."""

    #: The file handle's `download_url` as the call sent it.
    reference: str
    path: Path
    size: int
    sha256: str
    content_type: str | None
    filename: str
    #: How the command releases the file: a held upload goes back to its hold, fetched bytes go.
    release: Callable[[], None]
    #: The upload status record of the ticket the file was held from, if any.
    status: str | None = None
    #: The ownership fields of the hold the file was claimed from, if any: the kept save names itself to a redeem of
    #: that hold. Outside the hash, because a mapping has none and the exit takes its files as a set.
    hold: Mapping[str, str] | None = field(default=None, hash=False)
    #: An unstaged hold needs its claim lock at placement and a hash of the linked bytes.
    unstaged: bool = False


@dataclass(frozen=True, slots=True)
class Stored:
    """One staged file of a save that its command stored."""

    #: The file handle's `download_url` as the call sent it.
    reference: str
    sha256: str
    #: Where the file is now: its `file_id`, `ref` and `path`, as the command's receipt names them.
    receipt: Mapping[str, Any]


class _Deferral:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open = True
        self._waiting: list[Waiting] = []
        self._stored: list[Stored] = []

    def add(self, file: Waiting) -> bool:
        with self._lock:
            if self._open:
                self._waiting.append(file)
            return self._open

    def note(self, file: Stored) -> None:
        with self._lock:
            if self._open:
                self._stored.append(file)

    def files(self) -> list[Waiting]:
        with self._lock:
            return list(self._waiting)

    def stored(self) -> list[Stored]:
        with self._lock:
            return list(self._stored)

    def take(self, files: set[Waiting]) -> bool:
        with self._lock:
            if not files.issubset(self._waiting):
                return False
            self._waiting = [file for file in self._waiting if file not in files]
            return True

    def close(self) -> list[Waiting]:
        # A command still running past its caller's exit releases its files itself from here on.
        with self._lock:
            self._open = False
            left, self._waiting = self._waiting, []
        return left


_DEFERRAL: ContextVar[_Deferral | None] = ContextVar("kept_files_deferral", default=None)


@contextmanager
def deferral() -> Iterator[None]:
    """Hold back the release of a save's unstored staged files until its exit is known."""
    held = _Deferral()
    token = _DEFERRAL.set(held)
    try:
        yield
    finally:
        _DEFERRAL.reset(token)
        for file in held.close():
            _release(file)


def defer(file: Waiting) -> bool:
    """Leave one unstored staged file to the save's exit; False where no save waits for it."""
    held = _DEFERRAL.get()
    return held is not None and held.add(file)


def note_stored(file: Stored) -> None:
    """Record one stored file of the save whose exit is not known yet."""
    held = _DEFERRAL.get()
    if held is not None:
        held.note(file)


def waiting() -> list[Waiting]:
    """The unstored staged files of the save whose exit runs now."""
    held = _DEFERRAL.get()
    return [] if held is None else held.files()


def stored() -> list[Stored]:
    """The stored files of the save whose exit runs now."""
    held = _DEFERRAL.get()
    return [] if held is None else held.stored()


@dataclass(frozen=True, slots=True)
class FileParameters:
    """A stored form's declared handle lists and the path of its transcriptions."""

    handles: tuple[str, ...]
    transcriptions: tuple[str, ...] = ()


def parameters(command: str, form: str, tool: str | None) -> FileParameters:
    """Read the file declarations from the same command or tool that received the call."""
    from . import commands
    from .command_surface import resolve_command

    leaf = resolve_command(command, commands.PRODUCT_COMMANDS)
    if leaf is None:
        return FileParameters(())
    transcriptions = ("transcriptions",) if any(param.name == "transcriptions" for param in leaf.params) else ()
    if form == "leaf":
        return FileParameters(leaf.mcp_meta.get(_FILE_PARAMETERS, ()), transcriptions)

    from .public_surface import typed_tool

    wire = typed_tool(tool)
    if wire is None:
        return FileParameters(())
    handles = wire.meta.get(_FILE_PARAMETERS, ())
    names = tuple(name for name in handles if isinstance(name, str)) if isinstance(handles, (tuple, list)) else ()
    if transcriptions and "transcriptions" not in wire.model.model_fields:
        bag = next((route.bag for route in wire.routes if route.command == leaf.name), None)
        transcriptions = (bag, "transcriptions") if bag else ()
    return FileParameters(names, transcriptions)


def _file_lists(arguments: Mapping[str, Any], declared: FileParameters) -> Iterator[tuple[str, list[Any]]]:
    for name in declared.handles:
        if isinstance(files := arguments.get(name), list):
            yield name, files


def files_sent(arguments: Mapping[str, Any], declared: FileParameters) -> list[Any]:
    """The handle of every file that the call `arguments` stores: an adoption stores only the one that it selects.

    A leaf call names its adoption itself. A tool call names it in the bag that also holds its transcriptions.
    """
    files = [item for _, items in _file_lists(arguments, declared) for item in items]
    bag = arguments.get(declared.transcriptions[0]) if len(declared.transcriptions) > 1 else arguments
    if not isinstance(adoption := bag.get("adoption") if isinstance(bag, Mapping) else None, Mapping):
        return files
    selected = str(adoption.get(_SELECTED)).strip()
    return [item for item in files if isinstance(item, Mapping) and str(item.get(_FILE_ID)).strip() == selected]


def unstaged_holds(
    vault_root: Path, arguments: Mapping[str, Any], declared: FileParameters,
) -> list[Waiting]:
    """Use only the current request's access to still-live, unclaimed holds."""
    from . import held_uploads

    seen = {file.reference for file in (*waiting(), *stored())}
    found = []
    for item in files_sent(arguments, declared):
        reference = item.get(_REFERENCE) if isinstance(item, Mapping) else None
        if not held_uploads.is_held_reference(reference) or reference in seen:
            continue
        seen.add(reference)
        if (held := held_uploads.pin_source(vault_root, reference)) is not None:
            found.append(Waiting(reference, held.path, held.size, held.sha256, held.content_type, held.filename,
                                 lambda: None, held.record.get("status"), held_uploads.owner_fields(held.record),
                                 unstaged=True))
    return found


def sends_every_pin(arguments: Mapping[str, Any], vault_root: Path, file_states: str | None, stored: frozenset[str],
                    declared: FileParameters) -> bool:
    """Whether `arguments` send every pinned file of a kept row, by its handle or by its bytes, which are in `stored`."""
    sent = {item.get(_REFERENCE) for item in files_sent(arguments, declared) if isinstance(item, Mapping)}
    if not (left := {SCHEME + pin_id for pin_id in pinned_ids(file_states)} - sent):
        return True
    kept = kept_contents(vault_root, file_states)
    return kept is not None and all(stored.issuperset(kept[handle]) for handle in left)


def identity(
    arguments: Mapping[str, Any], declared: FileParameters, *, unstaged: Sequence[Waiting] = (),
) -> dict[str, Any] | None:
    """`arguments` with each staged file named by its bytes; None when they name no staged file.

    A retry sends a new link or the same handle for the same bytes, so the bytes identify the file.
    """
    held = _DEFERRAL.get()
    staged = () if held is None else (*held.files(), *held.stored())
    named, used = _replaced(arguments, _contents((*staged, *unstaged)), declared)
    return named if used else None


#: The bytes of a save's files as `sha256:<digest>`, by the reference under which the call names each file.
Contents = Mapping[str, list[str]]


def stored_contents() -> Contents:
    """The bytes of the files that the save whose exit runs now stored, or found stored already."""
    return _contents(stored())


def all_bytes(contents: Contents) -> frozenset[str]:
    """The bytes of every file of `contents`, whatever its reference."""
    return frozenset(data for named in contents.values() for data in named)


def _contents(files: Iterable[Waiting | Stored]) -> Contents:
    contents: dict[str, list[str]] = {}
    for file in files:
        contents.setdefault(file.reference, []).append("sha256:" + file.sha256)
    return contents


def kept_contents(vault_root: Path, file_states: str | None) -> Contents | None:
    """The bytes of a kept row's pinned files; None where the record of one cannot be read."""
    contents: dict[str, list[str]] = {}
    for pin_id in pinned_ids(file_states):
        try:
            record = json.loads((_store(vault_root) / f"{pin_id}.json").read_text(encoding="utf-8"))
            contents[SCHEME + pin_id] = ["sha256:" + record["sha256"]]
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return contents


def by_contents(arguments: Mapping[str, Any], contents: Contents, declared: FileParameters) -> dict[str, Any]:
    """The leaf call `arguments` with each file of `contents` named by its bytes: no link, no name, and no file id.

    A transcription and an adoption name their file by that id, so they name the bytes here too. Both lists are
    sorted: the order in which a call sends its files saves nothing.
    """
    written, used = _replaced(arguments, contents, declared)
    named: dict[str, str] = {}
    for name, items in _file_lists(written, declared):
        by_bytes = []
        for item in items:
            if isinstance(item, Mapping) and item.get(_REFERENCE) in used:
                named[str(item.get(_FILE_ID)).strip()] = item = item[_REFERENCE]
            by_bytes.append(item)
        written[name] = sorted(by_bytes, key=str)
    for name in declared.transcriptions:
        if isinstance(items := written.get(name), list):
            written[name] = sorted((
                {**item, _FILE_ID: named.get(str(item[_FILE_ID]).strip(), item[_FILE_ID])}
                if isinstance(item, Mapping) and _FILE_ID in item else item for item in items), key=str)
    if isinstance(adoption := written.get("adoption"), Mapping) and _SELECTED in adoption:
        written["adoption"] = {**adoption, _SELECTED: named.get(str(adoption[_SELECTED]).strip(), adoption[_SELECTED])}
    return written


def with_no_more_files(landed: Mapping[str, Any], kept: Mapping[str, Any], declared: FileParameters) -> dict[str, Any]:
    """`landed` without the files that `kept` does not name, both named by their bytes: one more file loses nothing."""
    lists = {name: items for name, items in _file_lists(landed, declared)}
    lists |= {name: items for name in declared.transcriptions if isinstance(items := landed.get(name), list)}
    return {**landed, **{name: [item for item in items if item in kept[name]]
                         for name, items in lists.items() if isinstance(kept.get(name), list)}}


def _release(file: Waiting) -> None:
    try:
        file.release()
    except Exception:  # noqa: BLE001 - one file's release never stops the others
        log.debug("a staged file could not be released", exc_info=True)


# --------------------------------------------------------------------------- pinning


@dataclass(frozen=True, slots=True)
class Pin:
    id: str
    file: Waiting


@dataclass(frozen=True, slots=True)
class Pinning:
    """The files that a kept row takes, and the stored call that names them."""

    pins: tuple[Pin, ...]
    #: The stored call, each pinned file's reference replaced by its handle.
    arguments: dict[str, Any]

    @property
    def size(self) -> int:
        return sum(pin.file.size for pin in self.pins)

    def states(self) -> list[dict[str, Any]]:
        """The row's `file_states`: each pinned file's id and size."""
        return [{"state": "pinned", "pin": pin.id, "size": pin.file.size} for pin in self.pins]


def plan(arguments: Mapping[str, Any], files: Sequence[Waiting], declared: FileParameters) -> Pinning | None:
    """The pins of `files` that `arguments` name; None when it names none of them."""
    pins = [Pin(secrets.token_hex(16), file) for file in files]
    handles: dict[str, list[str]] = {}
    for pin in pins:
        handles.setdefault(pin.file.reference, []).append(SCHEME + pin.id)
    stored, named = _replaced(arguments, handles, declared)
    if not named:
        return None
    taken = tuple(pin for pin in pins if SCHEME + pin.id in named)
    return Pinning(taken, stored)


@contextmanager
def holding(pinning: Pinning) -> Iterator[bool]:
    """Keep the original stages until the keeper finishes, even if its caller already left."""
    files = {pin.file for pin in pinning.pins if not pin.file.unstaged}
    held = _DEFERRAL.get()
    taken = not files or (held is not None and held.take(files))
    try:
        yield taken
    finally:
        if taken:
            for file in files:
                _release(file)


def _replaced(arguments: Mapping[str, Any], references: Contents,
              declared: FileParameters) -> tuple[dict[str, Any], set[str]]:
    """Rename only declared handles, in their original order."""
    written = dict(arguments)
    left = {reference: list(names) for reference, names in references.items()}
    used: set[str] = set()
    for name, items in _file_lists(arguments, declared):
        edited = []
        for item in items:
            reference = item.get(_REFERENCE) if isinstance(item, Mapping) else None
            if isinstance(reference, str) and left.get(reference):
                renamed = left[reference].pop(0)
                edited.append({**item, _REFERENCE: renamed})
                used.add(renamed)
            else:
                edited.append(item)
        written[name] = edited
    return written, used


def without_stored(
    arguments: Mapping[str, Any], files: Sequence[Stored], declared: FileParameters,
) -> tuple[dict[str, Any], int]:
    """`arguments` without the stored `files`, and how many files the call named in all.

    A per-file argument that names a dropped file by its `file_id` goes with it: the call refuses
    one that names no file it sends.
    """
    written = dict(arguments)
    left: dict[str, int] = {}
    for file in files:
        left[file.reference] = left.get(file.reference, 0) + 1
    dropped: set[str] = set()
    total = 0

    for name, items in _file_lists(arguments, declared):
        kept = []
        for item in items:
            reference = item.get(_REFERENCE) if isinstance(item, Mapping) else None
            if isinstance(reference, str):
                total += 1
                if left.get(reference):
                    left[reference] -= 1
                    if isinstance(label := item.get(_FILE_ID), str):
                        dropped.add(label.strip())
                    continue
            kept.append(item)
        written[name] = kept

    if dropped and declared.transcriptions:
        bag = declared.transcriptions[0] if len(declared.transcriptions) == 2 else None
        enclosing = written.get(bag) if bag else written
        name = declared.transcriptions[-1]
        if isinstance(enclosing, Mapping) and isinstance(items := enclosing.get(name), list):
            transcriptions = [
                item for item in items if not (
                    isinstance(item, Mapping) and isinstance(label := item.get(_FILE_ID), str)
                    and label.strip() in dropped
                )
            ]
            if bag:
                written[bag] = {**enclosing, name: transcriptions}
            else:
                written[name] = transcriptions
    return written, total


def _store(vault_root: Path) -> Path:
    return private_state.store(vault_root, STORE_DIRNAME)


def place(vault_root: Path, intake_id: str, scope: str, pinning: Pinning, *, deadline: float) -> tuple[Pin, ...]:
    """Make each pin durable while the intake transaction still owns its publication."""
    from . import held_uploads

    _check_deadline(deadline)
    store = _store(vault_root)
    pending = store / "pending"
    pending.mkdir(mode=0o700, exist_ok=True)
    private_state.sync_directory(store)
    private_state.sync_directory(store.parent)
    ids = [pin.id for pin in pinning.pins]
    private_state.write_record(pending, intake_id, {"pins": ids}, temp_suffix=".part", durable=True)
    private_state.sync_directory(pending)
    placed = []
    try:
        for kept in pinning.pins:
            _check_deadline(deadline)
            file = kept.file
            payload = store / f"{kept.id}.bin"
            if file.unstaged:
                try:
                    held_uploads.link_pin(vault_root, file.reference, payload, size=file.size,
                                          sha256=file.sha256, deadline=deadline)
                    _verify_pin(payload, file, deadline)
                except (OSError, Timeout):
                    payload.unlink(missing_ok=True)
                    continue
            else:
                _place(file, payload, deadline=deadline)
            with payload.open("r+b") as durable:
                if os.fstat(durable.fileno()).st_size != file.size:
                    raise OSError("the kept file differs from its stage")
                os.fsync(durable.fileno())
            record = {
                "row": intake_id, "scope": scope, "size": file.size, "sha256": file.sha256,
                "content_type": file.content_type, "filename": file.filename,
            }
            if file.status is not None:
                record["status"] = file.status
            with private_state.stage_record(pending, intake_id, record, temp_suffix=".part", durable=True) as metadata:
                os.replace(metadata, store / f"{kept.id}.json")
            placed.append(kept)
        private_state.sync_directory(store)
        _check_deadline(deadline)
    except Exception:
        _discard_pending(store, intake_id, ids)
        raise
    return tuple(placed)


def _verify_pin(payload: Path, file: Waiting, deadline: float) -> None:
    digest = hashlib.sha256()
    with payload.open("rb") as source:
        if os.fstat(source.fileno()).st_size != file.size:
            raise OSError("the kept file differs from its hold")
        while chunk := source.read(_CHUNK):
            _check_deadline(deadline)
            digest.update(chunk)
    if digest.hexdigest() != file.sha256:
        raise OSError("the kept file differs from its hold")


def published(vault_root: Path, intake_id: str, pinning: Pinning) -> None:
    """Finish the pin records and report ticket custody after the row committed."""
    from . import held_uploads, upload_handoff, write_intake

    try:
        pending = _store(vault_root) / "pending"
    except OSError:
        return  # the sweep can finish the pending records
    private_state.remove(pending / f"{intake_id}.json")
    ref = write_intake.ref_for(intake_id)
    for kept in pinning.pins:
        if kept.file.status is not None:
            upload_handoff.mark_kept(vault_root, kept.file.status, ref)
        if kept.file.hold is not None:
            held_uploads.note_kept(vault_root, kept.file.reference, owner=kept.file.hold, pin=kept.id, ref=ref)


def keeps(vault_root: Path, pin_id: str) -> bool:
    """Whether a kept save still holds the pinned file `pin_id`: its record is there until the save releases it."""
    if _ID.fullmatch(pin_id) is None:
        return False
    try:
        return (_store(vault_root) / f"{pin_id}.json").is_file()
    except OSError:
        return False


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise TimeoutError("the kept file could not be placed within the keeper's bound")


def _place(file: Waiting, payload: Path, *, deadline: float) -> None:
    """A second name for the staged bytes, which nothing rewrites; else a copy of them."""
    try:
        os.link(file.path, payload)
        return
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP):
            raise
    # Fetched bytes may be staged on another filesystem than the private state.
    part = payload.with_suffix(".part")
    try:
        digest = hashlib.sha256()
        with file.path.open("rb") as source, part.open("xb") as target:
            while chunk := source.read(_CHUNK):
                _check_deadline(deadline)
                target.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != file.sha256:
            raise OSError("the kept file differs from its stage")
        os.replace(part, payload)
    finally:
        private_state.remove(part)


def _discard_pending(store: Path, row: str, unowned: Iterable[str]) -> None:
    """Discard our copies and remove the recovery record once they are gone."""
    try:
        for key in unowned:
            (store / f"{key}.json").unlink(missing_ok=True)
            (store / f"{key}.bin").unlink(missing_ok=True)
            (store / f"{key}.part").unlink(missing_ok=True)
        (store / "pending" / f"{row}.json").unlink(missing_ok=True)
    except OSError:
        log.debug("a pending pin still needs cleanup", exc_info=True)


def sweep_pending(vault_root: Path, *, limit: int, deadline: float) -> None:
    """Reclaim a bounded batch interrupted between file placement and publication."""
    from . import write_intake
    from .state_paths import vault_state_dir

    store = vault_state_dir(vault_root) / STORE_DIRNAME
    pending = store / "pending"
    try:
        with os.scandir(pending) as entries:
            batch = tuple(entry.name for entry in islice(entries, limit))
    except FileNotFoundError:
        return
    if not batch:
        return
    # Placement holds this same lock. While we hold it, a missing owner cannot still publish.
    with write_intake._write(vault_root, deadline=deadline, work_deadline=deadline) as conn:  # noqa: SLF001
        preparations = {}
        for name in batch:
            row, _, suffix = name.partition(".")
            if _ID.fullmatch(row) is None:
                continue
            entry = pending / name
            if suffix == "json":
                try:
                    ids = json.loads(entry.read_text(encoding="utf-8"))["pins"]
                except (FileNotFoundError, ValueError, TypeError, KeyError):
                    continue
                if isinstance(ids, list) and all(isinstance(key, str) and _ID.fullmatch(key) for key in ids):
                    preparations[row] = ids
            elif suffix.endswith(".part"):
                private_state.remove(entry)
        if not preparations:
            return
        marks = ",".join("?" for _ in preparations)
        live = {
            row["id"]: set(pinned_ids(row["file_states"]))
            for row in conn.execute(f"SELECT id, file_states FROM intake WHERE id IN ({marks})", tuple(preparations))
        }
        for row, ids in preparations.items():
            _discard_pending(store, row, (key for key in ids if key not in live.get(row, ())))


# --------------------------------------------------------------------------- redeem and release


class Unavailable(Exception):
    """The handle names no file that this redeem may use."""


@dataclass(frozen=True, slots=True)
class Resolved:
    id: str
    path: Path
    size: int
    sha256: str
    content_type: str | None
    filename: str
    status: str | None = None


_REDEEMING: ContextVar[tuple[str, frozenset[str]] | None] = ContextVar(
    "kept_files_redeeming", default=None
)


@contextmanager
def redeeming(scope: str, ids: Iterable[str]) -> Iterator[None]:
    """Let the call that a redeem dispatches resolve its own row's pinned files, and no others."""
    token = _REDEEMING.set((scope, frozenset(ids)))
    try:
        yield
    finally:
        _REDEEMING.reset(token)


def resolve(vault_root: Path, reference: str) -> Resolved:
    """The pinned file `reference` names, for the redeem that runs now; its bytes are checked."""
    pin_id = reference[len(SCHEME):] if is_handle(reference) else ""
    allowed = _REDEEMING.get()
    if allowed is None or pin_id not in allowed[1] or _ID.fullmatch(pin_id) is None:
        raise Unavailable
    store = _store(vault_root)
    try:
        record = json.loads((store / f"{pin_id}.json").read_text(encoding="utf-8"))
        if record["scope"] != allowed[0]:
            raise Unavailable
        payload = store / f"{pin_id}.bin"
        digest = hashlib.sha256()
        size = 0
        with payload.open("rb") as source:
            while chunk := source.read(_CHUNK):
                size += len(chunk)
                digest.update(chunk)
    except (OSError, ValueError, KeyError, TypeError):
        raise Unavailable from None
    if size != record.get("size") or digest.hexdigest() != record.get("sha256"):
        raise Unavailable
    status = record.get("status")
    return Resolved(pin_id, payload, size, digest.hexdigest(), record.get("content_type") or None,
                    str(record.get("filename") or ""), status if isinstance(status, str) else None)


def held_by(conn: sqlite3.Connection, *intake_ids: str) -> tuple[str, ...]:
    """The pinned files of the named rows, read inside the caller's transaction."""
    if not intake_ids:
        return ()
    marks = ", ".join("?" for _ in intake_ids)
    try:
        rows = conn.execute(f"SELECT file_states FROM intake WHERE id IN ({marks})", intake_ids).fetchall()
    except sqlite3.OperationalError:
        return ()  # a store from before kept rows pins nothing
    return tuple(pin for row in rows for pin in pinned_ids(row[0]))


def upload_custody(
    vault_root: Path, ref: str, *, arrival: bool = False,
) -> Literal["kept", "missing", "saved", "unknown"]:
    """Read whether a kept save still holds the single file of its parts upload."""
    from . import context_refs, write_intake, write_intake_kept
    from .cli_ops import OpError
    from .state_paths import vault_state_dir

    intake_id = context_refs.parse_ref(ref, write_intake.NAMESPACE)
    if intake_id is None:
        return "unknown"
    try:
        with write_intake._bounded_receipt_snapshot(vault_root) as conn:  # noqa: SLF001 - point read on the pin owner
            row = conn.execute("SELECT state, file_states FROM intake WHERE id = ?", (intake_id,)).fetchone()
        if row is None:
            return "missing"
        if arrival and row["state"] == write_intake.APPLIED:
            return "saved"
        if arrival and names_to_attach(states(row["file_states"])):
            return "missing"
        # A redeem may substitute another file. Only a receipt bound to this upload can prove it was saved.
        if row["state"] not in (write_intake_kept.KEPT, write_intake.FAILED):  # nosemgrep: ep-word-membership -- intake states
            return "unknown"
        store = vault_state_dir(vault_root) / STORE_DIRNAME
        # A discarded row can leave orphan bytes. Check the row before inspecting its pin.
        for pin_id in pinned_ids(row["file_states"]):
            if _ID.fullmatch(pin_id):
                try:
                    mode = (store / f"{pin_id}.bin").lstat().st_mode
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(mode):
                    return "kept"
        # A pin can be released after this snapshot by a redeem that updates the upload's own status.
        return "unknown"
    except (OSError, sqlite3.Error, ValueError, RuntimeError, OpError):
        return "unknown"


def drop(conn: sqlite3.Connection, intake_id: str) -> tuple[str, ...]:
    """Clear the pinned files of a row that stays, inside the caller's transaction.

    Returns the ids to `release` once that transaction commits: a stop in between leaves the bytes
    and never a row that names a released file.
    """
    ids = held_by(conn, intake_id)
    if ids:
        conn.execute(
            "UPDATE intake SET file_states = NULL, pinned_bytes = 0 WHERE id = ?", (intake_id,)
        )
    return ids


def states(file_states: str | None) -> list[Mapping[str, Any]]:
    """A row's `file_states`, read leniently: a value it cannot read names no file."""
    try:
        values = json.loads(file_states) if file_states else []
    except ValueError:
        return []
    if not isinstance(values, list):
        return []
    return [value for value in values if isinstance(value, Mapping)]


def pinned_ids(file_states: str | None) -> tuple[str, ...]:
    return tuple(
        str(state["pin"]) for state in states(file_states)
        if state.get("state") == "pinned" and state.get("pin")
    )


def saved_before(file_states: str | None) -> list[dict[str, Any]]:
    """The files of a partly saved row that its first attempt stored, as receipts name them."""
    return [{key: value for key, value in state.items() if key != "state"}
            for state in states(file_states) if state.get("state") == "stored"]


def release(vault_root: Path, ids: Iterable[str]) -> None:
    """Remove pinned files whose row no longer keeps them. Never raises."""
    ids = [pin_id for pin_id in ids if _ID.fullmatch(pin_id)]
    if not ids:
        return
    try:
        store = _store(vault_root)
    except OSError:
        return
    for pin_id in ids:
        private_state.remove(store / f"{pin_id}.bin", store / f"{pin_id}.json")


# --------------------------------------------------------------------------- links never staged

#: The state of a file whose link its row dropped at the grace end: its bytes were never staged.
LINK_DROPPED = "link_dropped"


def _fetched_link(value: Any) -> bool:
    """A file reference that the call would fetch: neither a held upload nor a pinned file."""
    from .held_uploads import is_held_reference

    return isinstance(value, str) and not is_held_reference(value) and not is_handle(value)


def names_link(arguments: Mapping[str, Any], declared: FileParameters) -> bool:
    """Whether a kept row's stored call names a file by a link that it would fetch.

    A staged file is pinned by then, so such a link's bytes were never staged.
    """
    return any(isinstance(item, Mapping) and _fetched_link(item.get(_REFERENCE))
               for _, items in _file_lists(arguments, declared) for item in items)


def without_links(arguments: Mapping[str, Any], declared: FileParameters) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """`arguments` with each fetched link removed from its file, and each such file's state."""
    return _without_refs(arguments, declared, lambda item: _fetched_link(item.get(_REFERENCE)))


def without_unpinned(
    arguments: Mapping[str, Any], declared: FileParameters, missing_pins: set[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Remove an unowned or unavailable handle, retaining only the sender's own file names."""
    from .held_uploads import is_held_reference

    sent = files_sent(arguments, declared)
    written, dropped = _without_refs(arguments, declared, lambda item: (
        item in sent and (is_held_reference(reference := item.get(_REFERENCE))
                          or isinstance(reference, str) and reference in missing_pins)
    ))
    return written, [{**item, "held_upload": True} for item in dropped]


def _without_refs(
    arguments: Mapping[str, Any], declared: FileParameters, drop: Callable[[Mapping[str, Any]], bool],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    written = dict(arguments)
    dropped: list[dict[str, Any]] = []
    for name, items in _file_lists(arguments, declared):
        edited = []
        for item in items:
            if isinstance(item, Mapping) and drop(item):
                dropped.append({"state": LINK_DROPPED, **{
                    key: item[key] for key in (_FILE_ID, "file_name") if key in item}})
                edited.append({key: value for key, value in item.items() if key != _REFERENCE})
            else:
                edited.append(item)
        written[name] = edited
    return written, dropped


def names_to_attach(dropped: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    return tuple(str(item.get("file_name") or item.get(_FILE_ID) or "an unnamed file")
                 for item in dropped if item.get("held_upload"))


def unattached(
    arguments: Mapping[str, Any], file_states: str | None, declared: FileParameters,
) -> tuple[list[str], list[Any]]:
    """The files whose link the row dropped and that `arguments` still send without one, by name,
    and every file handle that `arguments` send, as a redeem's `overrides` would repeat them."""
    dropped = {str(state.get(_FILE_ID) or state.get("file_name")): state for state in states(file_states)
               if state.get("state") == LINK_DROPPED}
    if not dropped:
        return [], []
    missing: list[str] = []
    handles: list[Any] = []
    for _, items in _file_lists(arguments, declared):
        for item in items:
            if isinstance(item, Mapping):
                handles.append(item)
                state = dropped.get(str(item.get(_FILE_ID) or item.get("file_name")))
                if state is not None and _REFERENCE not in item:
                    missing.append(str(state.get("file_name") or item.get(_FILE_ID) or "an unnamed file"))
    return missing, handles
