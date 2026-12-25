"""The read door's requests count as foreground work for the worker's background passes, with no lag."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from evermatter import foreground_activity, foreground_signal, runtime_state

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the foreground file is a POSIX flock")

#: What the door does for one request: hold the flight, say so, and end it when its stdin closes.
_DOOR = (
    "import sys\n"
    "from evermatter import foreground_signal\n"
    "with foreground_signal.flight(sys.argv[2], sys.argv[1]):\n"
    "    print('held', flush=True)\n"
    "    sys.stdin.read()\n"
    "print('ended', flush=True)\n"
)


@pytest.fixture
def worker(tmp_path, monkeypatch):
    """A worker whose runtime directory is a temporary one, and the vault it serves."""
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: runtime)
    return runtime, vault


def _ended_earlier(vault: Path, seconds: float) -> None:
    """Move the end of the door's last request into the past, in place of waiting."""
    file = runtime_state.vault_file(runtime_state.FOREGROUND_FILE, vault)
    then = time.time() - seconds
    os.utime(file, (then, then))


def _door(runtime: Path, vault: Path) -> subprocess.Popen:
    door = subprocess.Popen(
        [sys.executable, "-c", _DOOR, str(runtime), str(vault)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    assert door.stdout.readline().strip() == "held"
    return door


def test_a_door_request_in_flight_is_foreground_work_in_the_worker_and_its_end_sets_the_idle_clock(worker):
    runtime, vault = worker
    assert not foreground_activity.foreground_active(vault), "no door has served this vault"
    door = _door(runtime, vault)
    try:
        assert foreground_activity.foreground_active(vault)
        assert foreground_activity.idle_seconds(vault) == 0.0
        assert foreground_activity.foreground_since(vault, time.monotonic() + 3600)
    finally:
        ending = time.monotonic()
        door.stdin.close()
        assert door.stdout.readline().strip() == "ended"
        door.wait(timeout=50)
    assert not foreground_activity.foreground_active(vault)
    # A background tick that began before the request ended must stop; one that began after it may go on.
    assert foreground_activity.foreground_since(vault, ending)
    assert 0.0 <= foreground_activity.idle_seconds(vault) <= time.monotonic() - ending + 0.1
    _ended_earlier(vault, 100)
    assert foreground_signal.idle_seconds(vault) >= 100, "idle time follows the file's modification time"
    assert not foreground_activity.foreground_since(vault, time.monotonic() - 50)


def test_idle_time_is_the_later_of_this_process_and_the_door(worker, monkeypatch):
    runtime, vault = worker
    with foreground_signal.flight(vault, runtime):
        pass
    _ended_earlier(vault, 1000)
    with foreground_activity.foreground_scope(vault):
        pass
    assert foreground_signal.idle_seconds(vault) >= 1000
    assert foreground_activity.idle_seconds(vault) < 500, "this process's own request, ended later, is the one that counts"
    monkeypatch.setitem(
        foreground_activity._LAST_EXIT, foreground_activity._canonical(vault), time.monotonic() - 1000)
    with foreground_signal.flight(vault, runtime):
        pass
    assert foreground_activity.idle_seconds(vault) < 500, "the door's request, ended later, is the one that counts"


def test_a_door_that_dies_mid_request_frees_the_vault_at_once(worker):
    runtime, vault = worker
    door = _door(runtime, vault)
    assert foreground_activity.foreground_active(vault)
    door.send_signal(signal.SIGKILL)
    door.wait(timeout=50)
    assert not foreground_activity.foreground_active(vault)


def test_a_worker_with_no_runtime_directory_sees_only_its_own_threads(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: None)
    vault = tmp_path / "vault"
    vault.mkdir()
    assert not foreground_activity.foreground_active(vault)
    assert foreground_signal.idle_seconds(vault) is None
