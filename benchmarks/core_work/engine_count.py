"""Counts the engine's instructions for each case that it serves, SQLite included, with Callgrind.

Each case runs the engine twice under Callgrind: once with one ask and once with more. The difference leaves out
the start of the process, the opening of the store and the first ask's cold caches. A worker holds the vault
meanwhile, because the engine reads only through a gate that a worker keeps open.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from types import ModuleType
from typing import Any

from read_conformance import coordinator, environment, serve, translate, volatile
from read_conformance.cases import Case, load

from . import vaults

ASKS = 10
SERVED = "served"
_TOTAL = re.compile(r"^(?:totals|summary): (\d+)", re.M)

Start = Callable[[Path], Any]  # an engine's command to a running engine, as a context manager


def _module(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("core_work_asker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _under_callgrind(binary: Path, valgrind: str, folder: Path) -> tuple[Path, Path]:
    """A command that runs the engine under Callgrind, and the file it leaves the count in."""
    counted = folder / "callgrind.out"
    command = folder / "engine"
    command.write_text(
        f"#!/bin/sh\nexec {valgrind} --tool=callgrind --quiet --callgrind-out-file={shlex.quote(str(counted))} "
        f'{shlex.quote(str(binary))} "$@"\n', encoding="utf-8")
    command.chmod(0o755)
    return command, counted


def _comparable(answer: Any) -> tuple[str, Any]:
    return answer.status, volatile.normalise({"reply": answer.reply})


def _instructions(start: Start, binary: Path, valgrind: str, op: str, arguments: dict[str, Any], asks: int) -> tuple[int, list[Any]]:
    with tempfile.TemporaryDirectory(prefix="core-work-") as folder:
        command, counted = _under_callgrind(binary, valgrind, Path(folder))
        with start(command) as running:
            answers = [_comparable(running.ask(op, arguments)) for _ in range(asks)]
        return int(_TOTAL.search(counted.read_text(encoding="utf-8", errors="replace")).group(1)), answers


def count_case(asking: ModuleType, start: Start, binary: Path, valgrind: str, case: Case) -> tuple[dict[str, Any] | None, str]:
    """The row of one warm ask, or None and the engine's reason for a case that it does not serve."""
    if case.principal != "owner":
        return None, "not the owner"
    try:
        arguments = asking.arguments(case)
    except translate.Refused:
        return None, "refused by the door"
    with start(binary) as running:
        for _ in range(2):
            normal = running.ask(case.op, arguments)
    if normal.status != SERVED:
        return None, str(normal.reason)
    one, _ = _instructions(start, binary, valgrind, case.op, arguments, 1)
    more, answers = _instructions(start, binary, valgrind, case.op, arguments, 1 + ASKS)
    different = sum(answer != _comparable(normal) for answer in answers)
    return {"op": case.op, "count": None if different else (more - one) // ASKS, "different_replies": different, "scans": {}}, SERVED


async def run(work: Path, cases: Sequence[Case], binary: Path, asker: Path, valgrind: str, out: Path) -> None:
    environment.isolate(work)
    from evermatter import runtime_state, state_paths

    vault = work / "vault"
    store = state_paths.vault_state_dir(vault) / "collections.sqlite"
    (work / "runtime").mkdir(mode=0o700, exist_ok=True)
    runtime_state.worker_directory = lambda *_, **__: work / "runtime"  # where a supervised worker keeps its gate
    with coordinator.store_mode(work):
        os.environ["EVERMATTER_WRITER_LEASE_TTL"] = "3600"  # a slow count must not lose its lease
        async with serve.Door(vault, initialise=False) as door:
            warm = await door.warm()
            if not all(warm.values()):
                raise RuntimeError(f"the vault did not finish its warm-up: {warm}")
            asking = _module(asker)
            wanted = [replace(case, args=vaults.nested(case.args)) if (vault / vaults.NESTED_ROOT).is_dir() else case for case in cases]

            def start(command: Path) -> Any:
                return asking.Asker(command, store, vault)

            with ThreadPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) // 2)) as pool:
                counted = await asyncio.to_thread(lambda: list(pool.map(lambda case: count_case(asking, start, binary, valgrind, case), wanted)))
            said = sorted((f"{case.op}, {reason}", case.id) for case, (_, reason) in zip(cases, counted, strict=True))
            for reason, named in groupby(said, key=itemgetter(0)):
                print(f"{reason}: {', '.join(name for _, name in named)}")
            rows = {case.id: row for case, (row, _) in zip(cases, counted, strict=True) if row is not None}
            out.write_text(json.dumps({"cases": rows, "unplanned": {}}, indent=1, sort_keys=True), encoding="utf-8")
            sys.stdout.flush()
            os._exit(0)  # the product's service threads do not end with the door


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="core_work.engine_count")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--asker", type=Path, default=Path(__file__).with_name("asker.py"))
    parser.add_argument("--valgrind", default="valgrind")
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args(argv)
    cases = [case for case in load(arguments.cases) if case.fixture == arguments.fixture]
    asyncio.run(run(arguments.work.resolve(), cases, arguments.engine.resolve(), arguments.asker.resolve(), arguments.valgrind,
                    arguments.out.resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
