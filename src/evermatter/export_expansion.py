"""Expand the app exports of a staged import into one Markdown transcript per item, inside the stage.

`file` calls `expand` before it scans the stage. Each recognised export (see `source_formats`) is read one item at a
time. An item becomes `<export stem> items/<name>.md` and, for each indexable attachment that it holds,
`<export stem> files/<transcript stem>/<attachment name>`, so filing treats them as any staged file: they are planned,
deduplicated, applied and counted like one. The expansion record keeps what was derived and where each export stands, so
that a call that runs out of budget resumes where it stopped. It is a folder, `<state>/import-expansion/<import_id>/`:

- `rows.jsonl` holds the truth, one row per item, appended and fsynced after the item's files are written:
  `{"export", "item", "status": "derived" | "failed" | "skipped", "code", "reason", "created", "next",
  "files": [{"path", "size", "sha256", "timed"}]}`. `next` is the export's resume position after the item. A row whose
  item has a title too long for a page title also has it whole, as `title`.
- `state.json` caches what the rows say, so that a status read opens one small file: each export's format, Source
  kind, state (`working`, `done` or `partial`), position and counts, the bytes of `rows.jsonl` it has read, and the
  `stop` of an expansion that waits for free space. A read replays the rows that came after those bytes, so a crash
  between a row and the state loses nothing.

An export file stays out of filing while it is `working`, because filing consumes it and a later call still has to read it.
A stage with no recognised export has no record. The export is untrusted content: its text is written as data and
no step follows, runs or interprets it.

The record belongs to the stage and not to a caller: it is built from every staged file, and no caller changes what it
says of a file that is hidden from them. The caller's view applies where something reaches the caller (`read`), and to the
work that a call does: an export that is hidden from the caller is not read for them and stays `working`, until a call by
someone who sees it goes on.

A Google Photos Takeout derives no files, so it is not an export in this sense. Its sidecars are read by one pass
(`export_sidecars`) that `expand` runs first, in the same record and under the same budget: its rows and its one state
entry sit beside the exports' and no export reads them.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import (
    cloud_import,
    export_parsers,
    export_sidecars,
    export_transcripts,
    import_stage,
    source_formats,
)
from .export_transcripts import Skipped, Transcript, Unreadable

WORKING, DONE, PARTIAL = "working", "done", "partial"  # nosemgrep: ep-word-set -- the closed states of an export in the expansion record.
CODE_PARTIAL = "IMPORT_EXPORT_PARTIAL"
CODE_CAP = "IMPORT_EXPANSION_CAP"
CODE_ITEM_UNREADABLE = export_transcripts.UNREADABLE_ITEM
CODE_NAME_TAKEN = export_transcripts.NAME_TAKEN_ITEM
#: The stop of an expansion whose volume is full; apply's stop on free space has the same code, and one remedy.
CODE_SPACE = "INSUFFICIENT_SPACE"
#: What a stop names when it is no export's: the whole record, or the sidecar pass.
_THE_STAGE, _THE_SIDECARS = "the staged import", "the photo sidecars"
RECORD_VERSION = 2
#: Derived bytes may pass the export's own bytes by this much: a transcript's headings and a note's references are not in the export's text.
_SLACK_BYTES = 64 * 1024 * 1024
#: Sync completed rows together and bound the number of items a stopped append can leave to replay.
_JOURNAL_BATCH = 32
#: The state is rewritten at least this often while an export is read, so a status read replays few rows.
_SAVE_EVERY = 500
#: The names that one transcript tries: its stem, then its stem with its position, then that with a counter up to this many.
_NAME_TRIES = 100
_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
_FULL_DISK = (errno.ENOSPC, errno.EDQUOT)  # nosemgrep: ep-word-set -- the closed errno values for a full volume or an exhausted quota.


@dataclass(frozen=True, slots=True)
class Reading:
    """What filing needs to know of the stage's expansion, from one read of its state."""

    exports: tuple[str, ...]  # every recognised export, by path in the stage; each files as an artifact, never as text
    held: tuple[str, ...]  # exports still being read, by path in the stage; filing leaves each out until it is read
    kinds: dict[str, str]  # each derived folder, by path in the stage, with the Source kind its transcripts file as
    files: int  # derived files written: transcripts and attachments
    failed: int  # items that could not be read, or found no free name
    skipped: int  # items that the entry's own rule leaves out; not failed, and not a partial read
    partial: int  # exports that were read in part, and the sidecar pass when it ended in part
    stop: dict | None  # why the expansion waits for the person: its code and the export, when the volume is full
    sidecars: str | None = None  # the state of the sidecar pass, or None for a stage with no sidecar to read
    sidecar_fault_has_member: bool = False
    sidecar_cursor: str = ""  # the last staged path examined by the sidecar pass


@dataclass(slots=True)
class FormatCount:
    """What the stage's exports of one format hold, over every file of that format: the numbered files of one export are one."""

    format: str  # the registry key
    items: int = 0  # items read so far, with the unreadable ones and without those that the entry's own rule leaves out
    failed: int = 0  # of those, the items that could not be read, or found no free name
    skipped: int = 0  # items that the entry's own rule leaves out
    reading: bool = False  # a file of it is still being read, so the counts can grow
    partial: bool = False  # a file of it could not be read to its end, so it held items that nobody counted


def _entry(format_key: str | None = None, kind: str | None = None, size: int = 0) -> dict:
    return {
        "format": format_key, "kind": kind, "state": WORKING, "code": None, "position": 0, "size": size,
        "items": 0, "files": 0, "bytes": 0, "failed": 0, "skipped": 0}


class _Record:
    """One stage's expansion as its rows say it, with the state that caches them."""

    def __init__(
        self, import_id: str, exports: dict[str, dict], stop: dict | None, rows_size: int, sidecars: dict | None = None,
    ) -> None:
        self.import_id = import_id
        self.exports = exports
        self.stop = stop
        self.rows_size = rows_size
        self.sidecars = sidecars  # the sidecar pass's one state entry (`export_sidecars`); None before the pass found a JSON file

    def append(self, root: Path, rows: list[dict]) -> None:
        """Sync the journal with these additional rows, then count them."""
        self.rows_size = import_stage.append_expansion_rows(root, self.import_id, rows)
        for row in rows:
            self.apply(row)

    def save(self, root: Path) -> None:
        _save(root, self)

    def apply(self, row: dict) -> None:
        """Count one row into its export. A row whose position its export has passed is one that a crash repeated, and counts once."""
        if export_sidecars.is_row(row):
            if self.sidecars is None:
                self.sidecars = export_sidecars.new_entry(None)
            export_sidecars.apply(self.sidecars, row)
            return
        export, after = row.get("export"), row.get("next")
        if not isinstance(export, str) or not isinstance(after, int) or isinstance(after, bool):
            return
        entry = self.exports.setdefault(export, _entry())
        if after <= entry["position"]:
            return
        entry["position"] = after
        status = row.get("status")
        if status == "derived":
            files = [file for file in row.get("files") or () if isinstance(file, dict) and isinstance(file.get("size"), int)]
            entry["items"] += 1
            entry["files"] += len(files)
            entry["bytes"] += sum(file["size"] for file in files)
        elif status == "failed":
            entry["failed"] += 1
        elif status == "skipped":
            entry["skipped"] += 1

    def document(self) -> dict:
        return {
            "version": RECORD_VERSION, "import_id": self.import_id, "rows_size": self.rows_size, "exports": self.exports,
            "stop": self.stop, "sidecars": self.sidecars}

    def files(self) -> int:
        return sum(entry["files"] for entry in self.exports.values())


def _checkpoint(root: Path, import_id: str) -> tuple[_Record, int]:
    """Read the saved expansion and the current size of its journal.

    A state that is missing or cannot be read is rebuilt from all the rows. Such an export has no format any more,
    so it ends as read in part, and the items already derived stay.
    """
    state = import_stage.read_expansion_state(root, import_id)
    rows_size = import_stage.expansion_rows_size(root, import_id)
    valid = (
        isinstance(state, dict) and state.get("version") == RECORD_VERSION and state.get("import_id") == import_id
        and isinstance(state.get("exports"), dict) and isinstance(state.get("rows_size"), int)
        and 0 <= state["rows_size"] <= rows_size
        and all(isinstance(entry, dict) for entry in state["exports"].values())
    )
    record = _Record(
        import_id, state["exports"] if valid else {}, state.get("stop") if valid and isinstance(state.get("stop"), dict) else None,
        state["rows_size"] if valid else 0, state["sidecars"] if valid and isinstance(state.get("sidecars"), dict) else None)
    return record, rows_size


def _replay(root: Path, record: _Record) -> _Record:
    for after, row in import_stage.read_expansion_rows(root, record.import_id, offset=record.rows_size):
        record.apply(row)
        record.rows_size = after
    return record


def _load(root: Path, import_id: str) -> _Record:
    record, _ = _checkpoint(root, import_id)
    # A full journal can expose readable rows from a sync that failed.
    if record.stop and record.stop.get("journal_space"):
        return record
    return _replay(root, record)


def _load_for_write(root: Path, import_id: str) -> _Record | None:
    """Make recovered rows durable before a writer can save their counts or resume from their positions."""
    record, journal_size = _checkpoint(root, import_id)
    if journal_size > record.rows_size:
        try:
            import_stage.append_expansion_rows(root, import_id, [])
        except OSError as error:
            if error.errno not in _FULL_DISK:
                raise
            _halt(root, record, _THE_STAGE, CODE_SPACE, journal_space=True)
            return None
    return _replay(root, record)


def _save(root: Path, record: _Record) -> None:
    import_stage.write_expansion_state(root, record.import_id, record.document())


def _folder_of(export: str) -> str:
    """The stage folder that holds an export's transcripts: beside the export, named for it."""
    path = PurePosixPath(export)
    return path.with_name(f"{path.stem} items").as_posix()


def _files_folder_of(export: str) -> str:
    """The stage folder that holds the attachments of an export's items, one folder for each item."""
    path = PurePosixPath(export)
    return path.with_name(f"{path.stem} files").as_posix()


def _partial_sidecars(entry: dict | None) -> dict | None:
    return entry if entry is not None and entry["state"] == export_sidecars.PARTIAL and entry.get("code") else None


def read(root: Path, import_id: str, *, whole: bool = False) -> Reading:
    """The stage's expansion as filing reads it for this caller; a stage with no record has expanded nothing.

    An export that is hidden from the caller, and a sidecar pass over files that all are, read as if they were not in the
    stage. `whole` gives every caller's reading, for the counts that a record of the stage stores.
    """
    record = _load(root, import_id)
    exports, sidecars, stop = record.exports, record.sidecars, record.stop
    if not whole and (hidden := import_stage.hidden_members(root, import_id)) is not None:
        exports = {path: state for path, state in exports.items() if not hidden(path)}
        if sidecars is not None:
            sidecars = _entry_of(export_sidecars.read(root, import_id))
        if _stops_others(stop, hidden, in_pass=sidecars is not None):
            stop = None
    partial_sidecars = _partial_sidecars(sidecars)
    cursor = (sidecars or {}).get("cursor")
    return Reading(
        exports=tuple(exports),
        held=tuple(path for path, state in exports.items() if state.get("state") == WORKING),
        kinds={_folder_of(path): state["kind"] for path, state in exports.items() if isinstance(state.get("kind"), str)},
        files=sum(state["files"] for state in exports.values()), failed=sum(state["failed"] for state in exports.values()),
        skipped=sum(state["skipped"] for state in exports.values()),
        partial=sum(1 for state in exports.values() if state.get("state") == PARTIAL and state.get("code"))
        + int(partial_sidecars is not None),
        stop=stop, sidecars=None if sidecars is None else sidecars["state"],
        sidecar_fault_has_member=bool(partial_sidecars and partial_sidecars.get("fault")),
        sidecar_cursor=cursor if isinstance(cursor, str) else "")


def _stops_others(stop: dict | None, hidden: Callable[[str], bool], *, in_pass: bool) -> bool:
    """Whether the record's stop holds an export that is hidden from this caller, or a sidecar pass that has no file for them."""
    if stop is None:
        return False
    export = stop.get("export")
    return not in_pass if export == _THE_SIDECARS else export != _THE_STAGE and hidden(str(export))


def _entry_of(reading: export_sidecars.Reading) -> dict | None:
    """The state entry that a reading of the sidecar pass stands for; None when it has no pass."""
    if reading.state is None:
        return None
    code = export_sidecars.CODE_PARTIAL if reading.state == export_sidecars.PARTIAL else None
    return {"state": reading.state, "code": code, "cursor": reading.cursor, "fault": reading.fault}


def counts_by_format(root: Path, import_id: str) -> list[FormatCount]:
    """What the stage's exports hold, by format in the order of their files, for every caller: from the state, not the rows.

    It is the sum over the files, so an item that two files hold counts twice.

    An export whose format is lost (see `_checkpoint`) is left out, because nothing says what its items are.
    """
    found: dict[str, FormatCount] = {}
    for entry in _load(root, import_id).exports.values():
        if not isinstance(key := entry.get("format"), str):
            continue
        count = found.setdefault(key, FormatCount(key))
        count.items += entry["items"] + entry["failed"]
        count.failed += entry["failed"]
        count.skipped += entry["skipped"]
        count.reading = count.reading or entry.get("state") == WORKING
        count.partial = count.partial or entry.get("state") == PARTIAL
    return list(found.values())


def transcript_texts(root: Path, import_id: str) -> dict[str, tuple[str | None, str]]:
    """The format key and the sha256 of each item's transcript, by path in the stage; one pass over the rows.

    The key is None where the format is lost. Items with one sha256 are one text, however many Sources hold it.
    """
    exports = _load(root, import_id).exports
    texts: dict[str, tuple[str | None, str]] = {}
    for export, row in _rows_once(root, import_id):
        files = row.get("files") if row.get("status") == "derived" else None
        # `_write` lists the transcript first, then its attachments. A damaged row names no text: `derived_of` skips it too.
        first = files[0] if isinstance(files, list) and files and isinstance(files[0], dict) else {}
        path, digest = first.get("path"), first.get("sha256")
        if isinstance(path, str) and isinstance(digest, str):
            texts[path] = (exports.get(export, {}).get("format"), digest)
    return texts


def _rows_once(root: Path, import_id: str) -> Iterator[tuple[str, dict]]:
    """Each item's row with its export; a row that a crash repeated comes once, as `_Record.apply` counts it."""
    passed: dict[str, int] = {}
    for _after, row in import_stage.read_expansion_rows(root, import_id):
        export, after = row.get("export"), row.get("next")
        if not isinstance(export, str) or not isinstance(after, int) or after <= passed.get(export, 0):
            continue
        passed[export] = after
        yield export, row


def unfiled(root: Path, import_id: str) -> list[dict]:
    """The items that expansion left out and the exports it read in part, as residual members: the stage holds no file for them.

    One pass over the rows. Each item is listed by the vendor's id where it has one, else by its position.
    """
    state = _load(root, import_id)
    members = []
    for export, row in _rows_once(root, import_id):
        if row.get("status") in ("failed", "skipped") and isinstance(row.get("code"), str):
            members.append(import_stage.residual_member(f"{export} item {row.get('item')}", 0, row["code"]))
    members += [
        import_stage.residual_member(f"{path} items", 0, entry["code"])
        for path, entry in state.exports.items() if entry.get("state") == PARTIAL and entry.get("code")]
    if (partial_sidecars := _partial_sidecars(state.sidecars)) is not None and not partial_sidecars.get("fault"):
        # The unreadable path already has a staged-member reason. A partial pass without a path needs its own entry.
        members.append(import_stage.residual_member("sidecars", 0, partial_sidecars["code"]))
    return members


def find_exports(root: Path, import_id: str, *, rewalk: bool = False) -> bool:
    """Record the stage's recognised exports as `working`, so a scan leaves each out until it is read; True when it found one.

    It walks the stage when the record holds no export yet or one has lost its format, and `rewalk` walks it again
    for an export that came after, such as one that a rerun of a local import copied. It reads no export item.
    It also opens the stage's Takeout sidecar pass, reading no file, so the scan already holds the photos that wait
    for it (`export_sidecars.open_pass`). A stage with no recognised export and no JSON file is left with no record.
    """
    record, journal_size = _checkpoint(root, import_id)
    # Discovery holds new exports even when a journal suffix is still waiting for a sync.
    journal_blocked = record.stop is not None and record.stop.get("journal_space") is True
    found = _register(root, record, rewalk or journal_blocked or journal_size > record.rows_size)
    if record.sidecars is None:
        export_sidecars.open_pass(
            root, record, listing=sorted(import_stage.staged_files(root, import_id)), skip=_derived_by(root, record)
        )
    return found


def _register(root: Path, record: _Record, rewalk: bool) -> bool:
    lost = any(entry["format"] is None for entry in record.exports.values())
    if (rewalk or lost or not record.exports) and _walk(root, record.import_id, record):
        _save(root, record)  # before the first row, so that a crash never leaves rows whose export has no format
        return True
    return False


def expand(root: Path, import_id: str, *, keep_going: Callable[[], bool], rewalk: bool = False) -> bool:
    """Derive transcripts from the stage's recognised exports until each is read or `keep_going` says the call is out of budget.

    It finds the exports as `find_exports` does. Each call resumes the export that is `working` at its recorded
    position, and always handles one item, so a call that starts with no budget left still moves on. An export that
    cannot be read to its end is `partial`, and the transcripts read before the fault stay. A full volume stops the
    call with the record's `stop`, and the next call tries again from the same item. It returns whether the call did
    work: it found an export or read from one. A call that returns False changed nothing.

    A caller's call works on what the caller may see: an export that is hidden from them stays `working`, with its stop,
    and is no work of this call. The sidecar pass starts only for a caller who sees a file of it, and then reads every file.
    """
    record = _load_for_write(root, import_id)
    if record is None:
        return True
    hidden = import_stage.hidden_members(root, import_id)
    in_pass = _sees_the_pass(root, record, hidden)
    if hidden is None or not _stops_others(record.stop, hidden, in_pass=in_pass):
        record.stop = None
    known = set(record.exports)
    worked = _register(root, record, rewalk) and (hidden is None or any(not hidden(export) for export in record.exports.keys() - known))
    if in_pass and (record.sidecars is None or record.sidecars["state"] == export_sidecars.WORKING):
        reading = _read_sidecars(root, record, keep_going, hidden)
        worked = worked or record.sidecars is not None  # a stage with no JSON file keeps no pass, and the call changed nothing
        if not reading:
            return worked
    for export, state in record.exports.items():
        if state.get("state") != WORKING or (hidden is not None and hidden(export)):
            continue
        worked = True
        if not _slice(root, record, export, state, keep_going):
            break
    return worked


def _sees_the_pass(root: Path, record: _Record, hidden: Callable[[str], bool] | None) -> bool:
    """Whether the sidecar pass has a file for this caller; a pass over files that all are hidden waits for someone who sees one."""
    if hidden is None:
        return True
    listing = [(path, size) for path, size in import_stage.staged_files(root, record.import_id) if not hidden(path)]
    return bool(export_sidecars.candidates(listing, "", _derived_by(root, record), export_sidecars.photo_formats(root)))


def _read_sidecars(root: Path, record: _Record, keep_going: Callable[[], bool], hidden: Callable[[str], bool] | None) -> bool:
    """Run the sidecar pass for this call; False when it is out of budget or waits for room, so the call ends here.

    The pass is read first: the photos of a Takeout wait for it, and a stage that holds both a Takeout and an
    app export gives the Takeout the call's budget before the export. A full volume stops the call with the record's `stop`.
    """
    listing = sorted(import_stage.staged_files(root, record.import_id))
    try:
        return export_sidecars.advance(
            root, record, listing=listing, skip=_derived_by(root, record), keep_going=keep_going, hidden=hidden)
    except OSError as error:
        if error.errno not in _FULL_DISK:
            raise
        return _halt(root, record, _THE_SIDECARS, CODE_SPACE, journal_space=True)


def _derived_by(root: Path, record: _Record) -> Callable[[str], bool]:
    """Whether a staged path is one that the sender did not send: a file that an expansion wrote, or a hidden one.

    Nothing under a recorded export's `items` and `files` folders is the sender's, and a stage with no manifest still expands.
    """
    derived = import_stage.derived_files(root, record.import_id)
    folders = tuple(f"{folder}/" for export in record.exports for folder in (_folder_of(export), _files_folder_of(export)))
    return lambda path: path in derived or path.startswith(folders) or any(part.startswith(".") for part in PurePosixPath(path).parts)


def _free_bytes(root: Path) -> int | None:
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return None


def _walk(root: Path, import_id: str, record: _Record) -> bool:
    """Add the stage's recognised exports that the record does not hold yet to it as `working`; True when it added one.

    A file that an expansion wrote is never an export: not a path of the rows, and nothing under a recorded export's
    `items` and `files` folders. A stage with no manifest therefore still expands.
    """
    known = [candidate for candidate in source_formats.formats(root) if export_parsers.derives(candidate)]
    base = root / import_stage.STAGE_DIR / import_id
    not_sent = _derived_by(root, record)
    found = False
    for path, size in sorted(import_stage.staged_files(root, import_id)):
        held = record.exports.get(path)
        if (
            (path in record.exports and (held or {}).get("format") is not None) or not_sent(path)
            or not any(candidate.names(PurePosixPath(path).name) for candidate in known)
        ):
            continue
        fmt = source_formats.recognise(root, base / path)
        if fmt is not None:
            # An export whose format is lost keeps the position that its rows reached; a new one starts at its first item.
            record.exports[path] = {**(held or _entry()), "format": fmt.key, "kind": fmt.item_kind, "size": size}
            found = True
    return found


def _slice(root: Path, record: _Record, export: str, state: dict, keep_going: Callable[[], bool]) -> bool:
    """Read one export from its recorded position; True when it is no longer `working`, so the next export may start.

    A fault in the export's own stream ends it as `partial`. A full volume stops the whole call: False, with the
    record's `stop` set. Any other fault in writing, such as a missing permission, is not the export's: it propagates,
    and the call that meets it again resumes from the recorded position.
    """
    import_id = record.import_id
    fmt = next((candidate for candidate in source_formats.formats(root) if candidate.key == state.get("format")), None)
    base = root / import_stage.STAGE_DIR / import_id
    incoming = f"{_files_folder_of(export)}/.incoming"
    _refuse_links(base, incoming)  # like every derived folder: nothing is written or removed through a link
    workdir = base / incoming
    shutil.rmtree(workdir, ignore_errors=True)  # what an earlier call left half-written
    taken = {
        path for _after, row in import_stage.read_expansion_rows(root, import_id) if row.get("export") == export
        for path in import_stage.derived_of(row)}
    # Check bounds against pending and committed rows. Only the committed record can become a checkpoint.
    draft = state.copy()
    working = _Record(import_id, {**record.exports, export: draft}, None, record.rows_size)
    rows: list[dict] = []
    since_save = 0

    def flush() -> bool:
        if not rows:
            return True
        try:
            record.append(root, rows)
        except OSError as error:
            if error.errno in _FULL_DISK:
                return _halt(root, record, export, CODE_SPACE, journal_space=True)
            raise
        rows.clear()
        return True

    try:
        if fmt is None:
            raise export_transcripts.ExportFault("the format is no longer in the registry")
        with source_formats.open_export(base / export) as stream:
            for found in export_parsers.read(fmt, stream, start=state["position"], workdir=workdir):
                outcome = _take(root, working, export, draft, found, taken)
                if isinstance(outcome, str):
                    return flush() and _halt(root, record, export, outcome)
                row = {"export": export, **outcome}
                rows.append(row)
                working.apply(row)
                since_save += 1
                out_of_budget = not keep_going()
                checkpoint = since_save >= _SAVE_EVERY or out_of_budget
                if (len(rows) >= _JOURNAL_BATCH or checkpoint) and not flush():
                    return False
                if checkpoint:
                    _save(root, record)
                    since_save = 0
                if out_of_budget:
                    return False
    except (export_transcripts.ExportFault, FileNotFoundError, NotADirectoryError, IsADirectoryError):
        # The export ends early, is not what it declared, or has left the stage: the items before it stay, and the export is partial.
        return flush() and _halt(root, record, export, CODE_PARTIAL)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if not flush():
        return False
    state["state"] = DONE
    _save(root, record)
    return True


def _halt(root: Path, record: _Record, export: str, code: str, *, journal_space: bool = False) -> bool:
    """End the call's read of an export with `code`: a full volume waits for room, and any other code ends the export as partial."""
    if code == CODE_SPACE:
        volume = import_stage.expansion_dir(root, record.import_id) if journal_space else root
        record.stop = {"code": code, "export": export, "free_bytes": _free_bytes(volume), "journal_space": journal_space}
        _save(root, record)
        return False
    state = record.exports[export]
    state["state"], state["code"] = PARTIAL, code
    _save(root, record)
    return True


def _take(
    root: Path, record: _Record, export: str, state: dict, found: export_transcripts.ReadItem, taken: set[str],
) -> dict | str:
    """Write an item's files and return its row or the code that stopped the write.

    A crash before the row is recorded leaves files that the same item writes again with the same bytes.
    """
    after, item = found
    if isinstance(item, Unreadable):
        return {"item": item.item_id, "status": "failed", "code": CODE_ITEM_UNREADABLE, "reason": item.reason, "next": after}
    if isinstance(item, Skipped):
        return {"item": item.item_id, "status": "skipped", "code": export_transcripts.SKIPPED_LABEL_ITEM, "reason": item.reason, "next": after}
    # A lone surrogate that a reader hands back cannot be encoded; it is written as a replacement character.
    data = item.text.encode("utf-8", errors="replace")
    if state["bytes"] + len(data) + sum(part.size for part in item.parts) > state["size"] + _SLACK_BYTES or (
        record.files() + 1 + len(item.parts) > cloud_import.max_members_from_env()
    ):
        _discard(item)
        return CODE_CAP
    base = root / import_stage.STAGE_DIR / record.import_id
    stem = _free_stem(base, export, item, after, data, taken)
    if stem is None:
        _discard(item)
        return {"item": item.item_id, "status": "failed", "code": CODE_NAME_TAKEN, "reason": "no file name is free for it in the stage", "next": after}
    try:
        files = _write(base, export, stem, item, data)
    except OSError as error:
        _discard(item)
        if error.errno in _FULL_DISK:
            return CODE_SPACE
        raise
    taken.update(file["path"] for file in files)
    titled = {} if item.whole_title is None else {"title": item.whole_title.encode("utf-8", errors="replace").decode("utf-8")}
    return {"item": item.item_id, "status": "derived", "created": item.created, **titled, "next": after, "files": files}


def _free_stem(base: Path, export: str, item: Transcript, after: int, data: bytes, taken: set[str]) -> str | None:
    """The file stem for an item's transcript; None when every name it tries is held.

    The item's own stem comes first, then the stem with the position that follows the item in its export, which
    is the item's alone, then that with a counter. A name is free when no file of this expansion has it and no file is
    there that is not these bytes. A file with these bytes is this item's own, left by a call that stopped before it
    recorded the row. A staged file of the sender is never replaced. The item's attachments must find their names free too.
    """
    digest = hashlib.sha256(data).hexdigest()
    items, attachments = _folder_of(export), _files_folder_of(export)
    names = [item.item_id, f"{item.item_id}-{after}", *(f"{item.item_id}-{after}-{count}" for count in range(2, _NAME_TRIES + 1))]
    for stem in names:
        path = f"{items}/{stem}.md"
        if path in taken or _held_by_other(base / path, digest):
            continue
        if all(
            (own := f"{attachments}/{stem}/{part.name}") not in taken and not _held_by_other(base / own, part.sha256)
            for part in item.parts
        ):
            return stem
    return None


def _held_by_other(target: Path, digest: str) -> bool:
    """Whether the name is taken by a file that is not these bytes: a staged member, or another item's file.

    A file with these very bytes is this item's own, left by a call that stopped before it recorded the row.
    """
    try:
        info = target.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not stat.S_ISREG(info.st_mode):
        return True
    try:
        return _digest_of(target) != digest
    except OSError:
        return True


def _digest_of(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as source:
        while block := source.read(1024 * 1024):
            sha.update(block)
    return sha.hexdigest()


def _write(base: Path, export: str, stem: str, item: Transcript, data: bytes) -> list[dict]:
    """Write an item's attachments, then its transcript last, and describe each file; the item's own modified time goes on all of them."""
    items, attachments = _folder_of(export), f"{_files_folder_of(export)}/{stem}"
    files = []
    for part in item.parts:
        path = f"{attachments}/{part.name}"
        timed = _publish(base, path, part.data, item.updated)
        files.append({"path": path, "size": part.size, "sha256": part.sha256, "timed": timed})
    path = f"{items}/{stem}.md"
    timed = _publish(base, path, data, item.updated)
    return [{"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "timed": timed}, *files]


def _discard(item: Transcript) -> None:
    """Delete the hidden files that an item's attachments still hold, when the item is not written."""
    for part in item.parts:
        if isinstance(part.data, Path):
            part.data.unlink(missing_ok=True)


def _refuse_links(base: Path, relative: str) -> None:
    """Refuse a link at any existing step of the stage path `relative`; the folders themselves are made later, when needed."""
    folder = base
    for name in PurePosixPath(relative).parts:
        folder = folder / name
        if folder.is_symlink():
            raise OSError(f"{name} is a link, so nothing is derived into it")


def _folder(base: Path, relative: str) -> Path:
    """The stage folder `relative`, made owner-only; a link in its path is refused, so nothing is derived through it."""
    folder = base
    for name in PurePosixPath(relative).parts:
        folder = folder / name
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink():
            raise OSError(f"{name} is a link, so nothing is derived into it")
    return folder


def _publish(base: Path, relative: str, data: bytes | Path, mtime: float | None) -> bool:
    """Put `data` at `relative` in the stage through a hidden temporary name, so a scan never sees half a file; True when it set the modified time.

    A `Path` is a hidden file that the reader already wrote, and moves into place.
    """
    target = base / relative
    _folder(base, PurePosixPath(relative).parent.as_posix())
    temporary = data if isinstance(data, Path) else target.parent / f".{target.name}.{time.monotonic_ns()}.tmp"
    try:
        if not isinstance(data, Path):
            with os.fdopen(os.open(temporary, _FILE_FLAGS, 0o600), "wb") as sink:
                sink.write(data)
        timed = False
        if mtime is not None:
            try:
                os.utime(temporary, (mtime, mtime))
                timed = True
            except (OSError, OverflowError, ValueError):
                pass  # a timestamp is metadata; the row says that the file does not carry the item's
        os.replace(temporary, target)
        return timed
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
