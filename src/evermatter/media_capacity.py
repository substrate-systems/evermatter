"""The one classification rule for media originals: text, offloadable artifact or resident artifact (D12).

The rule is pure arithmetic over configured bounds, so the CLI, the adoption
inventory, offload and eviction all import it and no caller keeps a copy.
"""

from __future__ import annotations

import functools
import logging
import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, NamedTuple

from . import sidecar_store

log = logging.getLogger(__name__)

# These three classes are the closed set that design D12 fixes; no caller extends them.
TEXT = "text"
OFFLOADABLE = "offloadable"
RESIDENT = "resident"

# age's STREAM format fixes the chunk and tag sizes (age v1 specification).
AGE_CHUNK_BYTES = 64 * 1024
AGE_TAG_BYTES = 16
# An upper bound on the header and nonce: one X25519 recipient measures 184 bytes.
# An underestimate would encrypt a file that the store then refuses by size.
AGE_HEADER_BYTES = 1024
# The store policy's default volume fraction (D12, choice 3); cellctl may render another.
DEFAULT_VOLUME_FRACTION = 0.25
# Every original, whatever its size, meets only the hard floor, which stops the disk filling, on every vault that
# is metered: a personal install, and any vault with an upload floor. Hydration of an evicted original larger than
# `small_save_bytes` keeps the upload floor, or the hard floor where the owner set none; a smaller one meets the hard
# floor. The unset hard floor is 1 % of the volume, never below one GiB or below `max_temporary_bytes` (offload
# writes one temporary file of up to that size), and never above ten GiB; the owner's policy overrides it with
# `small_save_floor_bytes`, and `0` there switches the hard floor off.
HARD_FLOOR_VOLUME_FRACTION = 0.01
HARD_FLOOR_MINIMUM_BYTES = 1024**3
HARD_FLOOR_MAXIMUM_BYTES = 10 * 1024**3
DEFAULT_SMALL_SAVE_BYTES = 1024**2
UPLOAD_SPACE_BUSY = "MEDIA_SPACE_BUSY"
_COMMIT_CREDIT: ContextVar[str | None] = ContextVar("upload_commit_credit", default=None)


@dataclass(frozen=True, slots=True)
class UploadRoom:
    free: int
    floor: int
    allocation_unit: int
    credits: sqlite3.Connection | None = None
    reserved: int = 0
    store_pages: tuple[Path, int] | None = None
    hard_floor: int = HARD_FLOOR_MINIMUM_BYTES
    vault: Path | None = None
    small_save_bytes: int = DEFAULT_SMALL_SAVE_BYTES

    def allocated(self, size: int) -> int:
        return -(-size // self.allocation_unit) * self.allocation_unit

    def floor_for(self, size: int | None, *, hydration: bool = False) -> int:
        """The floor an allocation meets: the upload floor for the hydration of an original above
        `small_save_bytes`, the hard floor for every other allocation.

        The hard floor never exceeds the upload floor, so an owner's smaller upload floor still holds.
        """
        if hydration and (size is None or size > self.small_save_bytes):
            return self.floor
        return min(self.floor, self.hard_floor)

    def require(self, needed: int, *, upload_size: int | None = None, offset: int = 0,
                hydration: bool = False) -> None:
        """Fence the bytes still to allocate on the vault's volume."""
        physical = self.allocated(offset + needed) - self.allocated(offset)
        self._require_physical(physical, needed if upload_size is None else upload_size, hydration=hydration)

    def reserve_commit(self, length: int, copies: int, *, incoming: int, offset: int,
                       extra_sizes: tuple[int, ...] = ()) -> None:
        """Reserve this session's known simultaneous commit copies before its last part grows."""
        session = _COMMIT_CREDIT.get()
        assert self.credits is not None and session is not None
        peak = self.allocated(length) * copies + sum(self.allocated(size) for size in extra_sizes)
        growth = self.allocated(offset + incoming) - self.allocated(offset)
        self._require_physical(peak + growth, length)
        _set_credit(self.credits, session, peak)

    def reserve_store_pages(
        self, database: Path, *, target_bytes: int, wal_bytes: int, upload_size: int,
    ) -> None:
        """Fence the WAL append and the database growth it can require at checkpoint."""
        self.set_store_pages(database, self.require_store_pages(
            database, target_bytes=target_bytes, wal_bytes=wal_bytes, upload_size=upload_size,
        ))

    def require_store_pages(
        self, database: Path, *, target_bytes: int, wal_bytes: int, upload_size: int,
    ) -> int:
        """Refuse store growth beyond the floor without recording it; return the checkpoint target.

        A writer that already recorded a target in this room checks a later estimate in memory,
        and records the real page count once it commits.
        """
        prior = self.store_pages[1] if self.store_pages is not None and self.store_pages[0] == database else 0
        target = max(target_bytes, prior)
        current = _file_size(database)
        extra = max(0, target - max(prior, current))
        self._require_physical(self.allocated(wal_bytes) + self.allocated(extra), upload_size)
        return target

    def set_store_pages(self, database: Path, target_bytes: int) -> None:
        """Remember checkpoint growth even when a reader keeps the WAL after commit."""
        assert self.credits is not None
        with self.credits:
            self.credits.execute(
                "INSERT INTO store_pages VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE "
                "SET database_path = excluded.database_path, target_bytes = excluded.target_bytes",
                (str(database), target_bytes),
            )

    def _require_physical(self, physical: int, size: int | None, *, hydration: bool = False, files: int = 1) -> None:
        floor = self.floor_for(size, hydration=hydration)
        if physical > 0 and self.free - self.reserved - physical < floor:
            from .disk_report import SpaceRefusal

            raise SpaceRefusal(self.vault, free=self.free, floor=floor, size=size, needed=physical,
                               reserved=self.reserved, hydration=hydration, files=files)


def require_room(vault: Path, size: int | None, *, more: tuple[int, ...] = ()) -> None:
    """Refuse with `MEDIA_SPACE_BUSY` an upload of ``size`` bytes that the hard floor would stop; reserve nothing.

    Without a size, the floor alone decides: refuse when not even one allocation unit is free above it. ``more``
    holds the sizes of the other files of one batch, which the floor must hold together with the first.

    Before it refuses, it evicts idle cached copies for the shortfall within a short time budget, with no lock
    held, and checks the room once more. Only a shortfall that eviction cannot cover is refused, and the refusal
    it raises is explained: it carries the recorded figures and has woken the eviction worker where room may come.
    """
    from .disk_report import SpaceRefusal

    def check() -> None:
        with upload_room(vault) as room:
            if room is not None:
                if size is None:
                    room._require_physical(room.allocation_unit, size)
                else:
                    room._require_physical(sum(room.allocated(each) for each in (size, *more)), size + sum(more),
                                           files=1 + len(more))

    try:
        check()
    except SpaceRefusal as refusal:
        if not (freed := refusal.make_room()):
            refusal.explain()
            raise
        try:
            check()
        except SpaceRefusal as short:
            short.evicted = freed
            short.explain()
            raise


def upload_floor(vault: Path) -> int | None:
    """The configured physical vault-volume upload floor, if the owner set one."""
    policy = _floor_policy(vault)
    return None if policy is None else policy.upload


@dataclass(frozen=True, slots=True)
class FloorPolicy:
    """The owner's floors: the upload floor (None: none set), the hard floor they set (None: sized from the
    volume), the largest temporary file that offload writes, and the size up to which a hydration meets the hard
    floor."""

    upload: int | None
    hard: int | None
    temporary_bytes: int
    small_save_bytes: int = DEFAULT_SMALL_SAVE_BYTES

    def hard_for(self, total: int) -> int:
        """The hard floor on a volume of ``total`` bytes: the owner's value, else 1 % of it within its bounds.

        The larger of the lower bound and the lesser of 1 % of the volume and the upper bound, so a lower bound
        above the upper one wins. A smaller upload floor still holds: callers take the lesser of the two.
        """
        if self.hard is not None:
            return self.hard
        minimum = max(HARD_FLOOR_MINIMUM_BYTES, self.temporary_bytes)
        return max(minimum, min(int(total * HARD_FLOOR_VOLUME_FRACTION), HARD_FLOOR_MAXIMUM_BYTES))


def _floor_policy(vault: Path) -> FloorPolicy | None:
    """The owner's floors, or None for a vault that is not metered: a served cell without an upload floor.

    A personal install is always metered: its disk is the owner's own, so the hard floor applies even when the
    policy sets no upload floor or no media store. A served cell's disk belongs to its platform, which sets
    `upload_floor_bytes` where it wants a floor.
    """
    from . import originals

    # The policy entry, not the store's: a personal install with no media store still sets its hard floor.
    config = originals.policy_entry(vault)
    floor = config.get("upload_floor_bytes") if config is not None else None
    if floor is None:
        return _policy(config or {}, None) if _personal_install() else None
    if type(floor) is not int or floor < 0:
        raise ValueError("upload_floor_bytes must be a nonnegative integer")
    return _policy(config, floor)


def _personal_install() -> bool:
    from .cloud_cell import store_identity

    return store_identity()["kind"] == "personal"


def _policy(config: dict[str, object], upload: int | None) -> FloorPolicy:
    limits = hydration_limits(config)
    small = _byte_setting(config, "small_save_bytes", "the default applies")
    return FloorPolicy(upload, _byte_setting(config, "small_save_floor_bytes", "the hard floor is sized from the volume"),
                       0 if limits is None else limits.temporary_bytes,
                       DEFAULT_SMALL_SAVE_BYTES if small is None else small)


def _byte_setting(config: dict[str, object], key: str, fallback: str) -> int | None:
    """An owner's byte count, or None when the policy sets none or an invalid one.

    An invalid value never stops a save: the setting falls back, and the log names the key once.
    """
    value = config.get(key)
    if value is None:
        return None
    if type(value) is not int or value < 0:
        _warn_once(f"{key}={value!r} is not a nonnegative integer; {fallback}")
        return None
    return value


class Floors(NamedTuple):
    """The floors an original meets on the vault's volume: the owner's upload floor (None when none is set) and the
    hard floor, which never exceeds the upload floor."""

    upload: int | None
    hard: int


def floors(vault: Path) -> Floors | None:
    """The floors an original meets on the vault's volume, or None when the vault is not metered."""
    policy = _floor_policy(vault)
    if policy is None:
        return None
    hard = policy.hard_for(shutil.disk_usage(vault).total)
    return Floors(policy.upload, hard if policy.upload is None else min(policy.upload, hard))


def managed_allocations(vault: Path) -> bool:
    """Whether allocations meet a floor: a personal install always, and any vault whose owner set an upload floor."""
    return _personal_install() or upload_floor(vault) is not None


@contextmanager
def upload_room(vault: Path, *, device: int | None = None, reserve: bool = False) -> Iterator[UploadRoom | None]:
    """Serialize managed vault-volume allocations with the current owner policy.

    A refusal for room is raised inside the lock from the room's own figures alone. The code that answers with it
    explains it once its locks are released (`SpaceRefusal.explain`), which is also what wakes the eviction worker.
    """
    if device is not None and device != vault.stat().st_dev or not managed_allocations(vault):
        yield None
        return
    with allocation_policy(vault) as directory:
        policy = _floor_policy(vault)
        if policy is None:
            yield None
            return
        credits_path = directory / "upload-commit-credit.sqlite"
        store = closing(_open_credits(credits_path, create=reserve)) if reserve or credits_path.exists() else nullcontext()
        with store as credits:
            reserved = 0
            store_pages = None
            if credits is not None:
                reserved = credits.execute("SELECT peak FROM credit_total").fetchone()[0]
                reserved -= _credit_for(credits, _COMMIT_CREDIT.get())
                store_pages = _store_pages(credits)
            allocation_unit = _allocation_unit(vault)
            if store_pages is not None:
                database, target = store_pages
                # Read the pending growth before free space. An intervening checkpoint can
                # over-reserve this sample, but cannot make both its unspent credit and its bytes available.
                pending = max(0, target - _file_size(database))
                reserved += -(-pending // allocation_unit) * allocation_unit
            yield _room_now(vault, policy, allocation_unit, credits=credits, reserved=reserved, store_pages=store_pages)


def _room_now(vault: Path, policy: FloorPolicy, allocation_unit: int, *, credits: sqlite3.Connection | None = None,
              reserved: int = 0, store_pages: tuple[Path, int] | None = None) -> UploadRoom:
    usage = shutil.disk_usage(vault)
    hard = policy.hard_for(usage.total)
    return UploadRoom(usage.free, hard if policy.upload is None else policy.upload, allocation_unit, credits,
                      reserved, store_pages, hard, vault, policy.small_save_bytes)


def require_hydration_room(vault: Path, size: int) -> None:
    """Refuse with `MEDIA_SPACE_BUSY` the hydration of ``size`` bytes that its floor would stop now; reserve nothing.

    It reads the policy and the volume without the allocation lock, so a request that must answer at once never
    waits on that lock. It counts no other writer's reserved bytes: the hydration's own metered allocation stays
    the check that holds, and this one only spares a request a restore that cannot fit.
    """
    if not managed_allocations(vault):
        return
    policy = _floor_policy(vault)
    if policy is None:
        return
    room = _room_now(vault, policy, _allocation_unit(vault))
    room._require_physical(room.allocated(size), size, hydration=True)


@contextmanager
def allocation_policy(vault: Path) -> Iterator[Path]:
    """Hold the same short lock for an allocation or a local policy change."""
    from .state_paths import ensure_vault_state_dir

    directory = ensure_vault_state_dir(vault)
    with _allocation_lock(directory):
        yield directory


@contextmanager
def _allocation_lock(directory: Path) -> Iterator[None]:
    from filelock import FileLock, Timeout

    from .cli_ops import OpError

    try:
        with FileLock(directory / "upload-space.lock", timeout=5):
            yield
    except Timeout as error:
        raise OpError(UPLOAD_SPACE_BUSY, "Another write is allocating vault space. Retry shortly.", "Retry shortly.") from error


def _open_credits(path: Path, *, create: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5)
    sidecar_store.overwrite_deleted(conn)
    if create or path.stat().st_size == 0:
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("CREATE TABLE IF NOT EXISTS credits (session TEXT PRIMARY KEY, peak INTEGER NOT NULL)")
                conn.execute("CREATE TABLE IF NOT EXISTS credit_total (id INTEGER PRIMARY KEY CHECK(id=1), peak INTEGER NOT NULL)")
                conn.execute("INSERT OR IGNORE INTO credit_total VALUES (1, 0)")
                conn.execute("CREATE TABLE IF NOT EXISTS store_pages ("
                             "id INTEGER PRIMARY KEY CHECK(id=1), database_path TEXT NOT NULL, target_bytes INTEGER NOT NULL)")
        except BaseException:
            conn.close()
            raise
    return conn


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def _store_pages(conn: sqlite3.Connection) -> tuple[Path, int] | None:
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'store_pages'").fetchone() is None:
        return None  # Earlier upload-credit ledgers acquired the table on their next reservation.
    row = conn.execute("SELECT database_path, target_bytes FROM store_pages WHERE id=1").fetchone()
    return (Path(row[0]), row[1]) if row is not None else None


def _credit_for(conn: sqlite3.Connection, session: str | None) -> int:
    row = conn.execute("SELECT peak FROM credits WHERE session = ?", (session,)).fetchone()
    return 0 if row is None else row[0]


def _set_credit(conn: sqlite3.Connection, session: str, peak: int) -> None:
    previous = _credit_for(conn, session)
    if peak == previous:
        return
    with conn:
        if peak:
            conn.execute("INSERT INTO credits VALUES (?, ?) ON CONFLICT(session) DO UPDATE SET peak=excluded.peak",
                         (session, peak))
        else:
            conn.execute("DELETE FROM credits WHERE session = ?", (session,))
        conn.execute("UPDATE credit_total SET peak = peak + ? WHERE id=1", (peak - previous,))


@contextmanager
def commit_credit(session: str) -> Iterator[None]:
    token = _COMMIT_CREDIT.set(session)
    try:
        yield
    finally:
        _COMMIT_CREDIT.reset(token)


def held_commit_credit() -> str | None:
    """The upload session whose reserved room this context's commit draws on, if any."""
    return _COMMIT_CREDIT.get()


def release_commit_credit(vault: Path, session: str) -> None:
    """Retire the reservation after the session's held bytes are gone."""
    from .state_paths import vault_state_dir

    directory = vault_state_dir(vault)
    path = directory / "upload-commit-credit.sqlite"
    if path.exists():
        with _allocation_lock(directory), closing(_open_credits(path)) as conn:
            _set_credit(conn, session, 0)


def _allocation_unit(vault: Path) -> int:
    if hasattr(os, "statvfs"):
        geometry = os.statvfs(vault)
        return geometry.f_frsize or geometry.f_bsize
    from ctypes import WinDLL, WinError, byref, c_wchar_p, create_unicode_buffer
    from ctypes.wintypes import DWORD

    kernel = WinDLL("kernel32", use_last_error=True)
    root = create_unicode_buffer(32768)
    if not kernel.GetVolumePathNameW(c_wchar_p(str(vault.resolve())), root, len(root)):
        raise WinError()
    sectors, bytes_per_sector, free, total = (DWORD() for _ in range(4))
    if not kernel.GetDiskFreeSpaceW(root, byref(sectors), byref(bytes_per_sector), byref(free), byref(total)):
        raise WinError()
    return sectors.value * bytes_per_sector.value


def metered_chunks(vault: Path, device: int, chunks: Iterator[bytes], *, upload_size: int | None,
                   hydration: bool = False) -> Iterator[bytes]:
    """Keep the allocation lock through one synchronous write, with no read or network wait under it."""
    offset = 0
    for chunk in chunks:
        with upload_room(vault, device=device) as room:
            if room is not None:
                room.require(len(chunk), offset=offset, upload_size=upload_size, hydration=hydration)
            yield chunk
        offset += len(chunk)


def append_disk_spool(vault: Path, sink: BinaryIO, chunk: bytes, *, device: int, rolling: bool) -> None:
    """Account for the in-memory prefix when the spool first moves to disk."""
    offset = sink.tell()
    needs = offset + len(chunk) if rolling else len(chunk)
    with upload_room(vault, device=device) as room:
        if room is not None:
            room.require(needs, offset=0 if rolling else offset, upload_size=offset + len(chunk))
        sink.write(chunk)
        sink.flush()


class MeteredSink:
    def __init__(self, vault: Path, sink: BinaryIO, *, device: int, size: int, hydration: bool = False) -> None:
        self.vault = vault
        self.sink = sink
        self.device = device
        self.size = size
        self.hydration = hydration
        self.offset = 0

    def write(self, chunk: bytes) -> int:
        with upload_room(self.vault, device=self.device) as room:
            if room is not None:
                room.require(len(chunk), offset=self.offset, upload_size=self.size, hydration=self.hydration)
            count = self.sink.write(chunk)
            self.sink.flush()
        self.offset += count
        return count

    def flush(self) -> None:
        self.sink.flush()


def age_ciphertext_size(plaintext_bytes: int) -> int:
    """The largest `age` ciphertext that `plaintext_bytes` of plaintext can produce."""
    if plaintext_bytes < 0:
        raise ValueError("a plaintext size cannot be negative")
    chunks = max(1, -(-plaintext_bytes // AGE_CHUNK_BYTES))
    return AGE_HEADER_BYTES + plaintext_bytes + AGE_TAG_BYTES * chunks


def _largest_plaintext_within(ciphertext_bound: int) -> int:
    """The largest plaintext whose `age_ciphertext_size` is at most `ciphertext_bound`, or -1."""
    available = ciphertext_bound - AGE_HEADER_BYTES
    if available < AGE_TAG_BYTES:
        return -1
    full, rest = divmod(available, AGE_CHUNK_BYTES + AGE_TAG_BYTES)
    return full * AGE_CHUNK_BYTES + max(0, rest - AGE_TAG_BYTES)


def classify(plaintext_bytes: int, largest_offloadable: int, *, text: bool = False) -> str:
    """The rule itself: text stays text, and an artifact offloads only up to the largest offloadable file.

    A sender that reads `largest_offloadable` from the cell's status applies the rule without the bounds.
    """
    if text:
        return TEXT
    return OFFLOADABLE if plaintext_bytes <= largest_offloadable else RESIDENT


@dataclass(frozen=True, slots=True)
class Bounds:
    """The rule's inputs. A missing object bound means the store sets none."""

    object_bytes: int | None
    hydration_bytes: int
    volume_bytes: int
    volume_fraction: float = DEFAULT_VOLUME_FRACTION

    def largest_offloadable(self) -> int:
        """The largest plaintext that classifies as offloadable, or -1 when none does."""
        ciphertext_bound = self.hydration_bytes if self.object_bytes is None else min(self.object_bytes, self.hydration_bytes)
        return min(_largest_plaintext_within(ciphertext_bound), int(self.volume_fraction * self.volume_bytes))

    def classify(self, plaintext_bytes: int, *, text: bool = False) -> str:
        """Classify one member; the caller applies the importer's text rule."""
        return classify(plaintext_bytes, self.largest_offloadable(), text=text)

    def hydration_fits(self, plaintext_bytes: int) -> bool:
        """Hydration reserves plaintext bytes only (D12, choice 3)."""
        return plaintext_bytes <= self.hydration_bytes


@dataclass(frozen=True, slots=True)
class HydrationLimits:
    """The store policy's hydration capacity: temporary bytes in use at once, and concurrent hydrations."""

    temporary_bytes: int
    hydrations: int


# The store policy keys of the hydration capacity (D12, choice 3); the policy schema fixes them.
_HYDRATION_KEYS = ("max_temporary_bytes", "max_hydrations")


def hydration_policy_problem(config: dict[str, object]) -> str | None:
    """Why the policy's hydration capacity is invalid, or None when it is valid or not configured."""
    values = {key: config.get(key) for key in _HYDRATION_KEYS}
    if all(value is None for value in values.values()):
        return None
    try:
        if min(int(value) for value in values.values()) > 0:  # int(None) raises TypeError.
            return None
    except (TypeError, ValueError):
        pass
    shown = ", ".join(f"{key}={value!r}" for key, value in values.items())
    return f"the media store policy needs both {' and '.join(_HYDRATION_KEYS)} as positive whole numbers; it sets {shown}"


def hydration_limits(config: dict[str, object]) -> HydrationLimits | None:
    """The policy's hydration capacity, or None when the policy configures none or an invalid one (D12, choice 3).

    With none, offload stores an original without a reservation, as before the capacity
    existed, and nothing classifies or evicts, because no hydration could be bounded. An
    invalid capacity counts as none, so it never stops the claims of local work; the
    chart and the cellctl render are where a policy fails closed.
    """
    problem = hydration_policy_problem(config)
    if problem is not None:
        _warn_once(f"media hydration capacity is off: {problem}")
        return None
    if config.get("max_temporary_bytes") is None:
        return None
    return HydrationLimits(int(config["max_temporary_bytes"]), int(config["max_hydrations"]))


def growth_threshold(config: dict[str, object]) -> float | None:
    """The fraction of the volume that the cell grows at, or None when the policy sets none or an invalid one (D12)."""
    value = config.get("growth_threshold")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
        return None
    return float(value)


@functools.cache
def _warn_once(message: str) -> None:
    # Every claim reads the policy, so the cache keeps one warning per problem in each process.
    log.warning("%s", message)


def bounds_for(config: dict[str, object], vault: Path) -> Bounds | None:
    """The rule's inputs for a store policy, or None when the policy sets no hydration capacity."""
    limits = hydration_limits(config)
    if limits is None:
        return None
    bound = config.get("max_object_bytes")
    fraction = config.get("volume_fraction")
    return Bounds(
        object_bytes=None if bound is None else int(bound),
        hydration_bytes=limits.temporary_bytes,
        volume_bytes=shutil.disk_usage(vault).total,
        volume_fraction=DEFAULT_VOLUME_FRACTION if fraction is None else float(fraction),
    )
