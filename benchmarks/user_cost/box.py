"""A box with a cell's limits, and what the kernel says of the memory and the processor time used in it.

One box is one control group: every process of an arm is in it, and nothing else. Both versions of control groups are
read. With version 1 the controllers `memory`, `cpu` and `cpuacct` have folders of their own, so a box is three folders
of one name. All boxes stand below one folder, `user-cost`. Root makes it and gives it to the ordinary user
(`delegate`), who can then make boxes, and put processes of their own in, without being root.

Where the session may not make a group, a Docker container with the same limits takes its place (`make`).
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import signal
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GIB = 1 << 30
#: The limits of a cell.
MEMORY, CPUS = 3 * GIB, 2.0
#: The ordinary user that the processes of an arm run as.
USER = "tester"
#: The folder of all boxes in each hierarchy.
PARENT = "user-cost"
#: Where vaults, runs and boxes' files lie; a container gets this folder, writable, and the system's folders, read-only.
WORK = Path("/tmp/cloud-test")
REPOSITORY = Path(__file__).resolve().parents[2]
CONTROLLERS = ("memory", "cpu", "cpuacct")
PERIOD_US = 100_000
#: How long the processes of a box may take to end once they are killed.
END_SECONDS = 20.0
#: Joins each group named by a `cgroup.procs` file, then becomes the program: so no instruction of it runs outside.
_JOIN = ('n=$1; shift; while [ "$n" -gt 0 ]; do echo $$ > "$1" || exit 97; shift; n=$((n-1)); done; exec "$@"')


def now() -> int:
    """The one clock of a measurement."""
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def moment() -> int:
    """The clock to 10 microseconds, never early: a request that began with its phase does not begin before it. Digits that
    nobody reads would double the size of what has to leave the machine."""
    return -(-now() // 10_000) * 10_000


class NoBox(RuntimeError):
    """This session cannot make a box; the text says why."""


# -- what the control files say -------------------------------------------------------------------------------------


def fields(text: str) -> dict[str, int]:
    """The numbers of a control file with one name and one number to a line."""
    found = {}
    for line in text.splitlines():
        name, _, value = line.partition(" ")
        if value.strip().isdigit():
            found[name] = int(value)
    return found


def look_v1(stat: Mapping[str, int], kernel: int, usage: int) -> dict[str, int]:
    """One look at a version 1 group. Its kernel figure holds reclaimable slab too, which no file of it states apart."""
    anon, shmem = stat["total_rss"], stat["total_shmem"]
    return {"charge": anon + shmem + kernel, "anon": anon, "shmem": shmem, "kernel": kernel,
            "file": max(0, stat["total_cache"] - shmem), "current": usage}


def look_v2(stat: Mapping[str, int], usage: int) -> dict[str, int]:
    """One look at a version 2 group. ``kernel`` is without the reclaimable slab and with the memory of sockets, so
    the three parts sum to ``charge``."""
    anon, shmem = stat["anon"], stat["shmem"]
    whole = stat.get("kernel")
    if whole is None:  # before Linux 5.18
        whole = sum(stat.get(name, 0) for name in ("kernel_stack", "pagetables", "percpu", "vmalloc", "slab"))
    kernel = whole + stat.get("sock", 0) - stat.get("slab_reclaimable", 0)
    return {"charge": anon + shmem + kernel, "anon": anon, "shmem": shmem, "kernel": kernel,
            "file": max(0, stat["file"] - shmem), "current": usage}


# -- where the groups are --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Layout:
    """The version of the control groups, and where each controller is mounted. Version 2 has one folder for all."""

    version: int
    mounts: dict[str, Path]


def find_layout(mountinfo: str) -> Layout | None:
    """Where memory and processor time are controlled, by the text of ``/proc/self/mountinfo``.

    A machine can mount both versions; version 1 counts when it has the memory controller, because a controller
    belongs to one of the two.
    """
    old: dict[str, Path] = {}
    new: Path | None = None
    for line in mountinfo.splitlines():
        before, _, after = line.partition(" - ")
        place, kind = Path(before.split()[4].replace("\\040", " ")), after.split()
        if kind[0] == "cgroup":
            for name in set(kind[2].split(",")) & set(CONTROLLERS):
                old.setdefault(name, place)
        elif kind[0] == "cgroup2":
            new = new or place
    if set(old) == set(CONTROLLERS):
        return Layout(1, old)
    return Layout(2, {"memory": new}) if new is not None and not old else None


def layout() -> Layout:
    found = find_layout(Path("/proc/self/mountinfo").read_text())
    if found is None:
        raise NoBox("no control groups for memory and processor time are mounted")
    return found


def environment() -> dict[str, str]:
    """For a program of the measurement: where it finds this package and the product, whatever folder it is in."""
    parts = [*filter(None, [os.environ.get("PYTHONPATH")]), *(str(REPOSITORY / part) for part in ("src", "benchmarks"))]
    return {**os.environ, "PYTHONPATH": os.pathsep.join(parts)}


class Reader:
    """Reads the control files of one box, from any process. It keeps them open, because it reads them ten times a second."""

    def __init__(self, version: int, folders: Mapping[str, str | Path]) -> None:
        self.version, self.folders = version, {name: Path(folder) for name, folder in folders.items()}
        self._open: dict[Path, int] = {}

    def wire(self) -> str:
        return json.dumps({"version": self.version, "folders": {n: str(f) for n, f in self.folders.items()}})

    @classmethod
    def from_wire(cls, text: str) -> Reader:
        return cls(**json.loads(text))

    def _text(self, name: str, controller: str = "memory") -> str:
        path = self.folders[controller] / name
        if path not in self._open:
            self._open[path] = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        return os.pread(self._open[path], 1 << 16, 0).decode()

    def _maybe(self, name: str, controller: str = "memory") -> str | None:
        try:
            return self._text(name, controller)
        except OSError:
            return None

    def read(self) -> dict[str, int]:
        """The values of one look, and ``swap``."""
        stat = fields(self._text("memory.stat"))
        if self.version == 1:
            look = look_v1(stat, int(self._text("memory.kmem.usage_in_bytes")), int(self._text("memory.usage_in_bytes")))
            return {**look, "swap": stat.get("total_swap", 0)}
        return {**look_v2(stat, int(self._text("memory.current"))), "swap": int(self._maybe("memory.swap.current") or 0)}

    def cpu(self) -> int:
        """The processor time of the box so far, in nanoseconds."""
        if self.version == 1:
            return int(self._text("cpuacct.usage", "cpuacct"))
        return fields(self._text("cpu.stat"))["usage_usec"] * 1000

    def details(self) -> dict[str, Any]:
        """The whole of the control files, under the kernel's own names."""
        stat = fields(self._text("memory.stat"))
        if self.version == 1:
            for name in ("memory.usage_in_bytes", "memory.kmem.usage_in_bytes", "memory.kmem.tcp.usage_in_bytes"):
                if (text := self._maybe(name)) is not None:
                    stat[name] = int(text)
            events = {**fields(self._text("memory.oom_control")), "failcnt": int(self._text("memory.failcnt"))}
            cpu_stat = {**fields(self._text("cpu.stat", "cpu")), "cpuacct.usage": self.cpu()}
        else:
            stat["memory.current"] = int(self._text("memory.current"))
            events, cpu_stat = fields(self._text("memory.events")), fields(self._text("cpu.stat"))
        return {"stat": stat, "events": events, "cpu_stat": cpu_stat, "peak": self.peak()}

    def peak(self) -> int | None:
        """The most that the kernel ever charged, with file cache; None where it does not say (before Linux 5.19)."""
        text = self._maybe("memory.max_usage_in_bytes" if self.version == 1 else "memory.peak")
        return None if text is None else int(text)

    def pids(self) -> list[int]:
        try:
            return [int(line) for line in (self.folders["memory"] / "cgroup.procs").read_text().split()]
        except FileNotFoundError:
            return []

    def end(self) -> None:
        """Kill the processes of this group, and of no other, then remove it."""
        deadline = time.monotonic() + END_SECONDS
        while pids := self.pids():
            if time.monotonic() > deadline:
                raise RuntimeError(f"processes of the box did not end: {pids}")
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(0.02)
        self.close()
        for folder in self.folders.values():
            for left in range(100):  # the kernel lets go of a dead process a moment after it left the list
                try:
                    folder.rmdir()
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    if left == 99:
                        raise
                    time.sleep(0.02)

    def close(self) -> None:
        for number in self._open.values():
            os.close(number)
        self._open.clear()


# -- the box ---------------------------------------------------------------------------------------------------------


def account() -> pwd.struct_passwd | None:
    """The ordinary user to become, or None for a program that already is an ordinary user."""
    if os.geteuid() != 0:
        return None
    try:
        return pwd.getpwnam(USER)
    except KeyError:
        raise NoBox(f"the processes of an arm run as the user {USER!r}, whom this machine does not have") from None


def _as_user(who: pwd.struct_passwd | None) -> list[str]:
    if who is None:
        return []
    return ["setpriv", f"--reuid={who.pw_uid}", f"--regid={who.pw_gid}", "--init-groups", "--"]


def delegate() -> Layout:
    """As root: make the folder of all boxes and give it to the ordinary user. Harmless when it is there already."""
    found, who = layout(), account()
    for mount in dict.fromkeys(found.mounts.values()):
        folder = mount / PARENT
        try:
            folder.mkdir(exist_ok=True)
        except OSError as error:
            raise NoBox(f"no control group can be made at {folder}: {error.strerror}") from error
        if found.version == 2:
            try:
                (folder / "cgroup.subtree_control").write_text("+memory +cpu")
                (folder / "outside").mkdir(exist_ok=True)
            except OSError as error:
                raise NoBox(f"{folder} cannot pass its controllers on: {error.strerror}") from error
        if who is not None:
            for path in (folder, folder / "cgroup.procs", folder / "cgroup.subtree_control",
                         folder / "outside", folder / "outside/cgroup.procs"):
                if path.exists():
                    os.chown(path, who.pw_uid, who.pw_gid)
    return found


def run_as_user(args: Sequence[str], **kw: Any) -> subprocess.Popen:
    """As root: a program of the measurement itself, outside every box, as the ordinary user who may make boxes.

    With version 2 a user may move a process only below a folder that is theirs, so the program begins in ``outside``.
    """
    found = delegate()
    joins = [found.mounts["memory"] / PARENT / "outside/cgroup.procs"] if found.version == 2 else []
    return subprocess.Popen(
        ["/bin/sh", "-c", _JOIN, "sh", str(len(joins)), *map(str, joins), *_as_user(account()), *map(str, args)], **kw)


class Box:
    """One control group with the limits of a cell."""

    kind = "group"

    def __init__(self, name: str, memory: int = MEMORY, cpus: float = CPUS) -> None:
        self.name, self.memory, self.cpus = name, memory, cpus
        self.limits = {"memory": memory, "swap": 0, "cpus": cpus}
        found = delegate() if os.geteuid() == 0 else layout()
        folders = {controller: mount / PARENT / name for controller, mount in found.mounts.items()}
        made: list[Path] = []
        try:
            for folder in folders.values():
                self._clear(folder)
                folder.mkdir()
                made.append(folder)
            self.reader = Reader(found.version, folders)
            self._limit()
        except OSError as error:
            for folder in made:
                folder.rmdir()
            raise NoBox(f"the box {name!r} cannot be made: {error}") from error

    @staticmethod
    def _clear(folder: Path) -> None:
        """An empty group that a killed run left is removed. One that holds processes is somebody's, and is refused."""
        if folder.exists():
            if (folder / "cgroup.procs").read_text().strip():
                raise FileExistsError(17, "a box of this name holds processes", str(folder))
            folder.rmdir()

    def _limit(self) -> None:
        put = lambda controller, name, value: (self.reader.folders[controller] / name).write_text(str(value))  # noqa: E731
        quota = int(self.cpus * PERIOD_US)
        if self.reader.version == 1:
            put("memory", "memory.limit_in_bytes", self.memory)
            if (self.reader.folders["memory"] / "memory.memsw.limit_in_bytes").exists():
                put("memory", "memory.memsw.limit_in_bytes", self.memory)  # memory and swap together: so no swap
            else:
                put("memory", "memory.swappiness", 0)
            put("cpu", "cpu.cfs_period_us", PERIOD_US)
            put("cpu", "cpu.cfs_quota_us", quota)
        else:
            put("memory", "memory.max", self.memory)
            put("memory", "memory.swap.max", 0)
            put("memory", "cpu.max", f"{quota} {PERIOD_US}")

    def popen(self, args: Sequence[Any], **kw: Any) -> subprocess.Popen:
        """``subprocess.Popen`` for a process that is in the box before the first instruction of ``args``."""
        joins = [str(folder / "cgroup.procs") for folder in self.reader.folders.values()]
        return subprocess.Popen(
            ["/bin/sh", "-c", _JOIN, "sh", str(len(joins)), *joins, *_as_user(account()), *map(str, args)], **kw)

    def read(self) -> dict[str, int]:
        return self.reader.read()

    def pids(self) -> list[int]:
        return self.reader.pids()

    def close(self) -> None:
        self.reader.end()

    def __enter__(self) -> Box:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class _Executed:
    """A process in a container, by its number on this machine; the rest is the client that waits for it."""

    def __init__(self, client: subprocess.Popen, pid: int) -> None:
        self._client, self.pid = client, pid

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def send_signal(self, number: int) -> None:
        if self._client.poll() is None:
            os.kill(self.pid, number)

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        self.send_signal(signal.SIGKILL)


class DockerBox(Box):
    """The same limits by a container, for a session that may not make a group itself.

    The container holds no files of its own: it sees this machine's system folders, read-only, and the work folder, so
    the arms run the same interpreter and the same files. It shares the numbers of the processes and the network.
    """

    kind = "container"
    _IMAGE = "user-cost-empty"
    _SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/opt")

    def __init__(self, name: str, memory: int = MEMORY, cpus: float = CPUS) -> None:
        self.name, self.memory, self.cpus = name, memory, cpus
        self.limits = {"memory": memory, "swap": 0, "cpus": cpus}
        self.container = f"user-cost-{name}"
        empty = b"\0" * 10240  # an archive without a file
        if not self._docker("images", "-q", self._IMAGE):
            self._docker("import", "-", self._IMAGE, given=empty)
        binds = [part for folder in self._SYSTEM if Path(folder).exists() for part in ("-v", f"{folder}:{folder}:ro")]
        self._docker("run", "-d", "--name", self.container, "--memory", str(memory), "--memory-swap", str(memory),
                     "--cpus", str(cpus), "--pid", "host", "--network", "host", *binds, "-v", f"{WORK}:{WORK}",
                     self._IMAGE, "/usr/bin/sleep", "infinity")
        first = self._docker("inspect", "-f", "{{.State.Pid}}", self.container)
        found, folders = layout(), {}
        for line in Path(f"/proc/{first}/cgroup").read_text().splitlines():
            _, controllers, below = line.split(":", 2)
            for controller in (set(controllers.split(",")) & set(CONTROLLERS)) if found.version == 1 else {"memory"}:
                if found.version == 1 or not controllers:
                    folders[controller] = found.mounts[controller] / below.lstrip("/")
        self.reader = Reader(found.version, folders)

    @staticmethod
    def _docker(*args: str, given: bytes | None = None) -> str:
        try:
            done = subprocess.run(["docker", *args], input=given, capture_output=True, timeout=100, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise NoBox(f"docker {args[0]} did not answer: {error}") from error
        if done.returncode:
            raise NoBox(f"docker {args[0]}: {done.stderr.decode(errors='replace').strip()[-300:]}")
        return done.stdout.decode().strip()

    def popen(self, args: Sequence[Any], **kw: Any) -> subprocess.Popen:
        who = account() or pwd.getpwuid(os.getuid())
        note = WORK / f"pid-{uuid.uuid4().hex}"
        environment = kw.pop("env", None)
        settings = [part for item in (os.environ if environment is None else environment).items()
                    for part in ("-e", "=".join(item))]
        client = subprocess.Popen(
            ["docker", "exec", "-i", "-u", f"{who.pw_uid}:{who.pw_gid}", "-w", str(kw.pop("cwd", None) or os.getcwd()),
             *settings, self.container, "/bin/sh", "-c", 'echo $$ > "$1"; shift; exec "$@"', "sh", str(note),
             *map(str, args)], **kw)
        deadline = time.monotonic() + 60
        while not (note.exists() and (text := note.read_text().strip())):
            if client.poll() is not None or time.monotonic() > deadline:
                raise NoBox("the container did not start the process")
            time.sleep(0.01)
        note.unlink()
        return _Executed(client, int(text))  # type: ignore[return-value]

    def close(self) -> None:
        self.reader.close()
        self._docker("rm", "-f", self.container)


def make(name: str, memory: int = MEMORY, cpus: float = CPUS) -> Box:
    """A box by a control group of its own, or by a container where the session may not make one."""
    try:
        return Box(name, memory, cpus)
    except NoBox as refused:
        if isinstance(refused.__cause__, FileExistsError) or shutil.which("docker") is None:
            raise
        try:
            return DockerBox(name, memory, cpus)
        except NoBox as second:
            raise NoBox(f"{refused}; {second}") from second
