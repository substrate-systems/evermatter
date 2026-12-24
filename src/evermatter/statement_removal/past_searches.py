"""Delete the past searches that hold a wording, the whole line of each."""

from __future__ import annotations

import json
from pathlib import Path

from .. import privacy_log, query_log
from .progress import Progress
from .report import Outcome
from .rewriting import CHANGED_MEANWHILE
from .wordings import Wordings

PLACE = "past searches"


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Delete the lines. The list belongs to this computer and not to ``root``, and no page's path is followed."""

    def stays(line: str) -> bool:
        try:
            said = json.loads(line)
        except ValueError:
            said = line
        return not wordings.stand_in(said)

    with privacy_log.withholding(wordings.holds):
        done = query_log.keep_past_searches(stays)
    if not done:
        return [Outcome(PLACE, "open", CHANGED_MEANWHILE)]
    return [Outcome(PLACE, "done")]
