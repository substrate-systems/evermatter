"""Where the vault's disk goes, and when the owner should hear that it is running low.

One function reads free space and bytes by category for `evermatter doctor` and `inspect_memory media.status`.
A figure that cannot be read is None, never zero. A write that a floor refuses reads only recorded figures, so it
answers at once; the status report reads the disk, each walk within a time budget.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import media_capacity
from .cli_ops import OpError
from .governance import principal

log = logging.getLogger(__name__)

#: What an HTTP refusal for room tells a client to wait when eviction can cover the shortfall: the woken eviction
#: worker starts within a second, and one pass frees room well inside this window.
SPACE_RETRY_AFTER_SECONDS = 30
#: A queued save that waits longer than this is a failing write path, and the owner hears of it.
QUEUE_WARNING_SECONDS = 300.0
#: The owner is warned before the floor refuses a write: below this many floors, or this fraction of the volume.
WARNING_FLOOR_MULTIPLE = 2
WARNING_VOLUME_FRACTION = 0.03
#: A statvfs block count is in 512-byte units, whatever the filesystem's block size.
_BLOCK_UNIT = 512
#: Each walk of the status report (the state directory, the cached copies) stops after this long; its figure is then unknown.
STATUS_WALK_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class RefusalFacts:
    """What a refused write says about the disk besides the floor, all recorded: the originals' bytes and when
    they were counted, and what eviction could free. ``evictable_bytes`` is None when unknown, and a lower
    bound when ``evictable_at_least``; ``eviction_blocked`` names why no eviction can run (a `media_store`
    `EVICTION_*` reason); ``store_busy`` says the store has not answered because an earlier read holds it, and
    ``store_slow`` that it has not answered in time. ``worker_present`` says that an eviction worker in this
    process takes a request for room; one that is not here cannot be woken."""

    originals_bytes: int | None
    originals_as_of: str | None
    evictable_bytes: int | None
    evictable_at_least: bool = False
    eviction_blocked: str | None = None
    store_busy: bool = False
    store_slow: bool = False
    worker_present: bool = False


#: What a person can do when eviction cannot run, by the reason `media_store` gives; each ends the advice sentence.
_EVICTION_BLOCKED = {
    "no_store": "The vault has no media store, so no original can be evicted; add one, or",
    "off": "Eviction of local originals is turned off in the media store policy; turn it on, or",
    "not_authorised": "The storage protection policy does not authorise eviction of local originals; "
                      "authorise it there, or",
    "store_unavailable": "The store that holds the verified copies cannot be reached, so no original can be evicted; "
                         "reconnect it (a drive must be mounted), or",
    "drained": "Evermatter has paused eviction while this store hands its originals back; to make room,",
}


class SpaceRefusal(OpError):
    """The refusal of an allocation that would leave less than the floor free: `MEDIA_SPACE_BUSY`.

    It is raised inside the allocation lock from the room's own figures alone, and says only what those show.
    `make_room` evicts idle cached copies for the shortfall, with no lock held. The code that answers with the
    refusal, once its locks are released, calls `explain` once (`explain_refusal` does so for any error), and
    `as_public_dict` does so for an answer that nobody explained: the message, details and remediation then say
    whether waiting can help. That holds when the evictable copies cover the
    shortfall, or may cover it (the count failed, or stopped at its window); the refusal then wakes this process's
    eviction worker for the free space the allocation needs, and the worker checks the coverage itself. Where no
    worker in this process can take the request, `explain` wakes nothing and says when the worker next runs. A
    shortfall that eviction cannot cover wakes nothing either.
    """

    def __init__(self, vault: Path | None, *, free: int, floor: int, size: int | None, needed: int,
                 reserved: int, hydration: bool, files: int = 1) -> None:
        self.vault = vault
        self.explained = False
        self.wakes_worker = False
        bound = principal.current_principal()
        #: The disk's figures are the owner's to read, as `disk_warning`'s are (D10). A refusal built for a bound
        #: caller who is not the owner says the outcome and the remedy only. With no caller bound, the code is the
        #: local process itself (the worker, the CLI), and its log keeps the figures.
        self.owner_figures = bound is None or bound.audience_id == principal.OWNER_AUDIENCE
        #: The bytes that `make_room` evicted before this refusal was raised again.
        self.evicted = 0
        self._figures = {"free": free, "floor": floor, "size": size, "needed": needed, "reserved": reserved,
                         "hydration": hydration, "files": files}
        super().__init__(media_capacity.UPLOAD_SPACE_BUSY, "", details={})
        self._say(None)

    def renewed(self) -> SpaceRefusal:
        """The same refusal built for the caller bound now, for an answer given later on another thread."""
        return SpaceRefusal(self.vault, **self._figures)

    @property
    def shortfall(self) -> int:
        """The bytes that must come free for this allocation to meet its floor."""
        figures = self._figures
        return figures["needed"] + figures["reserved"] + figures["floor"] - figures["free"]

    def make_room(self) -> int:
        """Evict idle cached copies, least valuable first, for the shortfall; the bytes freed. Hold no lock."""
        if self.vault is None or self.shortfall <= 0:
            return 0
        from . import media_store

        try:
            return media_store.evict_for_room(self.vault, self.shortfall)
        except Exception:  # noqa: BLE001 - the refusal must still answer; the worker's own pass evicts later
            log.debug("could not evict for room", exc_info=True)
            return 0

    def explain(self, *, defer_coverage: bool = False) -> SpaceRefusal:
        """Read the recorded figures, say whether waiting can help and wake the worker where room may come.

        Call it once, where the refusal is answered, with no lock held: it reads the media store and its probe may
        wait on a store that does not answer. Calling it again changes nothing.
        With deferred coverage, report unknown room and let the existing worker check whether it can help.
        """
        if not self.explained:
            self.explained = True
            if defer_coverage and self.vault is not None:
                from . import media_worker

                facts = RefusalFacts(None, None, None, worker_present=media_worker.eviction_worker_present(self.vault))
            else:
                facts = refusal_facts(self.vault)
            self._say(facts)
            if self.vault is not None and self.wakes_worker:
                from . import media_worker

                media_worker.request_eviction(self.vault, self._figures["free"] + self.shortfall)
        return self

    def as_public_dict(self) -> dict[str, object]:
        """The refusal as the answer a caller gets (`error_dict`, `public_refusal`, `str`), explained first.

        A refusal that leaves a lock-free place unexplained is explained where it becomes an answer, which is after
        its raiser's locks are released. A caller that reads only the code gets no text and wakes nothing.
        """
        self.explain()
        return super().as_public_dict()

    def _say_without_figures(self, size: int | None, waiting: bool | None) -> None:
        """The refusal for a caller who is not the owner: the outcome, whether waiting helps, and who can act."""
        if waiting:
            next_step = "Eviction of local originals is freeing space now; retry shortly."
        elif waiting is None:
            next_step = "Whether eviction can free room is not known; retry later, or ask the vault's owner to free disk space."
        else:
            next_step = "Ask the vault's owner to free disk space on the vault's volume."
        self.message = f"Not kept: the vault's disk has too little room for this. {next_step}"
        self.remediation = None
        self.details = {"size_bytes": size, "waiting_can_help": waiting}
        self.args = (f"{media_capacity.UPLOAD_SPACE_BUSY}: {self.message}",)

    def _say(self, facts: RefusalFacts | None) -> None:
        figures = self._figures
        free, floor, size, needed = figures["free"], figures["floor"], figures["size"], figures["needed"]
        held = f" Other uploads have reserved {figures['reserved']:,} bytes." if figures["reserved"] else ""
        freed = f" Evermatter evicted {self.evicted:,} bytes of stored copies for this, and the room is still short." \
            if self.evicted else ""
        used = "" if facts is None or facts.originals_bytes is None else (
            f" Evermatter's stored originals used {facts.originals_bytes:,} bytes when last counted"
            + (f" ({facts.originals_as_of})." if facts.originals_as_of else "."))
        files = figures["files"]
        allocation = f" {'needs' if files == 1 else 'need'} {needed:,} bytes of allocation"
        what = ("The hydration" if figures["hydration"]
                else "An upload" if size is None else f"The {size:,}-byte original" if files == 1
                else f"The {files} files, {size:,} bytes together,")
        evictable = None if facts is None else facts.evictable_bytes
        blocked = None if facts is None else facts.eviction_blocked
        at_least = facts is not None and facts.evictable_at_least
        busy = facts is not None and facts.store_busy
        slow = facts is not None and facts.store_slow
        covered = blocked is None and evictable is not None and evictable >= self.shortfall
        # Unknown, never "no": the count failed, or it stopped at its window short of the shortfall with more beyond
        # it. The worker's own coverage check decides, so the refusal wakes it as for a covered shortfall.
        unknown = blocked is None and not covered and (evictable is None or at_least)
        present = facts is not None and facts.worker_present
        helpable = covered or unknown
        #: The worker is woken only where room may come, and only where a worker in this process can take the request.
        self.wakes_worker = helpable and present
        # A slow store is waited for, and a worker elsewhere runs on its own schedule: neither promises a retry.
        waiting: bool | None = covered
        if unknown or (slow and covered) or (helpable and not present):
            waiting = None
        if not self.owner_figures:
            self._say_without_figures(size, waiting)
            return
        unchecked = unknown and evictable == 0
        # With no media store there is no upload floor: the hard floor is the only one to lower, by this key.
        lower = "set `small_save_floor_bytes` lower in the media store policy" if blocked == "no_store" \
            else "lower the floor"
        free_space = f"free disk space on the vault's volume, or {lower}."
        if blocked is not None:
            advice = f"{_EVICTION_BLOCKED[blocked]} {free_space}"
        elif helpable and not present and facts is not None:
            from .media_worker import EVICTION_INTERVAL_SECONDS

            advice = (f"No media worker in this process can take this request. Eviction runs on the worker's own "
                      f"schedule, about every {EVICTION_INTERVAL_SECONDS:.0f} seconds, and only down to its own "
                      f"target, so it may not free this much, or any. {free_space}")
        elif evictable is None:
            advice = "Free disk space on the vault's volume, or lower the floor."
        elif slow and covered:
            advice = ("The store that holds the verified copies is slow to answer; Evermatter will evict original "
                      f"copies once it does. {free_space}")
        elif waiting and busy:
            advice = ("The store that holds the verified copies is busy; eviction frees space when it answers. "
                      "Retry shortly.")
        elif waiting:
            advice = "Eviction of local originals is freeing space now; retry shortly."
        elif unchecked:
            advice = ("The first cached copies checked cannot be evicted now, and the others were not checked; "
                      f"{free_space}")
        elif evictable > 0:
            advice = (f"Eviction can free {'at least ' if at_least else 'at most '}{evictable:,} of the "
                      f"{self.shortfall:,} bytes this needs{', and more may follow' if at_least else ''}; {free_space}")
        else:
            advice = f"No stored original can be evicted to free space; {free_space}"
        self.message = (f"Not kept: the vault has {free:,} bytes free and keeps a {floor:,}-byte floor.{held}{freed}{used} "
                        f"{what}{allocation}. {advice}")
        # The advice is the message's last sentence; a second copy would be rendered after it.
        self.remediation = None
        self.details = {"free_bytes": free, "floor_bytes": floor, "size_bytes": size,
                        "shortfall_bytes": self.shortfall, "evicted_bytes": self.evicted,
                        "evictable_bytes": evictable,
                        "evictable_is_lower_bound": at_least and evictable is not None,
                        "eviction_blocked": blocked, "eviction_store_busy": busy, "eviction_store_slow": slow,
                        "originals_bytes": None if facts is None else facts.originals_bytes,
                        "originals_as_of": None if facts is None else facts.originals_as_of,
                        "waiting_can_help": waiting}
        self.args = (f"{media_capacity.UPLOAD_SPACE_BUSY}: {self.message}",)


def explain_refusal(error: BaseException) -> BaseException:
    """``error``, explained if it is a refusal for room, for a place that answers with it once its locks are released."""
    if isinstance(error, SpaceRefusal):
        error.explain()
    return error


def retry_headers(error: OpError) -> dict[str, str]:
    """The `Retry-After` header for an HTTP refusal for room, which is set only when waiting can help."""
    if error.code == media_capacity.UPLOAD_SPACE_BUSY and (error.details or {}).get("waiting_can_help"):
        return {"Retry-After": str(SPACE_RETRY_AFTER_SECONDS)}
    return {}


#: Whether this system reports the blocks a file takes (POSIX does; Windows has no ``st_blocks``).
_REPORTS_ALLOCATION = hasattr(os.stat_result, "st_blocks")


def _allocated(path: Path, deadline: float) -> int | None:
    """The bytes the volume allocates to the tree under ``path``; a file that vanishes mid-walk counts nothing.

    None where the system reports no allocation (Windows has no ``st_blocks``), so the figure is unknown, not 0.
    Raises `TimeoutError` once ``deadline`` (a monotonic time) has passed, so the walk never outlasts its budget.
    """
    if not _REPORTS_ALLOCATION:
        return None
    total = 0
    pending = [path]
    while pending:
        if time.monotonic() > deadline:
            raise TimeoutError(f"counting {path.name} took longer than the status budget")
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


@dataclass(frozen=True, slots=True)
class _State:
    """The allocated bytes of the machine-local state, and whether they share the vault's volume; None where the
    walk failed or ran out of time."""

    state: int | None
    on_vault_volume: bool | None


@dataclass(frozen=True, slots=True)
class _Backups:
    """The allocated bytes of the configured local backup repository when it is on the vault's volume.

    ``bytes`` is None with a ``reason`` when the figure is not this volume's: no backup is configured, the
    repository is remote or on another volume, or the walk failed. ``on_vault_volume`` is False for the cases that
    put no backup byte on this volume, so they leave the other use whole, and None where it is unknown.
    """

    bytes: int | None
    on_vault_volume: bool | None
    reason: str | None = None


def _state_bytes(vault: Path) -> _State:
    from .state_paths import vault_state_dir

    deadline = time.monotonic() + STATUS_WALK_SECONDS
    try:
        directory = vault_state_dir(vault)
        if not directory.is_dir():
            return _State(0, True)
        same = directory.stat().st_dev == vault.stat().st_dev
        return _State(_allocated(directory, deadline), same)
    except (OSError, ValueError, TimeoutError):
        return _State(None, None)


def _backup_bytes(vault: Path) -> _Backups:
    """The configured local backup repository's allocated bytes, when it is on the vault's volume.

    The repository is the backup configuration's `repository`. A remote repository, one on another volume and the
    lack of a backup put no backup byte on this disk, and the figure is then null with the reason, never 0.
    """
    from . import vault_backup
    from .backup_repository import require_external_repository

    deadline = time.monotonic() + STATUS_WALK_SECONDS
    try:
        config = vault_backup.load_config(vault)
        if config is None:
            return _Backups(None, False, "no backup is configured for this vault")
        repository = require_external_repository(vault, config.repository)
        if repository is None:
            return _Backups(None, False, "the backup repository is remote, so it uses none of this disk")
        if repository.stat().st_dev != vault.stat().st_dev:
            return _Backups(None, False, "the backup repository is on another volume")
        allocated = _allocated(repository, deadline)
        if allocated is None:
            return _Backups(None, None, "this system does not report the space that files take on disk")
        return _Backups(allocated, True)
    except FileNotFoundError:
        return _Backups(None, None, "the backup repository does not exist yet")
    except vault_backup.ConfigError:
        return _Backups(None, None, "the backup configuration cannot be read")
    except (OSError, ValueError, TimeoutError):
        return _Backups(None, None, "the backup repository could not be measured in time")


def refusal_facts(vault: Path | None) -> RefusalFacts:
    """The recorded figures a refused write reports.

    Every figure is a recorded one: the last inventory of the originals and a bounded read of the ledger's
    cached-copy rows, after the check that eviction can run at all. Nothing walks the state directory or reads a
    file, so a refusal answers at once.
    """
    if vault is None:
        return RefusalFacts(None, None, None)
    from . import media_store, media_worker

    recorded = media_store.recorded_local_originals(vault)
    room = media_store.evictable_room(vault)
    return RefusalFacts(None if recorded is None else recorded["bytes"],
                        None if recorded is None else recorded["observed_at"],
                        None if room is None else room.bytes, room is not None and room.at_least,
                        None if room is None else room.blocked, room is not None and room.store_busy,
                        room is not None and room.store_slow, media_worker.eviction_worker_present(vault))


def report(vault: Path) -> dict[str, object]:
    """Free space, the floors and bytes by category for the vault's volume, each figure None when unknown.

    The categories are disjoint. `originals` is the plaintext bytes that the last inventory recorded for the bound
    originals on the volume, as of `originals_observed_at`; `state` and `backups` are allocated bytes read now.
    `backups` is the configured local backup repository when it is on this volume, else None with
    `backups_unknown_reason`. `other` is the volume's used bytes now less those, so it counts everything else on
    the disk. It is None when an input is unknown or the inputs disagree (they sum to more than the used bytes),
    and `other_as_of` names the inventory time that it rests on. State or backups on another volume are not
    subtracted from this one.
    `cached_originals_bytes` is a part of `originals` that eviction can free, not a category.
    """
    from . import media_store

    vault = Path(vault).resolve()
    measured_at = datetime.now(UTC).isoformat(timespec="seconds")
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
    state, backups = _state_bytes(vault), _backup_bytes(vault)
    try:
        cached: int | None = media_store.cached_bytes(vault, seconds=STATUS_WALK_SECONDS)
    except (media_store.MediaStoreError, OSError, TimeoutError):
        cached = None
    originals = None if recorded is None else recorded["bytes"]
    if (
        used is None or originals is None or state.on_vault_volume is None or backups.on_vault_volume is None
        # An on-volume part that could not be measured leaves the rest unknown too.
        or (state.on_vault_volume and state.state is None) or (backups.on_vault_volume and backups.bytes is None)
    ):
        other = None
    else:
        counted = originals + (state.state if state.on_vault_volume else 0) + (backups.bytes or 0)
        other = used - counted if used >= counted else None
    return {
        "measured_at": measured_at,
        "total_bytes": total,
        "free_bytes": free,
        "used_bytes": used,
        "hard_floor_bytes": None if floors is None else floors.hard,
        "upload_floor_bytes": None if floors is None else floors.upload,
        "categories": {
            "originals": originals,
            "state": state.state,
            "backups": backups.bytes,
            "other": other,
        },
        "backups_unknown_reason": backups.reason,
        "cached_originals_bytes": cached,
        "state_on_vault_volume": state.on_vault_volume,
        "originals_observed_at": None if recorded is None else recorded["observed_at"],
        "other_as_of": None if other is None or recorded is None else recorded["observed_at"],
    }


def warning(vault: Path) -> str | None:
    """One line telling the owner that the disk is close to refusing writes, or that a save has waited too long.

    None when nothing is wrong or the figures are unknown: an unknown reading never raises an alarm. The line
    leads with the outcome. Each recall asks for it, so it reads the volume, the owner's policy, one recorded
    inventory and the oldest open save by two index seeks, and never counts the queue. Below its upload floor, a
    vault that has evicted originals also hears that they cannot come back until space frees.
    """
    from . import media_store, write_intake

    lines = []
    try:
        floors = media_capacity.floors(vault)
        usage = shutil.disk_usage(vault)
    except (OSError, ValueError):
        floors = usage = None
    if usage is not None and floors is not None:
        free = usage.free
        if free < max(WARNING_FLOOR_MULTIPLE * floors.hard, WARNING_VOLUME_FRACTION * usage.total):
            lines.append(f"Evermatter's disk has {_gb(free)} free; saves stop at {_gb(floors.hard)}." if floors.hard
                         else f"Evermatter's disk has {_gb(free)} free and its hard floor is off, so nothing stops "
                              "saves before it fills.")
        # A hydration of a large original meets the upload floor, or the hard floor where none is set.
        hydration = floors.hard if floors.upload is None else floors.upload
        recorded = media_store.recorded_local_originals(vault) if free < hydration else None
        if recorded is not None and recorded["evicted"]:
            lines.append(f"Files that Evermatter moved off this disk cannot come back until {_gb(hydration)} is free.")
    age = write_intake.oldest_open_age(vault)
    if age is not None and age > QUEUE_WARNING_SECONDS:
        lines.append(f"A queued save has waited {int(age // 60)} minutes.")
    return " ".join(lines) or None


def _gb(size: int) -> str:
    """A size in GiB to the figures a person reads; a non-zero size below the first decimal is not shown as zero."""
    if 0 < size < 0.05 * 1024**3:
        return "under 0.1 GiB"
    return f"{size / 1024**3:.0f} GiB" if size >= 10 * 1024**3 else f"{size / 1024**3:.1f} GiB"


def describe(figures: dict[str, object]) -> str:
    """One line for a person: free space, the floor, and each category, with `unknown` where a figure is None."""

    def size(value: object) -> str:
        return "unknown" if value is None else _gb(int(value))  # type: ignore[call-overload]

    categories = figures["categories"]
    assert isinstance(categories, dict)
    parts = ", ".join(f"{name} {size(categories[name])}" for name in ("originals", "state", "backups", "other"))
    floor = "no floor set" if figures["hard_floor_bytes"] is None else f"saves stop at {size(figures['hard_floor_bytes'])}"
    why = f" Backups unknown: {figures['backups_unknown_reason']}." if categories["backups"] is None and \
        figures.get("backups_unknown_reason") else ""
    # The originals' figure is the last inventory's, not a reading of now; the line says when it was counted.
    counted = f" (originals counted {figures['originals_observed_at']})" if categories["originals"] is not None \
        and figures.get("originals_observed_at") else ""
    return (f"{size(figures['free_bytes'])} free of {size(figures['total_bytes'])}; {floor}. "
            f"In use{counted}: {parts}; {size(figures['cached_originals_bytes'])} of the originals are cached copies.{why}")
