"""The save core's transaction, journal, claims and settling, for `add_observation`, under faults.

A worker of the shipped service and the shipped engine save in one store at once, and either one is killed or stopped
in the middle of it (`Rig`). Every remark holds a mark of its own, so the store says how often each one stands there.
The worker is this file run as a script; its engine is a child of the test, which starts it again as the service
manager does.

Run it like the other tests of the engine: ``PYTHONPATH=src:tests:benchmarks pytest native/test_observation_save_faults.py``. A longer
run of the generator: ``python native/test_observation_save_faults.py generate FOLDER LAYOUT SEED SECONDS``.
"""

from __future__ import annotations

import asyncio
import fcntl
import itertools
import json
import os
import random
import re
import resource
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from contextvars import copy_context
from functools import partial, wraps
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / part) for part in ("src", "tests", "benchmarks", "native")]
pytestmark = pytest.mark.timeout(900)

ENGINE = "EVERMATTER_READ_ENGINE_BINARY"
PAGES = ("Harbor tide log", "Lighthouse keeper roster", "Dockside mooring checklist", "Long fog watch journal")
ALONE = "An invented remark stands alone."
#: What a caller hears of a save that is neither made nor refused for good: the same call is to be sent again.
OPEN = {"MUTATION_ACKNOWLEDGEMENT_PENDING", "MUTATION_BUSY", "MUTATION_WARMING", "COLLECTION_STORE_BUSY",
        "MUTATION_LOCK_UNAVAILABLE", "WRITER_LEASE_LOST", "WRITER_LEASE_UNAVAILABLE", "COLLECTION_STORE_BASIS_MOVED",
        "MUTATION_IN_PROGRESS", "QUEUED_WRITE_STATUS_UNAVAILABLE"}
#: What a caller hears of a save that stands although its own answer is lost, and of one that nobody can tell.
STANDS, UNKNOWN = "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", "MUTATION_OUTCOME_UNKNOWN"
#: Where a save is cut off. Those of the worker end its process, those of the core end or stop the engine.
FAULTS = ("worker before", "worker asked", "worker answered", "worker settled", "worker saves", "worker saved",
          "core gone", "core dies", "core stops", "core asked dies", "core asked stops", "core lost", "both")


# --- the worker, a process of its own -----------------------------------------------------------


def _worker(root: Path, layout: str | None) -> None:
    """Build a vault in ``layout``, or serve the one that stands in ``root``."""
    import second_writer_process as harness

    replies = os.dup(1)
    os.dup2(2, 1)
    harness.REPLIES = replies
    harness.environment.isolate(root)
    os.environ["EVERMATTER_VAULT_PATH"] = str(root / "vault")
    os.environ.update({**harness.LEASE, "EVERMATTER_WRITER_LEASE_URL": os.environ["SECOND_WRITER_COORDINATOR"]})
    from evermatter import read_engine_client, runtime_resources, runtime_state
    from evermatter.collection_store import capability

    capability.RELEASED = capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1}
    if layout is None:
        # What the service manager arranges: the directory of the gate, and an engine that may run.
        (root / "runtime").mkdir(exist_ok=True)
        runtime_state.gate_directory = lambda: root / "runtime"
        read_engine_client.availability = lambda **_of: read_engine_client.Availability(None)
        os.environ["EVERMATTER_SAVE_CORE_ADD_OBSERVATION"] = "on"
        os.environ["EVERMATTER_SAVE_AUDIT"] = "on"
        # No save goes to an engine that a setting keeps off (`save_rebuild.activation`).
        os.environ.update({read_engine_client.SWITCH_ENV: "on", runtime_resources.READ_ENGINE_MEMORY_ENV: "1"})
        _arm()
    asyncio.run(_serve(root, layout, harness))


#: The next save's fault, how long after the engine has the save it comes, and what is done there.
_FAULT: list[tuple[Any, ...]] = []
#: What `_do` saw, for the test to read.
_NOTED: list[Any] = []


def _between(engine: int, ask: Callable[[], Any], act: Callable[[], None]) -> Any:
    """The answer to ``ask``, with ``act`` done here once the engine has its plan and waits for the vault's boundary.

    This is the thread that may write to the store. The engine's process stands still meanwhile.
    """
    from evermatter import mutation_lock, writer_lease

    vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
    lock = writer_lease.get_manager()._mutation_coordinator_for(vault).lock_path
    sign = str(mutation_lock._waiters_lock_path(lock))
    held = lock.open("ab")
    fcntl.flock(held, fcntl.LOCK_EX)

    def waits() -> bool:
        for file in Path(f"/proc/{engine}/fd").iterdir():
            with suppress(OSError):
                if os.readlink(file) == sign:
                    return True
        return False

    with ThreadPoolExecutor(1) as pool:
        asked = pool.submit(copy_context().run, ask)
        while not asked.done() and not waits():
            time.sleep(0.0005)
        if asked.done():  # it lacked the place of a page, and is asked once more
            held.close()
            return asked.result()
        os.kill(engine, signal.SIGSTOP)
        while any(task.joinpath("stat").read_text().rpartition(")")[2].split()[0] != "T"
                  for task in Path(f"/proc/{engine}/task").iterdir()):
            time.sleep(0.0005)  # until then it could still take the boundary
        _NOTED.append("between")
        held.close()
        try:
            act()
        except Exception as error:  # noqa: BLE001 - the test reads it
            _NOTED.append(f"{type(error).__name__}: {error}")
        finally:
            os.kill(engine, signal.SIGCONT)
        return asked.result()


def _do(engine: int, actions: list[list[Any]]) -> None:
    from evermatter import read_engine_client, read_gate, runtime_state, save_door, writer_lease
    from evermatter.collection_store import connection, preview
    from evermatter.governance import principal

    vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
    for kind, *told in actions:
        if kind == "sql":
            with closing(sqlite3.connect(connection.store_path(vault), isolation_level=None, timeout=5)) as other:
                _NOTED.append(other.execute(told[0]).rowcount)
        elif kind == "edit":  # another process that shares the lease writes a line, in a commit of its own
            from write_conformance import between
            from write_conformance.cases import Edit

            with principal.library_scope(), writer_lease.get_manager().mutation_guard(vault, operation="another_writer"):
                between._commit(preview.bound_writer(vault), [
                    Edit(told[0], "## Observations", f"{told[1]}\n\n## Observations")])
        elif kind == "gate":  # a transition of the service closes the gate, or another worker takes it over
            gate = Path(read_gate.frame_paths(vault, runtime_state.gate_directory())["state"])
            gate.write_text(json.dumps({**json.loads(gate.read_text()), **told[0]}))
        elif kind == "traces":  # what an earlier commit and an earlier holder left beside the store
            Path(told[1]).write_text("7")
            Path(told[0]).write_text("{}")
        elif kind == "policy":  # what the owner allows is another thing from here until the core has its answer
            stood = read_engine_client.governance_digest
            read_engine_client.governance_digest = lambda root, stood=stood: f"{stood(root)[:-8]}another."
            threading.Timer(1.5, setattr, (read_engine_client, "governance_digest", stood)).start()
        elif kind == "asleep":  # the engine's process stands still for a time, with the vault in its hands
            os.kill(engine, signal.SIGSTOP)
            threading.Timer(told[0], os.kill, (engine, signal.SIGCONT)).start()
        elif kind == "no room":  # no file of the engine may grow any more, as on a full disk
            resource.prlimit(engine, resource.RLIMIT_FSIZE, (4096, 4096))
        elif kind == "window":
            def exclusive() -> None:
                with (save_door.window(vault),
                      closing(sqlite3.connect(connection.store_path(vault), isolation_level=None, timeout=0)) as other):
                    try:
                        other.execute("BEGIN IMMEDIATE")
                        _NOTED.append("the window opens")
                    except sqlite3.OperationalError as error:
                        _NOTED.append(f"the window opens on a store that is written: {error}")

            threading.Thread(target=exclusive).start()
            time.sleep(0.1)
        else:
            raise ValueError(kind)


def _arm() -> None:
    """Have the save that finds a fault cut off there. Nothing else of the worker changes."""
    from evermatter import save_protocol, save_settle
    from evermatter.collection_store import connection

    sent, settle, turn, begin = (
        save_protocol.SaveClient.save, save_settle.settle, save_settle.turn, connection.WriterConnection.transaction)
    later: list[str] = []

    def die() -> None:
        os.kill(os.getpid(), signal.SIGKILL)

    def save(self: Any, *arguments: Any, confirm: Any, **options: Any) -> Any:
        fault, delay, actions = (*_FAULT.pop(), [])[:3] if _FAULT else (None, 0.0, [])
        engine = self._engine[0] if self._engine else 0

        def signalled(kind: int) -> None:
            with suppress(ProcessLookupError):
                os.kill(engine, kind)

        def stops() -> None:
            signalled(signal.SIGSTOP)
            threading.Timer(0.5 + 80 * delay, signalled, (signal.SIGCONT,)).start()

        def confirming(fencing_token: int) -> Any:
            if fault == "inside":
                _do(engine, actions)
                _NOTED.append("the core goes on")
            if fault == "worker asked":
                die()
            if fault == "core asked dies":
                signalled(signal.SIGKILL)
            if fault == "core asked stops":
                stops()
            if fault == "both":
                signalled(signal.SIGKILL)
                die()
            return confirm(fencing_token)

        if fault == "worker before":
            die()
        if fault in ("core gone", "worker settled", "worker saves", "worker saved"):
            signalled(signal.SIGKILL)
        if fault in ("worker settled", "worker saves", "worker saved"):
            later.append(fault)
        if fault in ("core dies", "core stops"):
            threading.Timer(delay, partial(signalled, signal.SIGKILL) if fault == "core dies" else stops).start()
        if fault == "between":  # what is done here may count as a commit, and the core would only ask for another look
            options.pop("looked_at", None)
        ask = partial(sent, self, *arguments, confirm=confirming, **options)
        reply = _between(engine, ask, partial(_do, engine, actions)) if fault == "between" else ask()
        if fault in ("inside", "between"):
            _NOTED.append([reply.status, reply.reason])
            _NOTED.extend(["traces", Path(told[0]).exists(), int(Path(told[1]).read_text())]
                          for kind, *told in actions if kind == "traces")
            if reply.reason == save_protocol.UNPLACED:
                _FAULT.append((fault, delay, actions))  # it asked for places only
                _NOTED.clear()
        if reply.status == save_protocol.SAVED and fault == "worker answered":
            die()
        if reply.status == save_protocol.SAVED and fault == "core lost":
            signalled(signal.SIGKILL)
            return save_protocol.SaveReply(save_protocol.UNSETTLED, "engine_exit")
        return reply

    def settling(*arguments: Any) -> Any:
        found = settle(*arguments)
        if later == ["worker settled"]:
            die()
        return found

    turned: list[bool] = []

    def turning(tx: Any, *, requested: bool = False) -> None:
        turn(tx, requested=requested)
        if later and save_settle._SERVING.get() is not None:
            if later == ["worker saves"]:
                die()
            turned.append(True)

    @contextmanager
    def beginning(self: Any, **options: Any) -> Iterator[Any]:
        with begin(self, **options) as tx:
            yield tx
        if turned:
            die()

    save_protocol.SaveClient.save, save_settle.settle, save_settle.turn = save, settling, turning
    connection.WriterConnection.transaction = beginning


async def _serve(root: Path, layout: str | None, harness: Any) -> None:
    from read_conformance import fixtures, serve

    from evermatter import command_surface, metrics, save_protocol, save_route, write_intake

    vault, told = root / "vault", threading.Lock()

    def answer(number: Any, value: Any) -> None:
        with told:
            harness.answer([number, value])

    async def ask(door: Any, number: int, kind: str, *step: Any) -> None:
        try:
            answer(number, await asked(door, kind, *step))
        except Exception as error:  # noqa: BLE001 - the test reads it
            answer(number, {"broke": f"{type(error).__name__}: {error}"})

    async def asked(door: Any, kind: str, *step: Any) -> Any:
        if kind == "call":
            tool, arguments, key = step
            return (await door.call(tool, arguments, meta={command_surface.MCP_IDEMPOTENCY_META_KEY: key} if key else None)
                    ).envelope()
        if kind == "fault":
            _FAULT[:] = [tuple(step)]
            return True
        if kind == "noted":
            return [_NOTED.pop(0) for _ in tuple(_NOTED)]
        if kind == "traces":
            from evermatter import writer_lease

            manager = writer_lease.get_manager()
            return [str(manager._mutation_coordinator_for(vault).metadata_path),
                    str(writer_lease._commit_generation_path(manager.config.state_dir, vault))]
        if kind == "boundary":
            from evermatter import writer_lease

            return str(writer_lease.get_manager()._mutation_coordinator_for(vault).lock_path)
        if kind == "clock":  # the clock that makes the tokens is ahead by so many seconds
            save_protocol.time = SimpleNamespace(
                time_ns=lambda: time.time_ns() + step[0] * 10**9, monotonic=time.monotonic)
            return True
        if kind == "settle":
            return await asyncio.to_thread(harness.settled, vault, harness.SETTLE_SECONDS)
        if kind == "made":
            return [[entry["labels"].get("reason", "core"), entry["value"]] for entry in metrics.snapshot()["counters"]
                    if entry["name"] == save_route.SAVES_METRIC]
        assert kind == "audit"
        return await asyncio.to_thread(_audited, vault)

    async with serve.Door(vault, initialise=layout is not None, layout=layout) as door:
        if layout is not None:
            await fixtures.build(door.call, "nested" if layout == fixtures.NESTED else "open", layout)
        await door.warm()
        assert layout is None or await asyncio.to_thread(harness.settled, vault, harness.SETTLE_SECONDS)
        if layout is None:
            write_intake.start(vault)
        answer(0, str(harness.store_file(vault)))
        running: set[asyncio.Task[None]] = set()
        while line := await asyncio.to_thread(sys.stdin.readline):
            task = asyncio.create_task(ask(door, *json.loads(line)))
            running.add(task)
            task.add_done_callback(running.discard)
        if layout is None:
            write_intake.stop(vault)
    from evermatter import writer_lease

    manager = writer_lease._MANAGERS.pop(writer_lease.LeaseConfig.from_env(), None)
    if manager is not None:
        manager.close()


def _audited(vault: Path) -> dict[str, Any]:
    """The service's own daily audit: Python derives the rows of the saved pages anew and compares them."""
    from write_conformance.child import _audited as audited

    from evermatter.collection_store import connection

    return audited(vault, connection.store_path(vault).with_name("save-core"))


# --- the test's side ----------------------------------------------------------------------------


class Rig:
    """One vault with its coordinator, its engine and its worker, of which each may die at any time."""

    def __init__(self, root: Path, url: str) -> None:
        self.root, self.url = root, url
        self.private = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") if len(str(root)) > 60 else root
        self.socket = self.private / f"sa1-{os.getpid()}-{next(_NUMBERS)}.sock"
        self.counts: Counter[str] = Counter()
        self.closing = False
        self._watch = threading.Lock()
        self._start_engine()
        self.keeper = threading.Thread(target=self._keep_engine, daemon=True)
        self.keeper.start()
        self.start()

    def _start_engine(self) -> None:
        with (self.root / "engine.log").open("ab") as log:
            self.engine = subprocess.Popen(
                [os.environ[ENGINE], "--socket", str(self.socket), "--memory-grant-bytes", str(1 << 28), "--watch-stdin"],
                stdin=subprocess.PIPE, stdout=log, stderr=log, restore_signals=False)  # SIGXFSZ stays ignored

    def _keep_engine(self) -> None:
        """Start the engine again when it died, as the service manager does."""
        while not self.closing:
            with self._watch:
                if not self.closing and self.engine.poll() is not None:
                    self.engine.stdin.close()
                    self.counts["engine died"] += 1
                    self._start_engine()
            time.sleep(0.1)

    def start(self) -> None:
        """Start a worker over the store, whatever the one before it left."""
        self.waiting: dict[int, Future[Any]] = {}
        ready = self.waiting[0] = Future()
        with (self.root / "worker.log").open("a") as log:
            self.worker = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "serve", str(self.root)], text=True, stderr=log,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                env={**_environment(self.url), "EVERMATTER_READ_ENGINE_SOCKET": str(self.socket)})
        threading.Thread(target=self._listen, args=(self.worker, self.waiting), daemon=True).start()
        self.store = Path(ready.result(120) or self.broken())

    def broken(self) -> str:
        raise AssertionError((self.root / "worker.log").read_text()[-3000:])

    @staticmethod
    def _listen(worker: subprocess.Popen[str], waiting: dict[int, Future[Any]]) -> None:
        for line in worker.stdout:
            number, value = json.loads(line)
            waiting.pop(number).set_result(value)
        worker.wait()
        while waiting:  # what the dead worker owed. None is no answer
            with suppress(KeyError):
                waiting.popitem()[1].set_result(None)

    def send(self, kind: str, *step: Any) -> Future[Any]:
        number, told = next(_NUMBERS), Future()
        self.waiting[number] = told
        try:
            self.worker.stdin.write(json.dumps([number, kind, *step]) + "\n")
            self.worker.stdin.flush()
        except (BrokenPipeError, ValueError):
            self.waiting.pop(number, None)
            if not told.done():
                told.set_result(None)
        if self.worker.poll() is not None and self.waiting.pop(number, None) is not None:
            told.set_result(None)
        return told

    def ask(self, kind: str, *step: Any, seconds: float = 120) -> Any:
        return self.send(kind, *step).result(seconds)

    def revive(self) -> None:
        if self.worker.poll() is not None:
            self.counts["worker died"] += 1
            with suppress(BrokenPipeError):  # what was not sent any more
                self.worker.stdin.close()
            self.start()

    def rows(self, sql: str, *arguments: Any) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(f"{self.store.as_uri()}?mode=ro", uri=True, timeout=30)) as link:
            return link.execute(sql, arguments).fetchall()

    def copies(self, mark: str) -> int:
        """How often the pages hold ``mark``. A page's history, which keeps older text, does not count."""
        pages = self.rows("SELECT CAST(body AS TEXT) FROM store_pages WHERE instr(body, CAST(? AS BLOB)) "
                          "AND path LIKE '%.md' AND path NOT LIKE '%/history/%'", mark)
        return sum(text.count(mark) for (text,) in pages)

    def close(self) -> None:
        self.closing = True
        with self._watch:
            self.engine.send_signal(signal.SIGCONT)
            self.worker.kill()
            self.worker.wait()
            self.engine.kill()
            self.engine.wait()
        self.keeper.join()
        self.socket.unlink(missing_ok=True)


_NUMBERS = itertools.count(1)


def _environment(url: str) -> dict[str, str]:
    from test_managed_collections_migration import OPERATOR, OPERATOR_SECRET

    return {**os.environ, "SECOND_WRITER_COORDINATOR": url, OPERATOR: OPERATOR_SECRET}


def build(base: Path, layout: str) -> Path:
    """A vault in ``layout`` at ``base/work``, and its copy, from which `arranged` puts it back."""
    from test_store_second_writer import coordinator

    root = base / "work"
    root.mkdir(parents=True)
    with coordinator(root) as url, (root / "worker.log").open("a") as log:
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "build", str(root), layout], check=True, stderr=log,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, env=_environment(url))
    shutil.copytree(root, base / "template", symlinks=True)
    return root


@contextmanager
def rigged(root: Path) -> Iterator[Rig]:
    """The built vault as it was, served by a worker with its engine."""
    from test_store_second_writer import arranged

    with arranged((root, root.with_name("template"))) as (_root, url):
        rig = Rig(root, url)
        try:
            yield rig
        finally:
            rig.close()


def remark(page: str, text: str, **extra: Any) -> tuple[str, dict[str, Any]]:
    links = {} if "links" in extra else {"unlinked_reason": ALONE}
    return "add_observation", {"note": page, "category": "finding", "text": text, **links, **extra}


def says(reply: Any) -> str:
    """What the caller hears: `saved`, `open` when the call is to be sent again, or the refusal's code."""
    if reply is None:
        return "open"
    said = reply["reply"] if isinstance(reply.get("reply"), dict) else {}
    refusal = said.get("error")
    code = refusal.get("code") if isinstance(refusal, dict) else None
    if code is None and not reply.get("error"):
        if "state" not in said:
            return "saved"
        if said["state"] == "failed":  # a queued save that was refused when its turn came
            return f"failed: {said.get('error_code') or said.get('code') or said.get('reason')}"
        return "saved" if said["state"] == "applied" else "open"
    if code is None:
        code = next(iter(re.findall(r"\b[A-Z]+(?:_[A-Z]+)+\b", str(reply))), f"unnamed: {str(reply)[:300]}")
    return "open" if code in OPEN or isinstance(refusal, dict) and refusal.get("retryable") else str(code)


def settled(rig: Rig, call: tuple[str, dict[str, Any]], key: str, reply: Any = None, seconds: float = 90) -> str:
    """Send the call again under its key until the caller hears how it ended."""
    ends = time.monotonic() + seconds
    while (said := says(reply)) == "open":
        assert time.monotonic() < ends, f"no end after {seconds} s: {reply}"
        rig.revive()
        reply = rig.ask("call", *call, key)
        if says(reply) == "open":
            time.sleep(0.3)
    return said


def audit_of(rig: Rig) -> dict[str, Any]:
    """What the daily audit finds in the store of ``rig``, once no save of it is under way."""
    for tries in itertools.count(1):  # an own copy of the store that a kill cut off takes a moment
        assert rig.ask("settle") is True
        report = rig.ask("audit", seconds=300)
        if "broke" not in report:
            return report
        print(f"audit {tries} broke off: {report['broke']}")
        assert tries < 4, report["broke"]


def proofs(store: Path) -> dict[str, Any]:
    """SQLite's own check, and Python's verifier over the chain of the records, which raises for a broken one."""
    from write_conformance.child import _proofs

    return _proofs(store, whole=True)


# --- the generator ------------------------------------------------------------------------------


class Generator:
    """Rounds of saves by both writers on a few pages, with one of them cut off in most rounds."""

    def __init__(self, rig: Rig, seed: int) -> None:
        self.rig, self.rng, self.seed = rig, random.Random(seed), seed
        self.heard: dict[str, tuple[tuple[str, dict[str, Any]], str, str]] = {}  # by key: the call, its mark, its end
        self.bound: set[str] = set()  # keys whose save was made at once; a queued one leaves its key free, core or not
        self.seen: Counter[str] = Counter()
        self.faults = iter(())
        self.number = 0

    def _mark(self) -> str:
        self.number += 1
        return f"tern{self.seed}x{self.number}q"

    def _call(self) -> tuple[tuple[str, dict[str, Any]], str]:
        rng, mark, page = self.rng, self._mark(), self.rng.choice(PAGES[:3])
        kind = rng.choices(("remark", "linked", "edit", "page"), (6, 3, 3, 1))[0]
        if kind == "remark":
            return remark(page, f"The {mark} was counted {rng.randrange(90)} times.", tags=rng.choice(([], ["harbor"]))), mark
        if kind == "linked":
            other = rng.choice([each for each in PAGES if each != page])
            return remark(page, f"Its {mark} follows the other page.", links=[
                {"relation": rng.choice(("supports", "supports", "contradicts", "relates_to")), "page": other}]), mark
        if kind == "edit":
            return ("edit_note", {
                "note": page, "why": "Invented correction.", "action": "replace_text", "old_text": "## Observations",
                "new_text": f"One {mark} more.\n\n## Observations", "unlinked_reason": ALONE}), mark
        return ("create_note", {
            "title": f"Wren {self.number} of {mark}", "type": "insight", "project": "harbor", "unlinked_reason": ALONE,
            "content": "A short page.\n\n## Observations\n- [finding] It stands alone #harbor"}), f"# Wren {self.number} of {mark}"

    def round(self) -> None:
        rng, rig = self.rng, self.rig
        fault = next(self.faults, None)
        if fault is None and rng.random() < 0.85:
            self.faults = iter(rng.sample(FAULTS, len(FAULTS)))
            fault = next(self.faults)
        if fault is not None:
            rig.ask("fault", fault, rng.choice((0.0, 0.002, 0.005, 0.01, 0.015, 0.02, 0.03, 0.05)))
            self.seen[f"fault: {fault}"] += 1
        sent = []
        if rng.random() < 0.2:  # another process keeps the vault for so long that the service queues the saves
            held = Path(rig.ask("boundary")).open("rb+")
            fcntl.flock(held, fcntl.LOCK_EX)
            threading.Timer(rng.choice((2.3, 3.0)), held.close).start()
            self.seen["busy"] += 1
        for _ in range(rng.randint(2, 5)):
            call, mark = self._call()
            key = f"key {mark}"
            sent.append((call, mark, key, rig.send("call", *call, key)))
            if rng.random() < 0.2:  # the client sends the same call twice at once
                sent.append((call, mark, key, rig.send("call", *call, key)))
            time.sleep(rng.choice((0, 0, 0.01, 0.05)))
        for key in rng.sample(sorted(self.heard), min(1, len(self.heard))):  # an old call comes once more
            call, mark, _end = self.heard[key]
            sent.append((call, mark, key, rig.send("call", *call, key)))
        others = []
        for key in rng.sample(sorted(self.bound), min(1, len(self.bound))) if rng.random() < 0.3 else ():
            other = self._mark()  # another remark under a key that was used
            others.append((other, rig.send("call", *remark(rng.choice(PAGES[:3]), f"No {other} was counted."), key)))
        answers = [(call, mark, key, told.result(120)) for call, mark, key, told in sent]
        rig.revive()
        ends: dict[str, str] = {}
        at_once = {key for _call, _mark, key, _reply in answers if key not in self.heard} - {
            key for _call, _mark, key, reply in answers if says(reply) != "saved" or "state" in reply["reply"]}
        for call, mark, key, reply in answers:
            first = says(reply)
            self.seen[f"answer: {first}"] += 1
            if first == "saved":  # what stands now stood when the caller heard it, unless something took it away
                assert rig.copies(mark) == 1, (fault, call, reply)
            end = settled(rig, call, key, reply)
            stood = ends.setdefault(key, end)  # a queued save that failed has another name for it than the first answer
            assert (stood in ("saved", STANDS)) == (end in ("saved", STANDS)) or UNKNOWN in (stood, end), (fault, call, stood, end)
        for call, mark, key, _reply in answers:
            self._stands(call, mark, key, ends[key], fault)
            self.heard[key] = call, mark, ends[key]
        self.bound |= at_once
        for other, told in others:
            said = says(told.result(120))
            assert said != "saved" and rig.copies(other) == 0, (fault, "a used key saved another remark", said, other, told.result())
            self.seen[f"used key: {said}"] += 1
        self.seen["rounds"] += 1

    def _stands(self, call: Any, mark: str, key: str, end: str, fault: str | None) -> None:
        copies = self.rig.copies(mark)
        assert copies <= 1, (fault, "saved more than once", copies, key, call)
        assert end == UNKNOWN or copies == (end in ("saved", STANDS)), (fault, "told otherwise", copies, end, key, call)
        self.seen["compared"] += 1
        self.seen[f"end: {end}"] += 1

    def whole(self) -> None:
        """All that must hold of the store after any number of rounds."""
        rig = self.rig
        report = audit_of(rig)
        assert proofs(rig.store)["integrity"] == ["ok"]
        for command, checks in report["commands"].items():
            for check, figures in checks.items():
                assert not figures["different"], (command, check, figures, report["examples"])
                self.seen[f"audit {check}: equal"] += figures["checked"]
        assert not (report["python"] or {"rows": {"different": 0}})["rows"]["different"], report["examples"]
        assert not report["kept"]["different"], report["kept"]
        ((revision, audited),) = rig.rows("SELECT revision, (SELECT max(revision) FROM store_audit) FROM store_mode")
        assert revision >= audited
        lost = rig.rows("SELECT p.path FROM store_pages p WHERE p.sha256 IS NOT (SELECT a.sha256 FROM store_audit a "
                        "WHERE a.path = p.path ORDER BY a.seq DESC LIMIT 1) AND p.revision > 1")  # the first has the vault's own
        assert lost == [], "a page whose last audit row is not about its bytes"
        ((made, kept),) = rig.rows(
            "SELECT (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = 'core.commits'), "
            "(SELECT count(*) FROM store_meta WHERE key LIKE 'core.result.%' AND json_extract(value, '$.by') IS NULL)")
        assert (made or 0) == kept, "the core's count of its commits is not that of its stored answers"
        for key, (call, mark, end) in self.heard.items():
            self._stands(call, mark, key, end, None)
        self.seen["by the core"] = kept
        self.seen.update({f"python: {reason}": count for reason, count in rig.ask("made") if reason != "core"})


def generate(folder: Path, layout: str, seed: int, seconds: float) -> None:
    """The long run: 25 rounds on the vault as it was built, the whole store proved, and the next seed.

    Name an optimised engine: the pages grow, and one built for tests then gives most saves back for its time.
    """
    root, ends, seen = build(folder, layout), time.monotonic() + seconds, Counter[str]()
    while time.monotonic() < ends:
        with rigged(root) as rig:
            generator = Generator(rig, seed)
            for _ in range(25):
                generator.round()
            generator.whole()
            assert generator.seen["by the core"], generator.seen
            seen.update({**generator.seen, **rig.counts, "vaults": 1})
        print(json.dumps(seen), flush=True)
        seed += 1
    print("END", flush=True)


# --- what each part of the transaction and of the settling promises ------------------------------


@pytest.fixture(scope="session")
def engine_binary(tmp_path_factory) -> str:
    """The engine that the environment names, or one that cargo builds."""
    if named := os.environ.get(ENGINE):
        return named
    target = os.environ.get("CARGO_TARGET_DIR") or str(tmp_path_factory.mktemp("cargo-target"))
    subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(ROOT / "native/read-engine/Cargo.toml")],
                   check=True, env={**os.environ, "CARGO_TARGET_DIR": target})
    os.environ[ENGINE] = f"{target}/debug/evermatter-read"
    return os.environ[ENGINE]


@pytest.fixture(scope="module")
def nested(tmp_path_factory, engine_binary) -> Path:
    return build(tmp_path_factory.mktemp("sa1") / "nested", "nested")


@pytest.fixture(scope="module")
def shared(tmp_path_factory, engine_binary) -> Iterator[Rig]:
    """One service for the tests that leave it whole, with every page that they name placed."""
    with rigged(build(tmp_path_factory.mktemp("sa1") / "root", "root")) as rig:
        for page in PAGES[:3]:
            warm(rig, page)
        yield rig


def warm(rig: Rig, page: str) -> None:
    """Save on ``page`` until the core makes the save: the first saves after a start may be Python's."""
    for number in range(20):
        before = by_the_core(rig)
        call = remark(page, f"The core was asked for the {number + 1}. time.")
        assert settled(rig, call, f"warm {next(_NUMBERS)}") == "saved"
        if by_the_core(rig) > before:
            return
        time.sleep(0.3)
    raise AssertionError(f"the core makes no save: {rig.ask('made')}")


def ready(rig: Rig) -> tuple[int, int]:
    """A number of the test's own, and how many saves the core has made, once it makes the one that comes next."""
    rig.revive()
    warm(rig, PAGES[0])
    return next(_NUMBERS), by_the_core(rig)


def by_the_core(rig: Rig) -> int:
    ((kept,),) = rig.rows("SELECT count(*) FROM store_meta WHERE key LIKE 'core.result.%' AND json_extract(value, '$.by') IS NULL")
    return kept


def changed(rig: Rig, sql: str) -> None:
    """Change the store as another process does."""
    with closing(sqlite3.connect(rig.store, isolation_level=None, timeout=10)) as other:
        other.execute(sql)


class Hurried(AssertionError):
    """The core gave the save back because its time was over, which on a busy machine says nothing about the save."""


def unhurried(test: Callable[..., None]) -> Callable[..., None]:
    """Do the test again, with a remark of its own, where the machine was too busy for it."""
    @wraps(test)
    def tried(*arguments: Any, **named: Any) -> None:
        for _ in range(7):
            with suppress(Hurried):
                return test(*arguments, **named)
        return test(*arguments, **named)

    return tried


def cut(rig: Rig, fault: str, call: tuple[str, dict[str, Any]], key: str, *actions: list[Any],
        late: bool = False) -> tuple[Any, list[Any]]:
    """The answer to a save in which ``actions`` are done, and what the worker noted of them and of the core's reply.

    The core may give back for its time only a save that the test makes ``late``.
    """
    rig.ask("noted")
    assert rig.ask("fault", fault, 0.0, list(actions))
    reply = rig.ask("call", *call, key)
    noted = rig.ask("noted")
    told = next((each for each in reversed(noted) if isinstance(each, list) and each[0] != "traces"), None)
    if not late and (told is None or told[1] in ("deadline", "boundary_busy", "turn_busy", "looked_before", "engine_timeout")):
        raise Hurried(noted, says(reply), rig.ask("made"))
    return reply, noted


@pytest.mark.parametrize(("mark", "back", "reason"), [
    ("INSERT INTO store_meta VALUES ('replica_divergence', '{\"reason\": \"invented\"}')",
     "DELETE FROM store_meta WHERE key = 'replica_divergence'", "store_diverged"),
    ("UPDATE store_mode SET mode = 'file'", "UPDATE store_mode SET mode = 'store'", "file_mode"),
    ("UPDATE store_meta SET value = value || 'x' WHERE key = 'instance_id'",
     "UPDATE store_meta SET value = rtrim(value, 'x') WHERE key = 'instance_id'", "identity_mismatch"),
    ("UPDATE store_meta SET value = value || 'x' WHERE key = 'store_id'",
     "UPDATE store_meta SET value = rtrim(value, 'x') WHERE key = 'store_id'", "identity_mismatch"),
    ("UPDATE store_meta SET value = value + 1 WHERE key = 'schema_version'",
     "UPDATE store_meta SET value = value - 1 WHERE key = 'schema_version'", "store_schema"),
], ids=["diverged", "left the store", "another copy", "another store", "newer schema"])
@unhurried
def test_a_store_that_became_another_one_before_the_commit_gets_no_save_of_the_core(shared, mark, back, reason):
    """Catches a core that looks at the store only while it plans. None of these marks moves the store's revision, so
    the save would be committed to a store that waits for its owner's decision, or that another release or machine has
    taken over by then, and the person would find the remark missing from the store that counts."""
    number, before = ready(shared)
    call, key = remark(PAGES[0], f"The plover{number}q was counted."), f"mark {number}"
    try:
        reply, noted = cut(shared, "between", call, key, ["sql", mark])
        # The service may see the mark first and take the core's lease away. `a_store_that_became_another_one_admits_no_save`
        # holds the core's own look, where nothing else can come first.
        assert noted in (["between", 1, ["refused", reason]], ["between", 1, ["refused", "no_lease"]])
        assert (by_the_core(shared), shared.copies(f"plover{number}q")) == (before, 0)
    finally:
        changed(shared, back)
        # The service's own work may have seen the mark, and then keeps the store closed until it starts again.
        shared.worker.kill()
        shared.worker.wait()
        shared.revive()
    assert settled(shared, call, key) == "saved"
    assert shared.copies(f"plover{number}q") == 1


@pytest.mark.parametrize("gate", [{"open": False}, {"fencing_token": 10**6}], ids=["closed", "another writer's"])
@unhurried
def test_a_gate_that_closes_while_the_core_saves_stops_the_commit(shared, gate):
    """Catches a core that looks at the gate only when it begins. The gate closes before an export or a replacement of
    the store, so the remark would land in a file that is being taken away, and the person was told that it is saved."""
    (number, before), folder = ready(shared), shared.root / "runtime"
    (state,) = folder.glob("*/read-gate.json")
    stood = state.read_text()
    call, key = remark(PAGES[0], f"The dunlin{number}q was counted."), f"gate {number}"
    try:
        _reply, noted = cut(shared, "inside", call, key, ["gate", gate])
        assert noted[1][0] == "refused", noted
        assert by_the_core(shared) == before
    finally:
        state.write_text(stood)
    assert settled(shared, call, key) == "saved"
    assert shared.copies(f"dunlin{number}q") == 1


@unhurried
def test_a_policy_that_changes_while_the_core_saves_stops_the_commit(shared):
    """Catches a core that asks which policy stands and does not look at the answer. The owner narrows what a page may
    show, and a remark that was judged under the old rules would be saved after them."""
    number, before = ready(shared)
    call, key = remark(PAGES[0], f"The ruff{number}q was counted."), f"policy {number}"
    _reply, noted = cut(shared, "inside", call, key, ["policy"])
    assert noted == ["the core goes on", ["refused", "conflict"]]
    assert by_the_core(shared) == before
    time.sleep(1.6)
    assert settled(shared, call, key) == "saved"
    assert shared.copies(f"ruff{number}q") == 1


def test_a_core_that_stood_still_with_the_vault_in_its_hands_commits_nothing(shared):
    """Catches a core that commits on an answer that is no longer new. While the machine slept, or the process was
    stopped, the lease may have gone to another machine, and its save and this one would both stand as the last."""
    number, before = ready(shared)
    call, key = remark(PAGES[0], f"The redshank{number}q was counted."), f"asleep {number}"
    _reply, noted = cut(shared, "inside", call, key, ["asleep", 1.0], late=True)  # longer than `txn::HOLD`
    assert noted == ["the core goes on", ["refused", "deadline"]]
    assert by_the_core(shared) == before
    assert settled(shared, call, key) == "saved"
    assert shared.copies(f"redshank{number}q") == 1


def test_an_exclusive_window_waits_for_the_save_that_the_core_has_begun(shared):
    """Catches a core that says it closed while it still commits. An export or a replacement of the store would then
    begin, and the remark of that moment would be in neither the copy nor the new store."""
    number, before = ready(shared)
    call = remark(PAGES[0], f"The godwit{number}q was counted.")
    reply, noted = cut(shared, "inside", call, f"window {number}", ["window"], late=True)
    ends = time.monotonic() + 10
    while not any("the window" in each for each in noted) and time.monotonic() < ends:
        time.sleep(0.05)
        noted += shared.ask("noted")
    assert "the window opens" in noted, noted
    assert settled(shared, call, f"window {number}", reply) == "saved"
    assert (shared.copies(f"godwit{number}q"), by_the_core(shared) - before) == (1, ["saved", None] in noted)
    warm(shared, PAGES[0])


@pytest.mark.parametrize("hours", [-2, 2])
def test_a_save_whose_token_is_not_of_this_hour_is_pythons(shared, hours):
    """Catches a core that takes a token of any age. Its outcome would be dropped before the claim that holds it ends,
    and a retry of the same call would then save the remark a second time."""
    number, before = ready(shared)
    call, key = remark(PAGES[0], f"The curlew{number}q was counted."), f"clock {number}"
    assert shared.ask("clock", hours * 3600)
    try:
        assert settled(shared, call, key) == "saved"
        assert ["token_old", 1] in [[reason, min(count, 1)] for reason, count in shared.ask("made")]
    finally:
        assert shared.ask("clock", 0)
    assert settled(shared, call, key) == "saved"
    assert (shared.copies(f"curlew{number}q"), by_the_core(shared)) == (1, before)


@unhurried
def test_the_journal_holds_the_text_that_the_commit_replaced_and_not_the_one_that_was_planned_from(shared):
    """Catches a journal that stays at the first plan where another hand wrote before the commit. The page is all that
    the owner has to go back to, and the other hand's line would not be in it."""
    number, before = ready(shared)
    call, page = remark(PAGES[0], f"The avocet{number}q was counted."), "Insights/Harbor tide log.md"
    from evermatter.save_settle import RESULT

    _reply, noted = cut(shared, "between", call, f"journal {number}", ["edit", PAGES[0], f"Another hand {number}."])
    assert (noted[0], noted[-1]) == ("between", ["saved", None]), noted
    assert by_the_core(shared) == before + 1
    # Python's own row for a save of the clock test is two hours ahead of every other, and no journal stands beside it.
    ((newest,),) = shared.rows(
        "SELECT max(key) FROM store_meta WHERE key LIKE 'core.result.%' AND json_extract(value, '$.by') IS NULL")
    lines = [json.loads(line) for line in (shared.store.with_name("save-core") / f"{newest.removeprefix(RESULT)}.jsonl")
             .read_text(encoding="utf-8").splitlines()]
    last = max(at for at, line in enumerate(lines) if "command" in line)
    kept = {line["path"]: line for line in lines[last + 1:]}
    assert len(kept) == len(lines) - last - 1, "a page stands there as it was planned from, and once more as it was"
    assert f"Another hand {number}." in kept[page]["body"]
    assert f"avocet{number}q" not in kept[page]["body"]
    ((revision,),) = shared.rows("SELECT revision FROM store_pages WHERE path = ?", page)
    assert kept[page]["revision"] < revision
    assert (shared.copies(f"avocet{number}q"), shared.copies(f"Another hand {number}.")) == (1, 1)


@unhurried
def test_a_commit_of_the_core_is_seen_by_what_was_prepared_before_it(shared):
    """Catches a core that leaves the commit generation as it was, or the record of a boundary's holder that died. What
    a part of the service prepared before the commit would pass as current, and a save that has to wait would be laid at
    the door of a process that is long gone."""
    number, before = ready(shared)
    holder, generation = shared.ask("traces")
    call = remark(PAGES[0], f"The knot{number}q was counted.")
    # Set while the engine waits for the boundary, and read as soon as it answers: later the worker's own work moves both.
    reply, noted = cut(shared, "between", call, f"generation {number}", ["traces", holder, generation])
    assert settled(shared, call, f"generation {number}", reply) == "saved"
    assert by_the_core(shared) == before + 1
    assert noted == ["between", ["saved", None], ["traces", False, 8]]
    ((commits,), (revisions,)) = shared.rows(
        "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key IN ('core.commits', 'core.revisions') ORDER BY key")
    assert commits == revisions, "a remark that moved the store's revision is not counted as such"


@unhurried
def test_the_audit_tells_the_time_of_the_save_and_not_that_of_a_clock_that_once_ran_ahead(shared):
    """Catches a core that takes the audit's time from the row before it. A device's clock ran a week ahead for one save
    and was put right, and every remark of the week after it would stand there with a day that has not come yet. The
    service's daily audit must also find nothing wrong in rows whose times go back."""
    number, before = ready(shared)
    changed(shared, "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at, from_path) "
            "SELECT revision, path, operation, origin, sha256, reason, strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '+7 days'), "
            "from_path FROM store_audit ORDER BY seq DESC LIMIT 1")
    ((last,),) = shared.rows("SELECT max(seq) FROM store_audit")
    call = remark(PAGES[0], f"The turnstone{number}q was counted.")
    reply, noted = cut(shared, "inside", call, f"ahead {number}")
    assert (settled(shared, call, f"ahead {number}", reply), noted) == ("saved", ["the core goes on", ["saved", None]])
    assert by_the_core(shared) == before + 1
    rows = shared.rows("SELECT path, at FROM store_audit WHERE seq > ? AND unixepoch(at) > unixepoch('now', '+1 hour')", last)
    assert rows == [], "saved now, and the audit says next week"
    report = audit_of(shared)
    figures = [checks for command in report["commands"].values() for checks in command.values()]
    assert sum(each["checked"] for each in figures) and not any(each["different"] for each in figures), report
    assert not report["kept"]["different"], report["kept"]


@pytest.mark.parametrize("folder", ["cannot be written", "is a file", "is gone"])
def test_a_save_without_a_journal_is_saved_once_and_not_by_the_core(shared, folder):
    """Catches a core that commits although it could not keep the text that it replaces. After a wrong save nobody could
    then say what the page held before it."""
    (number, before), journal = ready(shared), shared.store.with_name("save-core")
    call, aside = remark(PAGES[0], f"The sanderling{number}q was counted."), journal.with_name(f"aside-{number}")
    refused = dict(shared.ask("made")).get("journal", 0)
    journal.rename(aside)
    if folder == "cannot be written":
        journal.symlink_to("/proc/sys/kernel")  # a folder in which root makes no file either, whatever its mode says
    elif folder == "is a file":
        journal.write_text("")
    try:
        assert settled(shared, call, f"journal {number}") == "saved"
        # The worker makes a folder that is gone when it next renews the core's lease. Until then the save is Python's.
        assert folder == "is gone" or by_the_core(shared) == before
        if folder == "cannot be written":
            assert dict(shared.ask("made")).get("journal", 0) > refused, "the save was Python's for another reason"
    finally:
        if journal.is_symlink() or journal.is_file():
            journal.unlink()
        elif journal.exists():  # made anew, and a save of the core has kept in it the text that it replaced
            for kept in journal.iterdir():
                kept.rename(aside / kept.name)
            journal.rmdir()
        aside.rename(journal)
    assert shared.copies(f"sanderling{number}q") == 1
    warm(shared, PAGES[0])
    # The audit of a later test asks for the text of each save of this store.
    saves = {token for (token,) in shared.rows(
        "SELECT substr(key, 13) FROM store_meta WHERE key LIKE 'core.result.%' AND json_extract(value, '$.by') IS NULL")}
    assert saves <= {kept.stem for kept in journal.iterdir()}


@unhurried
def test_a_commit_that_the_disk_has_no_room_for_is_settled_before_python_saves(shared):
    """Catches a COMMIT that failed and is told as a plain refusal, and one that leaves half of itself. The disk may
    hold the save although the core could not say so, and a second one beside it would be the person's remark twice."""
    number, before = ready(shared)
    call, key = remark(PAGES[0], f"The whimbrel{number}q was counted."), f"full {number}"
    # By what is new: a token's own time says nothing here, because another test moves the clock that makes the tokens.
    outcomes = "SELECT key, value FROM store_meta WHERE key LIKE 'core.outcome.%'"
    stood = dict(shared.rows(outcomes))
    try:
        _reply, noted = cut(shared, "inside", call, key, ["no room"])
        assert noted == ["the core goes on", ["unsettled", "commit_unknown"]]
        assert settled(shared, call, key) == "saved"
        assert (shared.copies(f"whimbrel{number}q"), by_the_core(shared)) == (1, before)
        assert proofs(shared.store)["integrity"] == ["ok"]
        ((name, outcome),) = [row for row in shared.rows(outcomes) if row[0] not in stood]
        assert outcome == "saved", "Python's save did not take over the token"
        # Only the disk knows whether this COMMIT landed, so the old text stays until the outcome is as old as it may get.
        kept = (shared.store.with_name("save-core") / f"{name.removeprefix('core.outcome.')}.jsonl").read_text("utf-8")
        assert "Insights/Harbor tide log.md" in [json.loads(line).get("path") for line in kept.splitlines()]
    finally:
        shared.engine.kill()  # the next one has its room again
        shared.engine.wait()
        time.sleep(0.5)
    warm(shared, PAGES[0])
    # The daily audit reads that journal too. A sound save must not cost it its `equal` for as long as the text stays.
    report = audit_of(shared)
    assert report["saves_by_python"] >= 1 and "result_missing" not in report["saves_unread"], report["saves_unread"]


def test_two_writers_with_kills_stops_and_resends_save_each_remark_once(nested):
    """Catches a remark that is lost, made twice, or told otherwise than it stands, whichever process ends in the
    middle of it, and a row that the core leaves otherwise than Python derives it."""
    with rigged(nested) as rig:
        for page in PAGES[:3]:
            warm(rig, page)
        generator, ends = Generator(rig, 20260310), time.monotonic() + 15
        while time.monotonic() < ends:
            generator.round()
        generator.whole()
    assert generator.seen["compared"] >= 8 and generator.seen["by the core"] >= 1, generator.seen
    assert generator.seen["audit rows: equal"] >= 1, generator.seen


if __name__ == "__main__":
    if sys.argv[1] == "generate":
        generate(Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), float(sys.argv[5]))
    else:
        _worker(Path(sys.argv[2]), sys.argv[3] if sys.argv[1] == "build" else None)
