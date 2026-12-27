"""Time the engine's saves beside Python's on a copy of a real store, and print times and sizes only.

Both are asked through the service's own door, as `save_route` serves it with a command's setting on and off. Each pair
is one page, drawn by a fixed seed, with two remarks of one length, or two new recaps, and the two take turns to be
first, so that the caches and the machine's load favour neither. The copy keeps what is saved and takes on this run as
its owner, so give the run a copy that may be thrown away. Nothing of the store is printed: no text, title, path or id,
and a refusal by its name alone.

A machine that is busy with other work times that work. So the run measures how long a thread of its own waits for a
processor, before it starts and around each pair. A pair beside too much of it is counted apart, and the run gives up
rather than report what it cannot tell.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sqlite3
import statistics
import sys
import time
import traceback
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from .cli import RunError, _child, _copy_store
from .sources import START

_SEED = 20
_CORE, _PYTHON = "core", "python"
_COMMANDS = ("add_observation", "save_episode")
#: What a pair says about the engine's limits rather than about its input: the save still counts, with Python's part.
_GIVEN_BACK = ("deadline", "boundary_busy", "turn_busy", "engine_timeout")
#: How long the store may take to finish what a save left to it, before the next save starts anyway.
_SETTLE_SECONDS = 20.0
#: How the reason of a save that nobody made begins, and how long the service gets before the next try.
_NO_SAVE, _AGAIN_SECONDS = "no save", 3.0
_TITLES = {
    "call": "the save as its caller sees it",
    "turn": "engine: holding the store", "turn_cpu": "engine: the same, in processor time",
    "derive": "engine: deriving, while it holds the store", "wait": "engine: waiting for the store",
    "wall": "engine: its whole answer", "cpu": "engine: the same, in processor time",
    "queued": "engine: ready, but without a processor", "ask": "service: from the question to the engine's answer",
    "state": "service: stating the vault", "asks": "service: how often it asked (a number, no time)", "boundary": "service: holding the vault's boundary",
    "longest": "service: its longest transaction in the call", "held": "service: all its transactions in the call",
    "after": "service: its transactions after the answer", "service_cpu": "service: processor time in the call",
    "service_queued": "service: the same, added up over its threads", "load": "the machine's load over the last minute",
}
_MIB = 1024 * 1024
#: The share of its time that a thread may wait for a processor. Above it a save's time says more of other programs.
_CROWDED = 0.2
#: How long the machine gets to become quiet before the first pair, and how many crowded pairs in a row end the run.
_PATIENCE_SECONDS, _CROWDED_PAIRS = 180.0, 8
#: How long an open copy waits for the word to start.
_GO_SECONDS = 1200.0


class TooLoaded(Exception):
    """The machine is too busy with other programs for a time to mean anything."""


Times = dict[str, float]


def _queued(process: int) -> dict[str, float]:
    """How long each thread of a process was ready to run and had no processor, in ms."""
    found = {}
    for thread in Path(f"/proc/{process}/task").iterdir():
        try:
            found[thread.name] = int((thread / "schedstat").read_text(encoding="ascii").split()[1]) / 1e6
        except (OSError, IndexError):  # the thread ended
            continue
    return found


def _crowding() -> float:
    """The share of its time that this thread waits for a processor, over a short piece of work."""
    stat = Path("/proc/thread-self/schedstat")
    ran, waited, _slices = map(int, stat.read_text(encoding="ascii").split())
    until = time.thread_time() + 0.05
    while time.thread_time() < until:
        pass
    ran_now, waited_now, _slices = map(int, stat.read_text(encoding="ascii").split())
    return (waited_now - waited) / max(ran_now - ran + waited_now - waited, 1)


async def _room() -> None:
    """Return once the machine leaves this run a processor whenever it asks for one."""
    until, seen = time.monotonic() + _PATIENCE_SECONDS, [_crowding() for _ in range(5)]
    while statistics.median(seen[-5:]) > _CROWDED:
        if time.monotonic() > until:
            raise TooLoaded(f"over {_PATIENCE_SECONDS:.0f} s a thread waited {statistics.median(seen):.0%} of its time for a "
                            f"processor (load {os.getloadavg()[0]:.0f}, {os.cpu_count()} processors)")
        await asyncio.sleep(1)
        seen.append(_crowding())


def _since(before: dict[str, float], now: dict[str, float]) -> float:
    return sum(value - before.get(name, 0.0) for name, value in now.items())


def _deriving(store: Path) -> bool:
    """Whether the store still has pages to derive; one that failed is not waited for. Rendering is no part of a save."""
    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT EXISTS (SELECT 1 FROM store_derivation_queue WHERE failed_code IS NULL)").fetchone()[0] == 1


class _Door:
    """The service's door, with the engine behind `save_route`, and what one save took on each side."""

    def __init__(self, door: Any, vault: Path, store: Path, log: Path) -> None:
        from evermatter import mutation_lock, save_door, save_protocol, save_route, writer_lease
        from evermatter.collection_store import connection

        from .served import Core

        self.door, self.store, self.log, self.read = door, store, log, 0
        self.core = core = Core(store)
        manager = writer_lease.get_manager()
        boundary = manager._mutation_coordinator_for(vault)
        core._boundary = save_protocol.Boundary(
            lock=boundary.lock_path, waiters=mutation_lock._waiters_lock_path(boundary.lock_path),
            holder=boundary.metadata_path,
            generation=writer_lease._commit_generation_path(manager.config.state_dir, vault))
        self.asked: list[tuple[float, Any, dict[str, Any]]] = []
        self.stated: list[float] = []
        self.transactions: list[tuple[float, float]] = []
        ask, stated, transactions = core.client.save, self.stated, self.transactions

        class Route(save_route.Route):
            def grant(self, manager: Any) -> dict[str, Any]:
                save_door.serve(vault, core)
                return core.grant(manager)

            def state(
                self, owners: tuple[str, ...], asked: Iterable[str] = (), files: object = None, *,
                seconds: float | None = None,
            ) -> dict[str, dict[str, Any]]:
                began = time.perf_counter()
                try:
                    return super().state(owners, asked, files, seconds=seconds)
                finally:
                    stated.append((time.perf_counter() - began) * 1000)

            def with_places(
                self, held: dict[str, Any], asked: Iterable[str], *, seconds: float | None = None,
            ) -> dict[str, Any] | None:
                began = time.perf_counter()
                try:
                    return super().with_places(held, asked, seconds=seconds)
                finally:
                    stated.append((time.perf_counter() - began) * 1000)

        def asking(*arguments: Any, **options: Any) -> Any:
            began = time.perf_counter()
            reply = ask(*arguments, **options)
            self.asked.append(((time.perf_counter() - began) * 1000, reply, options["state"]))
            return reply

        self.route = route = Route(vault, core.client.socket_path)
        route.client, core.client.save = core.client, asking
        save_route._route = lambda _root: route
        save_route._ROUTES[vault] = route
        transaction = connection.WriterConnection.transaction

        @contextmanager
        def timed(writer: Any, **options: Any) -> Iterator[Any]:
            with transaction(writer, **options) as conn:
                began = time.perf_counter()
                yield conn
            transactions.append((began, time.perf_counter()))

        connection.WriterConnection.transaction = timed
        save_route._OPEN = tuple(save_route.commands())  # the commands that a release still keeps in the service too
        os.environ["EVERMATTER_SAVE_AUDIT"] = "on"
        self.setting = lambda command, value: os.environ.update({f"{save_route.SETTING_PREFIX}{command.upper()}": value})
        for command in _COMMANDS:
            self.setting(command, "on")

    async def settled(self) -> bool:
        """Wait until the store derived what the last save left to it, and the route read its state again."""
        until = time.monotonic() + _SETTLE_SECONDS
        await asyncio.sleep(1.5)
        while busy := await asyncio.to_thread(_deriving, self.store) or self.route._stale.is_set():
            if time.monotonic() > until:
                break
            await asyncio.sleep(0.2)
        return not busy

    async def save(self, by: str, command: str, arguments: dict[str, Any]) -> tuple[Times, str | None]:
        """What the save took, and why the engine did not make it, or why nobody did."""
        from .served import made

        self.setting(command, "on" if by == _CORE else "off")
        self.asked.clear(), self.stated.clear(), self.transactions.clear(), self._row()
        engine, spent = self.core._process.pid, time.process_time()
        waited, waited_here, counted = _queued(engine), _queued(os.getpid()), made()
        began = time.perf_counter()
        outcome = await self.door.call(command, arguments)
        ended = time.perf_counter()
        times = {"call": (ended - began) * 1000, "service_cpu": (time.process_time() - spent) * 1000,
                 "service_queued": _since(waited_here, _queued(os.getpid())), "load": os.getloadavg()[0]}
        self.setting(command, "on")
        code = outcome.reply.get("error") if isinstance(outcome.reply, dict) else None
        if outcome.error or code:
            return times, f"{_NO_SAVE}: {code.get('code') if isinstance(code, dict) else 'an error'}"
        await self.settled()
        spans = list(self.transactions)
        if inside := [(end - start) * 1000 for start, end in spans if start < ended]:
            times |= {"longest": max(inside), "held": sum(inside)}
        times["after"] = sum((end - start) * 1000 for start, end in spans if start >= ended)
        if by == _PYTHON:
            if (held := self._row()) is not None:
                times["boundary"] = held
            return times, None
        times["queued"] = _since(waited, _queued(engine))
        # The state is read before each question; what was read later is for the next save.
        times["state"] = sum(self.stated[:max(len(self.asked), 1)])
        if not self.asked:
            passed = made() - counted
            return times, "; ".join(name.rpartition(" ")[2] for name in passed) or "not counted"
        times |= {"asks": len(self.asked), "ask": sum(took for took, _reply, _state in self.asked)}
        for _took, reply, _state in self.asked:
            for name, value in reply.timings.items():
                times[name.removesuffix("_ms")] = times.get(name.removesuffix("_ms"), 0.0) + value
        return times, reply.reason

    def _row(self) -> float | None:
        """How long the last save since the last look held the vault's boundary, as the service's own journal says."""
        try:
            with (self.log / "mutations.jsonl").open(encoding="utf-8") as stream:
                stream.seek(self.read)
                rows = [json.loads(line) for line in stream]
                self.read = stream.tell()
        except FileNotFoundError:
            return None
        return next((row["boundary_hold_ms"] for row in reversed(rows) if row["outcome"] == "committed"), None)


class _Found:
    """The pairs of one command."""

    def __init__(self) -> None:
        self.times: dict[str, dict[str, list[float]]] = {_CORE: defaultdict(list), _PYTHON: defaultdict(list)}
        self.pairs = 0
        self.given_back: list[tuple[str, Times]] = []
        self.left_out: Counter[str] = Counter()
        #: The pairs beside too much other work, with why the engine gave its save back, if it did.
        self.crowded: list[str | None] = []

    def add(self, pair: dict[str, tuple[Times, str | None]]) -> None:
        self.pairs += 1
        for by, (times, reason) in pair.items():
            if reason in _GIVEN_BACK:
                self.given_back.append((reason, times))
                times = {"call": times["call"], "load": times["load"]}
            for name, value in times.items():
                self.times[by][name].append(value)


def _pages(store: Path) -> list[str]:
    """The notes of the copy, in an order that the seed gives."""
    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
        pages = [path for (path,) in conn.execute(
            "SELECT path FROM identities WHERE status = 'valid' AND '/' || path LIKE '%/Notes/%' ORDER BY path")]
    random.Random(_SEED).shuffle(pages)
    return pages


def _arguments(command: str, number: int, turn: int, pages: Sequence[str]) -> dict[str, Any]:
    text = f"An invented remark number {number:04d}{'ab'[turn]}, which only measures a save"
    if command == "add_observation":
        return {"note": pages[number], "category": "finding", "text": text,
                "unlinked_reason": "An invented remark stands alone."}
    return {"subject": f"Invented subject {number:04d}{'ab'[turn]}", "summary": text,
            "worked_on": ["Counted the invented ropes"], "decided": ["The ropes hang by length"]}


async def _pairs(door: _Door, saves: int, first: int, until: float) -> dict[str, _Found]:
    found, pages = {command: _Found() for command in _COMMANDS}, _pages(door.store)
    # The engine's comes first, so that nothing has read the state for it. Python's own saves are refused after a start
    # until the service has read the pages.
    for turn, by in enumerate((_CORE, _PYTHON)):
        for number in range(first + 5000, first + 9999):
            times, reason = await door.save(by, "save_episode", _arguments("save_episode", number, turn, pages))
            print(f"the first save after the start by {by}: {reason or 'made'}, " + ", ".join(
                f"{name} {times[name]:.0f}" for name in ("call", "state", "asks", "ask", "turn") if name in times), flush=True)
            if not (reason or "").startswith(_NO_SAVE) or time.monotonic() > until:
                break
            await asyncio.sleep(_AGAIN_SECONDS)
    await _room()
    in_a_row = 0
    for command, left in zip(_COMMANDS, range(len(_COMMANDS), 0, -1), strict=True):
        one, ends = found[command], time.monotonic() + (until - time.monotonic()) / left
        for number in range(first, len(pages)):
            if one.pairs >= saves or time.monotonic() > ends:
                break
            pair: dict[str, tuple[Times, str | None]] = {}
            crowded = [_crowding()]
            for turn, by in enumerate((_CORE, _PYTHON) if number % 2 else (_PYTHON, _CORE)):
                pair[by] = times, reason = await door.save(by, command, _arguments(command, number, turn, pages))
                crowded.append(_crowding())
                if reason is not None and reason not in _GIVEN_BACK:
                    one.left_out[f"{by}: {reason}"] += 1
                    break
            else:
                in_a_row = in_a_row + 1 if (busy := statistics.mean(crowded) > _CROWDED) else 0
                if busy:
                    one.crowded.append(pair[_CORE][1])
                else:
                    one.add(pair)
            # At once, so that a run which something ends keeps the pairs that it made.
            print(f"{command} {number}, waiting {statistics.mean(crowded):.0%}: " + "; ".join(
                f"{by} {reason or 'saved'} " + ", ".join(f"{name} {times[name]:.0f}" for name in ("call", "turn", "load") if name in times)
                for by, (times, reason) in pair.items()), flush=True)
            if any((reason or "").startswith(_NO_SAVE) for _times, reason in pair.values()):
                await asyncio.sleep(_AGAIN_SECONDS)
            if in_a_row >= _CROWDED_PAIRS:
                print(f"too loaded to measure: the last {in_a_row} pairs all ran beside too much other work", flush=True)
                return found
    return found


async def _told(go: Path | None) -> None:
    """Wait for the file that says that the machine is free for this run."""
    until = time.monotonic() + _GO_SECONDS
    while go is not None and not go.exists():
        if time.monotonic() > until:
            raise RunError(f"nobody said go within {_GO_SECONDS:.0f} s")
        await asyncio.sleep(1)


async def _measure(
    work: Path, vault: Path, state_root: Path, saves: int, first: int, seconds: float, ends: float, open_by: float,
    go: Path | None,
) -> dict[str, _Found]:
    from read_conformance import environment

    from .child import OPENING_SECONDS, NotQuiet, _owed, _places, _quiet, _served
    from .image import Camera
    from .order import Order

    order, began = Order(), time.monotonic()
    # As a server runs: without the pages in memory each of Python's saves would read them all again.
    async with _served(work, vault, state_root, order, build=False, resident=True) as door:
        warmed = await door.warm(min(180.0, (open_by - time.time()) / 3))
        print(f"warm after {time.monotonic() - began:.0f} s: {warmed}", flush=True)
        places, store = _places(work, vault)
        try:
            await _quiet(Camera(places, store), store, vault, order, min(OPENING_SECONDS, open_by - time.time()))
        except NotQuiet:
            if time.time() < open_by:
                raise
            print(f"measured beside work that the copy still does for itself: {_owed(store, vault, order)}", flush=True)
        print(f"open and quiet after {time.monotonic() - began:.0f} s{'' if go is None else ', waiting for the word to start'}",
              flush=True)
        await _told(go)
        timed = _Door(door, vault, store, environment.locations(work).log_dir)
        try:
            found = await _pairs(timed, saves, first, time.monotonic() + min(seconds, ends - time.time()))
            now, most = timed.core.memory()
            sizes = {name: len(json.dumps(part, ensure_ascii=False).encode()) / _MIB
                     for name, part in (timed.asked[-1][2] if timed.asked else {}).items()}
            print(f"the engine's memory: {now / _MIB:.0f} MiB now, {most / _MIB:.0f} MiB at most; stated with the last "
                  f"save: {sum(sizes.values()):.1f} MiB")
            return found
        finally:
            timed.core.close()


def _shares(values: Sequence[float]) -> str:
    ordered = sorted(values)
    late = statistics.quantiles(ordered, n=20, method="inclusive")[18] if len(ordered) > 1 else ordered[0]
    return f"{len(ordered):4}{statistics.median(ordered):10.1f}{late:10.1f}{ordered[-1]:10.1f}"


def _report(found: dict[str, _Found]) -> None:
    for command, one in found.items():
        print(f"\n{command}: {one.pairs} pairs, in ms\n{'':50}{_CORE + ': n, p50, p95, max':>36}{_PYTHON + ': n, p50, p95, max':>36}")
        for name, title in _TITLES.items():
            cells = [_shares(one.times[by][name]) if one.times[by].get(name) else "" for by in (_CORE, _PYTHON)]
            if any(cells):
                print(f"  {title:48}{cells[0]:>36}{cells[1]:>36}")
        print(f"  given back to Python by the engine: {len(one.given_back)} of {one.pairs}")
        for reason, times in one.given_back:
            print(f"    {reason}: " + ", ".join(f"{name} {times.get(name, 0):.0f}" for name in ("wall", "cpu", "queued", "load")))
        print(f"  left out, for the input: {dict(one.left_out)}")
        print(f"  left out, beside too much other work: {len(one.crowded)} pairs, of which given back: "
              f"{dict(Counter(reason for reason in one.crowded if reason))}")


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="write_conformance.timed", description=__doc__)
    parser.add_argument("--vault", type=Path, required=True, help="the copy's vault, never a live one")
    parser.add_argument("--state-root", type=Path, required=True, help="the copy's state root, which holds its store")
    parser.add_argument("--work", type=Path, required=True, help="a new folder for the run's own files")
    parser.add_argument("--taken-on", action="store_true", help="an earlier run with this --work took the copy on already")
    parser.add_argument("--go", type=Path, help="open the copy, and measure only once this file exists")
    parser.add_argument("--saves", type=int, default=30, help="how many pairs of each command")
    parser.add_argument("--seconds", type=float, default=1500.0, help="start no pair after the pairs took this long")
    parser.add_argument("--ends", type=float, default=float("inf"), help="start no pair after this time, in seconds since 1970")
    parser.add_argument("--open-by", type=float, default=float("inf"), help="measure from this time on, also while the copy "
                        "still does work of its own, in seconds since 1970")
    parser.add_argument("--first", type=int, default=0, help="the first pair's number, on a copy where an earlier run saved")
    args = parser.parse_args(argv)
    vault, state_root, work = args.vault.resolve(), args.state_root.resolve(), args.work.resolve()
    # A busy service answers a save that waits, and makes it later. Here each caller waits for its save.
    os.environ["EVERMATTER_BUSY_INTAKE_AFTER_SECONDS"] = "600"
    try:
        _copy_store(vault, state_root)
        work.mkdir(parents=True, exist_ok=args.taken_on)
        os.dup2(os.open(work / "service.log", os.O_WRONLY | os.O_CREAT, 0o600), 2)  # what the service says can quote the store
        place, began = ["--work", str(work / "run"), "--vault", str(vault), "--state-root", str(state_root)], time.monotonic()
        if not args.taken_on:
            _child([*place, "--admit", "--first", str(int(time.time() - START.timestamp()) + 1)], work / "admit.log", "0")
            print(f"taken on in {time.monotonic() - began:.0f} s", flush=True)
        found = asyncio.run(_measure(work / "run", vault, state_root, args.saves, args.first, args.seconds, args.ends,
                                     args.open_by, args.go))
    except TooLoaded as error:
        print(f"too loaded to measure: {error}")
        return 3
    except RunError as error:
        print(f"write_conformance.timed: {str(error).splitlines()[0]}")
        return 2
    except Exception as error:  # noqa: BLE001 - its message can quote the store, so only its kind and place are printed
        *_outer, last = traceback.extract_tb(error.__traceback__)
        print(f"write_conformance.timed: {type(error).__name__} in {last.name}, {Path(last.filename).name}:{last.lineno}")
        return 1
    _report(found)
    return 0 if all(one.times[_CORE].get("turn") for one in found.values()) else 1


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)  # a daemon thread of the product must not hold the run up
