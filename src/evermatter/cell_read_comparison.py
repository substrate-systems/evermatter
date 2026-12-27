"""Compare one pair at a time inside a hosted worker."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from . import cloud_cell, read_door, reply_judge, request_budget
from . import read_door_shadow as judge
from .governance.transaction import durable_json
from .read_door_ingress import SAMPLE_PAUSE, Rest

log = logging.getLogger(__name__)

FILE_NAME = cloud_cell.READ_COMPARISON_STATE_NAME
PAGE, RECORDS = read_door.COMMANDS[:2]
COMMANDS = PAGE, RECORDS
_FORMAT = 1
_MAX_STATE_BYTES = 64 << 10
DAY_SECONDS = 86400


class Verdict(StrEnum):
    SAME = "same"
    DIFFERS = "differs"
    SKIPPED = "not_compared"
    HANDED_BACK = "handed_back"


class Class(StrEnum):
    NONE = "none"
    OTHER = "other"
    MOVED = "store_moved"
    MEMORY = "memory"
    LARGE = "too_large"
    INCOMPLETE = "incomplete"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    EXPIRED = "expired"
    ERROR = "error"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    classes: tuple[str, ...] = (Class.NONE,)
    blocks: bool = False

    @property
    def equal(self) -> bool:
        return self.verdict == Verdict.SAME


@dataclass(frozen=True)
class Copy:
    body: bytes | None
    marks: list[str]
    kept_back: dict[str, str] | None = None
    refusal: Class | None = None


def _wire(result, limit: int) -> bytes | None:
    """Bound the retained encoding before joining it."""
    buffer = bytearray()
    for part in json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), sort_keys=True).iterencode(result):
        if len(part) > limit - len(buffer):
            return None
        encoded = part.encode("utf-8")
        if len(encoded) > limit - len(buffer):
            return None
        buffer.extend(encoded)
    return bytes(buffer)


def packet(result: dict[str, Any], marks: list[str]) -> Copy:
    # Feed the shared judge an empty envelope with the released result in its usual field.
    body = _wire({"success": True, "data": result}, read_door.REPLY_BYTES)
    return Copy(body, marks, refusal=Class.LARGE if body is None else None)


def _whole(compared: judge.Compared) -> bool:
    # Shared predicate to extract from read_door_shadow._outcome when its lane lands.
    return judge._outcome(compared, None)[3]  # noqa: SLF001 - use exactly the home's definition


def decide(worker: Copy, engine: Copy, *, moved: bool, delivered: bool, retry: bool = False) -> Decision:
    if worker.body is None:
        return Decision(Verdict.SKIPPED, (worker.refusal or Class.INCOMPLETE,))
    if engine.body is None:
        if engine.refusal == Class.LARGE and not engine.kept_back:
            return Decision(Verdict.SKIPPED, (Class.LARGE,))
        found = judge.handed_back(worker.body, worker.marks, engine.kept_back or {}, rest=True)
        if found is None:
            return Decision(Verdict.HANDED_BACK, (engine.refusal or Class.UNAVAILABLE,))
    else:
        found = judge.compare(worker.body, engine.body, (worker.marks, engine.marks), engine.kept_back, rest=True)
    found = judge.settled(found, moved=moved, marked=True, again=retry, at_once=delivered or retry)
    blocked = judge.forbidding(found.verdict, found.classes)
    if blocked:
        # The judge includes field paths. Only its named blocking classes and a fixed fallback reach disk.
        classes = tuple(sorted({name if name in reply_judge.BLOCKING else Class.OTHER for name in blocked}))
        return Decision(Verdict.DIFFERS, classes, True)
    if moved:
        return Decision(Verdict.SKIPPED, (Class.MOVED,))
    if found.verdict == "same" and _whole(found) and not any(
        mark.startswith(f"{read_door.COLD_TITLES}:") for mark in worker.marks
    ):
        return Decision(Verdict.SAME)
    return Decision(Verdict.SKIPPED, (Class.INCOMPLETE,))


class Counters:
    """Keep local routing decisions and aggregate counts in one atomic state file."""

    def __init__(self, path: Path, image: str, *, clock: Callable[[], float] = time.time):
        self.path = path
        self.image = image
        self.clock = clock
        self.lock = threading.RLock()
        self.blocked: set[str] = set()
        self.qualified: set[str] = set()
        self.failed = False
        self.day = self._today()
        self.counts: Counter[tuple[str, str, str]] = Counter()
        self.previous: Counter[tuple[str, str, str]] = Counter()
        self._load()
        self.routing = frozenset(self.qualified)
        self.published_totals: list[dict[str, str | int]] = []

    def _today(self) -> int:
        return int(self.clock() // DAY_SECONDS)

    @staticmethod
    def _read_counts(rows) -> Counter:
        classes = (*Class, *reply_judge.BLOCKING)
        return Counter({
            (command, verdict, kind): count
            for command, verdict, kind, count in rows
            if command in COMMANDS and verdict in tuple(Verdict)
            and kind in classes and type(count) is int and count > 0
        })

    def _load(self) -> None:
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(_MAX_STATE_BYTES + 1)
            if len(raw) > _MAX_STATE_BYTES:
                return
            data = json.loads(raw)
            if data.get("format") != _FORMAT or data.get("image") != self.image:
                return
            day = data["day"]
            if type(day) is not int or day > self.day:
                return
            counts = self._read_counts(data["counts"])
            previous = self._read_counts(data["previous"])
            qualified, blocked = data["qualified"], data["blocked"]
            if not all(isinstance(items, list) and all(name in COMMANDS for name in items)
                       for items in (qualified, blocked)):
                return
            self.blocked.update(blocked)
            self.qualified.update(name for name in qualified if name not in self.blocked)
            self.day, self.counts, self.previous = day, counts, previous
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return

    def _advance(self) -> None:
        day = self._today()
        if day > self.day:
            self.previous = self.counts if day == self.day + 1 else Counter()
            self.counts = Counter()
            self.day = day

    def _save(self) -> bool:
        def rows(counts):
            return [(*key, count) for key, count in sorted(counts.items())]

        try:
            durable_json(self.path, {
                "format": _FORMAT, "image": self.image, "day": self.day,
                "qualified": sorted(self.qualified), "blocked": sorted(self.blocked),
                "counts": rows(self.counts), "previous": rows(self.previous),
            })
        except OSError as error:
            self.failed = True
            self.routing = frozenset()
            log.warning("cell comparison counters could not be saved: %s", type(error).__name__)
            return False
        return True

    def active(self, command: str) -> bool:
        return command in self.routing

    def closed(self, command: str) -> bool:
        return self.failed or command in self.blocked

    def observe(self, command: str, result: Decision) -> bool:
        with self.lock:
            self._advance()
            if result.blocks:
                self.blocked.add(command)
                self.qualified.discard(command)
                self.routing = frozenset(self.qualified)
            for name in result.classes:
                self.counts[command, result.verdict, name] += 1
            return self._save()

    def activate(self, command: str, *, confirmed: bool = False) -> bool:
        with self.lock:
            if self.failed or (command in self.blocked and not confirmed):
                return False
            self.blocked.discard(command)
            self.qualified.add(command)
            if self._save():
                self.routing = frozenset(self.qualified)
                return True
            self.qualified.discard(command)
            self.blocked.add(command)
            return False

    def daily(self) -> list[dict[str, str | int]]:
        if not self.lock.acquire(blocking=False):
            return self.published_totals
        try:
            self._advance()
            self.published_totals = [
                {"command": command, "verdict": verdict, "class": kind, "count": count}
                for (command, verdict, kind), count in sorted(self.previous.items())
            ]
            return self.published_totals
        finally:
            self.lock.release()


@dataclass
class Pair:
    command: str
    run: Callable[[], tuple[Copy, Copy]] | None
    moment: tuple
    expires: float
    delivered: bool = False
    retry: Callable[[], tuple[Copy, Copy]] | None = None


class Driver:
    """One optional slot. Ingress puts a sample into it and the idle worker judges it."""

    def __init__(self, counters: Counters, *, moment, idle, admits, ready, clock=time.monotonic):
        self.counters = counters
        self.moment = moment
        self.idle = idle
        self.admits = admits
        self.ready = ready
        self.clock = clock
        self.key = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.slot = threading.Lock()
        self.rests = {name: Rest() for name in COMMANDS}
        self.next_sample = 0.0
        self.pending: Pair | None = None

    def distinct(self, arguments: dict[str, Any]) -> bytes | None:
        body = _wire(arguments, read_door.BODY_BYTES)
        return None if body is None else hashlib.blake2b(body, key=self.key, digest_size=32).digest()

    def active(self, command: str) -> bool:
        with self.lock:
            return self.counters.active(command) and self.ready() and self.rests[command].lets_in()

    def engine_finished(self, command: str, reason: str | None) -> None:
        with self.lock:
            self.rests[command].ended(reason)

    def reserve(self, command: str) -> bool:
        with self.lock:
            if (self.clock() < self.next_sample or self.counters.closed(command)
                    or self.rests[command].lasts() or not self.ready()):
                return False
            return self.slot.acquire(blocking=False)

    def enqueue(self, pair: Pair) -> None:
        with self.lock:
            self.pending = pair

    def abandon(self) -> None:
        self.slot.release()

    def drain_sample(self) -> None:
        with self.lock:
            pair = self.pending
            if pair is None or (not self.idle() and self.clock() < pair.expires):
                return
            self.pending = None
        started = self.clock()
        try:
            self.compare(pair)
        finally:
            with self.lock:
                self.next_sample = self.clock() + SAMPLE_PAUSE * (self.clock() - started)
            self.abandon()

    def _run(self, pair: Pair, *, retry: bool = False) -> Decision:
        try:
            if self.clock() >= pair.expires:
                return Decision(Verdict.SKIPPED, (Class.EXPIRED,))
            before = self.moment()
            if not before or before != pair.moment:
                return Decision(Verdict.SKIPPED, (Class.MOVED,))
            if not self.admits():
                self.engine_finished(pair.command, "memory")
                return Decision(Verdict.SKIPPED, (Class.MEMORY,))
            if not self.ready():
                return Decision(Verdict.HANDED_BACK, (Class.UNAVAILABLE,))
            run = pair.retry if retry else pair.run
            worker, engine = run()
            after = self.moment()
            return decide(worker, engine, moved=judge.moved(before, after, None),
                          delivered=pair.delivered and not retry, retry=retry)
        except request_budget.ReadBudgetExhausted:
            return Decision(Verdict.SKIPPED, (Class.TIMEOUT,))
        except Exception as error:  # noqa: BLE001 - optional work never owns an answer
            log.warning("cell comparison ended: %s", type(error).__name__)
            return Decision(Verdict.SKIPPED, (Class.ERROR,))

    def compare(self, pair: Pair) -> Decision:
        result = self._run(pair)
        pair.run = None
        was_active = self.counters.active(pair.command)
        if not self.counters.observe(pair.command, result):
            return Decision(Verdict.SKIPPED, (Class.ERROR,))
        if result.blocks and was_active and pair.delivered and pair.retry is not None and self.idle():
            confirmed = self._run(pair, retry=True)
            if self.counters.observe(pair.command, confirmed) and confirmed.equal:
                self.counters.activate(pair.command, confirmed=True)
        return result


IMAGE_ENV = "EVERMATTER_CELL_IMAGE_DIGEST"
IDLE_SECONDS = 30
_WORKER_RESERVE = 96 << 20
_FOREGROUND_RESERVE = 128 << 20
_current: Worker | None = None
#: What the comparison does in this worker, for the readiness reply. Python answers every read unless it says `running`.
state = "switched_off"


def _sleep_safe() -> bool:
    """Compare only where anonymous memory cannot be swapped out or dumped."""
    import resource

    from . import media_brakes

    try:
        if resource.getrlimit(resource.RLIMIT_CORE)[0] != 0:
            return False
        groups = media_brakes._cgroup_dir(Path("/proc"), Path("/sys/fs/cgroup"))  # noqa: SLF001
        if (groups / "memory.swap.max").read_text().strip() == "0":
            return True
        return len(Path("/proc/swaps").read_text().splitlines()) == 1
    except (OSError, ValueError, media_brakes._Unexpected):  # noqa: SLF001 - same cgroup discovery
        return False


@dataclass(frozen=True)
class PrivateOwner:
    """Scope for one night's copies. It carries no gateway credentials."""

    cell_id: str

    def valid(self, root: Path) -> bool:
        from . import read_engine_client
        from .governance.principal import cloud_owner_binding_matches, effective_principal

        return (cloud_owner_binding_matches(self.cell_id)
                and read_engine_client.principal_frame(root, effective_principal())["unrestricted"])


class Worker:
    def __init__(self, root, traffic, image, engine, serve, cell_id):
        from . import state_paths

        self.root = root
        self.traffic = traffic
        self.engine = engine
        self.serve = serve
        self.owner = PrivateOwner(cell_id)
        self.started = time.monotonic()
        self.stopped = threading.Event()
        self.media_waiting = threading.Event()
        self.paused_until = 0.0
        self.driver = Driver(
            Counters(state_paths.vault_state_dir(root) / FILE_NAME, image),
            moment=self.moment, idle=self.idle, admits=self.admits, ready=self.ready,
        )

    def moment(self) -> tuple:
        from . import read_engine_client, source_corrections, state_paths
        from .collection_store import connection
        from .vault_store import read

        # A revision alone misses a restored snapshot with the same sequence number.
        with read_door.collecting_marks(private=True), state_paths.resolution_scope():
            with read.snapshot(self.root, join_request=False, holder="cell read comparison") as view:
                revision = view.revision
                audit = view.audit_point()
                store_identity = connection.store_path(self.root).stat()
            return (revision, audit, store_identity.st_ino, judge.moment(self.root),
                    read_engine_client.boundary_digest(self.root),
                    read_engine_client.governance_digest(self.root),
                    source_corrections.receipts_stamp(self.root))

    def idle(self, seconds: float = 0) -> bool:
        state = self.traffic.readiness_fields()
        age = state["last_request_age_seconds"]
        return (not self.stopped.is_set() and state["inflight"] == 0
                and (time.monotonic() - self.started if age is None else age) >= seconds)

    def ready(self) -> bool:
        child = self.engine()
        return (not self.stopped.is_set() and not self.media_waiting.is_set()
                and time.monotonic() >= self.paused_until and child is not None and child.ready())

    def admits(self) -> bool:
        from . import media_brakes

        if not _sleep_safe() or self.media_waiting.is_set():
            return False
        child = self.engine()
        budget = _WORKER_RESERVE + _FOREGROUND_RESERVE
        if child is not None:
            budget += max(0, child.memory_bytes - (child.rss_bytes or 0))
        cell = media_brakes.read_cell()
        config = media_brakes.settings(cell=cell)
        return not media_brakes.pressure_exceeded(cell, config) and media_brakes.admits(
            cell, media_brakes.Budget(budget, budget), config,
        )

    def python(self, request: ReadRequest) -> Copy:
        from . import cloud_origin, writer_lease
        from .governance.principal import request_scope

        with (request_scope(request.principal), cloud_origin.bound(request.origin),
              read_door.collecting_marks(private=True) as marks,
              request_budget.bound_to(read_door.COPY_MS / 1000) as budget,
              # Without a checkpoint the store would keep the whole of this short budget for the delivery of a reply.
              request_budget.checking(request_budget.ReadCheckpoint(
                  budget, parent=request_budget.current_checkpoint(), bound_store_reads=True, bound_disclosure=True))):
            if not request.valid(self.root):
                return Copy(None, [], refusal=Class.EXPIRED)
            from .cli_ops import OpError

            try:
                result = writer_lease.invoke_command(request.command, self.root, **request.arguments)
            except OpError as error:
                if error.code == "QUERY_COST_LIMIT":
                    return Copy(None, marks, refusal=Class.LARGE)
                raise
            if isinstance(result, dict) and result.get("diagnostics", {}).get("code") == "QUERY_COST_LIMIT":
                return Copy(None, marks, refusal=Class.LARGE)
            return packet(request.render(result, False), marks)

    def native(self, request: ReadRequest, *, copy: bool, sampled: bool = False) -> tuple[dict | None, read_door.Attempt, Class | None]:
        from . import cloud_origin, read_door_serve
        from .governance.principal import request_scope

        attempt = read_door.Attempt(command=request.command.name, shadow=copy, sampled=sampled)
        seconds = read_door.budget_ms(request.command.name, copy=copy) / 1000
        deadline = time.monotonic() + seconds
        budget = request_budget.current()
        attempt.until = min(deadline, time.monotonic() + budget.remaining()) if budget is not None else deadline
        reason = "engine_unavailable"
        try:
            if not self.ready():
                return None, attempt, Class.UNAVAILABLE
            with request_scope(request.principal), cloud_origin.bound(request.origin):
                proof = request.origin if request.origin is not None else self.owner
                if not request.valid(self.root):
                    reason = "expired"
                    return None, attempt, Class.EXPIRED
                result = self.serve(attempt, request.command, self.root, request.arguments, proof)
        except read_door_serve.Pass as passed:
            reason = passed.reason
            if reason in ("reply_too_large", "compare_too_large"):
                return None, attempt, Class.LARGE
            if reason in ("engine_timeout", "deadline", "late"):
                return None, attempt, Class.TIMEOUT
            return None, attempt, Class.UNAVAILABLE
        except request_budget.ReadBudgetExhausted:
            reason = "deadline"
            return None, attempt, Class.TIMEOUT
        except Exception as error:  # noqa: BLE001 - the worker can still answer
            reason = read_door_serve.fault(error)
            log.warning("cell read engine ended: %s", type(error).__name__)
            return None, attempt, Class.ERROR
        else:
            reason = None
            attempt.served = True
            return result, attempt, None
        finally:
            attempt.reason = reason
            self.driver.engine_finished(request.command.name, reason)

    def engine_copy(self, request: ReadRequest) -> Copy:
        from . import cloud_origin
        from .governance.principal import request_scope

        with (request_scope(request.principal), cloud_origin.bound(request.origin),
              read_door.collecting_marks(private=True)):
            return self._engine_copy(request)

    def _engine_copy(self, request: ReadRequest) -> Copy:
        result, attempt, reason = self.native(request, copy=True)
        if result is None:
            return Copy(None, [], attempt.kept_back, reason)
        marks = [read_door.mark({key: value for key, value in intent.items() if key not in ("client", "request_id")})
                 for intent in attempt.intents]
        found = packet(request.render(result, True), marks)
        return Copy(found.body, found.marks, attempt.kept_back, found.refusal)

    def both(self, request: ReadRequest) -> tuple[Copy, Copy]:
        return self.python(request), self.engine_copy(request)

    async def restart(self) -> bool:
        import asyncio

        engine = self.engine()
        if engine is None:
            return False
        await engine.stop()
        engine.start()
        until = time.monotonic() + engine.ready_seconds
        while not self.ready() and time.monotonic() < until and not self.stopped.is_set():
            await asyncio.sleep(0.1)
        return self.ready()

    async def tick(self) -> None:
        import asyncio

        if self.media_waiting.is_set() and self.idle() and self.driver.slot.acquire(blocking=False):
            try:
                engine = self.engine()
                if engine is not None:
                    await engine.stop()
                self.paused_until = time.monotonic() + 60
                self.media_waiting.clear()
            finally:
                self.driver.abandon()
        if (time.monotonic() >= self.paused_until and self.paused_until
                and not self.media_waiting.is_set() and self.admits()):
            engine = self.engine()
            if engine is not None:
                engine.start()
            self.paused_until = 0
        await asyncio.to_thread(self.driver.drain_sample)


@dataclass(frozen=True)
class ReadRequest:
    command: Any
    arguments: dict
    principal: Any
    origin: Any
    render: Callable[[dict, bool], dict]
    private_owner: PrivateOwner | None = None

    def valid(self, root: Path) -> bool:
        from . import cloud_origin, read_engine_client, reserved_paths

        if self.private_owner is not None:
            admitted = self.private_owner.valid(root)
        else:
            admitted = (self.origin is not None and self.origin.expires is not None
                        and time.time() < self.origin.expires and self.principal.read_view is None
                        and cloud_origin.matches(self.principal)
                        and read_engine_client.principal_frame(root, self.principal)["unrestricted"])
        return admitted and reserved_paths.reserved_preflight(self.command, self.arguments) is None


class Foreground:
    def __init__(self, worker: Worker, request: ReadRequest):
        self.worker = worker
        self.request = request
        self.before = ()
        self.reserved = False
        self.delivered = False
        self.marks: list[str] = []

    def invoke(self, python: Callable[[], Any]) -> Any:
        from . import call_ledger, call_spans, read_door_control

        worker, request = self.worker, self.request
        driver, name = worker.driver, request.command.name
        try:
            if not self.reserved and driver.reserve(name):
                self.reserved = True
                self.before = worker.moment() if worker.admits() else ()
                if not self.before:
                    self.close()
                    worker.driver.engine_finished(name, "memory")
        except (Exception, request_budget.ReadBudgetExhausted) as error:  # noqa: BLE001 - sampling is optional
            self.close()
            log.warning("cell comparison reserve ended: %s", type(error).__name__)
        route = read_door.switch(name) == "on" and driver.active(name)
        if route and not worker.admits():
            driver.engine_finished(name, "memory")
            route = False
        if route:
            result, attempt, _ = worker.native(request, copy=False, sampled=self.reserved)
            call_spans.record_span("cell.core" if attempt.served else f"cell.pass.{attempt.reason}", attempt.elapsed_ms(),
                                   {f"{part}_ms": ms for part, ms in attempt.timings.items()}, covers=True)
            if result is not None:
                self.delivered = True
                call_ledger.note_implementation("core")
                if self.reserved:
                    self.marks = [read_door.mark({
                        key: value for key, value in intent.items() if key not in ("client", "request_id")
                    }) for intent in attempt.intents]
                read_door_control.record_cell_read(worker.root, attempt.intents)
                return result
            call_ledger.note_implementation("fallback")
        self.delivered = False
        if not self.reserved:
            return python()
        with read_door.collecting_marks() as marks:
            self.marks = marks
            return python()

    def released(self, result: Any) -> None:
        if not self.reserved or not isinstance(result, dict):
            return
        try:
            original = packet(result, self.marks)
            worker, request = self.worker, self.request
            delivered = self.delivered

            def compare():
                if delivered:
                    return worker.python(request), original
                return original, worker.engine_copy(request)

            worker.driver.enqueue(Pair(request.command.name, compare, self.before,
                                       time.monotonic() + read_door.SETTLE_SECONDS, delivered,
                                       lambda: worker.both(request)))
            self.reserved = False
        except Exception as error:  # noqa: BLE001 - the reply has already been released
            log.warning("cell comparison capture ended: %s", type(error).__name__)

    def close(self) -> None:
        if self.reserved:
            self.reserved = False
            self.worker.driver.abandon()


def foreground(command, root, arguments, principal, render) -> Foreground | None:
    from . import cloud_origin

    worker = _current
    if (worker is None or command.name not in COMMANDS or read_door.switch(command.name) == "off"
            or command.name == RECORDS and (arguments.get("action") != "query"
                                            or arguments.get("view") is not None
                                            or arguments.get("sql") is not None)):
        return None
    request = ReadRequest(command, dict(arguments), principal, cloud_origin.current(), render)
    try:
        if request.valid(root) and _wire(arguments, read_door.BODY_BYTES) is not None:
            return Foreground(worker, request)
    except (Exception, request_budget.ReadBudgetExhausted) as error:  # noqa: BLE001 - never refuse an ordinary read here
        log.warning("cell comparison admission ended: %s", type(error).__name__)
    return None


def media_needs_memory() -> None:
    if _current is not None:
        _current.media_waiting.set()


def lifespan(inner, root, traffic, cell_id):
    """Run the child, and the comparison beside it when a command asks for one and the image has a name.

    Without the comparison nothing routes a read to the child, so Python answers every read."""
    import asyncio
    import os
    import re
    from contextlib import asynccontextmanager

    from . import cell_read_engine, read_door_serve

    global state

    serving = cell_read_engine.lifespan(inner, root)
    image = os.environ.get(IMAGE_ENV) or ""
    if serving is inner:
        state = "no_engine"
    elif all(read_door.switch(command) == "off" for command in COMMANDS):
        state = "switched_off"
    elif re.fullmatch(r"sha256:[0-9a-f]{64}", image) is None:
        # A qualification belongs to one image, so none can be earned without its name.
        state = "no_image"
    else:
        state = "stopped"
    if state != "stopped":
        return serving

    @asynccontextmanager
    async def run(server):
        global _current, state
        async with serving(server) as served:
            worker = Worker(root, traffic, image, lambda: cell_read_engine._running, read_door_serve.serve_cell, cell_id)
            _current, state = worker, "running"
            try:
                async with asyncio.TaskGroup() as group:
                    group.create_task(_work(worker))
                    try:
                        yield served
                    finally:
                        worker.stopped.set()
            finally:
                _current, state = None, "stopped"

    return run


async def _work(worker: Worker) -> None:
    import asyncio

    from .cell_read_night import Night

    night = Night(worker)
    while not worker.stopped.is_set():
        try:
            await worker.tick()
            await night.tick()
        except request_budget.ReadBudgetExhausted:
            pass
        except Exception as error:  # noqa: BLE001 - keep the optional task out of service readiness
            log.warning("cell comparison tick ended: %s", type(error).__name__)
        await asyncio.sleep(0.1)


def daily_totals() -> dict[str, list] | None:
    worker = _current
    return None if worker is None else {"totals": worker.driver.counters.daily()}
