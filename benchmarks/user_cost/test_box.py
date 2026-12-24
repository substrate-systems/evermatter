"""The box and the sampler. Tests that need a control group are left out where the session may not make one.

As root they always run. For the ordinary user, root runs `python -m user_cost.test_box` once: it hands over the folder
of the boxes.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from user_cost import box as boxes
from user_cost import sampler

MIB = 1 << 20
MOUNTS_1 = """\
41 23 0:29 / /sys/fs/cgroup rw,relatime - tmpfs tmpfs rw,mode=755
42 41 0:30 / /sys/fs/cgroup/cpu rw,relatime - cgroup cgroup rw,cpu
43 41 0:31 / /sys/fs/cgroup/cpuacct rw,relatime - cgroup cgroup rw,cpuacct
45 41 0:33 / /sys/fs/cgroup/memory rw,relatime - cgroup cgroup rw,memory
51 41 0:39 / /sys/fs/cgroup/unified rw,relatime - cgroup2 cgroup2 rw
"""
MOUNTS_2 = "35 24 0:30 / /sys/fs/cgroup rw,nosuid shared:9 - cgroup2 cgroup2 rw,nsdelegate\n"


def test_the_folders_are_found_for_both_versions():
    """Catches a machine with both versions mounted that is read by the one without the memory controller."""
    one = boxes.find_layout(MOUNTS_1)
    assert (one.version, one.mounts["memory"], one.mounts["cpuacct"]) == (
        1, Path("/sys/fs/cgroup/memory"), Path("/sys/fs/cgroup/cpuacct"))
    joined = MOUNTS_1.replace("/cpu rw,relatime - cgroup cgroup rw,cpu\n", "/cpu,cpuacct rw - cgroup cgroup rw,cpu,cpuacct\n")
    assert boxes.find_layout(joined).mounts["cpu"] == Path("/sys/fs/cgroup/cpu,cpuacct")
    two = boxes.find_layout(MOUNTS_2)
    assert (two.version, two.mounts) == (2, {"memory": Path("/sys/fs/cgroup")})
    assert boxes.find_layout("22 1 8:1 / / rw - ext4 /dev/vda rw\n") is None


def files(folder: Path, texts: dict[str, str]) -> Path:
    folder.mkdir()
    for name, text in texts.items():
        (folder / name).write_text(text)
    return folder


def test_a_version_1_group_is_read(tmp_path):
    """Catches the group's own figures taken for the ones with its children, and shared memory counted as file cache."""
    memory = files(tmp_path / "memory", {
        "memory.stat": "cache 1\nrss 2\nshmem 3\ntotal_cache 900\ntotal_rss 500\ntotal_shmem 70\ntotal_swap 4\n",
        "memory.kmem.usage_in_bytes": "30\n", "memory.usage_in_bytes": "1430\n", "memory.failcnt": "0\n",
        "memory.max_usage_in_bytes": "2000\n", "memory.oom_control": "oom_kill_disable 0\nunder_oom 0\noom_kill 1\n"})
    cpu = files(tmp_path / "cpu", {"cpu.stat": "nr_periods 5\nnr_throttled 1\nthrottled_time 9\n"})
    cpuacct = files(tmp_path / "cpuacct", {"cpuacct.usage": "123456789\n"})
    reader = boxes.Reader(1, {"memory": memory, "cpu": cpu, "cpuacct": cpuacct})
    assert reader.read() == {
        "charge": 600, "anon": 500, "shmem": 70, "kernel": 30, "file": 830, "current": 1430, "swap": 4}
    assert reader.cpu() == 123456789
    whole = reader.details()
    assert whole["events"]["oom_kill"] == 1 and whole["peak"] == 2000 and whole["cpu_stat"]["nr_throttled"] == 1
    assert whole["stat"]["rss"] == 2 and whole["stat"]["memory.kmem.usage_in_bytes"] == 30


def test_a_version_2_group_is_read(tmp_path):
    """Catches reclaimable slab in the number, sockets left out of it, and microseconds taken for nanoseconds."""
    group = files(tmp_path / "group", {
        "memory.stat": "anon 500\nfile 900\nkernel 130\nshmem 70\nsock 2\nslab_reclaimable 100\nslab_unreclaimable 5\n",
        "memory.current": "1530\n", "memory.peak": "2000\n", "memory.events": "low 0\noom 1\noom_kill 1\n",
        "memory.swap.current": "8\n", "cpu.stat": "usage_usec 12\nuser_usec 7\n"})
    reader = boxes.Reader(2, {"memory": group})
    assert reader.read() == {
        "charge": 602, "anon": 500, "shmem": 70, "kernel": 32, "file": 830, "current": 1530, "swap": 8}
    assert reader.cpu() == 12_000
    assert reader.details()["events"] == {"low": 0, "oom": 1, "oom_kill": 1}
    (group / "memory.peak").unlink()
    assert boxes.Reader(2, {"memory": group}).peak() is None


def look(charge: int, file: int = 0, kernel: int = 0) -> dict[str, int]:
    return {"charge": charge, "anon": charge - kernel, "shmem": 0, "kernel": kernel, "file": file, "current": charge + file}


def test_near_looks_share_a_line_that_holds_the_highest(tmp_path):
    """Catches a lost look, a peak that is lost in a line, a slow climb that hides in one line, a line that stays only in
    memory, and a rewritten line that leaves the end of the old one."""
    samples = sampler.Samples(tmp_path / "samples.jsonl")
    read = lambda: [json.loads(line) for line in (tmp_path / "samples.jsonl").read_text().splitlines()]  # noqa: E731
    near, ms = sampler.NEAR, sampler.MS
    looks = [
        (100, look(9 * near, kernel=near)), (200, look(10 * near, kernel=7)), (500, look(8 * near)),  # as near as may be
        (600, look(10 * near + 1)),  # near the highest, and not near the first
        (700, look(10 * near + 1, file=sampler.NEAR_FILE)), (800, look(10 * near + 1, file=sampler.NEAR_FILE + 1)),
    ]
    for t, found in looks:
        samples.add(t * ms + 400_000, found)
        assert read()[-1]["last"] == t * ms, "the line is not in the file, or not rounded"
    assert [(line["t"] // ms, line["charge"], line["same"], line["last"] // ms, line["gap"] // ms) for line in read()] == [
        (100, 10 * near, 2, 500, 300), (600, 10 * near + 1, 1, 700, 300), (800, 10 * near + 1, 0, 800, 300)]
    first = read()[0]
    assert (first["anon"], first["kernel"], first["current"]) == (10 * near - 7, 7, 10 * near), "parts of two looks in one line"
    assert sum(1 + line["same"] for line in read()) == samples.looks == 6 and samples.gap == 300 * ms
    with pytest.raises(FileExistsError):
        sampler.Samples(tmp_path / "samples.jsonl")


# -- with a real group -----------------------------------------------------------------------------------------------


@pytest.fixture
def box(request):
    try:
        made = boxes.Box(f"test-{os.getpid()}", memory=512 * MIB)
    except boxes.NoBox as refused:
        pytest.skip(f"this session makes no control group: {refused}")
    with made:
        yield made


def started(box, code: str, **kw) -> subprocess.Popen:
    """A Python process in the box, once it has printed a line."""
    process = box.popen([sys.executable, "-I", "-S", "-c", code], stdout=subprocess.PIPE, text=True, cwd="/", **kw)
    assert process.stdout.readline().strip() == "ready", process.wait(10)
    return process


#: The kernel sums its counters every two seconds at the latest.
SETTLE = 2.5
HOLD = "print('ready', flush=True); import time; time.sleep(600)"


def test_memory_that_a_process_takes_shows_in_charge(box):
    started(box, HOLD)
    time.sleep(SETTLE)
    before = box.read()
    started(box, f"kept = b'x' * {64 * MIB}; {HOLD}")
    time.sleep(SETTLE)
    after = box.read()
    empty = before["charge"]  # what one such process takes without the 64 MiB
    assert after["charge"] - before["charge"] - empty == pytest.approx(64 * MIB, rel=0.1)


def test_a_file_shows_as_file_and_hardly_in_charge(box):
    name = Path("/var/tmp") / f"user-cost-test-{os.getpid()}"  # on a disk, and the ordinary user may write there
    started(box, f"""
import os
part = b"y" * (1 << 20)
with open({str(name)!r}, "wb") as file:
    os.unlink({str(name)!r})
    for _ in range(200):
        file.write(part)
    file.flush()
    os.fsync(file.fileno())
    kept = os.open(f"/proc/self/fd/{{file.fileno()}}", os.O_RDONLY)
while os.read(kept, 1 << 20):
    pass
{HOLD}""")
    time.sleep(SETTLE)
    found = box.read()
    assert found["file"] == pytest.approx(200 * MIB, rel=0.1)
    assert found["charge"] < 30 * MIB


def test_shared_memory_counts_once_and_a_grandchild_is_inside(box):
    first = started(box, f"""
import mmap, os
shared = mmap.mmap(-1, {64 * MIB})
def touch():
    for at in range(0, {64 * MIB}, 4096):
        shared[at] = 1
touch()
done, told = os.pipe()
if os.fork() == 0:
    if os.fork() == 0:
        touch()
        os.write(told, b"x")
    __import__("time").sleep(600)
os.read(done, 1)
{HOLD}""")
    time.sleep(SETTLE)
    assert len(box.pids()) == 3 and first.pid in box.pids()
    found = box.read()
    assert found["shmem"] == pytest.approx(64 * MIB, rel=0.1)
    assert found["charge"] < 64 * MIB * 1.1 + 30 * MIB


def test_a_process_is_inside_before_it_runs_and_is_no_root(box):
    process = box.popen(["/bin/cat", "/proc/self/cgroup", "/proc/self/status"], stdout=subprocess.PIPE, text=True)
    said = process.communicate(timeout=20)[0]
    assert f"{boxes.PARENT}/{box.name}" in said
    assert "Uid:\t0\t" not in said


def test_the_limit_holds(box):
    process = box.popen([sys.executable, "-I", "-S", "-c", f"kept = b'x' * {700 * MIB}; print('too much')"],
                        stdout=subprocess.PIPE, text=True, cwd="/")
    said = process.communicate(timeout=60)[0]
    assert process.returncode == -signal.SIGKILL and "too much" not in said
    assert box.reader.details()["events"]["oom_kill"] >= 1
    assert box.reader.peak() <= 512 * MIB


def test_closing_ends_the_processes_of_this_box_alone():
    try:
        one, two = boxes.Box(f"one-{os.getpid()}"), boxes.Box(f"two-{os.getpid()}")
    except boxes.NoBox as refused:
        pytest.skip(f"this session makes no control group: {refused}")
    with two:
        inside, outside = started(one, HOLD), started(two, HOLD)
        with pytest.raises(boxes.NoBox):
            boxes.Box(one.name)
        one.close()
        assert inside.wait(10) == -signal.SIGKILL and outside.poll() is None
        assert not any(folder.exists() for folder in one.reader.folders.values())


def test_the_sampler_counts_its_looks_and_reads_the_processes(box, tmp_path):
    process = started(box, HOLD)
    watch = sampler.Sampler(box.reader, tmp_path)
    try:
        watch.roles({"worker": process.pid})
        begun = watch.edge()
        time.sleep(1.5)
        ended = watch.edge()
        facts = watch.stop()
    finally:
        watch.kill()
    lines = {name: [json.loads(line) for line in (tmp_path / f"{name}.jsonl").read_text().splitlines()]
             for name in ("samples", "stat", "cpu", "processes")}
    assert sum(1 + line["same"] for line in lines["samples"]) == facts["looks"] >= 15
    assert facts["gap"] < 1_000_000_000 and begun["t"] < ended["t"]
    assert facts["highest"] == max(line["charge"] for line in lines["samples"])
    # The process that took the box's place in it is the shell's successor, so its number is the one that popen gave.
    assert {(line["role"], line["pid"]) for line in lines["processes"]} == {("worker", process.pid)}
    assert len(lines["processes"]) == 2 and len(lines["cpu"]) >= 3 and len(lines["stat"]) >= 3
    held = lines["processes"][-1]
    assert held["rollup"]["Rss"] == held["rss"] >= held["pss"] >= held["private"] > 0


def test_a_sampler_whose_runner_is_gone_ends_the_box(box, tmp_path):
    process = started(box, HOLD)
    watch = sampler.Sampler(box.reader, tmp_path)
    watch.edge()
    watch._process.stdin.close()
    assert process.wait(20) == -signal.SIGKILL
    assert watch._process.wait(20) == 1
    assert (tmp_path / "samples.jsonl").read_text().strip()


if __name__ == "__main__":
    print(boxes.delegate())
