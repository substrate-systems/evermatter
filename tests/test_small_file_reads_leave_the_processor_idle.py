"""Reading a small file must not keep a processor core busy afterwards."""

import json
import os
import subprocess
import sys

import pytest

READS = """
import asyncio, json, os, sys, tempfile, time
import evermatter
import caio
from aiofile import async_open

def spent():
    ticks = 0
    for thread in os.listdir("/proc/self/task"):
        with open(f"/proc/self/task/{thread}/stat") as handle:
            fields = handle.read().rpartition(")")[2].split()
        ticks += int(fields[11]) + int(fields[12])
    return ticks / os.sysconf("SC_CLK_TCK")

async def main():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "one.json")
        with open(path, "w") as handle:
            handle.write("{}")
        before = spent()
        for _ in range(20):
            async with async_open(path, "r") as handle:
                assert await handle.read() == "{}"
            await asyncio.sleep(0.05)
        return spent() - before

used = asyncio.run(main()) if sys.platform == "linux" else 0.0
print(json.dumps({"way": caio.preferred.__name__, "used": used}))
"""


def _run(**extra):
    env = {name: value for name, value in os.environ.items() if name != "CAIO_IMPL"} | extra
    done = subprocess.run([sys.executable, "-c", READS], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def test_reads_of_a_small_file_leave_no_thread_spinning():
    got = _run()
    assert got["way"] == "caio.python_aio"
    # Twenty reads over one second. The spinning thread takes most of that second; ordinary threads take a few hundredths.
    assert got["used"] < 0.5


def test_a_way_that_the_operator_chose_stays():
    pytest.importorskip("caio.thread_aio", exc_type=ImportError)
    assert _run(CAIO_IMPL="thread")["way"] == "caio.thread_aio"
