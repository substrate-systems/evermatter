"""Where the vault's disk goes, and when the owner should hear that it is running low.

One function reads free space and bytes by category for `evermatter doctor` and `inspect_memory media.status`.
A figure that cannot be read is None, never zero. Writes that a floor refuses use `refusal_facts`, which
reads only recorded and cheap figures so that the refusal answers at once.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import media_capacity
from .cli_ops import OpError

log = logging.getLogger(__name__)

#: What an HTTP refusal for room tells a client to wait when evictable originals exist: the woken eviction
#: worker starts within a second, and one pass frees room well inside this window.
SPACE_RETRY_AFTER_SECONDS = 30
#: A queued save that waits longer than this is a failing write path, and the owner hears of it.
QUEUE_WARNING_SECONDS = 300.0
#: The owner is warned before the floor refuses a write: below this many floors, or this fraction of the volume.
WARNING_FLOOR_MULTIPLE = 2
WARNING_VOLUME_FRACTION = 0.03
#: The state directory keeps a backup copy under one of these names; every other entry is state.
_BACKUP_DIRECTORY = "backups"
_BACKUP_SUFFIX = ".bak"
#: A statvfs block count is in 512-byte units, whatever the filesystem's block size.
_BLOCK_UNIT = 512


@dataclass(frozen=True, slots=True)
class RefusalFacts:
    """What a refused write says about the disk besides the floor: Evermatter's bytes, and whether waiting helps."""

    evermatter_bytes: int | None
    waiting_can_help: bool


class SpaceRefusal(OpError):
    """The refusal of an allocation that would leave less than the floor free: `MEDIA_SPACE_BUSY`.

    It is raised inside the allocation lock from the room's own figures alone. `explain` adds what the owner needs
    to act, which walks the state directory, so `upload_room` calls it after it has released the lock. It also
    wakes the eviction worker, which frees room off the request, and answers at once. The message says whether
    waiting can help: only when evictable local originals exist.
    """

    def __init__(self, vault: Path | None, *, free: int, floor: int, size: int | None, needed: int | None,
                 reserved: int, hydration: bool, files: int = 1) -> None:
        self.vault = vault
        self.explained = False
        self._figures = {"free": free, "floor": floor, "size": size, "needed": needed, "reserved": reserved,
                         "hydration": hydration, "files": files}
        super().__init__(media_capacity.UPLOAD_SPACE_BUSY, "", details={})
        self._say(None)

    def explain(self) -> SpaceRefusal:
        """Name Evermatter's own bytes and whether waiting can help; wake the eviction worker. Idempotent."""
        if not self.explained:
            self.explained = True
            self._say(refusal_facts(self.vault))
        return self

    def _say(self, facts) -> None:
        figures = self._figures
        free, floor, size, needed = figures["free"], figures["floor"], figures["size"], figures["needed"]
        held = f" Other uploads have reserved {figures['reserved']:,} bytes." if figures["reserved"] else ""
        used = "" if facts is None or facts.evermatter_bytes is None else (
            f" Evermatter's originals and state use {facts.evermatter_bytes:,} bytes.")
        files = figures["files"]
        allocation = "" if needed is None else f" {'needs' if files == 1 else 'need'} {needed:,} bytes of allocation"
        what = ("The hydration" if figures["hydration"]
                else "An upload" if size is None else f"The {size:,}-byte original" if files == 1
                else f"The {files} files, {size:,} bytes together,")
        waiting = facts is not None and facts.waiting_can_help
        if facts is None:
            advice = "Free disk space on the vault's volume, or lower the floor."
        elif waiting:
            advice = "Eviction of local originals is freeing space now; retry shortly."
        else:
            advice = "No stored original can be evicted to free space; free disk space on the vault's volume, or lower the floor."
        self.message = (f"Not kept: the vault has {free:,} bytes free and keeps a {floor:,}-byte floor.{held}{used} "
                        f"{what}{allocation}. {advice}")
        # The advice is the message's last sentence; a second copy would be rendered after it.
        self.remediation = None
        self.details = {"free_bytes": free, "floor_bytes": floor, "size_bytes": size,
                        "evermatter_bytes": None if facts is None else facts.evermatter_bytes,
                        "waiting_can_help": waiting}
        self.args = (f"{media_capacity.UPLOAD_SPACE_BUSY}: {self.message}",)


def retry_headers(error: OpError) -> dict[str, str]:
    """The `Retry-After` header for an HTTP refusal for room, which is set only when waiting can help."""
    if error.code == media_capacity.UPLOAD_SPACE_BUSY and (error.details or {}).get("waiting_can_help"):
        return {"Retry-After": str(SPACE_RETRY_AFTER_SECONDS)}
    return {}


def _allocated(path: Path) -> int:
    """The bytes the volume allocates to the tree under ``path``; a file that vanishes mid-walk counts nothing."""
    total = 0
    pending = [path]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        else:
                            total += entry.stat(follow_symlinks=False).st_blocks * _BLOCK_UNIT
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _state_bytes(vault: Path) -> tuple[int | None, int | None]:
    """The allocated bytes of the vault's machine-local state, and of the backups within it; None when unreadable."""
    from .state_paths import vault_state_dir

    try:
        directory = vault_state_dir(vault)
        if not directory.is_dir():
            return 0, 0
        state = backups = 0
        with os.scandir(directory) as entries:
            for entry in entries:
                size = _allocated(Path(entry.path)) if entry.is_dir(follow_symlinks=False) \
                    else entry.stat(follow_symlinks=False).st_blocks * _BLOCK_UNIT
                if entry.name == _BACKUP_DIRECTORY or entry.name.endswith(_BACKUP_SUFFIX):
                    backups += size
                else:
                    state += size
        return state, backups
    except (OSError, ValueError):
        return None, None


def refusal_facts(vault: Path | None) -> RefusalFacts:
    """The cheap facts a refused write reports; the refusal also asks the eviction worker for a pass.

    Evermatter's bytes are its recorded originals plus its state, or None when the originals were never counted.
    Waiting helps only when eviction could free a cached original.
    """
    if vault is None:
        return RefusalFacts(None, False)
    from . import media_store, media_worker

    try:
        media_worker.request_eviction(vault)
    except Exception:  # noqa: BLE001 - the refusal must still answer; the worker's own timer runs eviction
        log.debug("could not ask for an eviction pass", exc_info=True)
    recorded = media_store.recorded_local_originals(vault)
    state, backups = _state_bytes(vault)
    known = recorded is not None and state is not None and backups is not None
    evictable = media_store.evictable_bytes(vault)
    return RefusalFacts(
        recorded["bytes"] + state + backups if known else None,
        bool(evictable),
    )


def report(vault: Path) -> dict[str, object]:
    """Free space, the floors and bytes by category for the vault's volume, each figure None when unknown.

    Every category counts allocated bytes except `originals`, which counts the plaintext bytes that the last
    inventory recorded for the bound originals on the volume, cached copies included. `derived_cache` is the
    allocated bytes of the cached copies of stored originals, a part of `originals` that eviction can free.
    `other` is the volume's used bytes less originals, state and backups, so it counts everything else on the disk.
    """
    from . import media_store

    vault = Path(vault).resolve()
    try:
        usage = shutil.disk_usage(vault)
        total, free, used = usage.total, usage.free, usage.used
    except OSError:
        total = free = used = None
    floors = None
    try:
        floors = media_capacity.floors(vault) if total is not None else None
    except (OSError, ValueError):
        pass
    recorded = media_store.recorded_local_originals(vault)
    state, backups = _state_bytes(vault)
    try:
        cached: int | None = media_store.cached_bytes(vault)
    except (media_store.MediaStoreError, OSError):
        cached = None
    originals = None if recorded is None else recorded["bytes"]
    parts = (originals, state, backups)
    other = None if used is None or any(part is None for part in parts) else max(used - sum(parts), 0)
    return {
        "total_bytes": total,
        "free_bytes": free,
        "used_bytes": used,
        "hard_floor_bytes": None if floors is None else floors[1],
        "upload_floor_bytes": None if floors is None else floors[0],
        "categories": {
            "originals": originals,
            "derived_cache": cached,
            "state": state,
            "backups": backups,
            "other": other,
        },
        "originals_observed_at": None if recorded is None else recorded["observed_at"],
    }


def warning(vault: Path) -> str | None:
    """One line telling the owner that the disk is close to refusing writes, or that a save has waited too long.

    None when nothing is wrong or the figures are unknown: an unknown reading never raises an alarm. The line
    leads with the outcome.
    """
    from . import write_intake

    lines = []
    try:
        floors = media_capacity.floors(vault)
        usage = shutil.disk_usage(vault)
    except (OSError, ValueError):
        floors, usage = None, None
    if floors is not None and usage is not None:
        hard = floors[1]
        if usage.free < max(WARNING_FLOOR_MULTIPLE * hard, WARNING_VOLUME_FRACTION * usage.total):
            lines.append(f"Evermatter's disk has {_gb(usage.free)} free; saves stop at {_gb(hard)}.")
    queued = write_intake.status(vault)
    age = queued.get("oldest_open_age_seconds") if isinstance(queued, dict) else None
    if isinstance(age, (int, float)) and age > QUEUE_WARNING_SECONDS:
        lines.append(f"A queued save has waited {int(age // 60)} minutes.")
    return " ".join(lines) or None


def _gb(size: int) -> str:
    return f"{size / 1024**3:.0f} GB" if size >= 10 * 1024**3 else f"{size / 1024**3:.1f} GB"


def describe(figures: dict[str, object]) -> str:
    """One line for a person: free space, the floor, and each category, with `unknown` where a figure is None."""

    def size(value: object) -> str:
        return "unknown" if value is None else _gb(int(value))  # type: ignore[call-overload]

    categories = figures["categories"]
    assert isinstance(categories, dict)
    parts = ", ".join(f"{name.replace('_', ' ')} {size(categories[name])}"
                      for name in ("originals", "derived_cache", "state", "backups", "other"))
    floor = "no floor set" if figures["hard_floor_bytes"] is None else f"saves stop at {size(figures['hard_floor_bytes'])}"
    return f"{size(figures['free_bytes'])} free of {size(figures['total_bytes'])}; {floor}. In use: {parts}."
