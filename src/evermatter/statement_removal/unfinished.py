"""Uploads and downloaded links that ended nowhere yet: shown, deleted when marked, and else left to expire.

An upload that has ended keeps its record, because that record answers a repeat. Only its texts are replaced.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from .. import (
    held_uploads,
    link_acquisition,
    private_state,
    state_paths,
    upload_handoff,
    upload_sessions,
    upload_stage,
)
from .report import KEPT_LETTERS, Outcome, stays
from .wordings import Wordings

PLACE = "uploads_and_links"
#: As much of an upload's own text as a person needs to recognise it.
_SHOWN_BYTES = 64 * 1024
_UNMARKED = "nobody marked it; it stays until it expires"
_BUSY = "it is in use; call again when that has ended"


@dataclass(frozen=True)
class _Item:
    """One upload or link. ``delete`` is absent for one that has ended or that a live process still writes."""

    id: str
    record: dict[str, Any]
    shown: dict[str, Any]
    files: tuple[Path, ...] = ()
    delete: Callable[[], bool] | None = None
    #: Replaces the texts of a record that must stay; absent where only its expiry removes it.
    rewrite: Callable[[], bool] | None = None
    need: str = field(default=_BUSY)

    def held(self, wordings: Wordings, *, whole: bool = False) -> bool:
        """A file that cannot be read whole counts as one that may hold the words."""
        texts = wordings.stand_in if whole else wordings.holds
        return texts(self.record) or any(wordings.in_file(path, whole=whole) is not False for path in self.files)


def clean(root: Path, wordings: Wordings, *, marked: Collection[str] = ()) -> list[Outcome]:
    """Delete each marked item and show each other one that holds a wording. Without marks this only looks,
    except that the texts of ended uploads go."""
    outcomes = []
    for item in _items(root, wordings):
        chosen = item.id in marked and item.delete is not None
        if not chosen and not item.held(wordings):
            continue
        if chosen:
            gone = item.delete()  # type: ignore[misc] - `chosen` proves it is there
        elif item.rewrite is not None and wordings.stand_in(item.record):
            gone = item.rewrite()
        elif item.delete is None and item.rewrite is None and item.need == _BUSY:
            gone = False
        else:
            need = _UNMARKED if item.delete else KEPT_LETTERS if item.rewrite else item.need
            outcomes.append(stays(item.id, item.held(wordings, whole=True), need, _shown(item)))
            continue
        if not gone:
            outcomes.append(Outcome(item.id, "open", item.need, _shown(item)))
    return outcomes or [Outcome(PLACE, "done")]


def _shown(item: _Item) -> dict[str, Any]:
    texts = {}
    for path in item.files:
        if path.is_file():
            with path.open("rb") as stream:
                texts[path.suffix or path.name] = stream.read(_SHOWN_BYTES).decode("utf-8", "replace")
    return {**item.shown, **({"text": texts} if texts else {})}


def _items(root: Path, wordings: Wordings) -> Iterator[_Item]:
    yield from _sessions(root, wordings)
    yield from _held(root)
    yield from _tickets(root)
    yield from _statuses(root, wordings)
    yield from _links(root)
    yield from _staged(root)


def _record(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _sessions(root: Path, wordings: Wordings) -> Iterator[_Item]:
    for store in upload_sessions._existing_stores(root):  # noqa: SLF001
        names = {path.name.partition(".")[0] for path in (*store.glob("*.json"), *store.glob("*.part"),
                                                          *store.glob("receipts/*.json"))}
        for name in sorted(names):
            record = upload_sessions._read_record(store, name) or {"id": name}  # noqa: SLF001
            session = upload_sessions.Session(store, record, root)
            live = record.get("state", upload_sessions.RECEIVING) in upload_sessions._LIVE  # noqa: SLF001
            delegated = upload_sessions.delegated_source(name)
            yield _Item(
                f"upload:{name}", record,
                {"file": record.get("target"), "state": record.get("state"), "bytes": record.get("length")},
                files=(session.part,),
                delete=partial(_delete_session, session) if live else None,
                rewrite=None if live or delegated else partial(
                    upload_sessions.rewrite_ended, session, wordings.redacted),
                need=_BUSY if not delegated else "the receipt of an ended upload stays until it expires",
            )


def _delete_session(session: upload_sessions.Session) -> bool:
    try:
        upload_sessions.delete(session)
    except upload_sessions.SessionError:
        return False
    return not session.part.exists()


def _folder(root: Path, name: str) -> Path | None:
    """A store that exists; this never creates one."""
    path = state_paths.vault_state_dir(root) / name
    return path if path.is_dir() else None


def _held(root: Path) -> Iterator[_Item]:
    store = _folder(root, held_uploads.STORE_DIRNAME)
    for key in sorted({path.name.partition(".")[0] for path in store.iterdir()} - {""}) if store else ():
        record = _record(store / f"{key}.json") if store else {}
        yield _Item(
            f"held-upload:{key}", record,
            {"file": record.get("filename"), "bytes": record.get("size"), "for": record.get("lane")},
            files=tuple(sorted(path for path in store.glob(f"{key}.*") if path.suffix != ".json")) if store else (),
            delete=partial(held_uploads.discard, root, key),
        )


def _tickets(root: Path) -> Iterator[_Item]:
    """Uploads that were announced and not sent; the announcement can hold a file name and the whole save it is for."""
    for name in (upload_handoff.STORE_DIRNAME, upload_handoff._SOURCE_TICKET_STORE):  # noqa: SLF001
        store = _folder(root, name)
        for path in sorted(store.glob("*.json")) if store else ():
            record = _record(path)
            yield _Item(
                f"upload-ticket:{path.stem}", record,
                {"file": record.get("filename") or record.get("declared_file"), "destination": record.get("destination"),
                 "save": record.get("save")},
                delete=partial(_delete_ticket, path),
            )


def _delete_ticket(path: Path) -> bool:
    return _locked(path, partial(private_state.remove, path)) and not path.exists()


def _statuses(root: Path, wordings: Wordings) -> Iterator[_Item]:
    store = _folder(root, upload_handoff.STATUS_STORE_DIRNAME)
    for path in sorted(store.glob("*.json")) if store else ():
        record = _record(path)

        def rewrite(path: Path = path) -> None:
            if current := _record(path):
                private_state.write_record(path.parent, path.stem, wordings.redacted(current), temp_suffix=".part")

        yield _Item(f"upload-status:{path.stem}", record, {}, rewrite=partial(_locked, path, rewrite))


def _locked(path: Path, change: Callable[[], None]) -> bool:
    try:
        with FileLock(path.parent / ".lock", timeout=upload_handoff._STATUS_LOCK_SECONDS):  # noqa: SLF001
            change()
    except Timeout:
        return False
    return True


def _links(root: Path) -> Iterator[_Item]:
    store = _folder(root, link_acquisition.RECORDS)
    for path in sorted(store.glob("*.json")) if store else ():
        record = _record(path)
        yield _Item(
            f"link:{path.stem}", record, {"asked": record.get("request"), "result": record.get("result")},
            delete=partial(link_acquisition.discard, root, path.stem),
        )
    staging = _folder(root, link_acquisition.STAGING)
    for folder in sorted(path for path in staging.iterdir() if path.is_dir()) if staging else ():
        yield _Item(
            f"link-download:{folder.name}", {}, {},
            files=tuple(sorted(path for path in folder.rglob("*") if path.is_file())),
            delete=partial(_delete_folder, folder, lambda: link_acquisition.open_count(root) == 0),
        )
    downloads = state_paths.state_store_root() / "link-save"
    for folder in sorted(path for path in downloads.iterdir() if path.is_dir()) if downloads.is_dir() else ():
        yield _Item(
            f"link-copy:{folder.name}", {}, {},
            files=tuple(sorted(path for path in folder.rglob("*") if path.is_file())),
            delete=partial(_delete_folder, folder, lambda: True),
        )


def _delete_folder(folder: Path, unused: Callable[[], bool]) -> bool:
    if not unused():
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return not folder.exists()


def _staged(root: Path) -> Iterator[_Item]:
    """Files on their way into the memory. The sweep deletes those whose sender is gone; the others are live."""
    folder = upload_stage.stage_root(root)
    if not folder.is_dir():
        return
    upload_stage.sweep(root)
    for path in sorted(folder.iterdir()):
        if path.is_file():
            yield _Item(f"upload-on-its-way:{path.stem}", {}, {}, files=(path,))
