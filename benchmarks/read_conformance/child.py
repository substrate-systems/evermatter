"""One fixture's run, in its own process: build the vault, serve every case in Python and in the engine.

The process isolates its state before it imports the product, serves each case through the public door
as the oracle, asks the engine the same case at the same store revision, and writes one raw result per
case. Scoring happens in the parent, which never loads the product's state. Exiting ends every thread
and service this process started.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import resource
import sys
import time
from collections.abc import Sequence
from contextlib import AsyncExitStack, nullcontext
from pathlib import Path
from typing import Any

from . import environment
from .cases import Case, load

PYTHON_CALL_SECONDS = 120.0
# The engine's own answer when no store exists to pin: the window cannot open, so nothing is asked.
NO_STORE = {"status": "fallback", "reason": "no_store", "reply": None, "records": [], "intents": [],
            "revision": None, "timings": {}}


def _grouped(intents: list[Any]) -> dict[str, list[Any]]:
    """An engine's intents as sink to rows, the shape the recorder reports Python's in."""
    sinks: dict[str, list[Any]] = {}
    for intent in intents:
        if isinstance(intent, dict) and isinstance(intent.get("sink"), str):
            sinks.setdefault(intent["sink"], []).append(intent.get("row"))
        else:
            sinks.setdefault("unclassified", []).append(intent)
    return sinks


async def _serve_case(door: Any, engine: Any, recorder: Any, store: Path, case: Case) -> dict[str, Any]:
    from . import engine as engine_module
    from . import translate

    row: dict[str, Any] = {"id": case.id, "op": case.op, "fixture": case.fixture, "principal": case.principal}
    leaf: dict[str, Any] | None = None
    try:
        tool, arguments = translate.public_call(case)
        leaf = translate.leaf_arguments(tool, arguments)
        row["translated"] = {"tool": tool, "leaf": leaf}
    except translate.Refused as refusal:
        tool, arguments = case.tool, case.args
        row["translated"] = {"refused": {"code": refusal.code, "message": str(refusal)}}
    before = engine_module.revision(store)
    # The engine goes first: it writes nothing, and Python's read moves heat that the next ask would see.
    if leaf is None or engine is None:
        row["engine"] = None
    elif not store.exists():
        row["engine"] = NO_STORE
    else:
        row["engine"] = engine.ask(case.op, leaf, case.principal).wire()
    recorder.delta()
    started = time.perf_counter()
    try:
        outcome = await asyncio.wait_for(door.call(tool, arguments), PYTHON_CALL_SECONDS)
        row["python"] = {**outcome.envelope(), "intents": recorder.delta()}
    except Exception as error:  # noqa: BLE001 - a case the oracle cannot serve is a visible outcome, not a crash
        row["python"] = {"crash": f"{type(error).__name__}: {str(error)[:300]}", "intents": recorder.delta()}
    row["python"]["seconds"] = round(time.perf_counter() - started, 4)
    row["revision"] = {"before": before, "after": engine_module.revision(store)}
    if row["engine"] is not None:
        row["engine"]["intents"] = _grouped(row["engine"]["intents"])
    return row


async def run(arguments: argparse.Namespace) -> int:
    from evermatter import state_paths

    from . import coordinator, fixtures, intents, serve

    work = Path(arguments.workdir)
    vault = Path(arguments.vault) if arguments.vault else work / "vault"
    environment.isolate(work, Path(arguments.state_root) if arguments.state_root else None, arguments.profile)
    cases = load(Path(arguments.cases), arguments.fixture)
    cases = [case for case in cases if arguments.fixture is None or case.fixture == arguments.fixture]
    if arguments.limit:
        cases = cases[: arguments.limit]
    async with AsyncExitStack() as stack:
        if not arguments.vault and fixtures.FIXTURES[arguments.fixture].mode == fixtures.STORE:
            stack.enter_context(coordinator.store_mode(work))
        door = await stack.enter_async_context(serve.Door(vault, initialise=not arguments.vault))
        if arguments.fixture and not arguments.vault:
            await fixtures.build(door.call, arguments.fixture)
        warm = await door.warm()
        store = state_paths.vault_state_dir(vault) / "collections.sqlite"
        locations = environment.locations(work, Path(arguments.state_root) if arguments.state_root else None)
        recorder = intents.Recorder({
            "state": state_paths.vault_state_dir(vault), "log": locations.log_dir, "ledger": locations.ledger_dir,
            "governance": vault / "_Governance",
        })
        from . import engine as engine_module

        context = engine_module.Engine(Path(arguments.engine), store) if arguments.engine else nullcontext()
        with context as engine, Path(arguments.out).open("w", encoding="utf-8") as out:
            for case in cases:
                result = await _serve_case(door, engine, recorder, store, case)
                out.write(json.dumps(result, sort_keys=True, ensure_ascii=False) + "\n")
                out.flush()
    # The child's own high-water mark, in MiB (ru_maxrss is KiB on Linux): what a profile costs in memory.
    peak_mib = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    print(json.dumps({"fixture": arguments.fixture, "profile": arguments.profile, "cases": len(cases), "warm": warm,
                      "peak_rss_mib": peak_mib}))
    return 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="read_conformance child")
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--fixture")
    parser.add_argument("--vault")
    parser.add_argument("--state-root")
    parser.add_argument("--profile", choices=environment.PROFILES, default=environment.LEXICAL)
    parser.add_argument("--engine")
    parser.add_argument("--limit", type=int)
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
