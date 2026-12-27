"""Answer the ported saves as the service does with each command's setting on: through `save_route`, by the engine.

A twin has a lease and no gate, so it gives the engine a grant of its own under the token of that lease. It gives each
save the clock of its step and the ids that Python drew for the same save in its twin. A save that the engine refuses is
Python's, and is counted with the reason.
"""

from __future__ import annotations

import contextvars
import fcntl
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from functools import partial
from itertools import count, islice
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import time_machine
from read_conformance.serve import Outcome

from evermatter.stored_rows import STORE

from . import between, planned
from .candidate import At, Python
from .cases import Edit, Row, Step
from .clock import Clock
from .parts import new_bytes
from .score import READS
from .sources import ANOTHER

if TYPE_CHECKING:
    from evermatter.writer_lease import LeaseManager

BINARY = "EVERMATTER_READ_ENGINE_BINARY"
START_SECONDS = 20.0
#: How often the state that the route keeps is held against one that is read anew: at each such ask. That reads much of a
#: large store.
RECHECK_EVERY = 1
_BUDGET_MS = 60_000
#: The engine takes back a save that held the store too long or waited too long for it, as a busy machine makes it do. The
#: comparison is about what the engine writes, so it asks for that save this often before the save is Python's.
_ASKS, _BUSY = 20, {"deadline", "boundary_busy"}
#: The same, after the files of the save got their names. These go before the save is asked for again.
_LATE = "files_unsettled"
#: Ids that Python draws for the call and for its advice, and not for the save itself.
_OUTSIDE = ("command_surface.", "write_advice.")
#: Where the draws of another writer and of no save start.
_OTHERS = (ANOTHER, "projector.store_thread_runner")
#: Ids beyond those that Python stored. A plan may take one that its commit then needs not, and a call that Python refused
#: has none at all. A row that holds one of these differs from Python's. Each call gets its own, because a second save of
#: the engine that Python refused would else fail on the ids of the first, and hide.
_SPARE = 8


def stored_ids(step: Mapping[str, Any]) -> list[str]:
    """The ids that a recorded step of Python's twin drew for its save, in the order in which it drew them."""
    rows = new_bytes(row for address, row in step["changed"].items() if address.sink == STORE)
    dashed = lambda value: "-".join((value[:8], value[8:12], value[12:16], value[16:20], value[20:]))  # noqa: E731
    # The transition of a row is the first 24 digits of an id.
    return [value for site, value in step["mints"] if len(value) == 32 and not site.startswith(_OUTSIDE)
            and not any(other in site for other in _OTHERS) and (value[:24].encode() in rows or dashed(value).encode() in rows)]


class Core:
    """One engine process that saves in one store. Its gate and boundary are files of this object's own."""

    def __init__(self, store: Path) -> None:
        from evermatter import read_engine_client, runtime_resources, save_protocol

        # No save goes to an engine that a setting keeps off (`save_rebuild.activation`).
        os.environ.update({read_engine_client.SWITCH_ENV: "on", runtime_resources.READ_ENGINE_MEMORY_ENV: "1"})
        self.private = Path(tempfile.mkdtemp(prefix="wc-core-"))
        self.store = store
        self._boundary = save_protocol.Boundary(
            **{name: self.private / name for name in ("lock", "waiters", "holder", "generation")})
        self._frame: dict[str, Any] = {}
        socket = self.private / read_engine_client.SOCKET_NAME
        self._log = (self.private / "engine.log").open("wb")
        command = [os.environ[BINARY], "--socket", str(socket), "--memory-grant-bytes", "1", "--watch-stdin"]
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=self._log, stderr=self._log)
        deadline = time.monotonic() + START_SECONDS
        while not socket.exists():
            if self._process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"the engine did not start; see {self._log.name}")
            time.sleep(0.01)
        self.client = save_protocol.SaveClient(socket)
        self.client.reopen_store(1)

    def grant(self, manager: LeaseManager) -> dict[str, Any]:
        """Give the engine a fresh grant under the twin's lease, and return the store as a save names it.

        The route asks this lease for its token again inside the engine's transaction.
        """
        from evermatter import save_route

        if (held := manager.store_grant()) is None:
            raise save_route._Passed("no_lease")
        (_store_id, _instance_id, fencing_token), _expires = held
        if not self._frame or self._frame["grant"]["fencing_token"] != fencing_token:
            with closing(sqlite3.connect(f"{self.store.as_uri()}?mode=ro", uri=True)) as conn:
                self._frame = planned.frame(self.store, conn, {}, {}, self.private, save={}, fencing_token=fencing_token)
        grant = {**self._frame["grant"], "coordinated": manager.config.enabled,
                 "boundary": self._boundary, "journal": Path(self._frame["grant"]["journal"]),
                 "expires_ns": time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 600_000_000_000}
        if refused := self.client.grant(**grant):
            raise RuntimeError(f"the engine takes no grant: {refused}")
        return self._frame["store"]

    def between(self, ask: Callable[[], Any], work: Callable[[], None]) -> Any:
        """What ``ask`` brings back, with ``work`` done once the engine has its plan and waits for the boundary.

        It would give up on the boundary after a moment, so its process stands still during the work. An engine that
        makes no plan never waits, and then the work is done before the save is Python's. It is left out where the engine
        only asks for places, since the save is then asked again.
        """
        from evermatter import save_protocol

        with self._boundary.lock.open("ab") as held, ThreadPoolExecutor(1) as pool:
            fcntl.flock(held, fcntl.LOCK_EX)
            asked = pool.submit(contextvars.copy_context().run, ask)
            while not asked.done() and not self._waits():
                time.sleep(0.0005)
            if asked.done() and asked.result().reason == save_protocol.UNPLACED:
                return asked.result()
            self._process.send_signal(signal.SIGSTOP)
            try:
                contextvars.Context().run(work)  # another writer has nothing of the request that waits here
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)
                self._process.send_signal(signal.SIGCONT)
            return asked.result()

    def _waits(self) -> bool:
        """Whether the engine has raised its sign that it waits for the boundary: it holds that file open until its turn."""
        files = Path(f"/proc/{self._process.pid}/fd")
        for file in files.iterdir():
            try:
                if os.readlink(file) == str(self._boundary.waiters):
                    return True
            except FileNotFoundError:  # closed since it was listed
                continue
        return False

    def memory(self) -> tuple[int, int]:
        """The bytes that the engine holds now, and the most that it ever held."""
        told = Path(f"/proc/{self._process.pid}/status").read_text(encoding="ascii")
        held = dict(line.split(":", 1) for line in told.splitlines())
        return tuple(int(held[name].split()[0]) * 1024 for name in ("VmRSS", "VmHWM"))  # type: ignore[return-value]

    def kill(self) -> None:
        self._process.kill()
        self._process.wait()

    def close(self) -> None:
        self.client.end_grant()
        self._process.stdin.close()  # type: ignore[union-attr]
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.kill()


#: The advice about a page that a save of the engine gives: its collection, the names it links that have no page, and the
#: reminder after a pause.
GIVEN = ("records_routing", "entity_candidate", "undeclared_referents", "capture_sweep")


def _leave_row_advice(left_out: list[str]) -> None:
    """Have Python say none of the advice that the engine leaves out of a row's answer (`record::ADVICE_SKIPPED`), and
    mark it as late. The reminder after a pause stays in the answer.

    It still works all of it out, and moves the due-state projection by the row."""
    from evermatter import records, save_door
    from evermatter.collection_store import related_pages

    moving, sweeping = records._due_state_carrier, records._capture_sweep_carrier
    recurring, relating = records._RecurrenceAdvice.due, related_pages.RelatedPages.notes

    def leave(name: str, found: Any) -> None:
        if found:
            left_out.append(name)

    def sweep(root: Path, manifest: Any, *, key: str) -> Any:
        found = sweeping(root, manifest, key=key)
        save_door._defer(root, save_door._Advice(root, records._structured_reference(manifest, key)))
        return found

    records._due_state_carrier = lambda *row, **said: leave("due_state", moving(*row, **said))
    records._capture_sweep_carrier = sweep
    records._RecurrenceAdvice.due = lambda this: leave("recurrence", recurring(this)) or {}  # type: ignore[method-assign]
    related_pages.RelatedPages.notes = lambda this, created=None: (  # type: ignore[method-assign]
        leave("related_pages", relating(this, created)) or {})


def advise_as_the_engine() -> list[str]:
    """Have Python answer with the part of its advice that a save of the engine gives, and mark the rest as late.

    All of the advice still runs, because it also stores: the question to whom a created page belongs is asked once and
    recorded as asked. A save of the engine that stores no such row then differs, as it should. The returned list takes
    the name of each block that Python found and that this answer leaves out.
    """
    from evermatter import semantic_writes, write_advice

    left_out: list[str] = []
    _leave_row_advice(left_out)
    advise = write_advice.Run._advice_inside

    def inside(run: Any, advice: Any) -> Mapping[str, Any]:
        blocks = advise(run, advice)
        if not isinstance(advice, semantic_writes._PageAdvice):
            return blocks
        run.inside_skipped = True
        given = {name: blocks[name] for name in (*GIVEN, write_advice.ROUTING_UNVERIFIED_KEY) if name in blocks}
        left_out.extend(name for name, block in blocks.items() if name not in given and block is not None)
        return given

    write_advice.Run._advice_inside = inside  # type: ignore[method-assign]
    return left_out


def stated(vault: Path, kept: Any, owners: Sequence[str], asked: Iterable[str]) -> dict[str, Any]:
    """What a door states of the vault with a save, from the parts that it keeps."""
    from evermatter.vault_store import read

    with read.snapshot(vault, join_request=False) as view:
        return kept.at(view, owners, asked)


def _real_token(drawn: Callable[[], str]) -> Callable[[], str]:
    """The engine reads a token's age on the real clock, which stands still in a twin."""
    from evermatter import save_protocol

    def token() -> str:
        with patch.object(save_protocol, "time", SimpleNamespace(time_ns=time_machine.escape_hatch.time.time_ns)):
            return drawn()

    return token


def _routes() -> Counter[tuple[str, str]]:
    """Keep the routed command even for a grouped call or a save that prepares another command's case."""
    from evermatter import metrics, save_route

    saves = Counter[tuple[str, str]]()
    for entry in metrics.snapshot()["counters"]:
        if entry["name"] == save_route.SAVES_METRIC:
            said = entry["labels"]
            who = "core" if said["by"] == "core" else f"Python: {said['command']} {said['reason']}"
            saves[said["command"], who] += entry["value"]
    return saves


def made() -> Counter[str]:
    """This process's saves by who made them."""
    saves = Counter[str]()
    for (_, who), number in _routes().items():
        saves[who] += number
    return saves


class Served(Python):
    """Python's service with the setting of each ported command on."""

    def __init__(
        self, door: Any, store: Path, vault: Path, reference: Sequence[Mapping[str, Any]], clock: Clock | None = None,
    ) -> None:
        super().__init__(door, store)
        self.vault, self.core, self.clock = vault, Core(store), clock or Clock(Path(os.devnull))
        self.timings: list[dict[str, float]] = []
        #: Who made each step's save, as `made` counts it. A step that asks for none is not in here.
        self._by: dict[At, str] = {}
        self.routed: dict[At, str] = {}
        self._spare = map("{:032x}".format, count(1))
        self._ids = {tuple(step["at"]): stored_ids(step) for step in reference}
        self._at: At | None = None
        self._derives = False
        self._route: Any = None
        #: What another writer commits inside this step's save, until it did.
        self._edits: Sequence[Edit | Row] = ()
        #: Why that commit failed. The route tells its caller only that the save's outcome is not known.
        self._broken: Exception | None = None

    def install(self) -> None:
        """Switch the commands on, and put this twin's grant, clock and ids where the route asks for its own."""
        from evermatter import (
            find,
            read_engine_client,
            save_door,
            save_protocol,
            save_rebuild,
            save_route,
            save_settle,
            save_state,
            save_state_rows,
            semantic_contract,
        )
        from evermatter.collection_store import connection, preview

        connection.wal_reset_fixed = lambda *_version: True  # as `planned.frame` says of it
        core, vault, clock, stated_now, asks = self.core, self.vault, self.clock, stated, count()

        class Route(save_route.Route):
            def grant(self, manager: LeaseManager) -> dict[str, Any]:
                save_door.serve(vault, self)
                if not self.client.is_open:  # Python had the store to itself, for a new collection for one
                    self.client.reopen_store(read_engine_client._EPOCH)
                return core.grant(manager)

            def state(
                self, owners: tuple[str, ...], asked: Iterable[str] = (), files: object = None, *,
                seconds: float | None = None,
            ) -> dict[str, dict[str, Any]]:
                """What the route states. A part that it kept too long is a fault of this run."""
                with clock.span("state"):
                    held = super().state(owners, asked, files, seconds=seconds)
                if next(asks) % RECHECK_EVERY:
                    return held
                paths = held["inputs"]["places"]["paths"]
                with clock.span("recheck"):
                    now = stated_now(vault, save_state.Kept(vault), owners, paths)
                stale = [name for owner in now for name in now[owner]
                         if name != "places" and held[owner][name] != now[owner][name]]
                stale += [path for path in paths if save_state_rows.place(held["inputs"]["places"], path)
                          != save_state_rows.place(now["inputs"]["places"], path)]
                if stale:
                    told = f"the kept state is stale: {', '.join(stale)}"
                    print(told, file=sys.stderr, flush=True)  # the route's log names only the type of the error
                    raise RuntimeError(told)
                return held

            def places(self, paths: list[str]) -> dict[str, Any]:
                with clock.span("places"):
                    return super().places(paths)

            def with_places(
                self, held: dict[str, Any], asked: Iterable[str], *, seconds: float | None = None,
            ) -> dict[str, Any] | None:
                with clock.span("state"):
                    return super().with_places(held, asked, seconds=seconds)

        # What `state` holds: the marks of each part, which every save compares, and each part that is read again.
        save_state._registries = clock.timed("marks registries", save_state._registries)  # `Kept.at` asks for these by name
        for name in ("trail", "relayouts"):
            setattr(save_state_rows, name, clock.timed(name, getattr(save_state_rows, name)))
        save_state_rows.Places.at = clock.timed("placed", save_state_rows.Places.at)
        marks = {save_state._registries: save_state._registries}

        def named(part: save_state._Part) -> save_state._Part:
            name = f"{part.owner} {part.name or 'rules'}"
            basis = marks.setdefault(part.basis, clock.timed(f"marks {name}", part.basis))
            return replace(part, basis=basis, read=clock.timed(name, part.read))

        parts = tuple(map(named, save_state._parts()))
        with patch.object(save_state, "_parts", lambda: parts):
            route = self._route = Route(vault, core.client.socket_path)
        route.client = core.client
        ask, given = core.client.save, save_protocol.Given.here

        def another() -> Callable[[], None]:
            """The other writer's commit of this step, which comes once."""
            commit = between.on_store_thread(vault, self._edits)

            def now() -> None:
                self._edits = ()
                try:
                    commit()
                except Exception as error:
                    self._broken = error
                    raise

            return now

        def asking(command: str, *arguments: Any, **options: Any) -> Any:
            again = partial(ask, command, *arguments, **options)
            for left in reversed(range(_ASKS)):
                began = time.perf_counter()
                reply = core.between(again, another()) if self._edits else again()
                clock.asked(time.perf_counter() - began, reply.reason, reply.timings)
                if reply.reason == _LATE and left:
                    save_settle._take_back(vault, preview.bound_writer(vault).connection, options["token"], [])
                elif reply.reason not in _BUSY:
                    break
            if reply.status == save_protocol.SAVED:
                self.timings.append(reply.timings)
                self._derives = any(said.get("wrote") for said in reply.intents)
            elif reply.status != save_protocol.REFUSED and reply.reason != _LATE:
                raise RuntimeError(f"the engine left {command} {reply.status}: {reply.reason}")
            return reply

        def replayed(**named: Any) -> Any:
            assert self._at is not None
            return replace(given(**named), ids=[*self._ids[tuple(self._at)], *islice(self._spare, _SPARE)], turn_ns=time.time_ns())

        serving = save_settle.serving

        def handed_back(token: str | None) -> Any:
            """Python takes the save with its title index at hand, as its twin does (`child._titles_at_hand`)."""
            if token is not None and self._edits:
                contextvars.Context().run(another())
            if token is not None and find.await_query_resolver_build(vault, START_SECONDS) is None:
                raise RuntimeError("Python's title index did not come up to the store for a save that the core handed back")
            return serving(token)

        core.client.save, save_protocol.Given.here = asking, replayed
        save_settle._journal = lambda _root, token: core.private / "journal" / f"{token}.jsonl"
        save_settle.serving = handed_back
        save_route._python_refuses = clock.timed("python_refuses", save_route._python_refuses)
        # What the call does around the engine. `request` holds the spans of the state, and the ones that follow here.
        save_route._request = clock.timed("request", save_route._request)
        read_engine_client.governance_digest = clock.timed("digest", read_engine_client.governance_digest)
        save_rebuild.admit = clock.timed("admit", save_rebuild.admit)
        save_state.walk = clock.timed("walk", save_state.walk)
        save_door.follow_saved = clock.timed("follow", save_door.follow_saved)
        # Python's own save reads the pages that it does not have in memory for its advice, and a service's core save never
        # does. Where the service has none, they are read here for the same advice, in the time of the comparison.
        at_hand, read_all = save_door._corpus_at_hand, clock.timed("pages", semantic_contract.build_corpus_context)
        save_door._corpus_at_hand = lambda root: at_hand(root) or read_all(root)
        save_protocol.new_token = _real_token(save_protocol.new_token)
        save_route._route, save_route.BUDGET_MS = lambda _root: route, _BUDGET_MS
        save_route._OPEN = tuple(save_route.commands())  # the commands that a release still keeps in the service too
        os.environ["EVERMATTER_SAVE_AUDIT"] = "on"
        for command in save_protocol.COMMANDS:
            os.environ[f"{save_route.SETTING_PREFIX}{command.upper()}"] = "on"

    @property
    def made(self) -> Counter[str]:
        return made()

    async def call(self, at: At, step: Step, arguments: Mapping[str, Any]) -> Outcome:
        before, self._at, self._edits = _routes(), at, step.meanwhile
        outcome = await super().call(at, step, arguments)
        if self._broken is not None:
            raise RuntimeError(f"the other writer's commit in {at.case}#{at.step} failed, so nothing came between") from self._broken
        if self._edits:
            raise RuntimeError(f"{at.case}#{at.step} never reached the engine, so no other writer came between")
        delta = _routes() - before
        if delta:
            if delta.total() != 1:
                raise RuntimeError(f"{at} cannot credit one save for {delta.total()} route outcomes")
            self.routed[at], self._by[at] = next(iter(delta))
        if self._by.get(at) == "core" and self._derives:
            with self.clock.span("move_on"):
                self._move_on()
        if delta:
            with self.clock.span("read_ahead"):
                self._read_ahead()
        return outcome

    def by(self, at: At) -> str | None:
        """Why the engine did not make this step's save, or None when it did."""
        by = self._by.get(at)
        return READS if by is None else None if by == "core" else by.rpartition(" ")[2]

    def _read_ahead(self) -> None:
        """A service reads the state again half a second after each save (`Route._keep_fresh`). The next save comes sooner
        here, and would else wait for that read, which no person's next save does."""
        from evermatter import save_route

        assert self._route is not None
        owners = {owner for command in save_route.commands() for owner in save_route._PORTED[command]}
        save_route.Route.state(self._route, tuple(sorted(owners)))

    def _move_on(self) -> None:
        """Python derives in a commit of its own (`planned.Transaction._commit`)."""
        between.with_writer(self.vault, planned.move_on)
