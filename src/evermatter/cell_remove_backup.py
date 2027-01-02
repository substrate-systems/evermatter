"""Leave one clean point in a cell's backup repository (OpenSpec remove-item-from-cloud-cell, steps 5 and 7).

`older` lists the points that a clean copy replaces, at once after its own backup and while the cell is still stopped.
`prune` forgets exactly those, rewrites every pack that holds something that nothing uses, and reads all that is left.
Both can run again after a stop, and `prune` then goes on with what is there.

The ids decide, and not the times: a clock that was wrong could give an older point a later time.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Collection, Iterable
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from .originals import is_sha256

# nosemgrep: ep-word-set -- the phases of this command.
PHASES = ("older", "prune")
POINTS_FILE = "points.json"


class Stop(StrEnum):
    REQUEST_INVALID = "REQUEST_INVALID"
    LISTING_UNREADABLE = "LISTING_UNREADABLE"
    CLEAN_POINT_MISSING = "CLEAN_POINT_MISSING"
    CLEAN_POINT_LISTED = "CLEAN_POINT_LISTED"
    UNKNOWN_POINT = "UNKNOWN_POINT"
    FORGET_FAILED = "FORGET_FAILED"
    PRUNE_FAILED = "PRUNE_FAILED"
    CHECK_FAILED = "CHECK_FAILED"
    POINT_LEFT = "POINT_LEFT"


class BackupStopped(RuntimeError):
    def __init__(self, code: Stop) -> None:
        self.code = code
        super().__init__(code.value)


def older(clean: str) -> list[str]:
    """The id of every point but the clean one. Nothing else may write to the repository until `prune` has ended."""
    points = _points()
    if clean not in points:
        raise BackupStopped(Stop.CLEAN_POINT_MISSING)
    return sorted(points.keys() - {clean})


def prune(clean: str, listed: Collection[str]) -> int:
    """Forget the `listed` points and delete what only they held. Returns how many points are left.

    A point that is older than the clean one and that nobody listed stops the run before anything is forgotten, because
    nobody knows what it holds.
    """
    points = _points()
    if clean not in points:
        raise BackupStopped(Stop.CLEAN_POINT_MISSING)
    if clean in listed:
        raise BackupStopped(Stop.CLEAN_POINT_LISTED)
    if any(taken <= points[clean] for name, taken in points.items() if name != clean and name not in listed):
        raise BackupStopped(Stop.UNKNOWN_POINT)
    going = sorted(points.keys() & set(listed))
    # `restic forget` with no id would apply a policy to every point.
    if going and not _done(["forget", *going]):
        raise BackupStopped(Stop.FORGET_FAILED)
    if not _done(["prune", "--max-unused", "0"]):
        raise BackupStopped(Stop.PRUNE_FAILED)
    if not _done(["check", "--read-data"]):
        raise BackupStopped(Stop.CHECK_FAILED)
    left = _points()
    if clean not in left:
        raise BackupStopped(Stop.CLEAN_POINT_MISSING)
    if left.keys() & set(listed):
        raise BackupStopped(Stop.POINT_LEFT)
    return len(left)


def _points() -> dict[str, datetime]:
    """The time of each point by its id. A listing that cannot be read whole stops the run."""
    with tempfile.TemporaryFile() as output:
        if not _done(["snapshots", "--json"], stdout=output):
            raise BackupStopped(Stop.LISTING_UNREADABLE)
        output.seek(0)
        try:
            found = {str(each["id"]): datetime.fromisoformat(each["time"]) for each in json.loads(output.read())}
        except (ValueError, TypeError, KeyError, RecursionError):
            raise BackupStopped(Stop.LISTING_UNREADABLE) from None
    if any(not is_sha256(name) or taken.tzinfo is None for name, taken in found.items()):
        raise BackupStopped(Stop.LISTING_UNREADABLE)
    return found


def _done(arguments: Iterable[str], stdout=subprocess.DEVNULL) -> bool:
    try:
        return not subprocess.run(["restic", *arguments], stdout=stdout, check=False).returncode
    except OSError:
        return False



def run(phase: str, request_dir: Path) -> dict[str, object]:
    """One phase for the points that the request names. What it says holds ids and counts, and tells nothing of the
    account. The ids are in a file, so that the command of the Job never changes."""
    try:
        asked = json.loads((request_dir / POINTS_FILE).read_text(encoding="ascii"))
        clean, listed = asked["clean"], asked.get("older")
        if not is_sha256(clean) or asked.keys() - {"clean", "older"}:
            raise ValueError
        if listed is not None and not (isinstance(listed, list) and all(map(is_sha256, listed))):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise BackupStopped(Stop.REQUEST_INVALID) from None
    if phase == "older":
        return {"older": older(clean)}
    if listed is None:
        raise BackupStopped(Stop.REQUEST_INVALID)
    return {"left": prune(clean, listed)}
