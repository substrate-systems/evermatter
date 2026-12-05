"""A run's session files on disk: every session record, and the sessions that left none.

``run.play`` writes a session's ``session.json`` only after the session returns. A session cut short (an
interrupt, a killed process, a refused limit) leaves a paid transcript and no record. Its cost is unknown, so
the budget and the report count it at its full cap (``cap_usd * interrupted``), and the report marks its
totals partial. The budget and the report read the run through here, so they cannot disagree on what a
session is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

#: A case's current session folder, and the folders that hold its earlier attempts (``run.keep_attempt``).
CURRENT = "arms/*/sessions/*"
EARLIER = "arms/*/sessions/*/attempt-*"
TRANSCRIPT = "transcript.jsonl"
RECORD = "session.json"


@dataclass(frozen=True)
class Found:
    #: The records of each case's latest session, and of its earlier attempts.
    current: list[dict]
    earlier: list[dict]
    #: How many current and earlier session folders hold a transcript and no record.
    interrupted: int
    interrupted_earlier: int


def _read(run_dir: Path, pattern: str) -> tuple[list[dict], int]:
    records, interrupted = [], 0
    for folder in sorted(run_dir.glob(pattern)):
        if (folder / RECORD).exists():
            records.append(json.loads((folder / RECORD).read_text()))
        elif (folder / TRANSCRIPT).exists():
            interrupted += 1
    return records, interrupted


def read(run_dir: Path) -> Found:
    current, interrupted = _read(run_dir, CURRENT)
    earlier, interrupted_earlier = _read(run_dir, EARLIER)
    return Found(current, earlier, interrupted, interrupted_earlier)
