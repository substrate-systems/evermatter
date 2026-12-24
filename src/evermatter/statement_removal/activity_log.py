"""Clean the activity log and its archives: titles, reasons and paths, one entry at a time.

An entry keeps its date and kind, and one without the words keeps every byte. The entries about a collection that
still keeps its rows as files stay whole: that collection proves its history by them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .. import log_parts, privacy_log, vault
from ..log_parts import Kind
from . import file_collections
from .progress import Progress
from .report import Outcome
from .rewriting import CHANGED_MEANWHILE, Paths, rewrite, without_words
from .wordings import REMOVED, Wordings

PLACE = "activity log"
#: Why the words can still stand in a log after this ran.
KEPT = (
    "an entry there is about a collection that keeps its rows as files, or names a page, file or row that keeps its "
    "name, or it is damaged; that entry stays"
)
_CODE = re.compile(r"`([^`\n]+)`")


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Take the words out of every log file. ``progress`` is that of the removal, whose pages have their new paths."""
    with privacy_log.withholding(wordings.holds):
        cleaner = _Cleaner(root, wordings, progress)
        outcomes = []
        for path in vault._operation_log_paths(root):  # noqa: SLF001 - the owner's list of its files
            rel = path.relative_to(root).as_posix()
            if not rewrite(root, rel, cleaner.text):
                outcomes.append(Outcome(rel, "open", CHANGED_MEANWHILE))
    return outcomes or [Outcome(PLACE, "done")]


class _Cleaner:
    def __init__(self, root: Path, wordings: Wordings, progress: Progress) -> None:
        self.wordings, self.paths = wordings, Paths(root, wordings, progress)
        found = file_collections.find(root)
        self.as_files = {manifest.collection_id for manifest in found.as_files}
        self.unreadable = set(found.unreadable)

    def text(self, text: str) -> str:
        if not self._held(text):
            return text
        head, *entries = log_parts.entries(text)
        return "".join((without_words(head, self.wordings), *map(self.entry, entries)))

    def _held(self, text: str) -> bool:
        return self.wordings.holds(text) or self.wordings.in_name(text)

    def entry(self, entry: str) -> str:
        if not self._held(entry):
            return entry
        parts = log_parts.parts(entry)
        events = [_event(part.text) for part in parts if part.kind is Kind.EVENT]
        if any(self._stays(event) for event in events):
            return entry
        # Readers find the entry of a row by its path.
        change = {
            Kind.HEADING: str if events else self._heading, Kind.TEXT: self._text, Kind.EVENT: self._event,
            Kind.COPIED: self._copied, Kind.PUSHED_OUT: self._pushed_out, Kind.OPERATION: self._operation,
            Kind.FRAME: str,
        }
        return "".join(change[part.kind](part.text) for part in parts)

    def _stays(self, event: dict[str, Any] | None) -> bool:
        return event is None or event.get("collection_id") in self.as_files or event.get("manifest_path") in self.unreadable

    def _heading(self, text: str) -> str:
        found = log_parts.heading(text)
        if found is None:
            return without_words(text, self.wordings)
        lead, title, end = found
        now = self.paths.now(title)
        return lead + (now if "/" in title or self.paths.leads_somewhere(now) else self._words(title)) + end

    def _text(self, text: str) -> str:
        """The title and the reason. The paths that the writer put between backticks stay, as they read now."""
        text = _CODE.sub(lambda code: f"`{self.paths.now(code[1])}`" if "/" in code[1] else code[0], text)
        said = _CODE.sub(lambda code: "``" if "/" in code[1] else code[0], text)
        if not self.wordings.stand_in(said):
            return text
        named = ", ".join(dict.fromkeys(code[0] for code in _CODE.finditer(text) if "/" in code[1]))
        end = text[len(text.rstrip("\r\n")):]
        return ("> " if text.startswith("> ") else "") + REMOVED + (f" ({named})" if named else "") + end

    def _event(self, text: str) -> str:
        """The reason in a line about a row or a collection; its ids, paths and check numbers stay."""
        prefix, body, end = log_parts.event(text)
        event = json.loads(body)
        new = {**event, **{key: self.paths.value(event[key]) for key in ("rationale", "inverse") if key in event}}
        if new == event:
            return text
        return prefix + json.dumps(
            new, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True) + end

    def _copied(self, text: str) -> str:
        lead, source, arrow, target, end = log_parts.copied(text)
        return lead + self.paths.now(source) + arrow + self.paths.now(target) + end

    def _pushed_out(self, text: str) -> str:
        from .index_lists import listed

        lead, row, end = log_parts.pushed_out(text)
        return lead + listed(row, self.wordings, self.paths) + end

    def _operation(self, text: str) -> str:
        body = text.rstrip("\r\n")
        try:
            value = json.loads(body)
        except ValueError:
            return self._words(body) + text[len(body):]
        new = self.paths.value(value)
        return text if new == value else vault.operation_line(new) + text[len(body):]

    def _words(self, text: str) -> str:
        return REMOVED if self.wordings.stand_in(text) or self.wordings.stand_in_name(text) else text


def _event(text: str) -> dict[str, Any] | None:
    """An event line parsed; None for a line that is torn, so that nobody knows which collection it is about."""
    try:
        event = json.loads(log_parts.event(text)[1])
    except ValueError:
        return None
    return event if isinstance(event, dict) else None
