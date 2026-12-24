"""Looks at one box ten times a second, from a process of its own outside the box.

`Sampler` is the runner's side. The process itself (`python -m user_cost.sampler`) takes commands as lines on its
standard input and answers each with a line. It writes `samples.jsonl`, `stat.jsonl`, `cpu.jsonl` and
`processes.jsonl`. When its input ends without a `stop`, the runner was killed: it then ends the processes of the box,
so that no arm goes on without anybody who looks.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .box import Reader, environment, now

EVERY = 0.1
STAT_EVERY, CPU_EVERY, PROCESSES_EVERY = 10.0, 10.0, 60.0
#: `stat.jsonl` gets a line of its own when `charge` is this much higher than at the last such line.
STEP = 1 << 20
#: How far the looks of one line of `samples.jsonl` may lie from its first one, by charge and by file cache. The line holds
#: the highest look, so the peak is exact and the curve is exact to this much. Else an hour would not leave the machine.
NEAR, NEAR_FILE = 256 << 10, 4 << 20
MS = 1_000_000
#: What a line of `samples.jsonl` says of the box.
VALUES = ("charge", "anon", "shmem", "kernel", "file", "current")
TICK_NS = 1_000_000_000 // os.sysconf("SC_CLK_TCK")


# -- one process -----------------------------------------------------------------------------------------------------


def rollup(text: str) -> dict[str, int]:
    """Every field of ``smaps_rollup``, in bytes."""
    found = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if len(parts) == 2 and parts[1] == "kB":
            found[name] = int(parts[0]) * 1024
    return found


def stat_of(pid: int) -> dict[str, int]:
    """The parent, the processor time and the start of a process, in nanoseconds, by ``/proc/PID/stat``."""
    parts = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    if parts[0] in "ZX":
        raise ProcessLookupError(pid)  # it ended, and its parent has not looked yet
    return {"parent": int(parts[1]), "cpu": (int(parts[11]) + int(parts[12])) * TICK_NS, "began": int(parts[19]) * TICK_NS}


def process(pid: int, role: str) -> dict[str, Any] | None:
    """What one process holds, or None when it has ended."""
    try:
        whole = rollup(Path(f"/proc/{pid}/smaps_rollup").read_text())
        stat = stat_of(pid)
        command = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")[:-1]
    except (FileNotFoundError, ProcessLookupError):
        return None
    if not whole:
        return None
    return {"t": now(), "role": role, "pid": pid, "parent": stat["parent"], "command": command, "pss": whole["Pss"],
            "private": whole["Private_Clean"] + whole["Private_Dirty"], "rss": whole["Rss"],
            "anonymous": whole["Anonymous"], "rollup": whole, "cpu": stat["cpu"]}


# -- the files -------------------------------------------------------------------------------------------------------


class Samples:
    """`samples.jsonl`: a look that finds nearly what the first look of the last line found is added to that line, in the file
    itself. The line then says what the look with the highest charge among them found. Times are rounded to a millisecond.
    """

    def __init__(self, path: Path) -> None:
        self._file = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o644)
        self._at, self._size = 0, 0
        self._line: dict[str, int] | None = None
        self._first: dict[str, int] = {}
        self._last: int | None = None
        self.looks, self.gap, self.highest = 0, 0, 0

    def add(self, t: int, look: dict[str, int]) -> None:
        if self._last is not None:
            self.gap = max(self.gap, t - self._last)
        self._last = t
        self.looks += 1
        self.highest = max(self.highest, look["charge"])
        line = self._line
        found = {name: look[name] for name in VALUES}
        if (line is not None and abs(look["charge"] - self._first["charge"]) <= NEAR
                and abs(look["file"] - self._first["file"]) <= NEAR_FILE):
            line["same"] += 1
            if look["charge"] > line["charge"]:
                line.update(found)
        else:
            self._at, self._size, self._first = self._at + self._size, 0, found
            line = self._line = {"t": round(t / MS) * MS, **found, "same": 0}
        line["last"], line["gap"] = round(t / MS) * MS, round(self.gap / MS) * MS
        # It is written over the same line of before, which may have been longer: a look with a higher charge can have less
        # of something else. Blanks cover the rest.
        text = json.dumps(line).encode().ljust(self._size - 1) + b"\n"
        os.pwrite(self._file, text, self._at)
        self._size = len(text)

    def close(self) -> None:
        os.close(self._file)


class _Lines:
    """A file of lines, each written whole, from any thread."""

    def __init__(self, path: Path) -> None:
        self._file, self._lock = path.open("x"), threading.Lock()

    def add(self, line: dict[str, Any]) -> None:
        with self._lock:
            self._file.write(json.dumps(line) + "\n")
            self._file.flush()


class Watch:
    """The looks at one box, and what is written of them."""

    def __init__(self, reader: Reader, out: Path) -> None:
        self.reader, self.roles = reader, {}
        self.samples = Samples(out / "samples.jsonl")
        self._stat, self._cpu = _Lines(out / "stat.jsonl"), _Lines(out / "cpu.jsonl")
        self._processes = _Lines(out / "processes.jsonl")
        self._stated, self.swap = -STEP, 0
        self._reading: threading.Thread | None = None

    def look(self) -> None:
        t, look = now(), self.reader.read()
        self.samples.add(t, look)
        self.swap = max(self.swap, look["swap"])
        if look["charge"] > self._stated + STEP:
            self._stated = look["charge"]
            self.stat()

    def stat(self) -> None:
        self._stat.add({"t": now(), **self.reader.details()})

    def cpu(self) -> dict[str, int]:
        line = {"t": now(), "cpu": self.reader.cpu()}
        self._cpu.add(line)
        return line

    def processes(self) -> threading.Thread:
        """Read each process on a thread: the kernel stops a process while it counts its pages, and the looks go on."""
        if self._reading is None or not self._reading.is_alive():
            self._reading = threading.Thread(target=self._read_processes, daemon=True)
            self._reading.start()
        return self._reading

    def _read_processes(self) -> None:
        names = {pid: role for role, pid in self.roles.items()}
        for pid in self.reader.pids():
            if (line := process(pid, names.get(pid, "other"))) is not None:
                self._processes.add(line)

    def facts(self) -> dict[str, Any]:
        return {"looks": self.samples.looks, "gap": self.samples.gap, "highest": self.samples.highest, "swap": self.swap,
                **self.reader.details()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m user_cost.sampler")
    parser.add_argument("--box", required=True, help="the folders of the box, as Reader.wire gives them")
    parser.add_argument("--out", type=Path, required=True)
    given = parser.parse_args(argv)
    reader = Reader.from_wire(given.box)
    watch = Watch(reader, given.out)
    say = lambda line: print(json.dumps(line), flush=True)  # noqa: E731
    asked = b""
    waiting: threading.Thread | None = None
    begun = time.monotonic()
    look_at, due = begun, {"stat": begun, "cpu": begun, "processes": begun + PROCESSES_EVERY}
    every = {"stat": STAT_EVERY, "cpu": CPU_EVERY, "processes": PROCESSES_EVERY}
    while True:
        clock = time.monotonic()
        if clock >= look_at:
            watch.look()
            look_at = max(look_at + EVERY, clock)
            for name, at in due.items():
                if clock >= at:
                    getattr(watch, name)()
                    due[name] = clock + every[name]
        if waiting is not None and not waiting.is_alive():
            waiting = None
            say({"t": now(), "cpu": reader.cpu()})
        ready, _, _ = select.select([0], [], [], max(0.0, look_at - time.monotonic()))
        if not ready:
            continue
        more = os.read(0, 1 << 16)
        if not more:
            reader.end()
            return 1
        asked += more
        while b"\n" in asked:
            line, asked = asked.split(b"\n", 1)
            command = json.loads(line)
            if command["do"] == "roles":
                watch.roles = command["roles"]
                say({})
            elif command["do"] == "edge":
                # A reading that began before the edge says what was before it, so it ends first.
                if watch._reading is not None:
                    watch._reading.join()
                watch.look()
                watch.stat()
                watch.cpu()
                waiting = watch.processes()
            else:
                watch.look()
                say(watch.facts())
                watch.samples.close()
                return 0


class Sampler:
    """The runner's side of the process."""

    def __init__(self, reader: Reader, out: Path) -> None:
        self._process = subprocess.Popen(
            [sys.executable, "-m", "user_cost.sampler", "--box", reader.wire(), "--out", str(out)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment())

    def _ask(self, **command: Any) -> dict[str, Any]:
        self._process.stdin.write(json.dumps(command) + "\n")
        self._process.stdin.flush()
        answer = self._process.stdout.readline()
        if not answer:
            raise RuntimeError(f"the sampler ended by itself, with {self._process.wait()}")
        return json.loads(answer)

    def roles(self, roles: dict[str, int]) -> None:
        self._ask(do="roles", roles=roles)

    def edge(self) -> dict[str, int]:
        """The edge of a phase: a line in each file. Returns when the processes are read, with the time and the
        processor time of the box."""
        return self._ask(do="edge")

    def stop(self) -> dict[str, Any]:
        """End the looks, and say how many there were, the longest gap, the highest charge and the last control files."""
        facts = self._ask(do="stop")
        self._process.wait(10)
        return facts

    def kill(self) -> None:
        """Without a word, as when nothing is to be read of the box any more."""
        if self._process.poll() is None:
            self._process.kill()
            self._process.wait()


if __name__ == "__main__":
    sys.exit(main())
