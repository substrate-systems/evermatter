"""Long histories of rows, written by Python and by the core in turns and at once, with kills, against Python alone.

One process serves the vault with every command's save sent to a real engine (role ``host``), and a second Python process
commits beside it (role ``beside``). When the history is over, the same calls are made again by Python alone, in the order
in which they were committed, on a copy of the vault as it was before (role ``host`` with its pins). Python then draws the
ids and reads the clock that the first store shows, so every table has to be equal, the hashes too.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_SR1c.py``. It takes the engine
that ``EVERMATTER_READ_ENGINE_BINARY`` names, or builds one. ``SR1C_SEED``, ``SR1C_LAYOUT`` and ``SR1C_ROUNDS`` draw another
history.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import fcntl
import json
import os
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve()
SOURCE = HERE.parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(SOURCE / part) for part in ("src", "tests", "benchmarks", "native")]

WHY = "Invented round "
SHELF = """---
type: collection
exomem_id: 00000000-0000-4000-8000-0000000000e0
title: Tool shelf
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage: {strategy: sqlite, source: Items, format_version: 1}
item_schema:
  natural_key: [tool]
  fields:
    tool: {type: string, required: true}
    place: {type: string}
    count: {type: integer}
    weight: {type: number}
    lent: {type: boolean}
---
"""
CREATED = "Rope lockers"
COMMANDS = ("add_record", "edit_record", "change_records", "add_plan_item", "edit_plan_item")


# --- the processes ----------------------------------------------------------------------------


def _lease(url: str) -> dict[str, str]:
    credential = "lea" + "se"
    return {
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host", "EVERMATTER_WRITER_LEASE_VAULT_ID": "two-writers",
        "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service", "EVERMATTER_WRITER_LEASE_TOKEN": credential,
        "EVERMATTER_WRITER_LEASE_PREFERRED": "1", "EVERMATTER_WRITER_LEASE_TTL": "10", "EVERMATTER_WRITER_LEASE_URL": url,
        "EVERMATTER_BUSY_INTAKE_AFTER_SECONDS": "600",
    }


def _answer(value: Any) -> None:
    os.write(REPLIES, json.dumps(value, default=str, ensure_ascii=False).encode() + b"\n")


class _Pins:
    """The clock and the ids that Python takes for the next call, as the first store shows them."""

    def __init__(self) -> None:
        self.at: dt.datetime | None = None
        self.transitions: list[tuple[str, dt.datetime]] = []  # a call can make several, each with a time of its own
        self.collection: str | None = None
        self.key: str | None = None

    def install(self) -> None:
        import uuid

        from evermatter import memory_refs, records
        from evermatter.collection_store import record_inputs, writer
        from evermatter.vault_store import write

        pins = self
        drawn, new_id, stamp = records._transition_id, memory_refs.new_id, write.timestamp

        class Shown(type(dt.datetime)):
            def __instancecheck__(cls, value: object) -> bool:
                return isinstance(value, dt.datetime)

        class Stopped(dt.datetime, metaclass=Shown):
            @classmethod
            def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
                return dt.datetime.now(tz) if pins.at is None else pins.at.astimezone(tz)

        for module in (record_inputs, writer):
            module.dt = SimpleNamespace(**{**vars(dt), "datetime": Stopped})
        write.timestamp = lambda: stamp() if pins.at is None else pins.at.strftime("%Y-%m-%dT%H:%M:%SZ")
        records._transition_id = lambda: pins.next() or drawn()
        memory_refs.new_id = lambda: pins.collection or new_id()
        record_inputs.uuid = SimpleNamespace(**{**vars(uuid), "uuid4": lambda: pins.key or uuid.uuid4()})

    def next(self) -> str | None:
        if not self.transitions:
            return None
        transition, self.at = self.transitions.pop(0)
        return transition

    def set(self, pinned: dict[str, Any] | None) -> None:
        pinned = pinned or {}
        self.at = dt.datetime.fromisoformat(pinned["at"]) if "at" in pinned else None
        self.transitions = [(transition, dt.datetime.fromisoformat(at)) for transition, at in pinned.get("transitions", ())]
        self.collection, self.key = pinned.get("collection"), pinned.get("key")


class _Faults:
    """What the next save that goes to the core meets, once."""

    def __init__(self, vault: Path) -> None:
        self.vault, self.next, self.done = vault, "", Counter[str]()

    def install(self) -> None:
        from evermatter import save_door, save_protocol, save_route, save_settle

        sent, settle, follow, request = (
            save_protocol.SaveClient.save, save_settle.settle, save_door.follow_saved, save_route._request)
        faults = self

        def dies(point: str) -> None:
            if faults.next == point:
                os.kill(os.getpid(), signal.SIGKILL)

        def engine_dies(client: Any) -> None:
            with contextlib.suppress(OSError, TypeError):
                os.kill(client._engine[0], signal.SIGKILL)

        def asking(client: Any, *arguments: Any, **options: Any) -> Any:
            dies("worker before it sends")
            point = faults.next
            if point.startswith("core"):
                faults.next = ""
                faults.done[point] += 1
            confirm = options["confirm"]

            def confirming(fencing_token: int) -> Any:
                dies("worker after it sent")
                if point == "core before its commit":
                    engine_dies(client)
                if point == "core silent":
                    os.kill(client._engine[0], signal.SIGSTOP)
                return confirm(fencing_token)

            if point == "core at once":
                threading.Timer(0.001 * (os.getpid() % 7), engine_dies, (client,)).start()
            reply = sent(client, *arguments, **{**options, "confirm": confirming})
            if reply.status == save_protocol.SAVED:
                dies("worker after the commit")
                if point == "core after its commit":
                    engine_dies(client)
                    return save_protocol.SaveReply(save_protocol.UNSETTLED, "engine_exit")
            return reply

        def settling(*arguments: Any) -> Any:
            faults.done["settled"] += 1
            found = settle(*arguments)
            faults.done["settled saved" if found.saved else "settled cancelled"] += 1
            dies("worker while it settles")
            return found

        def following(*arguments: Any) -> Any:
            found = follow(*arguments)
            dies("worker before it keeps the answer")
            return found

        def requesting(*arguments: Any, **options: Any) -> Any:
            found = request(*arguments, **options)
            dies("worker after its claim")
            return found

        save_protocol.SaveClient.save, save_settle.settle = asking, settling
        save_door.follow_saved, save_route._request = following, requesting


def _made() -> dict[str, int]:
    from evermatter import metrics, save_route

    return {f"{said['command']} {said.get('reason', 'core')}": entry["value"] for entry in metrics.snapshot()["counters"]
            if entry["name"] == save_route.SAVES_METRIC and (said := entry["labels"])}


async def host(root: Path, build: str) -> None:
    """Serve the vault. ``SR1C_SOCKET`` names the engine that gets the saves; without it Python makes each one."""
    from read_conformance import environment, serve

    environment.isolate(root)
    os.environ.update(_lease(os.environ["SR1C_URL"]))
    from evermatter import runtime_state, save_route
    from evermatter.collection_store import capability, connection

    capability.RELEASED = capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1}
    vault, socket = root / "vault", os.environ.get("SR1C_SOCKET")
    pins, faults = _Pins(), _Faults(vault)
    pins.install()
    if socket:
        private = root / "runtime"
        private.mkdir(mode=0o700, exist_ok=True)
        runtime_state.gate_directory = lambda: private  # a manager's worker has one, and no manager runs here
    async with serve.Door(vault, initialise=bool(build), layout=build or None) as door:
        warm = await door.warm()
        if socket:
            connection.wal_reset_fixed = lambda *_version: True  # `served.Served.install` says of it that no damage can occur
            save_route._OPEN = tuple(save_route.commands())
            save_route.BUDGET_MS = int(os.environ.get("SR1C_BUDGET", save_route.BUDGET_MS))
            routes: dict[Path, Any] = {}

            def route(found: Path) -> Any:
                return routes.get(found) or routes.setdefault(found, save_route.Route(found, Path(socket)))

            save_route._route = route
            faults.install()
            for command in COMMANDS:
                os.environ[f"{save_route.SETTING_PREFIX}{command.upper()}"] = "on"
        _answer({"ready": warm})

        async def called(step: dict[str, Any]) -> None:
            from evermatter import command_surface

            meta = {command_surface.MCP_IDEMPOTENCY_META_KEY: step["key"]} if step.get("key") else None
            began = time.monotonic()
            reply = (await door.call(step["tool"], step["args"], meta=meta)).envelope()
            _answer({"n": step["n"], "took": time.monotonic() - began, **reply})

        running: set[asyncio.Task] = set()
        while line := await asyncio.to_thread(sys.stdin.readline):
            step = json.loads(line)
            if step["do"] == "call":
                pins.set(step.get("pins"))
                task = asyncio.create_task(called(step))
                running.add(task)
                task.add_done_callback(running.discard)
            elif step["do"] == "rest":
                await door.rest()
                from evermatter.vault_store import read

                await asyncio.to_thread(read.readiness, vault)
                _answer({"n": step["n"]})
            elif step["do"] == "fault":
                faults.next = step["point"]
                _answer({"n": step["n"]})
            elif step["do"] == "core":
                for command in COMMANDS:
                    os.environ[f"{save_route.SETTING_PREFIX}{command.upper()}"] = "on" if step["on"] else "off"
                _answer({"n": step["n"]})
            elif step["do"] == "boundary":
                from evermatter import writer_lease

                _answer({"n": step["n"], "lock": str(writer_lease.active_manager()._mutation_coordinator_for(vault).lock_path)})
            elif step["do"] == "made":
                _answer({"n": step["n"], "made": _made() if socket else {}, "faults": faults.done})
    from evermatter import writer_lease

    manager = writer_lease._MANAGERS.pop(writer_lease.LeaseConfig.from_env(), None)
    if manager is not None:
        manager.close()


def beside(root: Path) -> None:
    """A second Python process that commits rows, as the role ``derive`` of `second_writer_process.py` does."""
    import second_writer_process as second

    second.REPLIES = REPLIES
    second.environment.isolate(root)
    os.environ.update(_lease(os.environ["SR1C_URL"]))
    os.environ["EVERMATTER_VAULT_PATH"] = str(root / "vault")
    told = second.answer

    def steps() -> Any:
        for line in sys.stdin:
            step = json.loads(line)
            second.answer = lambda value, n=step["n"]: told({"n": n, "error": False, "reply": value})
            yield ["call", step["tool"], step["args"], *([step["key"]] if step.get("key") else [])]

    class Each:
        """The next steps after one that Python refused with an error."""

        def __init__(self) -> None:
            self.rest = steps()

        def __iter__(self) -> Any:
            return self

        def __next__(self) -> Any:
            return next(self.rest)

    each = Each()
    told({"ready": True})
    while True:
        try:
            second.commit(root, derives=True, steps=each)
            return
        except Exception as error:  # noqa: BLE001 - the driver judges how the call ended
            second.answer({"error": {"code": getattr(error, "code", None) or type(error).__name__, "message": str(error)}})


class Process:
    """One role of this file. Several calls may run in it at once; each answer names its call."""

    def __init__(self, role: str, root: Path, url: str, *said: str, socket: Path | None = None) -> None:
        self.log = root.parent / f"{root.name}-{role}.log"
        env = {**os.environ, "SR1C_URL": url, "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("SR1C_SOCKET", None)
        if socket:
            env["SR1C_SOCKET"] = str(socket)
        with self.log.open("a") as errors:
            self.child = subprocess.Popen(
                [sys.executable, str(HERE), role, str(root), *said], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=errors, text=True, env=env)
        self._answers: dict[int, Any] = {}
        self._came, self._ended, self._n = threading.Condition(), False, 0
        self.counted = Counter[tuple[str, str]]()
        first = self.child.stdout.readline()
        assert first, self.log.read_text()[-4000:]
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        for line in self.child.stdout:
            said = json.loads(line)
            with self._came:
                if isinstance(said.get("reply"), dict) and "error" in said["reply"]:
                    said["error"] = True
                self._answers[said.pop("n")] = said
                self._came.notify_all()
        with self._came:
            self._ended = True
            self._came.notify_all()

    def send(self, do: str = "call", **said: Any) -> int:
        self._n += 1
        with contextlib.suppress(BrokenPipeError, ValueError):
            self.child.stdin.write(json.dumps({"n": self._n, "do": do, **said}) + "\n")
            self.child.stdin.flush()
        return self._n

    def answer(self, n: int, seconds: float = 120) -> dict[str, Any] | None:
        """The answer to call ``n``, or None when the process died before it."""
        with self._came:
            assert self._came.wait_for(lambda: n in self._answers or self._ended, seconds), (
                f"no answer to {n}", self.log.read_text()[-3000:])
            return self._answers.pop(n, None)

    def ask(self, do: str = "call", **said: Any) -> dict[str, Any] | None:
        return self.answer(self.send(do, **said))

    def make(self, tool: str, args: dict[str, Any], key: str | None = None) -> None:
        """A call that has to be saved, sent again while the process still starts."""
        for _ in range(60):
            reply = self.ask(tool=tool, args=args, key=key)
            if "MUTATION_WARMING" not in json.dumps(reply):
                break
            time.sleep(0.5)
        assert reply and not reply["error"], reply

    def end(self, *, kill: bool = False) -> None:
        if kill:
            self.child.kill()
        with contextlib.suppress(BrokenPipeError):
            self.child.stdin.close()
        try:
            self.child.wait(5)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()


class Engine:
    """The engine, started again whenever it dies, as its manager does."""

    def __init__(self, binary: Path, root: Path) -> None:
        from evermatter import read_engine_client

        # The engine says from its folder which release it is of.
        self.binary = read_engine_client.engine_binary(root / "release" / "bin" / "python")
        self.binary.parent.mkdir(parents=True)
        self.binary.symlink_to(binary)
        self.socket, self.starts, self._over = root / "s", 0, False
        self._log = (root / "engine.log").open("ab")
        self._start()
        self._keeper = threading.Thread(target=self._keep, daemon=True)
        self._keeper.start()

    def _start(self) -> None:
        self.starts += 1
        self.process = subprocess.Popen(
            [str(self.binary), "--socket", str(self.socket), "--memory-grant-bytes", "1", "--watch-stdin"],
            stdin=subprocess.PIPE, stdout=self._log, stderr=self._log)
        ends = time.monotonic() + 20
        while not self.socket.exists() and time.monotonic() < ends:
            time.sleep(0.01)

    def _keep(self) -> None:
        while not self._over:
            if self.process.poll() is not None:
                self._start()
            elif Path(f"/proc/{self.process.pid}/stat").read_text().rpartition(")")[2].split()[0] == "T":
                time.sleep(3)  # its manager replaces one that does not answer
                self.process.kill()
            time.sleep(0.02)

    def end(self) -> None:
        self._over = True
        self._keeper.join(10)
        self.process.kill()
        self.process.wait()
        self._log.close()


# --- a vault, and what its store says ------------------------------------------------------------


def store_of(root: Path) -> Path:
    (found,) = (root / "state").rglob("collections.sqlite")
    return found


def rows_of(store: Path, query: str, *given: Any) -> list[Any]:
    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True, timeout=20)) as conn:
        return conn.execute(query, given).fetchall()


def proven(store: Path) -> int:
    """Python's own verifier over every collection from its first transaction, and SQLite's check. The number of
    transactions that it read."""
    from evermatter.collection_store import chain, history, native_operands

    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True, timeout=20)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        native_operands.register_native_operands(conn, databases={native_operands.FileRole.STORE: "main"})
        chain.verify_store_chain(conn)
        for (collection_id,) in conn.execute("SELECT collection_id FROM collections").fetchall():
            history.verify(conn, collection_id)
        found = [message for (message,) in conn.execute("PRAGMA integrity_check")]
        assert found == ["ok"], found
        return conn.execute("SELECT count(*) FROM txns").fetchone()[0]


# --- a history, and the same history by Python alone ------------------------------------------------------------

BOOKS = SHELF.replace("0000000000e0", "0000000000e1").replace("Tool shelf", "Book box").replace(
    "natural_key: [tool]", "natural_key: [tool, place]")  # a row without a place gets a random key
PLAN = """---
type: collection
exomem_id: 00000000-0000-4000-8000-0000000000e2
title: Garden plan
semantic_profile: planning
collection_version: 1
schema_version: 1
lifecycle: active
storage: {strategy: sqlite, source: Items, format_version: 1}
item_schema:
  natural_key: [title]
  fields:
    title: {type: string, required: true}
    kind: {type: string}
    status: {type: string}
    lifecycle: {type: string}
    priority: {type: string}
    commitment: {type: string}
    horizon: {type: string}
    health: {type: string}
    area: {type: string}
    parent: {type: string}
    window_start: {type: date}
    window_end: {type: date}
---
"""
FAULTS = {"core": ["core before its commit", "core after its commit", "core at once", "core silent"],
          "worker": ["worker before it sends", "worker after it sent", "worker after the commit", "worker before it keeps the answer",
                     "worker after its claim"]}
TOOLS = ["Rip saw", "Awl", "Mallet", "Bevel gauge", "Spokeshave", "Drawknife", "Card scraper", "Block plane"]
PLACES = ["Loft bench", "Yard shed", "Annex", "Dry cellar", "Boat house"]
TITLES = ["Rope lockers", "Bell list", "Seed tins", "Lamp crates"]


@dataclasses.dataclass
class Call:
    why: str
    tool: str
    args: dict[str, Any]
    key: str
    what: str
    by: str = ""
    reply: dict[str, Any] | None = None
    pins: dict[str, Any] | None = None
    held: str | None = None
    resumes: str | None = None

    def said(self) -> dict[str, Any]:
        return {"tool": self.tool, "args": self.args, "key": self.key}

    @property
    def saved(self) -> bool:
        return self.reply is not None and not self.reply["error"]

    @property
    def code(self) -> str:
        if self.reply.get("died"):
            return "no answer"
        said = json.dumps(self.reply, default=str)
        found = re.search(r'"code": "([^"]+)"', said) or re.search(r"\b[A-Z][A-Z]+(?:_[A-Z]+)+\b", said)
        return found.group(found.lastindex or 0) if found else said[:200]


class Arena:
    """One vault at one path. The store takes the name of its folder from that path, so both histories are lived in it."""

    def __init__(self, base: Path, layout: str, binary: Path) -> None:
        self.base, self.layout, self.binary, self.root = base, layout, binary, base / "work"
        self.template = base / "template"
        self.records = "Records" if layout == "root" else "Knowledge Base/Records"
        base.mkdir(parents=True, exist_ok=True)
        self.made, self.faults, self.asides = Counter[str](), Counter[str](), 0
        self.engine, self.is_used = None, False

    def build(self) -> None:
        self.root.mkdir()
        with self.lease():
            host_ = self.start("host", self.layout, core=False)
            host_.ask("rest")
            for title, text in (("Tool shelf", SHELF), ("Book box", BOOKS), ("Garden plan", PLAN)):
                plan = title == "Garden plan"
                folder = self.records.replace("Records", "Planning") if plan else self.records
                host_.make("manage_memory", {
                    "operation": "plans.create" if plan else "records.create", "arguments": {
                        "manifest_path": f"{folder}/{title}/_collection.md", "manifest_text": text, "why": "Start it."}})
            for title in ("Tool shelf", "Book box"):
                for tool in TOOLS[:3]:
                    host_.make("add_record", {"collection": title, "item": {"tool": tool, "count": 1}, "why": "First rows."})
            host_.make("add_plan_item", {"collection": "Garden plan", "item": {"title": "Prune the hedge"}, "why": "First plan."})
            host_.ask("rest")
            host_.end()
        shutil.copytree(self.root, self.template, symlinks=True)

    @contextlib.contextmanager
    def lease(self) -> Any:
        from test_managed_collections_migration import loopback_coordinator

        with loopback_coordinator(self.root) as self.url:
            yield

    def start(self, role: str, *said: str, core: bool = True) -> Process:
        return Process(role, self.root, self.url, *(said or (("",) if role == "host" else ())),
                       socket=self.engine.socket if core and role == "host" else None)

    def aside(self) -> Path:
        """Put the vault as it is now beside the template, and the template in its place."""
        self.asides += 1
        there = self.base / f"kept-{self.asides}"
        self.root.rename(there)
        shutil.copytree(self.template, self.root, symlinks=True)
        return there

    # -- the first history

    def rows(self, query: str, *given: Any) -> list[Any]:
        return rows_of(self.store, query, *given)

    def count(self, process: Process) -> None:
        """Add what ``process`` did since it was counted last."""
        said = process.ask("made")
        if said:
            now = Counter({**{("made", name): n for name, n in said["made"].items()},
                           **{("faults", name): n for name, n in said["faults"].items()}})
            for (kind, name), n in (now - process.counted).items():
                getattr(self, kind)[name] += n
            process.counted = now


class Story:
    """What a seed draws: the calls of a history, a few at once, to two processes."""

    switches = True  #: whether the core's switches go off and on again

    def __init__(self, arena: Arena, seed: int, rounds: int, *, core: bool = True, faults: bool = True) -> None:
        self.arena, self.draw, self.rounds, self.core, self.faulty = arena, random.Random(seed), rounds, core, faults  # noqa: S311
        self.seed, self.n, self.order, self.calls = seed, 0, [], []
        self.epoch = 0
        self.kills, self.codes, self.odd = Counter[str](), Counter[str](), []
        self.titles, self.held = list(TITLES), []

    # -- drawing

    def some(self, plan: bool = False) -> dict[str, Any]:
        draw = self.draw
        if plan:
            fields = {"priority": draw.choice(["high", "low"]), "health": draw.choice(["on-track", "at-risk"]),
                      "window_start": f"2026-0{draw.randrange(1, 9)}-1{draw.randrange(9)}"}
        else:
            fields = {"place": draw.choice(PLACES), "count": draw.randrange(-3, 900), "weight": draw.choice([0.5, 2, -1.25, 1e3]),
                      "lent": draw.random() < 0.5}
        return {name: fields[name] for name in sorted(draw.sample(sorted(fields), draw.randrange(1, len(fields))))}

    def present(self, title: str) -> list[tuple[str, str, str]]:
        from evermatter import page_ids
        from evermatter.collection_store import tokens

        found = self.arena.rows(
            "SELECT i.item_key, i.collection_id, i.row_version, i.payload_hash, i.retracted_txn FROM item_rows i JOIN collections c USING (collection_id) "
            "WHERE c.manifest_path LIKE ? ORDER BY i.item_key", f"%/{title}/_collection.md")
        return [(page_ids.part_id(key, tokens.item_version(cid, key, version, digest)), key, gone)
                for key, cid, version, digest, gone in found]

    def call(self, what: str = "") -> Call:
        draw, self.n = self.draw, self.n + 1
        what = what or draw.choice(["add"] * 3 + ["edit"] * 6 + ["take back"] * 2 + ["bring back"] * 2 + ["add plan"] * 2
                                   + ["edit plan"] * 3 + ["new field"] + ["new collection"] * (draw.random() < 0.3))
        title = draw.choice(["Tool shelf", "Tool shelf", "Book box"])
        why = f"{WHY}{self.n}."
        args: dict[str, Any] = {"collection": title, "why": why}
        if what in ("edit", "take back"):
            here = [row for row in self.present(title) if row[2] is None]
            if len(here) < 3:
                what = "add"
        if what == "add" or what == "bring back" and not self.gone:
            tool, args["item"] = "add_record", {"tool": draw.choice(TOOLS), **self.some()}
            if draw.random() < 0.4:
                args["item"]["tool"] += f" {draw.randrange(30)}"
        elif what == "bring back":
            tool, args["collection"], args["item"] = "add_record", "Tool shelf", {"tool": draw.choice(self.gone), **self.some()}
        elif what == "edit":
            row = draw.choice(here[:4])  # a few rows that everybody wants
            tool, args["record"], args["changes"] = "edit_record", row[0], self.some()
            if draw.random() < 0.1:
                args["options"] = {"corrects": draw.choice(self.arena.rows(
                    "SELECT t.transition_id FROM txns t JOIN audit_effects e USING (txn_id) WHERE e.item_key=? ORDER BY t.txn_id", row[1]))[0]}
        elif what == "take back":
            tool, args = "manage_memory", {"operation": "records.retract", "arguments": {**args, "item_id": draw.choice(here)[0]}}
        elif what == "add plan":
            tool, args["collection"] = "add_plan_item", "Garden plan"
            args["item"] = {"title": f"Dig the {draw.choice(PLACES)} bed {draw.randrange(20)}", **self.some(plan=True)}
        elif what == "edit plan":
            tool, args["collection"] = "edit_plan_item", "Garden plan"
            args["plan_item"], args["changes"] = draw.choice(self.present("Garden plan"))[0], self.some(plan=True)
        elif what == "new field":
            name = f"note_{draw.randrange(14)}"
            tool, args["options"] = "add_record", {"new_fields": [name]}
            args["item"] = {"tool": draw.choice(TOOLS) + f" {draw.randrange(90)}", name: draw.choice(["oiled", 3, True, 0.5])}
        else:
            what, tool = "new collection", "add_record"
            args.update(collection=draw.choice(TITLES), new_collection={"natural_key": ["bin"]},
                        item={"bin": draw.choice(PLACES), "depth": draw.randrange(9)})
        if tool in ("add_record", "edit_record") and draw.random() < 0.2:
            args["effective_at"] = f"2026-0{draw.randrange(1, 10)}-1{draw.randrange(10)}T0{draw.randrange(10)}:00:00Z"
        return Call(why, tool, args, f"key-{self.seed}-{self.n}", what)

    @property
    def gone(self) -> list[str]:
        return sorted(json.loads(natural)[0] if natural.startswith("[") else natural for (natural,) in self.arena.rows(
            "SELECT i.natural_key FROM item_rows i JOIN collections c USING (collection_id) WHERE i.retracted_txn IS NOT NULL "
            "AND c.manifest_path LIKE '%/Tool shelf/_collection.md' AND i.natural_key IS NOT NULL"))

    # -- living it

    def live(self) -> None:
        arena = self.arena
        if arena.is_used:  # every history begins on the same vault
            shutil.rmtree(arena.aside())
        arena.is_used = True
        folder = arena.base / f"e{len(os.listdir(arena.base))}"  # short, for a socket's path has little room
        folder.mkdir()
        arena.engine = Engine(arena.binary, folder)
        arena.store = store_of(arena.root)
        with arena.lease():
            self.host, self.beside = arena.start("host", core=self.core), arena.start("beside")
            on = True
            try:
                for number in range(self.rounds):
                    if self.core and self.switches and self.draw.random() < 0.15:
                        on = self.draw.random() < 0.85
                        self.host.ask("core", on=on)
                    self.round(number)
                    arena.count(self.host)  # its counts die with it
                for call in self.draw.sample(self.calls, min(len(self.calls), 25)):
                    self.resend(call)
                self.host.ask("rest")
                self.judge("the end")
                arena.count(self.host)
            finally:
                self.host.end(kill=True)
                self.beside.end(kill=True)
                arena.engine.end()
        arena.faults["engine starts"] += arena.engine.starts

    def seqs(self) -> dict[str, list[Any]]:
        found: dict[str, list[Any]] = {}
        for row in self.arena.rows(
                "SELECT t.why, t.commit_seq, t.txn_id, t.transition_id, t.committed_at, t.collection_id, t.operation, "
                "(SELECT group_concat(item_key) FROM audit_effects e WHERE e.txn_id=t.txn_id AND e.effect NOT LIKE 'manifest%') "
                "FROM txns t ORDER BY t.commit_seq"):
            found.setdefault(row[0], []).append(row)
        return found

    def again(self) -> None:
        """The host died: start another, as its manager does."""
        self.host.end(kill=True)
        self.host = self.arena.start("host", core=self.core)

    def round(self, number: int) -> None:
        draw = self.draw
        if draw.random() < 0.12:
            return self.refuse()
        calls = [self.call() for _ in range(draw.choice([1, 1, 2, 3]))]
        point = ""
        if self.faulty and self.core and draw.random() < 0.2:
            point = draw.choice(FAULTS["worker" if draw.random() < 0.2 else "core"])
            if point in FAULTS["worker"]:
                self.arena.count(self.host)  # its counts die with it
            self.host.ask("fault", point=point)
        sent = []
        for call in calls:
            call.by = "beside" if len(calls) > 1 and draw.random() < 0.4 or draw.random() < 0.15 else "host"
            if call.what == "new collection":  # only the serving process may start one
                call.by = "host"
            process = getattr(self, call.by)
            sent.append((call, process, process.send(**call.said())))
            if draw.random() < 0.06:  # the client sends it once more before the first answer came
                sent.append((call, process, process.send(**call.said())))
        for call, process, n in sent:
            reply = process.answer(n)
            if reply is None:
                if process is self.host:
                    self.kills[point] += 1
                    self.again()
                reply = {"died": True, "error": True}
            if call.reply is None or not reply["error"]:
                call.reply = reply
        for call in calls:
            for _ in range(12):
                if call.saved or not call.reply.get("died") and not any(
                        word in call.code for word in ("BUSY", "PENDING", "PROGRESS", "FLIGHT", "UNKNOWN", "UNAVAILABLE", "INTERRUPTED", "WARMING")):
                    break
                self.codes[f"resent after {'a kill' if call.reply.get('died') else call.code}"] += 1
                time.sleep(0.3)
                call.reply = getattr(self, call.by).ask(**call.said())
                if call.reply is None:
                    self.again()
                    call.reply = {"died": True, "error": True}
            if not call.saved:
                self.codes[f"{call.what} {call.by}: {call.code}"] += 1
        if point and self.host.ask("fault", point="") is None:
            self.again()
        self.calls += calls
        self.judge(f"round {number} {point} {[(c.what, c.by, c.why) for c in calls]}", calls)
        for call in calls:
            if not call.saved:
                self.kept(call)
        if draw.random() < 0.15:
            self.resend(draw.choice(self.calls))

    def refuse(self) -> None:
        """A row that is refused and kept, or a call that goes on from one, alone: no history says where it stands."""
        draw = self.draw
        if self.held and draw.random() < 0.6:
            old = self.held.pop(draw.randrange(len(self.held)))
            call = self.call("add")
            call.what, call.tool = "go on", old.tool
            call.args = {**{name: value for name, value in old.args.items() if name in ("collection", "record")}, "why": call.why,
                         "held": old.held, ("changes" if old.tool == "edit_record" else "item"): {"count": 4}}
            call.resumes = old.why
            for _ in range(200):
                if self.arena.rows("SELECT 1 FROM projection_state WHERE kind='held' AND path LIKE '%/'||?||'.md' AND state='current' "
                                   "AND pending_sha256 IS NULL", old.held):
                    break
                time.sleep(0.05)
        else:
            call = self.call(draw.choice(["add", "edit"]))
            while call.tool not in ("add_record", "edit_record"):
                call = self.call("add")
            call.args["changes" if call.tool == "edit_record" else "item"]["count"] = "many"
        call.by = draw.choice(["host", "host", "beside"])
        before = set(self.arena.rows("SELECT held_id, held_bytes FROM held_candidates"))
        call.reply = getattr(self, call.by).ask(**call.said())
        for row in self.arena.rows("SELECT held_id, held_bytes FROM held_candidates"):
            if row not in before:
                call.held = row[0]
                (at,), = self.arena.rows("SELECT updated_at FROM held_candidates WHERE held_id=?", call.held)
                call.pins = {"at": at}
                self.held.append(call)
        if not call.saved:
            self.codes[f"{call.what}: {call.code}"] += 1
        self.calls.append(call)
        self.judge(f"held {call.what} {call.by} {call.why}", [call])
        if call.held and call not in self.order:
            self.order.append(call)

    def kept(self, call: Call) -> None:
        """Python kept what it refused, such as a new field that another call made first with another type."""
        for held, at, body in self.arena.rows("SELECT held_id, updated_at, held_bytes FROM held_candidates"):
            if f"why: {call.why}".encode() in (body if isinstance(body, bytes) else body.encode()):
                call.held, call.pins = held, {"at": at}
                self.order.append(call)

    def resend(self, call: Call) -> None:
        """The same call with the same key makes nothing more, and says again what it said."""
        if call.held:  # Python tries it again, and keeps its row once more
            return
        before = len(self.arena.rows("SELECT 1 FROM txns"))
        reply = getattr(self, call.by).ask(**call.said())
        if reply is None:
            self.again()
            reply = self.host.ask(**call.said())
        after = self.seqs()
        if not call.saved and not reply["error"]:  # what was refused before may be right by now
            self.codes["a refused call that a resend saved"] += 1
            call.reply = reply
            self.order.append(call)
            self.pin(call, after[call.why])
        elif len(self.arena.rows("SELECT 1 FROM txns")) != before:
            self.odd.append(f"a resend of {call} made a transaction")
        elif call.saved and (reply["error"] or self.transition(reply) != self.transition(call.reply)):
            self.odd.append(f"a resend of {call} said {json.dumps(reply)[:600]}")

    @staticmethod
    def transition(reply: dict[str, Any]) -> str | None:
        return ((reply["reply"] or {}).get("timeline") or {}).get("transition_id") if isinstance(reply["reply"], dict) else None

    def pin(self, call: Call, txns: list[Any]) -> None:
        created = [row[5] for row in txns if row[6] == "create"]
        keys = [row[7] for row in txns if row[7]]
        call.pins = {"at": txns[0][4], "transitions": [(row[3], row[4]) for row in txns], **({"key": keys[-1].split(",")[0]} if keys else {}),
                     **({"collection": created[0]} if created else {})}

    def judge(self, where: str, calls: list[Call] = ()) -> None:
        """Python's verifier takes the whole history, and each answer is true of the store."""
        try:
            proven(self.arena.store)
        except Exception as error:
            raise AssertionError(f"seed {self.seed}, {where}: {error!r}") from error
        epoch = int((self.arena.rows("SELECT value FROM store_meta WHERE key='lease_epoch'") or [(0,)])[0][0])
        if epoch < self.epoch:
            self.odd.append(f"{where}: the lease's epoch fell from {self.epoch} to {epoch}")
        self.epoch = epoch
        found = self.seqs()
        for call in calls:
            if call.saved and call.why not in found and call.reply["reply"].get("replayed"):
                continue  # the row is there already, and the answer says so
            rows = [row for row in found.get(call.why, []) if row[7] or call.what == "revise"]
            if call.saved and len(rows) != 1 or not call.saved and found.get(call.why):
                self.odd.append(f"{where}: {call} has the transactions {found.get(call.why)}")
            elif call.saved and self.transition(call.reply) not in (None, rows[0][3]):
                self.odd.append(f"{where}: the reply of {call} names another transition than {rows}")
        done = sorted((found[call.why][0][1], call.why, call) for call in calls if call.why in found)
        for _seq, why, call in done:
            self.pin(call, found[why])
            self.order.append(call)

    def between(self, call: Call, change: Callable[[], None]) -> bool:
        """Make ``call`` through the host, and ``change`` while the core stands between its plan and its lock. Whether it
        stood there: the core writes its journal with its plan and takes the vault's boundary next, so it is stopped at
        the first sight of the journal, and has come too far when it holds the boundary by then."""
        journal, pid = self.arena.store.with_name("save-core"), self.arena.engine.process.pid
        before, lock = set(os.listdir(journal)) if journal.exists() else set(), self.host.ask("boundary")["lock"]
        n, until, is_there = self.host.send(**call.said()), time.monotonic() + 5, False
        while not is_there and time.monotonic() < until:
            is_there = journal.exists() and not before.issuperset(os.listdir(journal))
        try:
            os.kill(pid, signal.SIGSTOP)
        except ProcessLookupError:  # a new collection of Python's stops the core
            is_there = False
        try:
            with open(lock, "r+b") as boundary:
                try:
                    fcntl.flock(boundary, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    is_there = False
            if is_there:
                change()
        finally:
            with suppress(ProcessLookupError):  # the worker gives up a core that is silent for too long
                os.kill(pid, signal.SIGCONT)
        call.reply, call.by = self.host.answer(n), "host"
        self.calls.append(call)
        return is_there

    # -- the second history, by Python alone

    def twin(self) -> tuple[Path, list[str]]:
        """The same calls in the order of their commits. The first history's vault, and how the two differ."""
        first = self.arena.aside()
        store, said = store_of(self.arena.root), []
        with self.arena.lease():
            alone = self.arena.start("host", core=False)
            alone.ask("rest")
            try:
                for call in self.order:
                    args = json.loads(json.dumps(call.args))
                    if call.resumes:
                        for _ in range(200):
                            if rows_of(store, "SELECT 1 FROM projection_state WHERE kind='held' AND path LIKE '%/'||?||'.md' "
                                       "AND state='current' AND pending_sha256 IS NULL", args["held"]):
                                break
                            time.sleep(0.05)
                    for _ in range(60):
                        reply = alone.ask(tool=call.tool, args=args, key=call.key, pins=call.pins)
                        if "MUTATION_WARMING" not in json.dumps(reply):  # a busy machine: nothing was made
                            break
                        time.sleep(0.5)
                    if reply["error"] == call.saved:
                        said.append(f"Python answers {call} so: {json.dumps(reply)[:900]}")
                        break
                alone.ask("rest")
            finally:
                alone.end(kill=True)
        proven(store)
        said += [f"the file {path}" for path in differing(self.arena.root / "vault", first / "vault")]
        return first, said + differences(store, store_of(first))


def differing(python: Path, ours: Path) -> list[str]:
    """The files of the two vaults that differ, but for the published copy of the store, which a timer writes."""
    held = [{path.relative_to(vault).as_posix(): path.read_bytes() for path in vault.rglob("*")
             if path.is_file() and "_Collections" not in path.parts} for vault in (python, ours)]
    return sorted(name for name in held[0].keys() | held[1].keys() if held[0].get(name) != held[1].get(name))


#: What each writer draws for itself, and what a timer or a reader writes.
OWN = {("txns", "*", "request_id"): "a random id of the call", ("held_candidates", "*", "dependency_json"): "holds a random id,"
       " and nothing else that `held_bytes` lacks",
       ("query_cursor_state", "*", "basis_id"): "a random id",
       ("store_meta", "published_intent_sha256", "*"): "of the published copy",
       ("store_meta", "lease_epoch", "value"): "counts how often the lease was taken, which a killed worker's successor does again",
       ("sensitivity_items", "/row/*", "content"): "names the manifest that stood when that thread came to the row",
       ("store_meta", "sensitivity_*stamp*", "value"): "counts the turns of a thread, which can take several saves in one",
       ("projection_state", "*", "install_json"): "a random id and the pages that a turn of the store thread wrote before"}


def differences(python: Path, ours: Path) -> list[str]:
    """Every row of every table in which two stores differ, but for what `stored_rows.DECLARED` lets differ."""
    from evermatter import stored_rows

    said = []
    twins = []
    for store in (python, ours):
        with closing(stored_rows.reader(store)) as conn:
            rows, columns = stored_rows.read(conn, stored_rows.STORE, dict.fromkeys(stored_rows.tables(conn)))
        twins.append(stored_rows.Twin(columns, rows))
    every = twins[0].rows.keys() | twins[1].rows.keys()
    for twin in twins:  # without it a row that differs is one that differed before
        twin.before = dict.fromkeys(every)
        twin.declared = {**stored_rows.DECLARED, **{
            stored_rows.Field(stored_rows.STORE, *where): stored_rows.Declared(reason, False) for where, reason in OWN.items()}}
    verdict = stored_rows.Verdict()
    for address in sorted(every, key=repr):
        stored_rows.row_diffs(twins[0], twins[1], address, verdict)
    for diff in verdict.diffs:
        said.append(f"{diff}"[:700])
    return said


# --- the tests ----------------------------------------------------------------------------------

if __name__ != "__main__":
    import pytest
    from test_managed_collections_migration import OPERATOR, OPERATOR_SECRET
    from test_managed_collections_migration import coordinator_url  # noqa: F401
    from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
    from test_read_page_parity import vault_root  # noqa: F401
    from test_record_saves import store  # noqa: F401
    from test_save_protocol import client, grant  # noqa: F401

    pytestmark = pytest.mark.timeout(300)

    @pytest.fixture
    def arena(tmp_path, built_engine, monkeypatch) -> Callable[[str], Arena]:  # noqa: F811
        monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)

        def made(layout: str) -> Arena:
            found = Arena(tmp_path / "a", layout, built_engine)
            found.build()
            return found

        return made


def test_a_history_of_two_writers_with_kills_is_what_python_alone_makes(arena) -> None:
    """The worker, whose saves the core makes, and a second Python process write the same few rows at once. The core is
    killed, calls come again, and rows go and come back. Each answered save is there once, Python's verifier takes every
    collection from its first transaction, and the store is the one that Python alone makes of the same calls."""
    vault = arena(os.environ.get("SR1C_LAYOUT", "nested"))
    story = Story(vault, int(os.environ.get("SR1C_SEED", "31")), int(os.environ.get("SR1C_ROUNDS", "12")))
    story.live()
    _first, said = story.twin()
    by_core = sum(n for name, n in vault.made.items() if name.endswith(" core"))
    print(f"seed {story.seed}: {by_core} saves by the core of {len(story.order)}, {dict(vault.made)}, {dict(vault.faults)}, kills {dict(story.kills)}")
    assert by_core >= 5 and len(story.order) > by_core, f"this compared nothing: {vault.made}"
    assert not story.odd, "\n".join(story.odd)
    assert not said, "\n".join(said)


class Gap(Story):
    """One call to the core, and what another writer does between the core's plan and its lock."""

    switches = False

    def __init__(self, arena: Arena, sent: Call, change: Call) -> None:
        super().__init__(arena, 1, 1, faults=False)
        self.sent, self.change, self.is_between = sent, change, False

    def round(self, number: int) -> None:
        def meanwhile() -> None:
            self.change.reply = self.beside.ask(**self.change.said())

        first = Call(f"{WHY}0.", "add_record", {"collection": "Book box", "why": f"{WHY}0.", "item": {"tool": "Gimlet"}}, "key-gap-0", "add")
        first.reply = self.beside.ask(**first.said())  # its first call takes longer than the worker waits for the core
        self.judge("the first call", [first])
        self.host.ask("rest")
        self.is_between = self.between(self.sent, meanwhile)
        for call in (self.change, self.sent) if self.is_between else (self.sent,):
            self.judge(call.what, [call])
            if not call.saved:
                self.kept(call)


def test_a_new_field_is_judged_with_the_row_that_was_kept_meanwhile(arena) -> None:
    """A person's other session sends a tool with `tags: 3`, and the row is refused and kept. At the same moment this
    session adds a tool with the new field `tags`. Python refuses that field, because the kept row would not fit it. The
    core says "Saved", for it asked for kept rows only when it planned, and a kept row moves neither of the two counters
    that would make it plan again. From then on every further new field of the collection is refused with "Field has wrong
    type: tags", a field that the person did not send, until the kept row is thrown away."""
    vault = arena("nested")
    for _ in range(12):
        sent = Call(f"{WHY}1.", "add_record", {
            "collection": "Tool shelf", "why": f"{WHY}1.", "item": {"tool": "Froe", "tags": "oiled"},
            "options": {"new_fields": ["tags"]}}, "key-gap-1", "new field")
        kept = Call(f"{WHY}2.", "add_record", {
            "collection": "Tool shelf", "why": f"{WHY}2.", "item": {"tool": "Adze", "tags": 3}}, "key-gap-2", "add")
        gap = Gap(vault, sent, kept)
        vault.made.clear()
        gap.live()
        if gap.is_between and kept.held and not any("engine_" in name for name in vault.made):  # the core did answer
            break
    else:
        pytest.fail("the core never stood between its plan and its lock")
    _first, said = gap.twin()
    assert not said, "\n".join(said)


SHELF_ID = "00000000-0000-4000-8000-0000000000e0"
#: What a hand changes in the store, and how it takes the change back where it still stands.
JUDGED = (f"UPDATE store_meta SET value='0:x'||value WHERE key='sensitivity_links:{SHELF_ID}'",
          "UPDATE store_meta SET value=substr(value,4) WHERE key LIKE 'sensitivity_links:%' AND value LIKE '0:x%'")
AUDITED = (f"UPDATE collections SET audit_head='x'||audit_head WHERE collection_id='{SHELF_ID}'",
           "UPDATE collections SET audit_head=substr(audit_head,2) WHERE audit_head LIKE 'x%'")
SHOWN = (f"UPDATE projection_state SET state='held' WHERE collection_id='{SHELF_ID}' AND kind='manifest'",
         f"UPDATE projection_state SET state='current' WHERE collection_id='{SHELF_ID}' AND kind='manifest' AND state='held'")
HEAD = ("UPDATE store_meta SET value='x'||value WHERE key='store_head_hash'",
        "UPDATE store_meta SET value=substr(value,2) WHERE key='store_head_hash' AND value LIKE 'x%'")

VERIFIED = ("UPDATE collections SET verified_through_txn=created_txn WHERE collection_id='" + SHELF_ID + "'",
            "UPDATE collections SET verified_through_txn=(SELECT max(txn_id) FROM txns t WHERE t.collection_id=collections.collection_id) "
            "WHERE collection_id='" + SHELF_ID + "' AND verified_through_txn=created_txn")
#: What the core says of each change.
TOLD = {"the manifest's page waits": ["conflict"], "the links were judged for another manifest": ["store_error"],
        "the day has no more room": ["conflict"], "the collection has another history": ["conflict"],
        "the store has another head": ["store_error"], "the store has another head for a row": ["store_error"],
        "Python has not verified the last transactions": ["collection_shape"],
        "a row with the field was refused before": ["collection_shape"]}
#: What the core answers when the machine is slow, whatever it was asked.
SLOW = ("engine_", "no_lease", "deadline", "boundary_busy", "turn_busy", "projection_pending")


class Turned(Story):
    """A store in which one row changes under a planned save, by a hand that leaves the counters as they were."""

    switches = False

    def __init__(self, arena: Arena) -> None:
        super().__init__(arena, 1, len(TOLD), faults=False)
        self.said: dict[str, list[str]] = {}

    def by_hand(self, sql: tuple[str, str]) -> tuple[Callable[[], None], Callable[[], None]]:
        def written(which: int) -> None:
            with closing(sqlite3.connect(self.arena.store, timeout=20)) as conn, conn:
                assert conn.execute(sql[which]).rowcount == 1 or which, sql
        return lambda: written(0), lambda: written(1)

    def many(self, is_there: bool) -> None:
        """Ten collections beside the one that a save has made today, which is more than a day has room for."""
        with closing(sqlite3.connect(self.arena.store, timeout=20)) as conn, conn:
            if not is_there:
                conn.execute("DELETE FROM collections WHERE collection_id LIKE 'spare %'")
                return
            conn.row_factory = sqlite3.Row
            made = "SELECT c.* FROM collections c JOIN txns t ON t.txn_id=c.created_txn WHERE json_extract(t.receipt_json,'$.automatic')=1"
            row = dict(conn.execute(made).fetchone())
            for n in range(10):
                spare = {name: f"spare {n}" if name == "collection_id" else f"{value} {n}" if isinstance(value, str) and "/" in value
                         else value for name, value in row.items()}
                conn.execute(f"INSERT INTO collections({','.join(spare)}) VALUES ({','.join('?' * len(spare))})", list(spare.values()))  # noqa: S608

    def round(self, number: int) -> None:
        def field(name: str) -> dict[str, Any]:
            return {"collection": "Tool shelf", "item": {"tool": f"Froe {name}", name: "oiled"}, "options": {"new_fields": [name]}}

        def box(title: str) -> dict[str, Any]:
            return {"collection": title, "new_collection": {"natural_key": ["bin"]}, "item": {"bin": "Annex", "depth": 3}}

        def row(tool: str) -> dict[str, Any]:
            return {"collection": "Tool shelf", "item": {"tool": tool, "count": 2}}

        cases: list[tuple[str, Callable[[str], dict[str, Any]], str, Callable[[], None], Callable[[], None]]] = [
            ("the manifest's page waits", field, "wax", *self.by_hand(SHOWN)),
            ("the links were judged for another manifest", field, "grip", *self.by_hand(JUDGED)),
            ("the day has no more room", box, "Seed tins", lambda: self.many(True), lambda: self.many(False)),
            ("the collection has another history", field, "bevel", *self.by_hand(AUDITED)),
            ("the store has another head", box, "Lamp crates", *self.by_hand(HEAD)),
            ("the store has another head for a row", row, "Hollow auger", *self.by_hand(HEAD)),
            ("Python has not verified the last transactions", row, "Tack puller", *self.by_hand(VERIFIED)),
            ("a row with the field was refused before", field, "tags", lambda: None, lambda: None),
        ]
        what, made, name, change, undo = cases[number]
        if not number:
            self.host.make("add_record", {**box("Rope lockers"), "why": f"{WHY}0."}, "key-turn-0")
        for again in range(6):
            self.host.ask("rest")
            self.arena.count(self.host)
            call = Call(f"{WHY}{number}{again}.", "add_record", made(f"{name}{'_' if made is field else ' '}{again}"), f"key-turn-{number}-{again}", what)
            call.args["why"] = call.why
            before = Counter(self.arena.made)
            if name == "tags":
                refused = {"collection": "Tool shelf", "item": {"tool": "Adze", f"tags_{again}": 3}, "why": "Invented refusal."}
                assert self.host.ask(tool="add_record", args=refused, key=f"key-refused-{again}")["error"]
                self.arena.count(self.host)
                before = Counter(self.arena.made)
                call.reply, is_between = self.host.ask(**call.said()), True
            else:
                is_between = self.between(call, change)
            if is_between:
                undo()
            self.arena.count(self.host)
            told = [each.removeprefix("add_record ") for each in self.arena.made - before]
            if is_between and not any(each.startswith(SLOW) for each in told):  # the core did answer
                self.said[what] = told
                if told == TOLD[what]:  # else a thread of Python's may have put the row right before the core came to it
                    return


def test_the_core_asks_again_under_its_lock_what_no_counter_tells(arena) -> None:
    """The core plans a new field or a new collection, and then a row changes that the plan rests on, while the two
    counters by which the core knows that its plan is old stay as they are. Without the second look a new field would
    never come to the page of its collection, a day would get more collections than it has room for, and a history whose
    head is wrong would be written on as if it were right, so that nobody learns of it."""
    story = Turned(arena("nested"))
    story.live()
    assert story.said == TOLD


def harbor(tmp_path: Path) -> str:
    """The id of the one row of the new collection "Harbor works", which Python made."""
    import test_record_saves as saves
    from fastmcp import Client

    from evermatter import server as server_module

    (tmp_path / "journal").mkdir()

    async def made() -> str:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await saves.collection(server, saves.WORKS, saves.VESSELS, [{"vessel": "Heron", "crew": 1}])
            return await saves.row_id(server, "Harbor works", "Heron")

    return asyncio.run(made())


def test_a_transaction_that_alone_names_another_event_leaves_nothing(vault_root, store, client, grant, tmp_path) -> None:  # noqa: F811
    """Both heads are right, and the row of the transaction has another hash, or the store counts another number of
    transactions. No other fault that the tests put into the store reaches these two comparisons. A person would be told "Saved", and after the next start Python would
    refuse the whole collection, whose history no longer proves itself."""
    import test_record_saves as saves

    from evermatter import save_protocol

    row = harbor(tmp_path)
    call = {"collection": "Harbor works", "why": "An invented reason."}
    for command, args in (("edit_record", {**call, "record": row, "changes": {"crew": 2}}),
                          ("change_records", {"operation": "records.retract", "arguments": {**call, "item_id": row}})):
        for fault in (("txns", f"event_hash={saves.WRONG}", f"txn_id={saves.NEW}"), ("store_meta", "value='1'", "key='commit_seq'")):
            assert grant() is None
            with saves.wrong(store[0], fault):
                before = saves.tables(store[0])
                reply = saves.asked(vault_root, client, store, command, args)
                assert (reply.status, reply.reason) == (save_protocol.REFUSED, "store_error"), (command, fault)
                assert saves.tables(store[0]) == before, (command, fault)
    assert grant() is None
    assert saves.asked(vault_root, client, store, command, args).status == save_protocol.SAVED


def test_a_save_keeps_the_outcomes_that_a_claim_can_still_ask_for(vault_root, store, client, grant, tmp_path) -> None:  # noqa: F811
    """A save drops the outcomes and replies of saves that are more than seven days old. One that drops them earlier
    takes the only proof that a call was saved, and a client that sends the call again after a night gets it twice."""
    import test_record_saves as saves

    from evermatter import save_protocol, save_settle

    row, day = harbor(tmp_path), 86_400_000
    now, kinds = time.time_ns() // 1_000_000, (save_settle.OUTCOME, save_settle.RESULT)
    keys = {age: [f"{kind}{now - age * day:012x}7abc8def012345678901" for kind in kinds] for age in (1, 6, 8)}
    with closing(sqlite3.connect(store[0])) as conn, conn:
        for key in (key for found in keys.values() for key in found):
            conn.execute("INSERT INTO store_meta(key,value) VALUES (?,'saved')", (key,))
        # Many later rows, for the newest ones stay whatever their age.
        conn.execute("INSERT INTO store_meta(rowid,key,value) SELECT max(rowid)+9000,'invented_filler','' FROM store_meta")
    assert grant() is None
    args = {"collection": "Harbor works", "why": "An invented reason.", "record": row, "changes": {"crew": 2}}
    assert saves.asked(vault_root, client, store, "edit_record", args).status == save_protocol.SAVED
    with closing(sqlite3.connect(store[0])) as conn:
        kept = {key for (key,) in conn.execute("SELECT key FROM store_meta")}
    assert {age: [key in kept for key in found] for age, found in keys.items()} == {1: [True, True], 6: [True, True], 8: [False, False]}


if __name__ == "__main__":
    REPLIES = os.dup(1)
    os.dup2(2, 1)
    if sys.argv[1] == "host":
        asyncio.run(host(Path(sys.argv[2]), sys.argv[3]))
    else:
        beside(Path(sys.argv[2]))
