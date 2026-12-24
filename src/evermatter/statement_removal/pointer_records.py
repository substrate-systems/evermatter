"""Clean the records of pointer writes and the maps from an operation to its records.

A record keeps its check numbers. Its write can no longer be undone, which the report names as lost.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import pointer_write, privacy_log
from .progress import Progress
from .report import LOST_POINTER_UNDO, Outcome, Report
from .rewriting import Paths, without_words
from .wordings import REMOVED, Wordings

PLACE = "records of pointer corrections"
#: Why the words can still stand in a record after this ran.
KEPT = "the record names a page that keeps its name, so it stays as well"


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Take the words out of every record and map. ``progress`` is that of the removal, whose pages have their new
    paths and whose report names the losses.

    The caller holds the vault's mutation boundary, as every writer of a record does.
    """
    report = Report(wordings, progress.state.setdefault("report", {}))
    with privacy_log.withholding(wordings.holds):
        paths = Paths(root, wordings, progress)
        for stem, record in list(pointer_write.stored_records(root, pointer_write.STORE)):
            new = _record(record, wordings, paths)
            if new == record:
                continue
            # The loss is kept before the record changes: a run that starts again finds the words no more.
            report.add(report.lost, str(new.get("page")), LOST_POINTER_UNDO)
            progress.save(progress.state)
            pointer_write.replace_record(root, pointer_write.STORE, stem, pointer_write.without_undo(new))
        for stem, found in list(pointer_write.stored_records(root, pointer_write.OPERATIONS)):
            new = _operation(found, paths)
            if new != found:
                pointer_write.replace_record(root, pointer_write.OPERATIONS, stem, new)
    return [Outcome(PLACE, "done")]


def _record(record: Mapping[str, Any], wordings: Wordings, paths: Paths) -> dict[str, Any]:
    new = dict(record)
    if isinstance(record.get("page"), str):
        new["page"] = paths.now(record["page"])
    if wordings.stand_in(record.get("reason")):
        new["reason"] = REMOVED
    if isinstance(record.get("spans"), list):
        new["spans"] = [_span(span, wordings) for span in record["spans"]]
    return new


def _span(span: Any, wordings: Wordings) -> Any:
    if not isinstance(span, dict):
        return span
    return {key: without_words(value, wordings) if isinstance(value, str) else value for key, value in span.items()}


def _operation(found: Mapping[str, Any], paths: Paths) -> dict[str, Any]:
    """The map with each page at its present path. Two pages that both lost their name stay two entries."""
    if not isinstance(found.get("records"), dict):
        return dict(found)
    records: dict[str, Any] = {}
    for page, record in found["records"].items():
        now = paths.now(page)
        while now != page and (now in records or now in found["records"]):
            now += "'"
        records[now] = record
    return {**found, "records": records}
