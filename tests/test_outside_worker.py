"""The worker's exit proof leaves out the processes the manager runs beside it, whichever providers run them."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from evermatter import service_manager

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc"), reason="the exit proof reads /proc")

_SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]
#: A worker that leaves when its stdin closes, so the proof loops while the test replaces a sibling.
_SLOW_WORKER = [
    sys.executable, "-c",
    "import signal, sys; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); sys.stdin.read()",
]


class Beside:
    """A provider with one process that the test can replace, as the engine's supervisor restarts its engine."""

    def __init__(self, process: subprocess.Popen):
        self.lock = threading.Lock()
        self.process = process
        #: Set by each look of the proof at this provider.
        self.asked = threading.Event()

    def outside_worker(self) -> frozenset[int]:
        with self.hold_outside_worker() as pids:
            return pids

    @contextlib.contextmanager
    def hold_outside_worker(self):
        self.asked.set()
        with self.lock:
            yield frozenset({self.process.pid})

    def replace(self) -> subprocess.Popen:
        with self.lock:
            old = self.process
            self.process = subprocess.Popen(_SLEEP, start_new_session=True)
        old.kill()
        old.wait()
        return self.process


def _alive(process: subprocess.Popen) -> bool:
    return process.poll() is None


def test_the_exit_proof_spares_every_registered_provider_even_when_one_restarts_mid_proof():
    first = subprocess.Popen(_SLEEP, start_new_session=True)
    second = subprocess.Popen(_SLEEP, start_new_session=True)
    sibling = Beside(subprocess.Popen(_SLEEP, start_new_session=True))
    outside = service_manager.OutsideWorker()
    outside.register(Beside(first))
    outside.register(Beside(second))
    outside.register(sibling)
    # Children that earlier tests left to this process are not the runtime's.
    unrelated = frozenset(service_manager._descendants()) - {first.pid, second.pid, sibling.process.pid}
    assert outside() == {first.pid, second.pid, sibling.process.pid}
    replaced: list[subprocess.Popen] = []

    async def scenario():
        worker = await asyncio.create_subprocess_exec(
            *_SLOW_WORKER, start_new_session=True, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        assert await worker.stdout.readline() == b"ready\n"
        loop = asyncio.get_running_loop()
        sibling.asked.clear()

        def replace_once_the_proof_looks():
            if sibling.asked.wait(50):
                replaced.append(sibling.replace())
            loop.call_soon_threadsafe(worker.stdin.close)

        restart = threading.Thread(target=replace_once_the_proof_looks)
        restart.start()
        try:
            await service_manager.stop_owned_process(
                worker, timeout=50, include_adopted=True, ignore_sessions=unrelated, outside=outside
            )
        finally:
            restart.join()
        assert worker.returncode is not None

    try:
        asyncio.run(scenario())
        assert replaced, "the sibling restarted while the proof ran"
        assert all(_alive(process) for process in (first, second, replaced[0])), "no registered process is signalled"
    finally:
        for process in (first, second, *replaced):
            process.kill()
            process.wait()


def test_a_child_that_no_provider_names_is_still_found():
    registered = subprocess.Popen(_SLEEP, start_new_session=True)
    stray = subprocess.Popen(_SLEEP, start_new_session=True)
    outside = service_manager.OutsideWorker()
    outside.register(Beside(registered))
    try:
        found = service_manager._descendants(outside=outside)
        assert stray.pid in found and registered.pid not in found
    finally:
        for process in (registered, stray):
            process.send_signal(signal.SIGKILL)
            process.wait()
            time.sleep(0)
