"""Runs the cleaners of everything that waits or lies aside: replies, saves, the bin, unapplied texts and uploads."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from .. import privacy_log
from . import bin_entries, corrected_texts, deletion, media_text, replies, saves, unfinished
from .marks import require_shown
from .progress import Progress
from .report import Outcome
from .wordings import Wordings


def clean(
    root: Path, wordings: Wordings, *, marked: Mapping[str, bool] | None = None, progress: Progress,
    write: Callable[[str, str], None],
) -> list[Outcome]:
    """Clean all of these places; call again with the same marks until each outcome is `done` or stays named.

    What a chat could be handed goes first. ``marked`` holds the ids that a find list gave and the person chose, each
    with whether it was shown in full. What goes whole must have been; replies and corrected texts only lose words.
    ``write`` is described at ``corrected_texts.clean``. The caller holds the memory's write boundary, has called
    ``saves.wait_until_none_under_way`` before it, and saves ``progress`` whenever an entry is set.
    """
    root, marked = Path(root), marked or {}
    require_shown({name: shown for name, shown in marked.items()
                   if name != replies.SHARED and not name.startswith(corrected_texts.PREFIX)})
    with privacy_log.withholding(wordings.holds):
        return [
            *replies.clean(root, wordings, marked=marked, progress=progress),
            *saves.clean(root, wordings, progress=progress),
            *corrected_texts.clean(root, wordings, marked=marked, write=write),
            *media_text.clean(root, wordings, marked=marked, progress=progress),
            *bin_entries.clean(root, wordings, marked=marked, progress=progress),
            *unfinished.clean(root, wordings, marked=marked),
            *deletion.shared_bytes(root, progress),
            *deletion.recorded_copies(progress),
        ]
