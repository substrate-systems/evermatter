"""The old text of a corrected Source. No reply answers from it, but it still holds what it said."""

from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path

from .. import source_corrections, source_custody
from . import deletion
from .report import KEPT_LETTERS, Outcome, stays
from .wordings import Wordings

PLACE = "corrected_texts"
#: How a mark names one. Its words are cut, so it need not have been shown in full.
PREFIX = "corrected-text:"


def clean(
    root: Path, wordings: Wordings, *, marked: Collection[str] = (), write: Callable[[str, str], None]
) -> list[Outcome]:
    """Cut the words from each marked old text. ``write(path, text)`` is the removal's own page writer, which
    makes no entry in the page history; the correction's receipt and its links stay as they are."""
    outcomes = []
    owners, _unplaced = source_corrections._owners(root, source_corrections.replaced_identities(root))  # noqa: SLF001
    for identity, paths in sorted(owners.items()):
        name = f"{PREFIX}{identity}"
        for path in paths:
            data = deletion.read(root, path)
            text = "" if data is None else data.decode("utf-8", "replace")
            if not wordings.holds(text):
                continue
            if (refusal := source_custody.erase_refusal(root, text)) is not None:
                outcomes.append(stays(name, wordings.stand_in(text), f"{refusal[1]}; its text is never changed", text))
            elif name not in marked:
                outcomes.append(stays(name, wordings.stand_in(text), "nobody marked the old text of this correction", text))
            else:
                write(path, wordings.replaced(text))
                left = deletion.read(root, path)
                if wordings.stand_in(left):
                    outcomes.append(Outcome(name, "open", "the old text could not be cut by the words alone", text))
                elif wordings.holds(left):
                    outcomes.append(stays(name, False, KEPT_LETTERS))
    return outcomes or [Outcome(PLACE, "done")]
