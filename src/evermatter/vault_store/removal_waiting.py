"""The steps for what waits outside the store with a removed Source in hand (OpenSpec remove-saved-source, D4).

A waiting save, an upload or a link job carries the Source when a digest, its saved address or its own reference says
so, and never because of words in its text. One that the service accepted after the removal is the owner's change of
mind and stays.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from . import path_keys
from .removal_work import _IN_USE, Task, Unfinished, truncate

#: How long a step waits for the lock of one upload store. A longer one is asked again in the next pass.
LOCK_SECONDS = 5.0


def _removed(task: Task):
    from .. import memory_refs, write_intake_removal

    work = task.marker.work
    with task.read() as conn:
        names = json.loads(task.binds(conn)["names"])
    return write_intake_removal.Removed(
        at=task.marker.removed_at,
        ids=frozenset(filter(None, map(memory_refs.normalize_id, task.identities))),
        paths=frozenset(map(path_keys.key, task.pages)),
        names=frozenset(names),
        addresses=frozenset(work.get("addresses", ())),
        contents=frozenset((*work.get("payloads", ()), *(sha256 for _, sha256 in task.originals))),
        captures=frozenset(work.get("captures", ())),
    )


# --------------------------------------------------------------------------------------------------- waiting saves


def saves(task: Task) -> None:
    """Close each queued, failed or kept save that carries the Source, with its files, and clean the queue's log."""
    from .. import write_intake, write_intake_removal

    removed = _removed(task)
    try:
        write_intake_removal.close(task.root, removed)
    except write_intake_removal.StillApplied:
        raise Unfinished("a save that carries it is being applied") from None
    if write_intake_removal.kept_files(task.root, removed):
        raise Unfinished("a file of a closed save is still in use")
    if not write_intake.store_path(task.root).is_file():
        return
    with closing(write_intake.connect(task.root, mode="write")) as conn:
        truncate(conn)


# --------------------------------------------------------------------------------------------------------- uploads


def uploads(task: Task) -> None:
    """Delete each upload of the removed file, and each ticket and status that names it."""
    from .. import held_uploads, upload_handoff

    removed = _removed(task)
    for store in _stores(task, held_uploads.STORE_DIRNAME):
        with _lock(store):
            for record, document in _records(store):
                if _digest(document.get("sha256")) in removed.contents and _began(record, document, removed.at):
                    _unlink(record.with_suffix(".bin"), record)
            # What a crashed hold or claim left has no record, so its bytes say what it is.
            for left in (*store.glob("*.part"), *store.glob("*.claimed-*")):
                if left.stat().st_mtime <= removed.at and _hash(left) in removed.contents:
                    _unlink(left)
    _sessions(task, removed)
    for store in _stores(task, upload_handoff.STORE_DIRNAME, upload_handoff._SOURCE_TICKET_STORE):  # noqa: SLF001
        with _lock(store):
            for record, document in _records(store):
                if record.stat().st_mtime <= removed.at and _brings(document, removed):
                    _unlink(record)
    for store in _stores(task, upload_handoff.STATUS_STORE_DIRNAME):
        with _lock(store):
            for record, document in _records(store):
                if any(name in text for text in _texts(document) for name in removed.names) or (
                    record.stat().st_mtime <= removed.at and _brings(document, removed)
                ):
                    _unlink(record)


def _sessions(task: Task, removed) -> None:
    from .. import upload_sessions

    busy = False
    for store in _stores(task, upload_sessions.STORE_DIRNAME, upload_sessions.SOURCE_STORE_DIRNAME):
        for folder in (store, store / upload_sessions._RECEIPTS_DIRNAME):  # noqa: SLF001
            for record, document in _records(folder):
                if document.get("created", 0) > removed.at or not (
                    _digest(document.get("sha256")) in removed.contents or _brings(document.get("target"), removed)
                    or any(name in text for text in _texts(document) for name in removed.names)
                ):
                    continue
                try:
                    with upload_sessions._session_lock(store, record.stem):  # noqa: SLF001
                        current = upload_sessions._read_record(store, record.stem, strict=True)  # noqa: SLF001
                        if current is not None and current.get("state") in (
                            upload_sessions.VERIFYING, upload_sessions.COMMITTING,
                        ):
                            busy = True
                            continue
                        upload_sessions._drop(store, record.stem, task.root)  # noqa: SLF001
                except Timeout:
                    busy = True
    if busy:
        raise Unfinished("an upload of the same file is being saved")


def _stores(task: Task, *names: str) -> Iterator[Path]:
    """The folders that are there. A removal makes none."""
    return (folder for name in names if (folder := task.state_dir / name).is_dir())


@contextmanager
def _lock(store: Path) -> Iterator[None]:
    """The lock under which the store's owner writes its records."""
    lock = FileLock(store / ".lock", timeout=LOCK_SECONDS)
    try:
        lock.acquire()
    except Timeout:
        raise Unfinished(_IN_USE) from None
    try:
        yield
    finally:
        lock.release()


def _records(folder: Path) -> Iterator[tuple[Path, dict[str, Any]]]:
    """Each readable JSON record. A damaged one names nothing, and its own store deletes it."""
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            continue
        if isinstance(document, dict):
            yield path, document


def _began(record: Path, document: Mapping[str, Any], at: float) -> bool:
    from .. import held_uploads

    expires = document.get("expires")
    started = expires - held_uploads.HOLD_TTL_SECONDS if isinstance(expires, int | float) else record.stat().st_mtime
    return started <= at


def _texts(value: Any) -> Iterator[str]:
    """Every text inside a JSON value, keys left out."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _brings(document: Any, removed) -> bool:
    """Whether a text inside the record is a digest, an address or a whole text of the removed Source."""
    from .. import duplicates
    from . import removal

    return any(
        _digest(text) in removed.contents or removed.content(text)
        or ((address := duplicates.canonical_url(text)) is not None and removal.digest(address) in removed.addresses)
        for text in _texts(document)
    )


def _digest(value: object) -> str:
    return str(value).removeprefix("sha256:").lower()


def _hash(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _unlink(*paths: Path) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


# ------------------------------------------------------------------------------------------------------- link jobs


def links(task: Task) -> None:
    """Delete the record, the bytes and the folder of each link job of the saved address, once its thread has ended.

    A job whose record is gone writes nothing more. Its lease lasts until its thread ends, and a dead owner's lease
    goes stale, so a fresh lease without a record is a job that still runs.
    """
    from .. import link_acquisition, link_comments, private_state

    removed = _removed(task)
    records, staging, bytes_of = (task.state_dir / name for name in (
        link_acquisition.RECORDS, link_acquisition.STAGING, link_comments.BYTES))
    for record, document in _records(records):
        if document.get("version") == link_acquisition.RECORD_VERSION and _of_source(document, removed):
            with link_acquisition._record_mutex(task.root, record.stem):  # noqa: SLF001
                # A save of the same video after the removal opens the record of its comments again.
                current = link_acquisition.read_record(task.root, record.stem)
                if current is not None and _of_source(current, removed):
                    _unlink(record)
                    link_acquisition.release(task.root, record.stem)
    ending = False
    for lease in records.glob("*.lease") if records.is_dir() else ():
        if not (records / f"{lease.stem}.json").exists():
            if link_acquisition.runs(task.root, lease.stem):
                ending = True
            else:
                _unlink(lease)
    if ending:
        raise Unfinished("a fetch of its address is ending")
    for mutex in records.glob("*.write.lock") if records.is_dir() else ():
        if not (records / f"{mutex.name.removesuffix('.write.lock')}.json").exists():
            _unlink(mutex)
    for kept in bytes_of.glob("*.bytes") if bytes_of.is_dir() else ():
        if not (records / f"{kept.stem}.json").exists():
            _unlink(kept)
    for scratch in staging.iterdir() if staging.is_dir() else ():
        # The folder's name starts with its job. A folder of a job that nothing runs is what a crash left.
        job_id = scratch.name.partition(link_acquisition.SCRATCH_MARK)[0]
        if not link_acquisition.runs(task.root, job_id):
            shutil.rmtree(scratch) if scratch.is_dir() and not scratch.is_symlink() else _unlink(scratch)
    if records.is_dir():
        private_state.sync_directory(records)


def _of_source(record: Mapping[str, Any], removed) -> bool:
    """Whether the job began before the removal and its address or its result is the removed Source."""
    from . import removal

    began = dt.datetime.fromisoformat(str(record["created_at"]).replace("Z", "+00:00")).timestamp()
    canonical = (record.get("request") or {}).get("canonical")
    return began <= removed.at and (
        (isinstance(canonical, str) and removal.digest(canonical) in removed.addresses)
        or any(name in text for key in ("source", "result", "page") for text in _texts(record.get(key))
               for name in removed.names)
    )
