"""One arm in a box: start it, send it the plan, and leave a folder from which everything can be calculated.

`python -m user_cost.run` starts the run as a process of its own, as the ordinary user, and stays beside it. When the
last sample is taken the run holds its processes, and the one beside it, which can be root, reads how much of the
kernel's memory could be taken back. `user_cost.block` starts several runs in the same way.

A run is written whatever happens to it. What makes it worthless is in ``why_not``.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import platform
import queue
import select
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import arms, encoder, sampler, stores
from . import box as boxes
from .box import moment, now

PHASES = {"warm": 60.0, "hour": 3600.0, "burst": 60.0, "saves": 120.0, "idle": 3600.0}
#: Phases that end with their time. A slow arm then leaves requests over, which are counted and are no fault of the run:
#: every arm is under load for the same time.
CUT = frozenset({"burst"})
#: The longest silence between two looks that a valid run may have.
MAX_GAP = 1_000_000_000
#: How many digits of a reply's hash a line keeps. The hash of the whole file stands in the manifest.
REPLY_HASH = 16
FORM = 1


# -- small things ----------------------------------------------------------------------------------------------------


def phase_seconds(text: str) -> dict[str, float]:
    """`warm=60,hour=20`: what is not named keeps its length."""
    found = dict(PHASES)
    for part in filter(None, text.split(",")):
        name, _, seconds = part.partition("=")
        if name not in PHASES:
            raise argparse.ArgumentTypeError(f"there is no phase {name!r}; the phases are {', '.join(PHASES)}")
        found[name] = float(seconds)
    return found


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def run_name(arm: str, block: int, order: int, again: bool) -> str:
    return f"{block}-{order}-{arm}" + ("-again" if again else "")


def on_a_disk(path: Path) -> None:
    """A file in a memory file system counts as shared memory of whoever writes it, so no vault and no log lies there."""
    kind = subprocess.run(["stat", "-f", "-c", "%T", path], capture_output=True, text=True, check=True).stdout.strip()
    if kind in ("tmpfs", "ramfs"):
        raise ValueError(f"{path} is on a memory file system ({kind})")


def machine() -> dict[str, Any]:
    named = lambda file, key: next((line.split(":", 1)[1].strip() for line in Path(file).read_text().splitlines()  # noqa: E731
                                    if line.startswith(key)), None)
    return {"cores": os.cpu_count(), "memory": int(named("/proc/meminfo", "MemTotal").split()[0]) * 1024,
            "processor": named("/proc/cpuinfo", "model name")}


def utc() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def add_line(path: Path, line: dict[str, Any]) -> None:
    """Add a line to a file that several runs share."""
    with path.open("a", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.write(json.dumps(line) + "\n")
        file.flush()
        os.fsync(file.fileno())


def began_at(pid: int) -> int | None:
    """When a process began; None for one that ended."""
    try:
        return sampler.stat_of(pid)["began"]
    except (FileNotFoundError, ProcessLookupError):
        return None


def identities(processes: dict[str, int]) -> dict[str, tuple[int, int | None]]:
    """Each process by its number and the moment it began, because a number is used again."""
    return {role: (pid, began_at(pid)) for role, pid in processes.items()}


class Stopped(Exception):
    """The run ends before its plan does. The message says why it is worth nothing."""


# -- the callers -------------------------------------------------------------------------------------------------------


class Callers:
    """Sends the requests of a phase, each caller on a thread of its own, and writes down what came back at once."""

    def __init__(self, arm: Any, out: Path, cpu: Callable[[], int]) -> None:
        self.arm, self.out, self._cpu = arm, out, cpu
        (out / "replies").mkdir()
        self._file, self._lock = (out / "requests.jsonl").open("x"), threading.Lock()
        self.halt = threading.Event()
        self.sent, self.attempts = 0, 0
        self.unsent: Counter[str] = Counter()
        self.by: Counter[str] = Counter()
        #: How many requests of a phase ended with each status.
        self.ended: Counter[tuple[str, str]] = Counter()
        self.again: dict[str, Counter[str]] = {}
        self.first: tuple[int, int] | None = None

    def ask(self, request: dict[str, Any]) -> dict[str, Any]:
        """One attempt."""
        with self._lock:
            self.attempts += 1
        try:
            return self.arm.ask(request)
        except Exception as error:  # noqa: BLE001 - a call that broke is a result of the run
            return {"status": "failed", "by": None, "why": repr(error), "reply": {"failure": repr(error)}}

    def send(self, request: dict[str, Any]) -> None:
        begin = moment()
        answer, again = arms.settled(self, request)
        end = answer.get("end") or moment()  # an arm that still has to find out who answered says when the answer came
        reply = json.dumps(answer["reply"], ensure_ascii=False).encode()
        (self.out / "replies" / f"{request['n']}.json").write_bytes(reply)
        line = {**{name: request[name] for name in ("n", "phase", "kind")}, "begin": begin, "end": end,
                **{name: answer[name] for name in ("status", "by", "why")}, "bytes": len(reply),
                "reply": hashlib.sha256(reply).hexdigest()[:REPLY_HASH]}
        with self._lock:
            if self._file.closed:
                return  # the run broke off while this call was under way
            self._file.write(json.dumps(line) + "\n")
            self._file.flush()
            self.sent += 1
            self.by[str(answer["by"])] += 1
            self.again.setdefault(request["phase"], Counter()).update(again)
            self.ended[request["phase"], answer["status"]] += 1
            if self.first is None and arms.full(answer):
                self.first = (end, self._cpu())

    def close(self) -> None:
        self.halt.set()
        with self._lock:
            self._file.close()

    def _caller(self, requests: list[dict[str, Any]], begun: float, until: float) -> None:
        for place, request in enumerate(requests):
            at = begun + request["at_ms"] / 1000
            # A request that is due after the end of its phase is not sent, and the run then says so.
            if self.halt.wait(max(0.0, min(at, until) - time.monotonic())):
                return
            if at > until or request["phase"] in CUT and time.monotonic() >= until:
                if request["phase"] in CUT:
                    with self._lock:
                        self.unsent[request["phase"]] += len(requests) - place
                return
            self.send(request)

    def begin(self, requests: list[dict[str, Any]], seconds: float) -> list[threading.Thread]:
        """Start the callers of a phase. A caller that is late sends its next request at once."""
        begun = time.monotonic()
        found: dict[int, list[dict[str, Any]]] = {}
        for request in requests:
            found.setdefault(request["caller"], []).append(request)
        threads = [threading.Thread(target=self._caller, args=(mine, begun, begun + seconds), daemon=True)
                   for mine in found.values()]
        for thread in threads:
            thread.start()
        return threads


# -- one run -----------------------------------------------------------------------------------------------------------


def arm_for(given: argparse.Namespace, name: str, place: str) -> Any:
    """The arm ``name`` by the arguments that all programs share, over a copy of its vault at ``place``."""
    if name == "engine":
        from .replay import ReplayArm

        return ReplayArm(given.recording, given.engine)
    return arms.make(name, stores.lay_out(given.store, arms.MODES[name], place), engine=given.engine,
                     model=encoder.small() if given.encoder is None else given.encoder,
                     engine_memory_mb=given.engine_memory_mb, door_memory_mb=given.door_memory_mb)


class Run:
    """The course of one run, and what it leaves."""

    def __init__(self, given: argparse.Namespace, hold: Callable[[boxes.Reader], dict[str, Any]]) -> None:
        self.given, self.hold = given, hold
        self.name = run_name(given.arm, given.block, given.order, given.again)
        self.out: Path = given.out / self.name
        self.mode = arms.MODES[given.arm]
        self.model = encoder.small() if given.encoder is None else given.encoder
        self.store = json.loads((given.store / self.mode / "store.json").read_text(encoding="utf-8"))
        self.plan = [json.loads(line) for line in given.plan.read_text(encoding="utf-8").splitlines() if line]
        self.why_not: list[str] = []
        self.facts: dict[str, Any] = {"asked_again": {}, "vectors": {}, "owed": {}, "given_back": {}}
        self.phases: list[dict[str, Any]] = []
        self.served: dict[str, dict[str, int]] = {}
        self.began: dict[str, tuple[int, int | None]] = {}
        self.switches: dict[str, Any] | None = None
        self.same: bool | None = None
        self.started = self.ready = None
        self.looks: Any = None
        self.callers: Any = None
        self.end: dict[str, Any] = {}  # what the sampler said last

    def _check_given(self) -> None:
        """What is wrong with the order, before anything is made."""
        if not self.plan or {request["phase"] for request in self.plan} - set(PHASES):
            raise ValueError("the plan is empty, or names a phase that is not one")
        built = self.given.store / self.mode / "built.json"
        if built.exists():
            made_by = json.loads(built.read_text(encoding="utf-8"))["encoder_sha256"]
            if made_by != encoder.sha256(self.model):
                raise ValueError("the vectors of this vault were made by another encoder than --encoder names")
        for folder in (self.given.out, boxes.WORK):
            on_a_disk(folder)

    def measure(self) -> bool:
        given = self.given
        self._check_given()
        self.out.mkdir()  # an error when it is there: no run is written over
        engine = sha256(given.engine) if given.arm in ("mix", "engine") else None
        head = {"run": self.name, "arm": given.arm, "block": given.block, "order": given.order, "again": given.again,
                "commit": arms.commit(), "engine_sha256": engine, "plan_sha256": sha256(given.plan)}
        manifest, began = given.out / "manifest.jsonl", utc()
        add_line(manifest, {**head, "switches": None, "switches_same_at_end": None, "began": began, "ended": None,
                            "state": "began", "valid": None, "why_not": [], "files": {}})
        box = arm = None
        try:
            box = boxes.make(self.name)
            arm = self._arm()
            self._course(arm, box)
        except Stopped as stopped:
            self.why_not.append(str(stopped))
        except BaseException as error:  # noqa: BLE001 - also a signal: the run is written all the same
            self.why_not.append(f"the run broke off: {type(error).__name__}: {str(error)[:600]}")
        finally:
            for step in (lambda: self._close(arm, box), lambda: self._write(box, head)):
                try:
                    step()
                except Exception as error:  # noqa: BLE001
                    self.why_not.append(f"the end of the run failed: {type(error).__name__}: {str(error)[:600]}")
            valid = not self.why_not
            add_line(manifest, {
                **head, "switches": self.switches, "switches_same_at_end": self.same, "began": began, "ended": utc(),
                "state": "ended", "valid": valid, "why_not": self.why_not,
                "files": {path.name: sha256(path) for path in sorted(self.out.iterdir()) if path.is_file()}})
        return valid

    def _arm(self) -> Any:
        return arm_for(self.given, self.given.arm, self.name)

    # -- the course ----------------------------------------------------------------------------------------------------

    def _course(self, arm: Any, box: boxes.Box) -> None:
        self.looks = sampler.Sampler(box.reader, self.out)
        self.started = now()
        arm.start(box)
        self.ready = now()
        self.began = identities(arm.processes())
        self.looks.roles({role: pid for role, (pid, _) in self.began.items()})
        self.switches = arms.switches(arm.processes())
        self.facts.update(arm.facts())
        self.callers = Callers(arm, self.out, box.reader.cpu)
        # The first phase begins with the box, because an arm that starts already costs its user something.
        begin = self.started
        try:
            for phase, seconds in self.given.phase_seconds.items():
                begin = self._phase(arm, phase, seconds, begin)
        finally:
            self.callers.halt.set()
        self._look_at(arm)
        self.why_not += arm.health() if hasattr(arm, "health") else []
        self.same = arms.switches(arm.processes()) == self.switches
        if not self.same:
            self.why_not.append("the settings of a process changed during the run")
        self.end, self.looks = self.looks.stop(), None
        self.facts.update(arm.facts())  # some of them count what the whole run did
        self.facts["kernel_reclaimable"] = self.hold(box.reader)

    def _look_at(self, arm: Any) -> None:
        """Stop when a process is no longer the one that began."""
        for role, (pid, began) in self.began.items():
            if began is None or began_at(pid) != began:
                raise Stopped(f"the process {role} ended")

    def _phase(self, arm: Any, phase: str, seconds: float, begin: int) -> int:
        callers = self.callers
        requests = [request for request in self.plan if request["phase"] == phase]
        until = time.monotonic() + seconds
        before = arm.counts() if hasattr(arm, "counts") else None
        attempts, by = callers.attempts, callers.by.copy()
        threads = callers.begin(requests, seconds)
        try:
            while time.monotonic() < until or any(thread.is_alive() for thread in threads):
                self._look_at(arm)
                time.sleep(0.1)
            if phase == "warm":
                self._warm(arm, begin)
        finally:
            after = None
            try:
                self._look_at(arm)
                after = arm.counts() if before is not None else None
                if (now_running := identities(arm.processes())) != self.began:
                    self.why_not.append(f"the processes changed in {phase}: {self.began} became {now_running}")
                if hasattr(arm, "vectors"):
                    self.facts["vectors"][phase] = arm.vectors()
                if getattr(arm, "root", None) is not None:
                    self.facts["owed"][phase] = stores.owed(arm.root)
            finally:
                edge = self.looks.edge()
                self.phases.append({"name": phase, "begin": begin, "end": edge["t"]})
                self.facts["asked_again"] = {name: dict(count) for name, count in callers.again.items() if count}
        if after is None:
            new = callers.by - by
            self.served[phase] = {"rust": new["rust"], "python": new["python"]}
        else:
            # What the counters of Rust do not name was answered by Python: some tools never pass the counters.
            rust = after["rust"] - before["rust"]
            self.served[phase] = {"rust": rust, "python": callers.attempts - attempts - rust}
            self.facts["given_back"][phase] = {name.removeprefix("pass "): count - before.get(name, 0)
                                               for name, count in after.items()
                                               if name != "rust" and count > before.get(name, 0)}
        ended = {status: count for (of, status), count in callers.ended.items() if of == phase}
        # The engine is asked only for what it served in the recording, which can be nothing of a phase: then all is refused.
        if requests and not ended.get("ok") and not (self.given.arm == "engine" and set(ended) == {"refused"}):
            self.why_not.append(f"no request of {phase} was answered")
        return edge["t"]

    def _warm(self, arm: Any, begin: int) -> None:
        """Until a recall and a search are answered in full and the store is at rest: a time alone would leave memory
        that belongs here to the next phase."""
        probes, again = [], Counter()
        # The replayer has waited for the engine's index before the first request, and refuses what Python answered.
        for kind in () if self.given.arm == "engine" else ("recall", "search"):
            same = [request for request in self.plan if request["kind"] == kind]
            probes += [request for request in same if request["phase"] == "warm"][-1:] or same[:1]
        for request in probes:
            arms.answered(self.callers, request, again=again)
            self._look_at(arm)
        if getattr(arm, "root", None) is not None:
            stores.rest(arm.root, alive=lambda: self._look_at(arm))
        self.facts["warm"] = {"seconds": (now() - begin) / 1e9, "asked": [request["n"] for request in probes],
                              "asked_again": dict(again)}

    # -- the end -------------------------------------------------------------------------------------------------------

    def _close(self, arm: Any, box: boxes.Box | None) -> None:
        try:
            if self.looks is not None:  # the run broke off
                try:
                    self.end = self.looks.stop()
                finally:
                    self.looks.kill()
        finally:
            try:
                if arm is not None:
                    if hasattr(arm, "tail"):
                        (self.out / "arm.log").write_text(arm.tail(), encoding="utf-8")
                    arm.stop()
            finally:
                if box is not None:
                    box.close()

    def _judge(self) -> None:
        """What the box and the plan say against the run."""
        end, sent, unsent = self.end, 0, 0
        if self.callers:
            sent, unsent = self.callers.sent, self.callers.unsent.total()
            self.facts["unsent"] = dict(self.callers.unsent)
        if sent + unsent != len(self.plan):
            self.why_not.append(f"the plan was not sent whole: {sent} of {len(self.plan)} requests")
        if not end:
            self.why_not.append("nothing was sampled to the end")
            return
        if end["events"].get("oom_kill"):
            self.why_not.append("the kernel ended a process for want of memory")
        if end["swap"]:
            self.why_not.append(f"swap was used: {end['swap']} bytes")
        if end["gap"] > MAX_GAP:
            self.why_not.append(f"two samples lie {end['gap'] / 1e9:.1f} s apart")

    def _write(self, box: boxes.Box | None, head: dict[str, Any]) -> None:
        if self.callers:
            self.callers.close()
        self._judge()
        end, first = self.end, self.callers and self.callers.first
        held = [found["held"] for found in self.facts["vectors"].values() if found.get("held") is not None]
        root = stores.LIVE / self.name
        self.facts["sampled"] = {name: end.get(name) for name in ("looks", "gap", "highest", "swap")}
        if box is not None:
            self.facts["box"] = box.kind
        lines = {
            "form": FORM, **{name: head[name] for name in ("arm", "block", "order", "again", "commit", "engine_sha256")},
            "python": platform.python_version(), **{name: self.store[name] for name in ("notes", "seed", "mode")},
            "store_sha256": stores.sha256(self.given.store / self.mode / "root"),
            "encoder": encoder.label(self.model), "encoder_sha256": encoder.sha256(self.model), "machine": machine(),
            "cgroup": box and box.reader.version, "inclusive": end.get("peak"), "limits": box and box.limits,
            "facts": self.facts,
            "processes": [{"role": role, "pid": pid, "began": began}
                          for role, (pid, began) in self.began.items()],
            "phases": self.phases, "started": self.started, "ready": self.ready,
            "first_answer": first and first[0], "cpu_to_first_answer": first and first[1],
            "vectors": {"held": max(held, default=None),
                        "on_disk": stores.vector_bytes(root) if self.given.arm != "engine" and root.exists() else None},
            "served": self.served, "valid": not self.why_not, "why_not": self.why_not}
        if not held:
            lines["vectors"]["why"] = "no process of this arm said it"
        (self.out / "run.json").write_text(json.dumps(lines, indent=1) + "\n", encoding="utf-8")


# -- the one beside the runs ---------------------------------------------------------------------------------------------


def reclaimable(readers: dict[str, boxes.Reader]) -> dict[str, dict[str, Any]]:
    """How much of each box's kernel memory was only kept for later: version 1 counts it and does not say.

    The caches of folders are dropped for the whole machine, so this is done when every run has its last sample."""
    refusal = None
    if any(reader.version == 2 for reader in readers.values()):
        refusal = "with version 2 `charge` already leaves out the reclaimable part"
    elif os.geteuid() != 0:
        refusal = "only root may let the kernel drop its caches"
    else:
        parent = next(iter(readers.values())).folders["memory"].parent
        mine = {reader.folders["memory"].name for reader in readers.values()}
        others = sorted(path.parent.name for path in parent.glob("*/cgroup.procs")
                        if path.parent.name not in mine and path.read_text().strip())
        if others:
            refusal = f"another box is being measured on this machine: {others[0]}"
    if refusal is not None:
        return {name: {"bytes": None, "why": refusal} for name in readers}
    kernel = lambda: {name: reader.read()["kernel"] for name, reader in readers.items()}  # noqa: E731
    before = kernel()
    Path("/proc/sys/vm/drop_caches").write_text("2")
    time.sleep(0.5)
    after = kernel()
    return {name: {"bytes": before[name] - after[name], "before": before[name], "after": after[name]} for name in readers}


def beside(orders: Sequence[tuple[float, Sequence[str]]]) -> list[int]:
    """Start each run after its number of seconds, wait until every run holds or has ended, then let them all end.

    Gives the exit code of each run. One that fails does not end the others."""
    news: queue.Queue[tuple[int, str | None]] = queue.Queue()
    begun, running, codes = time.monotonic(), {}, {}
    waiting = dict(enumerate(orders))
    held: dict[int, boxes.Reader] = {}

    def listen(number: int, process: subprocess.Popen) -> None:
        for line in process.stdout:
            news.put((number, line))
        news.put((number, None))

    try:
        while waiting or running:
            for number, (after, arguments) in list(waiting.items()):
                if time.monotonic() - begun >= after:
                    del waiting[number]
                    command = [sys.executable, "-m", "user_cost.run", "--beside", *arguments]
                    start = boxes.run_as_user if os.geteuid() == 0 else subprocess.Popen
                    running[number] = start(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                            env=boxes.environment())
                    threading.Thread(target=listen, args=(number, running[number]), daemon=True).start()
            if held and not waiting and set(held) == set(running):
                for number, said in reclaimable({str(number): reader for number, reader in held.items()}).items():
                    try:
                        running[int(number)].stdin.write(json.dumps(said) + "\n")
                        running[int(number)].stdin.flush()
                    except OSError:
                        pass  # it ended meanwhile
                held.clear()
            try:
                number, line = news.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                codes[number] = running.pop(number).wait()
                held.pop(number, None)
            elif line.startswith("held "):
                held[number] = boxes.Reader.from_wire(line[len("held "):])
            else:
                print(line, end="", flush=True)
    finally:
        for process in running.values():
            process.stdin.close()  # a run whose neighbour is gone ends itself, and says so
        for process in running.values():
            process.wait()
    return [codes[number] for number in sorted(codes)]


def _hold(reader: boxes.Reader) -> dict[str, Any]:
    """Tell the one beside that the last sample is taken, and wait for what it reads."""
    print("held " + reader.wire(), flush=True)
    line = sys.stdin.readline()
    if not line:
        raise Stopped("the program that started the run ended")
    return json.loads(line)


def _end_with_the_other() -> None:
    """The one beside may end first. Its pipe then closes, and the run stops as by a signal."""
    poll = select.poll()
    poll.register(sys.stdin.fileno(), select.POLLHUP | select.POLLERR)
    poll.poll()
    os.kill(os.getpid(), signal.SIGTERM)


def _signalled(number: int, frame: object) -> None:
    signal.signal(number, signal.SIG_IGN)  # the end that follows is not disturbed by a second one
    raise Stopped(f"the run was stopped by {signal.Signals(number).name}")


def shared(prog: str) -> argparse.ArgumentParser:
    """The arguments of every program that starts arms."""
    made = argparse.ArgumentParser(prog=prog)
    made.add_argument("--plan", type=Path, required=True)
    made.add_argument("--out", type=Path, required=True, help="the folder above the runs")
    made.add_argument("--engine", type=Path, required=True, help="the read engine's program")
    made.add_argument("--recording", type=Path, help="the recording that the arm `engine` replays")
    made.add_argument("--encoder", type=Path, help="the folder of a served model; without it the small one is used")
    made.add_argument("--engine-memory-mb", type=int, default=arms.ENGINE_MEMORY_MB)
    made.add_argument("--door-memory-mb", type=int, default=arms.DOOR_MEMORY_MB)
    return made


def parser(prog: str) -> argparse.ArgumentParser:
    """The arguments that a run and a block share."""
    made = shared(prog)
    made.add_argument("--block", type=int, required=True)
    made.add_argument("--phase-seconds", type=phase_seconds, default=dict(PHASES), help="warm=60,hour=3600,...")
    return made


def make_out(out: Path) -> None:
    """The folder above the runs. A folder that root makes belongs to the user who writes into it."""
    if not out.exists():
        out.mkdir(parents=True)
        if (who := boxes.account()) is not None:
            os.chown(out, who.pw_uid, who.pw_gid)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    made = parser("python -m user_cost.run")
    made.add_argument("--arm", choices=arms.NAMES, required=True)
    made.add_argument("--store", type=Path, required=True, help="the folder that user_cost.stores built")
    made.add_argument("--order", type=int, required=True)
    made.add_argument("--again", action="store_true", help="the second run of this arm in its block")
    made.add_argument("--beside", action="store_true", help=argparse.SUPPRESS)  # started by `beside`
    given = made.parse_args(argv)
    if given.arm == "engine" and given.recording is None:
        made.error("the arm `engine` needs --recording")
    make_out(given.out)
    if not given.beside:
        return beside([(0.0, argv)])[0]
    signal.signal(signal.SIGTERM, _signalled)
    signal.signal(signal.SIGINT, _signalled)
    threading.Thread(target=_end_with_the_other, daemon=True).start()
    run = Run(given, _hold)
    try:
        valid = run.measure()
    except (FileExistsError, ValueError) as refused:
        print(f"refused: {refused}", file=sys.stderr)
        return 2
    print(json.dumps({"run": run.name, "valid": valid, "why_not": run.why_not}), flush=True)
    return 0 if valid else 1


if __name__ == "__main__":
    sys.exit(main())
