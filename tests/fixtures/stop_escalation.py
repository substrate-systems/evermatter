"""Stop a real process tree that ignores SIGTERM, as a subreaper, and report what is left.

It runs in its own process because only a subreaper keeps an escaped descendant
owned once its parent dies, as the managed supervisor does. Usage:
`stop_escalation.py KILL_AFTER|none TIMEOUT`; it prints one JSON line.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time

from evermatter import service_manager

# Bounded on purpose: a broken stop must not leave a fork loop running.
WORKER = """
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if os.fork() == 0:
    os.setsid()  # outside the worker's group, so only the per-descendant sweep reaches it
    for _ in range(60):  # a fork that lands during the kill sweep is a descendant not yet seen
        if os.fork() == 0:
            time.sleep(30)
            os._exit(0)
        time.sleep(0.05)
    time.sleep(30)
    os._exit(0)
print("ready", flush=True)
time.sleep(30)
"""


def _kill_everything_owned() -> None:
    while owned := service_manager._descendants():
        for pid in owned:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
        time.sleep(0.01)


async def main(kill_after: float | None, timeout: float) -> dict:
    service_manager.enable_subreaper()
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c", WORKER,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    try:
        await child.stdout.readline()
        await asyncio.sleep(0.2)
        try:
            await service_manager.stop_owned_process(
                child, timeout=timeout, include_adopted=True, kill_after=kill_after,
            )
            outcome = "stopped"
        except TimeoutError:
            outcome = "timed out"
        return {
            "outcome": outcome,
            "left": len(service_manager._descendants()),
            "returncode": child.returncode,
        }
    finally:
        _kill_everything_owned()


if __name__ == "__main__":
    report = asyncio.run(
        main(None if sys.argv[1] == "none" else float(sys.argv[1]), float(sys.argv[2]))
    )
    print(json.dumps(report))
