"""Clean the two index files that writers add a row to: a row keeps its date, its kind and its place in the list."""

from __future__ import annotations

import re
from pathlib import Path

from .. import privacy_log
from ..kbdir import managed_join
from .progress import Progress
from .report import Outcome
from .rewriting import CHANGED_MEANWHILE, Paths, rewrite, without_words
from .wordings import REMOVED, Wordings

PLACE = "index files"
#: Why the words can still stand in an index file after this ran.
KEPT = "a row there names a page or file that keeps its name; the row stays with it"
#: The path of a row, as `indexes` writes it: between backticks, or as a link.
_PATH = re.compile(r"`(?P<code>[^`\n]+)`|\[\[(?P<link>[^\]\n|#]+)(?P<rest>[^\]\n]*)\]\]")
_TITLE = re.compile(r'(?<=— ").*(?="(?:; tags: |; |$))')


def paths() -> tuple[str, str]:
    return managed_join("index.md"), managed_join("Sources/index.md")


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Take the words out of both files. ``progress`` is that of the removal, whose pages have their new paths."""
    with privacy_log.withholding(wordings.holds):
        at = Paths(root, wordings, progress)

        def change(text: str) -> str:
            return "".join(listed(line, wordings, at) for line in text.splitlines(keepends=True))

        outcomes = [Outcome(rel, "open", CHANGED_MEANWHILE) for rel in paths() if not rewrite(root, rel, change)]
    return outcomes or [Outcome(PLACE, "done")]


def listed(row: str, wordings: Wordings, at: Paths) -> str:
    """One row of a listing as it reads now: the path followed, the title replaced, the rest kept."""
    pieces, end = [], 0
    for found in _PATH.finditer(row):
        pieces += [_said(row[end:found.start()], wordings), _place(found, wordings, at)]
        end = found.end()
    return "".join((*pieces, _said(row[end:], wordings)))


def _place(found: re.Match[str], wordings: Wordings, at: Paths) -> str:
    if found["code"] is not None:
        return f"`{at.now(found['code'])}`"
    return f"[[{at.now(found['link'])}{without_words(found['rest'], wordings)}]]"


def _said(text: str, wordings: Wordings) -> str:
    """The title of a row goes whole; in a tag or a line of the person's own only the words go."""
    text = _TITLE.sub(lambda title: REMOVED if wordings.stand_in(title[0]) else title[0], text, count=1)
    return without_words(text, wordings)
