"""Reading a small file must not keep a processor core busy afterwards."""

import json
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="only Linux has the way that spins")

READS = """
import asyncio, json, os, tempfile, time
import evermatter
import caio
from aiofile import async_open

async def main():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "one.json")
        with open(path, "w") as handle:
            handle.write("{}")
        before = time.process_time()  # every thread of the process counts, the kernel's polling thread too
        for _ in range(20):
            async with async_open(path, "r") as handle:
                assert await handle.read() == "{}"
            await asyncio.sleep(0.05)
        return time.process_time() - before

used = asyncio.run(main())
print(json.dumps({"way": caio.preferred.__name__, "used": used}))
"""


def _run(**extra):
    env = {name: value for name, value in os.environ.items() if name != "CAIO_IMPL"} | extra
    done = subprocess.run([sys.executable, "-c", READS], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize("set_before", [{}, {"CAIO_IMPL": ""}], ids=["nothing", "an empty value"])
def test_reads_of_a_small_file_leave_no_thread_spinning(set_before):
    got = _run(**set_before)
    # Twenty reads over one second: the spinning thread takes most of that second, ordinary threads a few hundredths.
    assert (got["way"], got["used"] < 0.5) == ("caio.thread_aio", True), got


def test_a_way_that_the_operator_chose_stays():
    assert _run(CAIO_IMPL="python")["way"] == "caio.python_aio"
