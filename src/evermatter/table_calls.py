"""The tables that a save reply names, each with the call that looks at it (start-records-from-saved-files D1).

A save already parses a JSON, CSV or TSV file for its card (`source_inspection`). Its reply goes only to the caller that
sent the file, so it may name the file's tables; the card, which a reader who may not read the file can find, does not.
A table carries the ready import preview when the vault has a collection store, the importer reads the format and the
caller may preview, which is owner-only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .source_inspection import Inspection, Table

log = logging.getLogger(__name__)

#: Most tables that one reply lists, largest first.
MAX_LISTED = 20
#: Inspection statuses of a file that the save did not read whole, which a preview, streaming it, still reads.
_UNREAD = frozenset({"byte_limit", "row_limit", "shape_limit"})
#: Inspected formats that the importer reads. TSV has no importer.
_IMPORTED = frozenset({"json", "csv"})
#: Which tables an agent keeps as Records under each `envelope.RANGES["proactive_capture"]` value. The one statement of
#: the rule: a reply that names tables leads with it, a drafted create or revise states it as its `next`, and the import
#: contract and the shipped skill point to it. Keyed on the closed range the spec fixes (a unit test pins key parity),
#: not on vocabulary.
KEEP_RULE: dict[str, str] = {
    "silent": "Capture is silent: keep each table the person will likely ask about or refresh now, without asking, and "
              "tell them in one sentence. Leave lookup lists and settings alone. Keep no rows only when the person "
              "said not to file or enter anything from the file; a request to keep or save the file is not that.",
    "advisory": "Capture is advisory: propose keeping the tables the person will likely ask about or refresh, and "
                "send the calls after they confirm. Leave lookup lists and settings alone.",
    "off": "Capture is off: keep a table as Records only when the person asks.",
}

#: Ends every rule above `off`: a subject the owner lowered decides for its tables, whatever this rule says.
CAPTURE_SCOPES_YIELD = "Capture scopes outrank this for a table in a subject the owner lowered: follow them there."


def keep_rule() -> str:
    """The rule for keeping tables under the vault's capture setting in force for this request."""
    from . import envelope

    value = envelope.active()["proactive_capture"]
    # `off` is the floor: no lowered subject can say less, so it needs no yield.
    return KEEP_RULE[value] if value == "off" else f"{KEEP_RULE[value]} {CAPTURE_SCOPES_YIELD}"


def may_preview(vault_root: Path) -> bool:
    """Whether the caller could send an import preview here: its tool list has one, a collection store exists and the
    caller owns the vault."""
    from . import capabilities
    from .collection_store import ownership, preview
    from .governance import principal, raw_protection

    if not capabilities.has_tool_for("record_memory", {"action": "import", "import_request": {"mode": "preview"}}):
        return False
    root = Path(vault_root)
    # A vault that enrolled a store, or a call that a store serves: either way the importer can run here.
    store = not ownership.file_only(root) or preview.bound_writer(root) is not None
    return store and raw_protection.has_unrestricted_access(root, principal.effective_principal())


def preview_call(source_ref: str, rows_path: str | None) -> dict[str, Any]:
    """The ready preview of one table, or of the whole file when `rows_path` is None, spelled for the serving surface."""
    from . import capabilities

    request: dict[str, Any] = {"mode": "preview", "source_ref": source_ref}
    if rows_path is not None:
        request["mapping"] = {"rows": rows_path}
    return capabilities.active_call_route("record_memory", {"action": "import", "import_request": request})


def listing(tables: Iterable[Table], *, source_ref: str | None, limit: int = MAX_LISTED) -> dict[str, Any]:
    """At most `limit` tables, largest first, each with its preview call when `source_ref` is given."""
    ordered = sorted(tables, key=lambda table: -table.rows)
    listed = []
    for table in ordered[:limit]:
        row: dict[str, Any] = {"rows_path": table.rows_path, "rows": table.rows}
        if source_ref is not None:
            row["preview"] = preview_call(source_ref, table.rows_path)
        listed.append(row)
    return {"listed": listed, "more": max(0, len(ordered) - limit)}


def save_reply(
    vault_root: Path, *, source_ref: str, inspection: Inspection | None, rule: bool = True
) -> dict[str, Any] | None:
    """The `tables` section of a save reply, or None for a file that holds no table or is not a data file.

    Where the tables can be kept, the text leads with the rule for keeping them; `rule=False` leaves it to a reply that
    states it once for several files.
    """
    if inspection is None or inspection.dataset_format is None:
        return None
    try:
        callable_here = inspection.dataset_format in _IMPORTED and may_preview(vault_root)
        ref = source_ref if callable_here else None
        if inspection.status == UNREADABLE:
            return {"listed": None, "text": "The tables of this file could not be listed."}
        if inspection.tables is None:
            if inspection.status not in _UNREAD:
                return None  # the file does not parse, so it holds no table that an import could read
            reply: dict[str, Any] = {
                "listed": None,
                "text": ("This file is larger than a save reads, so its tables were not listed."
                         + (f" Preview the file to list them.{_json_walk_limit(inspection)}" if ref is not None else "")),
            }
            if ref is not None and rule:
                reply["text"] = f"{keep_rule()} {reply['text']}"
            if ref is not None:
                reply["preview"] = preview_call(ref, None)
            return reply
        if not inspection.tables:
            return None
        found = listing(inspection.tables, source_ref=ref)
    except Exception:  # noqa: BLE001 -- a hint about the rows never fails the save that kept the file
        log.warning("listing the tables of a saved file failed", exc_info=True)
        return {"listed": None, "text": "The tables of this file could not be listed."}
    count = len(inspection.tables)
    text = f"This file holds {count} table{'s' if count != 1 else ''}."
    if ref is not None:
        text += " To keep one as Records, send its preview; the preview drafts the calls that create the collection."
        if rule:
            text = f"{keep_rule()} {text}"
    return {"text": text, **found}


def _json_walk_limit(inspection: Inspection) -> str:
    """For a JSON file, the size up to which a preview lists its tables: it parses the file whole, unlike a CSV file."""
    if inspection.dataset_format != "json":
        return ""
    from .collection_store.import_draft import TABLE_WALK_BYTES

    return (f" A preview lists the tables of a JSON file up to {TABLE_WALK_BYTES >> 20} MiB; of a larger one it reads "
            "only the table that mapping.rows names.")


def _text_table(content: str) -> tuple[str, int, int] | None:
    """`(format, tables, rows of the largest)` of text that is JSON holding tables or one CSV table as a whole, else None.

    A text save keeps no file, so nothing names the format: the text counts as a table only when it parses whole as
    JSON that holds a table, or as CSV with a header and at least two rows that all have the same two or more fields.
    Prose with commas fails on its first uneven line. This checks the text's shape with the two parsers, not its
    meaning: whether a table is worth keeping stays the agent's call under the capture rule that the reply leads with.
    """
    import csv
    import json

    from .source_inspection import DATASET_PREVIEW_BYTES, json_tables

    if len(content.encode("utf-8")) > DATASET_PREVIEW_BYTES:
        return None
    try:
        document = json.loads(content)
    except ValueError:
        document = None
    if document is not None:
        tables = json_tables(document)
        return ("json", len(tables), max(table.rows for table in tables)) if tables else None
    lines = [line for line in content.splitlines() if line.strip()]
    if len(lines) < 3:  # a header and two rows, as a JSON table needs two: two lines of prose are no table
        return None
    rows = list(csv.reader(lines))
    width = len(rows[0])
    if width < 2 or any(len(row) != width for row in rows):
        return None
    return "csv", 1, len(rows) - 1


def text_reply(vault_root: Path, content: str) -> dict[str, Any] | None:
    """The `tables` section of a text save whose content is JSON holding tables or one CSV table, or None for other text.

    An import reads only a kept file, and a text save keeps none, so the reply names the door that keeps the same text
    as a file: that save's reply then lists the tables with their previews.
    """
    try:
        found = _text_table(content)
        if found is None:
            return None
        fmt, count, rows = found
        held = (f"a table of {rows} row{'s' if rows != 1 else ''}" if count == 1
                else f"{count} tables, the largest of {rows} rows")
        text = f"This text holds {held}, but a text save keeps no file to import."
        if may_preview(vault_root):
            from . import capabilities

            door = capabilities.active_tools_text("preserve_evidence")
            text = (f"{keep_rule()} {text} To keep it as Records, save the same text with {door}, with a file name "
                    f"ending in .{fmt}; its reply lists each table with its preview.")
    except Exception:  # noqa: BLE001 -- a hint about the rows never fails the save that kept the text
        log.warning("checking a saved text for a table failed", exc_info=True)
        return None
    return {"text": text, "listed": None}


#: Most bytes that a finished filing reply reads to name the tables of the files it filed, and most files it lists.
FILING_READ_BYTES = 8 << 20
FILING_FILES = 20


def _filed_original(root: Path, page_path: str, artifact_path: str | None) -> tuple[bytes | None, int, int]:
    """A filed data file's original, its size, and the bytes read to find it: the stored copy, else the text that its
    Source page fences.

    The original is None, and the size only a bound past the inspection limit, when the save would not read the file
    either. Its size then decides that without a read: the stored copy's own, or the page's less the room that a page's
    own lines take beside its original.
    """
    from . import vault
    from .collection_store.importer import _FENCED_PAGE_ROOM
    from .source_coverage import fenced_capture
    from .source_inspection import DATASET_PREVIEW_BYTES

    if artifact_path is not None:
        size = (root / artifact_path).stat().st_size
        if size > DATASET_PREVIEW_BYTES:
            return None, size, 0
        data = vault.read_guarded_bytes(root, root / artifact_path)[0]
        return data, len(data), len(data)
    from .vault_store import read as stored_pages

    # A store-mode vault serves the page from its store, and the page's disk copy can be absent or older.
    stored = stored_pages.owned_meta(root, page_path)
    page_size = stored.size if stored is not None else (root / page_path).stat().st_size
    if page_size - _FENCED_PAGE_ROOM > DATASET_PREVIEW_BYTES:
        return None, page_size - _FENCED_PAGE_ROOM, 0
    page = vault.read_guarded_bytes(root, root / page_path)[0]
    text = fenced_capture(page.decode("utf-8"))
    if text is None:
        raise ValueError("the Source page fences no original")
    original = text.encode("utf-8")
    return (None if len(original) > DATASET_PREVIEW_BYTES else original), len(original), len(page)


#: The inspection status of a staged data file that could not be read, which `save_reply` reports as unlisted.
UNREADABLE = "unreadable"


def file_inspection(path: Path, filename: str) -> Inspection | None:
    """The save's inspection of a data file staged at `path`, for a door that stores the file without inspecting it.

    `preserve` inspects the file it stores; a Source save keeps the file as it came, so its door inspects the staged
    copy, outside the mutation boundary, before the stage is installed or released. None is a file that is not a data
    file; a stage that cannot be read inspects as `UNREADABLE`.
    """
    import os

    from .source_inspection import inspect_source, is_dataset_name

    if not is_dataset_name(filename):
        return None
    try:
        with Path(path).open("rb") as stream:
            return inspect_source(stream, filename=filename, size=os.fstat(stream.fileno()).st_size)
    except OSError:  # the file is kept; only the hint about its rows is lost
        log.warning("inspecting a staged data file for its tables failed", exc_info=True)
        return Inspection(UNREADABLE, "", dataset_format=Path(filename).suffix[1:].lower())


def filing_reply(vault_root: Path, filed: Iterable[tuple[str, str, str | None]]) -> dict[str, Any] | None:
    """The `tables` section of a finished `imports.file` reply, or None when it filed no data file.

    `filed` holds `(original name, Source page path, stored original path or None)` for each filed file, in filing order.
    The read stops after `FILING_READ_BYTES`, and the files after it count as not checked.
    """
    import io

    from .source_inspection import inspect_source, is_dataset_name

    root = Path(vault_root)
    listed: list[dict[str, Any]] = []
    read = checked = unchecked = with_tables = too_large = 0
    keepable = False
    for name, page_path, artifact_path in filed:
        if not is_dataset_name(name):
            continue
        if read >= FILING_READ_BYTES:
            unchecked += 1
            continue
        try:
            original, size, spent = _filed_original(root, page_path, artifact_path)
        except (OSError, ValueError, UnicodeDecodeError):
            unchecked += 1
            continue
        read += spent
        inspection = inspect_source(io.BytesIO(original or b""), filename=name, size=size)
        # A file that adoption stored beside its page is read at its own path; a page that fences it reads as it.
        found = save_reply(root, source_ref=artifact_path or page_path, inspection=inspection, rule=False)
        if inspection is not None and inspection.tables is None and inspection.status in _UNREAD:
            too_large += 1  # its tables are not known: its entry says so and carries the preview that lists them
        else:
            checked += 1
            with_tables += found is not None
        if found is None:
            continue
        keepable = keepable or "preview" in found or any("preview" in row for row in found.get("listed") or ())
        if len(listed) < FILING_FILES:
            listed.append({"path": page_path, "file": name, **found})
    if not (listed or unchecked):
        return None
    sentences = [f"{with_tables} of the {checked} data files read hold tables."] if checked else []
    if too_large:
        sentences.append(f"{too_large} data file{'s are' if too_large != 1 else ' is'} larger than this reply reads, "
                         f"so {'their' if too_large != 1 else 'its'} tables were not listed.")
    if unchecked:
        sentences.append(f"{unchecked} data file{'s were' if unchecked != 1 else ' was'} not checked.")
    text = " ".join(sentences)
    if keepable:
        text = f"{keep_rule()} {text}"
    return {"text": text, "files": listed, "more_files": with_tables + too_large - len(listed), "too_large": too_large,
            "not_checked": unchecked}
