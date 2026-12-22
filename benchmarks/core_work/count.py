"""Counts each case of one fixture on one built vault, in its own process, through the public door.

The checker and the cases come from the revision that holds this file. The product is whichever `evermatter` the
import path names, which is how the gate counts the base and the head with one counter.
"""

from __future__ import annotations

from . import counter
from .judge import AGREE

CLOCK, COUNTER = counter.Clock(), counter.Counter()  # before the product is imported

import argparse  # noqa: E402
import asyncio  # noqa: E402
import gc  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402
from collections.abc import Sequence  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

from read_conformance import coordinator, environment, serve, translate, volatile  # noqa: E402
from read_conformance.cases import Case, load  # noqa: E402

SLOWER = 20  # how much slower the product's clocks run while a call is counted
WARM_CALLS = 3
WINDOWS = 12  # a case is settled when AGREE of at most this many counts lie within the tolerance
TOLERANCE = 0.005


def settled(counts: Sequence[int], agree: int = AGREE, tolerance: float = TOLERANCE) -> int | None:
    """The middle of the lowest ``agree`` counts that lie within ``tolerance`` of each other, or None.

    A pass that starts within a call adds to some counts and takes from none, so the lowest group is the call's own work.
    """
    ordered = sorted(counts)
    for first in range(len(ordered) - agree + 1):
        group = ordered[first:first + agree]
        if group[-1] - group[0] <= tolerance * group[0]:
            return group[agree // 2]
    return None


def _comparable(outcome: Any) -> Any:
    return volatile.normalise(outcome.envelope())


def _command(tool: str, arguments: dict[str, Any]) -> str:
    """The command that serves a public call, which is the name that the scope table uses."""
    from evermatter import commands, public_surface

    if tool in public_surface.PASSTHROUGH_COMMANDS.values():
        return tool
    command, _ = public_surface.public_surface().resolve(
        tool, arguments, commands.product_commands_for("mcp"), strict=False, passthrough=frozenset())
    return command.name


async def count_case(door: Any, case: Case, planner: counter.Planner) -> dict[str, Any]:
    try:
        tool, arguments = translate.public_call(case)
    except translate.Refused:
        tool, arguments = case.tool, case.args
    CLOCK.slow(1)
    for _ in range(WARM_CALLS):
        normal = await door.call(tool, arguments)
    expected = _comparable(normal)
    CLOCK.slow(SLOWER)
    counts, different, statements, seen = [], 0, {}, []
    gc.collect()
    gc.disable()
    try:
        for _ in range(WINDOWS):
            COUNTER.start()
            try:
                outcome = await door.call(tool, arguments)
            finally:
                places, ran = COUNTER.stop()
            if _comparable(outcome) != expected:
                different += 1  # not the work of the normal reply
                continue
            seen.append(places)
            if not counts or places.total() < min(counts):
                statements = ran
            counts.append(places.total())
            if settled(counts) is not None:
                break
    finally:
        gc.enable()
        CLOCK.slow(1)
    row = {"op": case.op, "tool": tool, "count": settled(counts), "counts": counts, "different_replies": different,
           "refused": normal.error, "scans": planner.scans(statements),
           # The least of all calls: a pass that only some calls meet is not the call's own.
           "places": {place: min(places[place] for places in seen) for place in (seen[0] if seen else ())}}
    try:
        row["command"] = _command(tool, arguments)
    except Exception:  # noqa: BLE001 - a call that the door refuses has no command, and its case still has a count
        row["command"] = None
    return row


async def run(work: Path, cases: Sequence[Case], out: Path) -> None:
    environment.isolate(work)
    with coordinator.store_mode(work):
        os.environ["EVERMATTER_WRITER_LEASE_TTL"] = "3600"  # a slow count must not lose its lease
        async with serve.Door(work / "vault", initialise=False) as door:
            warm = await door.warm()
            if not all(warm.values()):
                raise RuntimeError(f"the vault did not finish its warm-up: {warm}")
            planner = counter.Planner(COUNTER.temporary)
            rows = {}
            for case in cases:
                rows[case.id] = await count_case(door, case, planner)
            out.write_text(json.dumps({"cases": rows, "unplanned": planner.unplanned}, indent=1, sort_keys=True), encoding="utf-8")
            sys.stdout.flush()
            os._exit(0)  # the product's service threads do not end with the door


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="core_work.count")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args(argv)
    cases = [case for case in load(arguments.cases) if case.fixture == arguments.fixture]
    asyncio.run(run(arguments.work.resolve(), cases, arguments.out.resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
