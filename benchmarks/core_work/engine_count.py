"""Counts the engine's instructions for each case that it serves, SQLite included, with Callgrind.

Each case runs the engine twice under Callgrind: once with one ask and once with more. The difference leaves out
the start of the process, the opening of the store and the first ask's cold caches.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from read_conformance import engine, environment, translate
from read_conformance.cases import Case, load

ASKS = 10
SERVED = "served"
_TOTAL = re.compile(r"^(?:totals|summary): (\d+)", re.M)


def _under_callgrind(binary: Path, valgrind: str, folder: Path) -> tuple[Path, Path]:
    """A command that runs the engine under Callgrind, and the file it leaves the count in."""
    counted = folder / "callgrind.out"
    command = folder / "engine"
    command.write_text(
        f"#!/bin/sh\nexec {valgrind} --tool=callgrind --quiet --callgrind-out-file={shlex.quote(str(counted))} "
        f'{shlex.quote(str(binary))} "$@"\n', encoding="utf-8")
    command.chmod(0o755)
    return command, counted


def _instructions(binary: Path, valgrind: str, store: Path, case: Case, leaf: dict[str, Any], asks: int) -> tuple[int, list[Any]]:
    with tempfile.TemporaryDirectory(prefix="core-work-") as folder:
        command, counted = _under_callgrind(binary, valgrind, Path(folder))
        with engine.Engine(command, store) as running:
            answers = [running.ask(case.op, leaf, case.principal) for _ in range(asks)]
        return int(_TOTAL.search(counted.read_text(encoding="utf-8", errors="replace")).group(1)), answers


def count_case(binary: Path, valgrind: str, store: Path, case: Case) -> dict[str, Any] | None:
    """The instructions of one warm ask, or None for a case that the engine does not serve."""
    try:
        tool, arguments = translate.public_call(case)
        leaf = translate.leaf_arguments(tool, arguments)
    except translate.Refused:
        return None
    with engine.Engine(binary, store) as running:
        for _ in range(2):
            normal = running.ask(case.op, leaf, case.principal)
    if normal.status != SERVED:
        return None
    one, _ = _instructions(binary, valgrind, store, case, leaf, 1)
    more, answers = _instructions(binary, valgrind, store, case, leaf, 1 + ASKS)
    different = sum((answer.status, answer.reply) != (normal.status, normal.reply) for answer in answers)
    return {"op": case.op, "count": None if different else (more - one) // ASKS, "different_replies": different, "scans": {}}


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="core_work.engine_count")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--valgrind", default="valgrind")
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args(argv)
    work = arguments.work.resolve()
    environment.isolate(work)
    from evermatter import state_paths

    store = state_paths.vault_state_dir(work / "vault") / "collections.sqlite"
    cases = [case for case in load(arguments.cases) if case.fixture == arguments.fixture]
    binary = arguments.engine.resolve()
    with ThreadPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) // 2)) as pool:
        rows = dict(zip([case.id for case in cases],
                        pool.map(lambda case: count_case(binary, arguments.valgrind, store, case), cases), strict=True))
    arguments.out.write_text(json.dumps({"cases": {name: row for name, row in rows.items() if row is not None},
                                         "unplanned": {}}, indent=1, sort_keys=True), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
