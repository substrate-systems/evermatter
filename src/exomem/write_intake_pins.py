"""Pinned files: a kept save's staged bytes, held with its row until it is applied or dismissed.

A covered save that staged a fetched or held file and then did not land keeps the file with its
kept row (OpenSpec keep-every-write-attempt, design decision 13). The bytes move into this private
store, outside the session holds' quota, binding and sweep, and the row's stored call names each
file by a `pinned:<id>` handle. Only a redeem of that row resolves the handle, after the row's
scope check. The row's redeem, its landing or its dismissal releases the files.

A covered save's unstored staged files wait for its exit (`deferral`). The kept row of that exit
links or copies the ones it keeps into the store; every file is then released as the command would
have released it, so a held upload goes back to its hold and a plain retry still finds it. The row
is written before the bytes are pinned, so a stop between the two leaves a handle that names no
file, which a redeem answers by asking for the file again, never bytes that no row names.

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
import shutil
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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

    def take(self, file: Waiting) -> bool:
        with self._lock:
            if file not in self._waiting:
                return False
            self._waiting.remove(file)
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


def identity(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    """`arguments` with each staged file named by its bytes; None when they name no staged file.

    A retry sends a new link or the same handle for the same bytes, so the bytes identify the file.
    """
    held = _DEFERRAL.get()
    if held is None:
        return None
    contents: dict[str, list[str]] = {}
    for file in (*held.files(), *held.stored()):
        contents.setdefault(file.reference, []).append("sha256:" + file.sha256)
    named, used = _replaced(arguments, contents)
    return named if used else None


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


def plan(arguments: Mapping[str, Any], files: Sequence[Waiting]) -> Pinning | None:
    """The pins of `files` that `arguments` name; None when it names none of them."""
    pins = [Pin(secrets.token_hex(16), file) for file in files]
    handles: dict[str, list[str]] = {}
    for pin in pins:
        handles.setdefault(pin.file.reference, []).append(SCHEME + pin.id)
    stored, named = _replaced(arguments, handles)
    if not named:
        return None
    taken = tuple(pin for pin in pins if SCHEME + pin.id in named)
    return Pinning(taken, stored)


def _replaced(value: Any, references: Mapping[str, list[str]]) -> tuple[Any, set[str]]:
    """`value` with each file handle whose reference is in `references` renamed, in order."""
    left = {reference: list(names) for reference, names in references.items()}
    used: set[str] = set()

    def walk(item: Any) -> Any:
        if isinstance(item, Mapping):
            out = {key: walk(child) for key, child in item.items()}
            reference = item.get(_REFERENCE)
            if isinstance(reference, str) and left.get(reference):
                out[_REFERENCE] = left[reference].pop(0)
                used.add(out[_REFERENCE])
            return out
        if isinstance(item, list):
            return [walk(child) for child in item]
        return item

    return walk(value), used


#: The file handle field that a capture's other per-file arguments (its transcriptions) name a file
#: by, from the same file handle protocol.
_FILE_ID = "file_id"


def without_stored(
    arguments: Mapping[str, Any], files: Sequence[Stored]
) -> tuple[dict[str, Any], int]:
    """`arguments` without the stored `files`, and how many files the call named in all.

    A per-file argument that names a dropped file by its `file_id` goes with it: the call refuses
    one that names no file it sends.
    """
    left: dict[str, int] = {}
    for file in files:
        left[file.reference] = left.get(file.reference, 0) + 1
    dropped: set[str] = set()
    total = 0

    def handles(item: Any) -> Any:
        nonlocal total
        if isinstance(item, Mapping):
            total += isinstance(item.get(_REFERENCE), str)
            return {key: handles(child) for key, child in item.items()}
        if isinstance(item, list):
            kept = []
            for child in item:
                reference = child.get(_REFERENCE) if isinstance(child, Mapping) else None
                if isinstance(reference, str) and left.get(reference):
                    left[reference] -= 1
                    total += 1
                    if isinstance(child.get(_FILE_ID), str):
                        dropped.add(child[_FILE_ID])
                    continue
                kept.append(handles(child))
            return kept
        return item

    def named(item: Any) -> Any:
        if isinstance(item, Mapping):
            return {key: named(child) for key, child in item.items()}
        if isinstance(item, list):
            return [named(child) for child in item
                    if not (isinstance(child, Mapping) and _REFERENCE not in child
                            and child.get(_FILE_ID) in dropped)]
        return item

    return named(handles(arguments)), total


def _store(vault_root: Path) -> Path:
    return private_state.store(vault_root, STORE_DIRNAME)


def pin(vault_root: Path, intake_id: str, scope: str, pinning: Pinning) -> None:
    """Link or copy each pinned file into the store, for the row `intake_id`. Never raises.

    Each file is then released as its command would have released it. A file that cannot be pinned
    leaves the row's handle naming nothing, and a redeem asks for the file again.
    """
    from . import write_intake

    held = _DEFERRAL.get()
    try:
        store = _store(vault_root)
    except OSError:
        log.warning("kept files could not be pinned: their store is unavailable", exc_info=True)
        return
    for kept in pinning.pins:
        if held is not None and not held.take(kept.file):
            continue
        payload = store / f"{kept.id}.bin"
        try:
            _place(kept.file.path, payload)
            private_state.write_record(store, kept.id, {
                "row": intake_id, "scope": scope, "size": kept.file.size,
                "sha256": kept.file.sha256,
                "content_type": kept.file.content_type, "filename": kept.file.filename,
            }, temp_suffix=".part")
        except OSError:
            log.warning("a kept file could not be pinned", exc_info=True)
            private_state.remove(payload)
        else:
            if kept.file.status is not None:
                from . import upload_handoff

                ref = write_intake.ref_for(intake_id)
                upload_handoff.mark_kept(vault_root, kept.file.status, ref)
        _release(kept.file)


def _place(source: Path, payload: Path) -> None:
    """A second name for the staged bytes, which nothing rewrites; else a copy of them."""
    try:
        os.link(source, payload)
        return
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP):
            raise
    # Fetched bytes may be staged on another filesystem than the private state.
    part = payload.with_suffix(".part")
    try:
        shutil.copyfile(source, part)
        os.replace(part, payload)
    finally:
        private_state.remove(part)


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
    return Resolved(pin_id, payload, size, digest.hexdigest(), record.get("content_type") or None,
                    str(record.get("filename") or ""))


def held_by(conn: sqlite3.Connection, intake_id: str) -> tuple[str, ...]:
    """The pinned files of the row `intake_id`, read inside the caller's transaction."""
    try:
        row = conn.execute("SELECT file_states FROM intake WHERE id = ?", (intake_id,)).fetchone()
    except sqlite3.OperationalError:
        return ()  # a store from before kept rows pins nothing
    return pinned_ids(row[0] if row is not None else None)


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


def names_link(arguments: Any) -> bool:
    """Whether a kept row's stored call names a file by a link that it would fetch.

    A staged file is pinned by then, so such a link's bytes were never staged.
    """
    if isinstance(arguments, Mapping):
        return _fetched_link(arguments.get(_REFERENCE)) or any(
            names_link(value) for value in arguments.values())
    if isinstance(arguments, list):
        return any(names_link(value) for value in arguments)
    return False


def without_links(arguments: Any) -> tuple[Any, list[dict[str, Any]]]:
    """`arguments` with each fetched link removed from its file, and each such file's state."""
    dropped: list[dict[str, Any]] = []

    def walk(value: Any) -> Any:
        if isinstance(value, Mapping):
            if _fetched_link(value.get(_REFERENCE)):
                dropped.append({"state": LINK_DROPPED, **{
                    key: value[key] for key in (_FILE_ID, "file_name") if key in value}})
                return {key: child for key, child in value.items() if key != _REFERENCE}
            return {key: walk(child) for key, child in value.items()}
        if isinstance(value, list):
            return [walk(child) for child in value]
        return value

    return walk(arguments), dropped


def unattached(arguments: Any, file_states: str | None) -> tuple[list[str], list[Any]]:
    """The files whose link the row dropped and that `arguments` still send without one, by name,
    and every file handle that `arguments` send, as a redeem's `overrides` would repeat them."""
    dropped = {str(state.get(_FILE_ID)): state for state in states(file_states)
               if state.get("state") == LINK_DROPPED}
    missing: list[str] = []
    handles: list[Any] = []

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            if _FILE_ID in value:
                handles.append(value)
            state = dropped.get(str(value.get(_FILE_ID)))
            if state is not None and _REFERENCE not in value:
                missing.append(str(state.get("file_name") or value.get(_FILE_ID)))
                return
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    if dropped:
        walk(arguments)
    return missing, handles
