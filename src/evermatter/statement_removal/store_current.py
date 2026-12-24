"""What a removal changes by an ordinary new version: current rows, the current description and the text of a log file."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from .. import structured_collections
from ..collection_store import log_view, record_inputs
from ..collection_store.writer import CollectionWriter
from . import store_text
from .marks import changed_since
from .store_marks import Description, LogText, Marked, Path, RowValue, of_kind
from .store_text import Group
from .wordings import REMOVED


def request_id(removal: str, *names: object) -> str:
    """One request of one removal, so that a run which continues finds the version that the earlier one wrote."""
    return "statement-removal:" + hashlib.sha256(json.dumps([removal, *names]).encode()).hexdigest()


def rows(marked: Marked) -> dict[tuple[str, int], list[Group]]:
    """The marks on the newest version of each row."""
    found: dict[tuple[str, int], list[Group]] = {}
    for place, marks in of_kind(marked, RowValue):
        if place.version == place.newest:
            found.setdefault((place.item, place.newest), []).append((place.path, marks))
    return found


def check(writer: CollectionWriter, cid: str, marked: Marked) -> None:
    """Refuse a mark on current content that changed since it was read. Older content is checked by a trial cut."""
    row, manifest, _ = writer._collection(cid)
    for (key, newest), groups in rows(marked).items():
        item = writer._item(cid, key)
        if item is None:
            continue  # A retracted row is cut in place.
        if item["row_version"] != newest:
            raise changed_since()
        store_text.applied(json.loads(item["values_json"]), item["body"], groups,
                           lambda path: store_text.holds_text(manifest.schema.fields, path))
    for place, marks in of_kind(marked, Description):
        if place.newest != row["manifest_version"]:
            raise changed_since()
        if place.version == place.newest:
            store_text.cut_description(writer.manifest_text(cid)[1], marks)
    if any(True for _ in of_kind(marked, LogText)):
        _log_text(row, manifest, marked)


def renew_row(writer: CollectionWriter, cid: str, key: str, newest: int, groups: Sequence[Group], request: str,
              refused_by: Callable[[], None]) -> bool:
    """Write the row without the marked text as its next version; False where nothing of it was changed by this.

    ``refused_by`` is called before the write when the collection does not accept the row without a marked value.
    """
    with writer.read_snapshot(mutation=True):
        if writer.request_receipt(request) is not None:
            return True
        row, manifest, declared = writer._collection(cid)
        item = writer._item(cid, key)
        if item is None or item["row_version"] != newest:
            return False  # Another writer came first: the marked version is an older one now and is cut in place.
        container, version = writer.current_guards(cid, key)

        def is_text(path: Path) -> bool:
            return store_text.holds_text(manifest.schema.fields, path)

        def change(chosen: Sequence[Group]) -> dict[str, Any]:
            old = json.loads(item["values_json"])
            values, body = store_text.applied(old, item["body"], chosen, is_text)
            return {"item_key": key, "changes": {name: value for name, value in values.items() if old[name] != value},
                    "delete_fields": sorted(set(old) - set(values)), "body": None if body == item["body"] else body}

        def accepts(chosen: list[Group]) -> bool:
            try:
                return record_inputs.update(writer, row, manifest, declared, {
                    **change(chosen), "expected_container_hash": container, "expected_item_version": version,
                    "why": REMOVED, "operation": "update", "refresh_presentation": False, "hold": False, "held": None,
                }).error is None
            except structured_collections.CollectionError:
                return False

        # Texts first: a value that has to stay must not keep a sentence of the same row.
        accepted, refused = store_text.fitting(sorted(groups, key=lambda group: bool(group[0]) and not is_text(group[0])), accepts)
        arguments = change(accepted) if accepted else None
    if refused:
        refused_by()
    if arguments is None:
        return False
    writer.update_record(cid, **arguments, expected_container_hash=container, expected_item_version=version,
                         why=REMOVED, hold=False, request_id=request)
    return True


def renew_description(writer: CollectionWriter, cid: str, marked: Marked, request: str,
                      refused_by: Callable[[], None]) -> None:
    """Write the description without the marked text as its next version; ``refused_by`` as for a row."""
    marks = [mark for place, own in of_kind(marked, Description) if place.version == place.newest for mark in own]
    if not marks:
        return
    with writer.read_snapshot(mutation=True):
        if writer.request_receipt(request) is not None:
            return
        row, manifest, declared = writer._collection(cid)
        if any(place.newest != row["manifest_version"] for place, _own in of_kind(marked, Description)):
            return
        text = writer.manifest_text(cid)[1]

        def accepts(chosen: list[Any]) -> bool:
            left = store_text.cut_description(text, chosen)
            if left is None:
                return False
            try:
                writer._prepare_revision(manifest, declared, left)
            except (structured_collections.CollectionError, ValueError):
                return False
            return True

        accepted, refused = store_text.fitting(marks, accepts)
        left = store_text.cut_description(text, accepted) if accepted else None
        container = writer.current_guards(cid)[0]
    if refused:
        refused_by()
    if left is not None:
        writer.revise_collection(cid, manifest_text=left, expected_manifest_hash=manifest.manifest_version.hash,
                                 expected_container_hash=container, why=REMOVED, request_id=request)


def renew_log_text(writer: CollectionWriter, cid: str, marked: Marked, request: str) -> bool:
    """Write the text around a log's rows without the marked stretches; False where its section would be lost."""
    if not any(True for _ in of_kind(marked, LogText)):
        return True
    with writer.read_snapshot(mutation=True):
        if writer.request_receipt(request) is not None:
            return True
        row, manifest, _ = writer._collection(cid)
        frame = _log_text(row, manifest, marked)
        try:
            log_view.section_bounds(manifest, (frame.text + frame.suffix).encode())
        except structured_collections.CollectionError:
            return False
    writer.replace_log_frame(cid, frame.as_json(), why=REMOVED, request_id=request)
    return True


def _log_text(row: Any, manifest: Any, marked: Marked) -> log_view.LogFrame:
    frame = log_view.load(row["log_frame_json"], manifest)
    for place, marks in of_kind(marked, LogText):
        if place.part not in ("text", "suffix"):
            raise changed_since()
        left = store_text.cut_document(getattr(frame, place.part), marks)
        frame = replace(frame, **{place.part: left})
    end = frame.suffix or frame.text
    return replace(frame, final_newline=end.endswith(("\n", "\r")) if frame.suffix else frame.final_newline)

