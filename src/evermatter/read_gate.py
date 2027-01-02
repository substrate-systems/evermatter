"""The read gate: what a read door checks before it admits a release, and the lock that makes a worker transition
wait for the door's open windows (design D10 of ``move-the-evermatter-core-to-rust``).

Each vault has a lock file and a state file in its folder of the managed runtime directory (``runtime_state``).
Only the worker writes them.

- **State.** ``epoch``, ``store_id``, ``instance_id``, the writer's ``fencing_token`` and ``open``. A door and an
  engine start a window only on an open state. The door admits a release only while the epoch is still its
  window's, the token is its lease's and the lease has not expired. A transition and a withdrawn admission
  get a fresh random epoch: any change is enough, and a counter could repeat after a second worker's write or a
  cleared directory. The file is replaced whole, so no reader sees half of it, and so the lock is on a file of its
  own.
- **Lock.** The door holds it shared from a window's start until its receipt commits, and the engine shared for its
  own window. A worker transition announces itself (``open`` false, same epoch, so no new window starts and the
  open ones can still commit), asks for the lock exclusively, and after at most half of the bound that transition
  already has goes on without it: the worker never blocks on a door. Either way it then writes the new epoch.

The lock is a ``flock``, so a process that dies frees it at once. A worker with neither a read door nor an engine
beside it has no gate, and every call here then does nothing.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from . import runtime_state

if os.name != "nt":  # Windows has no fcntl, and no gate either: `runtime_state.gate_directory` is None there.
    import fcntl

logger = logging.getLogger(__name__)

#: ``(store_id, instance_id, fencing_token)`` that the worker serves now.
Served = tuple[str, str, int]


@dataclass(frozen=True)
class State:
    """The gate's state file."""

    epoch: int
    store_id: str | None
    instance_id: str | None
    fencing_token: int | None
    open: bool


def boot_clock() -> float:
    """The seconds since this machine started, its sleep included where the platform counts it.

    Every process of the machine reads the same clock. A lease ends on it, because the coordinator's own clock goes on
    while the machine sleeps, and `time.monotonic` does not.
    """
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    return time.monotonic() if clock is None else time.clock_gettime(clock)


@dataclass(frozen=True)
class Lease:
    """What the worker grants a door: ``slots`` windows at a time, until ``expires``, under ``fencing_token``.

    ``expires`` is on `boot_clock`, so the worker's bound holds in the door without a margin for transit.
    """

    slots: int
    expires: float
    fencing_token: int

    def live(self) -> bool:
        return boot_clock() < self.expires


def read_state(path: Path) -> State | None:
    """The state file, or None when it is missing, unreadable or not a state."""
    try:
        raw = json.loads(path.read_bytes())
        state = State(**raw)
    except (OSError, TypeError, ValueError):
        return None
    return state if type(state.epoch) is int and type(state.open) is bool else None


def _new_epoch() -> int:
    return secrets.randbits(62)


def _state(served: Served | None, epoch: int) -> State:
    if served is None:
        return State(epoch, None, None, None, False)
    store_id, instance_id, token = served
    return State(epoch, store_id, instance_id, token, True)


def _write(folder: Path, state: State) -> None:
    """Replace the state file. A state that cannot be written is removed: the old one would pass the recheck."""
    with contextlib.suppress(OSError):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder / runtime_state.GATE_LOCK_FILE).touch(mode=0o600)  # a door finds it from the first state on
    runtime_state.replace(folder / runtime_state.GATE_FILE, asdict(state))


def directory() -> Path | None:
    """A cell shares the gate and custody mark with its child. Conversation state stays in the worker."""
    from .read_engine_client import cell_client

    return cell_client.socket_path.parent if cell_client is not None else runtime_state.worker_directory()


def _worker_folder(vault_root: os.PathLike[str] | str) -> Path | None:
    base = directory() or runtime_state.gate_directory()
    return None if base is None else runtime_state.vault_folder(base, vault_root)


@dataclass
class _Held:
    """This process's hold on one vault's lock file, shared by the transitions that overlap in it."""

    descriptor: int | None = None
    depth: int = 0
    exclusive: bool = False


# Guards `_HELD`, every state write and each transition's lock attempt. Nothing blocks while holding it.
_LOCK = threading.Lock()
_HELD: dict[Path, _Held] = {}


class Transition:
    """One worker transition on a vault's gate: ``begin``, then ``ready`` until True, ``bump`` and ``end``.

    Transitions that overlap in one process share the lock, so none of them waits on another; the last to end
    publishes what the worker serves then.
    """

    def __init__(self, folder: Path | None, served: Callable[[], Served | None]):
        self._folder, self._served = folder, served
        self._held: _Held | None = None
        self._door_until = 0.0

    def begin(self, until: float) -> None:
        """Announce the transition, so no window starts from here on. ``until`` is the ``time.monotonic`` bound the
        transition already has; the door gets at most half of it, which leaves the rest for the worker's own work.
        A second call changes nothing."""
        if self._folder is None or self._held is not None:
            return
        now = time.monotonic()
        self._door_until = now + max(0.0, until - now) / 2
        with _LOCK:
            held = _HELD.setdefault(self._folder, _Held())
            if held.depth == 0:
                held.descriptor = _lock_descriptor(self._folder)
            held.depth += 1
            self._held = held
            state = read_state(self._folder / runtime_state.GATE_FILE)
            announced = _state(None, _new_epoch()) if state is None else State(**{**asdict(state), "open": False})
            _write(self._folder, announced)

    def ready(self) -> bool:
        """Whether the transition may go on: no door window is left, or the door's share of the bound is over."""
        if self._held is None:
            return True
        with _LOCK:
            held = self._held
            if not held.exclusive and held.descriptor is not None:
                try:
                    fcntl.flock(held.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held.exclusive = True
                except BlockingIOError:
                    return time.monotonic() >= self._door_until
                except OSError:
                    logger.warning("the read gate lock could not be taken", exc_info=True)
            return True

    def bump(self) -> None:
        """Write a new epoch, closed: every window that started before now refuses its release."""
        if self._held is None:
            return
        with _LOCK:
            _write(self._folder, _state(None, _new_epoch()))

    def end(self) -> None:
        """Publish what the worker serves now and let the door back in."""
        if self._held is None:
            return
        with _LOCK:
            held, self._held = self._held, None
            held.depth -= 1
            if held.depth:
                return
            del _HELD[self._folder]
            state = read_state(self._folder / runtime_state.GATE_FILE)
            try:
                served = self._served()
            except Exception:  # noqa: BLE001 - an unknown state is closed; a transition never fails on the gate
                logger.warning("the read gate could not read what the worker serves", exc_info=True)
                served = None
            _write(self._folder, _state(served, state.epoch if state else _new_epoch()))
            if held.descriptor is not None:
                os.close(held.descriptor)


#: The transition of a gate that does not exist: ``ready`` is always True and nothing is written.
NO_DOOR = Transition(None, lambda: None)


def _lock_descriptor(folder: Path) -> int | None:
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return os.open(folder / runtime_state.GATE_LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
                       0o600)
    except OSError:
        logger.warning("the read gate lock could not be opened", exc_info=True)
        return None


def transition(vault_root: os.PathLike[str] | str, served: Callable[[], Served | None]) -> Transition:
    """A worker transition on ``vault_root``'s gate. ``served`` names what the worker serves when it ends."""
    folder = _worker_folder(vault_root)
    return NO_DOOR if folder is None else Transition(folder, served)


def publish(vault_root: os.PathLike[str] | str, served: Served | None) -> None:
    """Write what the worker serves now, keeping the epoch. During a transition it does nothing: its end writes."""
    folder = _worker_folder(vault_root)
    if folder is None:
        return
    with _LOCK:
        if folder in _HELD:
            return
        state = read_state(folder / runtime_state.GATE_FILE)
        _write(folder, _state(served, state.epoch if state else _new_epoch()))


def reset(vault_root: os.PathLike[str] | str) -> None:
    """A new epoch, closed: a starting worker before it opens the store, and a withdrawn admission. No window
    opened before admits."""
    folder = _worker_folder(vault_root)
    if folder is None:
        return
    with _LOCK:
        _write(folder, _state(None, _new_epoch()))


# The door's and the engine's side.


def frame_paths(vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str) -> dict[str, str] | None:
    """The ``gate`` of an engine frame: the engine takes the lock and reads the state itself."""
    lock = runtime_state.vault_file(runtime_state.GATE_LOCK_FILE, vault_root, runtime_dir)
    state = runtime_state.vault_file(runtime_state.GATE_FILE, vault_root, runtime_dir)
    return None if lock is None or state is None else {"lock": str(lock), "state": str(state)}


@dataclass(frozen=True)
class Window:
    """A door's window: the state it started on, while it holds the gate shared."""

    state_path: Path
    epoch: int
    store_id: str
    instance_id: str

    def admits(self, lease: Lease) -> bool:
        """Asked just before the receipt: the epoch and the store are the window's, the token the lease's,
        and the lease has not expired. False means pass: no receipt, and Python serves."""
        now = read_state(self.state_path)
        return (now is not None and now.epoch == self.epoch
                and (now.store_id, now.instance_id) == (self.store_id, self.instance_id)
                and now.fencing_token == lease.fencing_token and lease.live())


@contextmanager
def window(
    vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str, lease: Lease
) -> Iterator[Window | None]:
    """The door's hold on the gate from a window's start until its receipt commits (D10).

    It never waits. None means Python serves: a transition holds the gate or has announced itself, the store is not
    served, or the lease is not for this writer or has expired.
    """
    lock = runtime_state.vault_file(runtime_state.GATE_LOCK_FILE, vault_root, runtime_dir)
    state_path = runtime_state.vault_file(runtime_state.GATE_FILE, vault_root, runtime_dir)
    descriptor = None
    try:
        if lock is not None:
            descriptor = os.open(lock, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        if descriptor is not None:
            os.close(descriptor)
        descriptor = None
    if descriptor is None or state_path is None:
        yield None
        return
    try:
        state = read_state(state_path)
        if state is None or not state.open or state.fencing_token != lease.fencing_token or not lease.live():
            # A door that passes holds nothing: it may serve the request through Python inside this block.
            os.close(descriptor)
            descriptor = None
            yield None
        else:
            yield Window(state_path, state.epoch, state.store_id, state.instance_id)
    finally:
        if descriptor is not None:
            os.close(descriptor)
