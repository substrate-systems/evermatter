"""The parts of one activity-log file, so that one of them can change while every other byte stays.

The writers are `vault.prepend_log_entry`, the entry writers of `add`, `edit`, `link`, `note` and `replace`, and the
collections' audit lines. Joining what a function here returns gives its text back exactly.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import NamedTuple

from . import automatic_collection, vault
from .collection_profiles import PROFILES

#: The line that records a whole change of a collection's files, beside the audit line of each row.
MIGRATION_PREFIX = "Applied structured-file migration "
#: How a writer names the listing row that its own entry pushed out (`indexes._prepend_recent_activity`).
_PUSHED_OUT = re.compile(r"(?P<lead>\(bottom entry drops off at cap-.* bottom was: )(?P<row>.*)(?P<end>…\))")
_COPIED = re.compile(r"(?P<lead>(?:> )?- )(?P<source>.+)(?P<arrow> -> )(?P<target>.+)(?P<end> sha256=[0-9a-f]{64})")
_HEADING = re.compile(r"(?P<lead>## \[[^\]\n]+\] [^|\n]+ \| )(?P<title>.+)")
_FENCE = "```exomem-operation-v1"
_EVENT_PREFIXES = (*(profile.activity_prefix for profile in PROFILES.values()),
                   automatic_collection.CREATE_LINE_PREFIX, MIGRATION_PREFIX)


class Kind(Enum):
    HEADING = "heading"
    #: What the writer said in words: the title of the page and the reason.
    TEXT = "text"
    #: One line of a program about a collection or one of its rows: a prefix and a JSON object.
    EVENT = "event"
    #: One file of an import: where it came from and where it was filed.
    COPIED = "copied"
    PUSHED_OUT = "pushed out"
    #: The JSON line of the operation record.
    OPERATION = "operation"
    #: Blank lines and fences.
    FRAME = "frame"


class Part(NamedTuple):
    kind: Kind
    text: str


def entries(text: str) -> list[str]:
    """What stands before the first entry, and then each entry up to the next one."""
    at, separator = vault._find_log_separator(text)  # noqa: SLF001 - the owner's one way to find where entries begin
    head = 0 if at < 0 else at + len(separator)
    starts = [match.start() for match in vault._LOG_ENTRY_START_RE.finditer(text, head)]  # noqa: SLF001
    cuts = [0, *starts, len(text)]
    return [text[start:end] for start, end in zip(cuts, cuts[1:], strict=False)]


def parts(entry: str) -> list[Part]:
    """The parts of one entry in their order. A reason of several paragraphs is one part."""
    found: list[Part] = []
    fenced = False
    for index, line in enumerate(re.findall(r"[^\n]*\n|[^\n]+", entry)):
        bare = line.rstrip("\r\n")
        if index == 0:
            kind = Kind.HEADING
        elif fenced:
            fenced = bare != "```"
            kind = Kind.OPERATION if fenced else Kind.FRAME
        elif bare == _FENCE:
            fenced, kind = True, Kind.FRAME
        elif not bare.strip():
            kind = Kind.FRAME
        elif bare.startswith(_EVENT_PREFIXES):
            kind = Kind.EVENT
        elif _COPIED.fullmatch(bare):
            kind = Kind.COPIED
        elif _PUSHED_OUT.fullmatch(bare.removeprefix("> ")):
            kind = Kind.PUSHED_OUT
        else:
            kind = Kind.TEXT
        blank = [part.kind is Kind.FRAME and not part.text.strip() for part in found[-1:]] == [True]
        if kind is Kind.TEXT and blank and found[-2].kind is Kind.TEXT:
            line = found.pop().text + line  # The next paragraph of the same reason.
        if kind is Kind.TEXT and found[-1].kind is Kind.TEXT or kind is Kind.FRAME and blank and not bare.strip():
            found[-1] = Part(kind, found[-1].text + line)
        else:
            found.append(Part(kind, line))
    return found


def heading(text: str) -> tuple[str, str, str] | None:
    """Date and kind, title, and line end of a heading; None for a heading that no writer makes."""
    matched = _HEADING.match(text)
    if matched is None:
        return None
    title = matched["title"].rstrip()
    return matched["lead"], title, text[len(matched["lead"]) + len(title):]


def event(text: str) -> tuple[str, str, str]:
    """The prefix, the JSON object and the line end of an event line."""
    prefix = next(each for each in _EVENT_PREFIXES if text.startswith(each))
    body = text[len(prefix):].rstrip("\r\n")
    return prefix, body, text[len(prefix) + len(body):]


def copied(text: str) -> tuple[str, str, str, str, str]:
    """The lead, source, arrow, target and end of a line about an imported file."""
    bare = text.rstrip("\r\n")
    matched = _COPIED.fullmatch(bare)
    assert matched is not None
    return matched["lead"], matched["source"], matched["arrow"], matched["target"], matched["end"] + text[len(bare):]


def pushed_out(text: str) -> tuple[str, str, str]:
    """The lead, the listing row and the end of a line about a row that left a listing."""
    quote = "> " if text.startswith("> ") else ""
    bare = text.rstrip("\r\n")
    matched = _PUSHED_OUT.fullmatch(bare.removeprefix("> "))
    assert matched is not None
    return quote + matched["lead"], matched["row"], matched["end"] + text[len(bare):]
