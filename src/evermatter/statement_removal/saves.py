"""Waiting, kept and failed saves that hold the words, refused drafts among them.

Such a save may be the only copy of other things, so it is shown in full and never dropped here. The person
confirms the drop through the confirmation that already exists; until then the save counts as holding the words.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .. import (
    private_state,
    reserved_paths,
    write_intake,
    write_intake_kept,
    write_intake_pins,
    write_intake_settle,
)
from ..cli_ops import OpError
from . import compaction, replies
from .progress import Progress
from .report import KEPT_LETTERS, Outcome, stays
from .wordings import Wordings

PLACE = "waiting_saves"
WAIT_SECONDS = 30.0
_WAIT_STEP_SECONDS = 0.2
_REASON = "The person asked to remove words that this save holds."
#: The columns by which a save is found again. They are ids, digests and logins, never a text that was saved.
_IDENTITY = ("id", "origin", "principal", "owner", "replay_key", "replay_digest", "resend_digest", "scope")  # nosemgrep: ep-word-set -- intake column names, fixed by this schema.


def wait_until_none_under_way(root: Path, wordings: Wordings, *, seconds: float = WAIT_SECONDS) -> None:
    """Wait for each save that is under way and holds a wording, or refuse the removal before it changes anything.

    Call this without the write boundary: the save that it waits for needs that boundary to end.
    """
    deadline = time.monotonic() + seconds
    while replies.saves_under_way(root, wordings) or any(_is_open(row) for row in _holding(root, wordings)):
        if time.monotonic() >= deadline:
            raise OpError(
                "SAVE_UNDER_WAY",
                "Nothing was removed: a save that holds these words is still under way.",
                "Send the same removal again when the save has ended.",
                details={"committed": False},
            )
        time.sleep(_WAIT_STEP_SECONDS)


def clean(root: Path, wordings: Wordings, *, progress: Progress) -> list[Outcome]:
    """Show each save that waits for the person, hand its confirmation over, and cut the text of applied ones."""
    path = write_intake.store_path(root)
    outcomes: list[Outcome] = []
    changed = False
    for row in _holding(root, wordings):
        if not _holds_words(root, row, wordings):
            outcomes.append(stays(_place(row), False, KEPT_LETTERS))
        elif row["state"] == write_intake.APPLIED:
            _redact(root, row, wordings)
            changed = True
        elif _is_open(row):
            outcomes.append(Outcome(_place(row), "open", "the save is under way; call again when it has ended"))
        else:
            outcomes.append(_handed_over(root, row, progress))
    if any(outcome.state == "open" for outcome in outcomes):
        # The person's confirmation deletes the row outside this call, so the file is rewritten after that.
        compaction.not_yet(PLACE, progress)
        return outcomes
    outcomes += compaction.after_cut(path, PLACE, changed, progress)
    return outcomes or [Outcome(PLACE, "done")]


def _place(row: dict[str, Any]) -> str:
    return write_intake.ref_for(row["id"])


def _is_open(row: dict[str, Any]) -> bool:
    return row["state"] in (write_intake.QUEUED, write_intake.APPLYING, write_intake_kept.REDEEMING)


def _holding(root: Path, wordings: Wordings) -> list[dict[str, Any]]:
    """Every save whose stored call, title, answer or kept file holds a wording."""
    if not write_intake.store_path(root).exists():
        return []
    with write_intake._store(root, mode="read") as conn:  # noqa: SLF001
        rows = [dict(row) for row in conn.execute("SELECT * FROM intake ORDER BY seq")]
        titles = _titles(conn)
        for row in rows:
            row["title"] = titles.get(row["seq"])
            row["pins"] = write_intake_pins.held_by(conn, row["id"])
    return [row for row in rows if wordings.holds(_texts(row))
            or any(wordings.in_file(path) is not False for path in _files(root, row))]


def _holds_words(root: Path, row: dict[str, Any], wordings: Wordings) -> bool:
    """Whether whole words stand in it: a save about Miranda is nobody's to drop for Mira."""
    return wordings.stand_in(_texts(row)) or any(
        wordings.in_file(path, whole=True) is not False for path in _files(root, row))


def _titles(conn: sqlite3.Connection) -> dict[int, str]:
    if not write_intake._has_table(conn, "intake_titles"):  # noqa: SLF001
        return {}
    return dict(conn.execute("SELECT seq, title FROM intake_titles").fetchall())


def _texts(row: dict[str, Any]) -> dict[str, str]:
    return {name: value for name, value in row.items() if isinstance(value, str) and name not in _IDENTITY}


def _files(root: Path, row: dict[str, Any]) -> Iterator[Path]:
    """The files that the save keeps with it: pinned ones and the originals of a queued Source."""
    pins = private_state.store(root, write_intake_pins.STORE_DIRNAME)
    for pin in row["pins"]:
        yield from (path for path in (pins / f"{pin}.json", pins / f"{pin}.bin") if path.is_file())
    if manifest := row.get("input_manifest"):
        folder = private_state.store(root, reserved_paths.WRITE_INTAKE_INPUTS_DIRNAME) / json.loads(manifest)["key"]
        if folder.is_dir():
            yield from (path for path in sorted(folder.iterdir()) if path.is_file())


def _shown(root: Path, row: dict[str, Any]) -> dict[str, Any]:
    """The whole save as the person sees it before the decision."""
    names = [json.loads(path.read_text("utf-8")).get("filename") for path in _files(root, row) if path.suffix == ".json"]
    return {
        "ref": _place(row), "command": row["command"], "state": row["state"], "title": row["title"],
        "arguments": None if row["arguments"] is None else json.loads(row["arguments"]),
        "error": _json_or_text(row["error"]), "outcome": _json_or_text(row["outcome"]), "files": names,
    }


def _handed_over(root: Path, row: dict[str, Any], progress: Progress) -> Outcome:
    """The save in full with the existing confirmation. A new link ends the one before it, so one removal makes one."""
    given: dict[str, float] = progress.get("saves_handed_over", {})
    ref, shown = _place(row), {"save": _shown(root, row)}
    if given.get(ref, 0) > time.time():
        return Outcome(ref, "open", "the person must open the link that this removal already gave", shown)
    try:
        prepared = write_intake_settle.prepare(root, ref, write_intake_settle.DISMISS, None, _REASON)
    except OpError as error:
        if error.code == "KEPT_DECISION_UNAVAILABLE":
            return Outcome(ref, "stays", "this memory cannot take the person's confirmation yet", shown)
        return Outcome(ref, "open", f"the confirmation could not be prepared ({error.code}); call again", shown)
    if "confirm_url" in prepared["prepared"]:
        progress.put("saves_handed_over", {**given, ref: time.time() + write_intake_settle.LINK_SECONDS})
    return Outcome(ref, "open", "the person must confirm that this save is dropped", {**shown, "confirmation": prepared})


def _redact(root: Path, row: dict[str, Any], wordings: Wordings) -> None:
    """An applied save keeps its receipt, by which a repeat is recognised, and loses the text of its answer."""
    changed = {
        name: _redacted(value, wordings)
        for name, value in _texts(row).items() if name != "title" and wordings.holds(value)
    }
    with write_intake._write(root) as conn:  # noqa: SLF001
        for name, value in changed.items():
            conn.execute(f"UPDATE intake SET {name} = ? WHERE seq = ? AND state = ?",
                         (value, row["seq"], write_intake.APPLIED))
        if row["title"] is not None:
            conn.execute("UPDATE intake_titles SET title = ? WHERE seq = ?",
                         (wordings.redacted(row["title"]), row["seq"]))


def _redacted(value: str, wordings: Wordings) -> str:
    parsed = _json_or_text(value)
    return wordings.redacted(value) if isinstance(parsed, str) else json.dumps(
        wordings.redacted(parsed), ensure_ascii=False)


def _json_or_text(value: str | None) -> Any:
    try:
        return None if value is None else json.loads(value)
    except ValueError:
        return value
