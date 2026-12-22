"""The work gate: ``count`` measures the base and the head of a pull request, ``judge`` decides, ``arm`` writes the ceilings.

Run it from the base revision, so that a pull request cannot change what judges it. See README.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import judge

VAULTS = {"small": 500, "large": 2000}
FIXTURES = ("open", "governed")  # a file vault has no store, and the core never serves it
CASES = "benchmarks/read_conformance/public_cases.jsonl"
CONTRACT = "src/evermatter/request_latency_contract.json"
STEP_SECONDS = 1200
RECOUNTS = 3  # a real rise stays above its limit however often it is counted


class GateError(RuntimeError):
    """The gate could not measure. The message names the step and the end of its log."""


@dataclass(frozen=True)
class Arm:
    """One revision to count: its checkout, the Python that has its dependencies, and its engine when there is one."""

    name: str
    root: Path
    python: Path
    engine: Path | None


def rows(text: str) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for line in text.splitlines() if line.strip() for row in [json.loads(line)]}


def missing(root: Path, counted: dict[str, dict[str, Any]]) -> list[str]:
    """The sub-second commands without a counted case: those of the scope table and of the latency contract.

    The table splits some commands into reads and writes. Every case so far is a read.
    """
    names = set()
    for table in (root / "openspec" / "changes").glob("**/core-scope.md"):
        for line in table.read_text(encoding="utf-8").splitlines():
            if re.match(r"\|\s*(Reads|Writes)\b", line):
                names |= {f"{name} ({part})" if part else name for name, part in re.findall(r"`(\w+)`(?: \((reads|writes)\))?", line)}
    split = {name.split(" ")[0] for name in names if " " in name}
    bars = json.loads((root / CONTRACT).read_text(encoding="utf-8"))["bars"]
    names |= {name for bar in bars if bar["id"] == "programme-public-warm" for name in bar["operations"] if name not in split}
    covered = {row[key] for row in counted.values() for key in ("command", "tool") if row.get(key)}
    return sorted(name for name in names if name.removesuffix(" (reads)") not in covered)


def _run(step: str, command: Sequence[str], env: dict[str, str], log: Path) -> None:
    with log.open("w", encoding="utf-8") as out:
        try:
            code = subprocess.run(command, env=env, stdout=out, stderr=subprocess.STDOUT, timeout=STEP_SECONDS).returncode
        except subprocess.TimeoutExpired:
            code = f"no end after {STEP_SECONDS} s"
    if code != 0:
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:])
        raise GateError(f"{step} failed ({code}):\n{tail}")


class Counting:
    """Counts one report. The checker and its scoreboard come from ``home``; each arm brings only the product."""

    def __init__(self, home: Path, arms: Sequence[Arm], work: Path) -> None:
        self.home, self.arms, self.work = home, list(arms), work
        self.work.mkdir(parents=True, exist_ok=True)
        self.cases = {arm.name: rows((arm.root / CASES).read_text(encoding="utf-8")) for arm in arms}
        self.trusted = rows((home / CASES).read_text(encoding="utf-8"))

    def _env(self, arm: Arm) -> dict[str, str]:
        return {**os.environ, "PYTHONPATH": f"{arm.root / 'src'}{os.pathsep}{self.home / 'benchmarks'}",
                "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"}

    def _vault(self, fixture: str, size: str) -> Path:
        return self.work / f"{fixture}-{size}"

    def build(self, fixture: str, size: str) -> None:
        """Build a vault with the first arm's product, and keep a copy: its path is part of its state.

        The product refuses a save that a busy machine delays too long, so a failed build gets a second try.
        """
        first, vault = self.arms[0], self._vault(fixture, size)
        for attempt in (1, 2):
            try:
                _run(f"the {fixture} vault of {VAULTS[size]} pages",
                     [str(first.python), "-m", "core_work.vaults", "--work", str(vault), "--pages", str(VAULTS[size]), "--fixture", fixture],
                     self._env(first), self.work / f"build-{fixture}-{size}-{attempt}.log")
                break
            except GateError:
                if attempt == 2:
                    raise
                shutil.rmtree(vault, ignore_errors=True)
        shutil.copytree(vault, f"{vault}.kept", symlinks=True)

    def count(self, arm: Arm, fixture: str, size: str, only: frozenset[str] | None = None) -> dict[str, Any]:
        """Each case's row on one vault. ``only`` names the cases to count again."""
        vault = self._vault(fixture, size)
        wanted = {**(self.cases["head"] if arm.name == "head" else {}), **self.trusted}
        if only is not None:
            wanted = {name: row for name, row in wanted.items() if name in only or f"{name} (engine)" in only}
        wanted = {name: row for name, row in wanted.items() if row.get("fixture") == fixture}
        if not wanted:
            return {"cases": {}, "unplanned": {}}
        label = f"{arm.name}-{fixture}-{size}{'' if only is None else '-again'}"
        listed = self.work / f"{label}.jsonl"
        listed.write_text("".join(json.dumps(row) + "\n" for row in wanted.values()), encoding="utf-8")
        found: dict[str, Any] = {"cases": {}, "unplanned": {}}
        jobs = [("", ["core_work.count"])]
        if arm.engine is not None:
            jobs.append((" (engine)", ["core_work.engine_count", "--engine", str(arm.engine)]))
        for suffix, module in jobs:
            shutil.rmtree(vault)
            shutil.copytree(f"{vault}.kept", vault, symlinks=True)
            out = self.work / f"{label}{suffix.strip(' ()')}.json"
            _run(f"counting the {arm.name} on the {fixture} vault of {VAULTS[size]} pages{suffix}",
                 [str(arm.python), "-m", *module, "--work", str(vault), "--fixture", fixture, "--cases", str(listed), "--out", str(out)],
                 self._env(arm), self.work / f"{label}{suffix.strip(' ()')}.log")
            part = json.loads(out.read_text(encoding="utf-8"))
            found["cases"].update({f"{name}{suffix}": row for name, row in part["cases"].items()})
            found["unplanned"].update(part["unplanned"])
        return found

    def _lane(self, fixture: str, size: str, only: frozenset[str] | None) -> dict[str, dict[str, Any]]:
        if only is None:
            self.build(fixture, size)
        return {arm.name: self.count(arm, fixture, size, only) for arm in self.arms}

    def everywhere(self, only: frozenset[str] | None = None) -> dict[str, dict[str, dict[str, Any]]]:
        """Arm, case and size to a row. The vaults run side by side, and the arms of one vault in turn."""
        lanes = [(fixture, size) for size in ("large", "small") for fixture in FIXTURES]
        found: dict[str, dict[str, dict[str, Any]]] = {arm.name: {} for arm in self.arms}
        self.unplanned: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
            for (_, size), lane in zip(lanes, pool.map(lambda lane: self._lane(*lane, only), lanes), strict=True):
                for arm, part in lane.items():
                    for case, row in part["cases"].items():
                        found[arm].setdefault(case, {})[size] = row
                    self.unplanned.update(part["unplanned"] if arm == "head" else {})
        return found


def _ceilings(root: Path) -> dict[str, Any]:
    path = root / judge.CEILINGS
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _flat(counted: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {case: next(iter(sizes.values())) for case, sizes in counted.items()}


def count(home: Path, arms: Sequence[Arm], work: Path) -> dict[str, Any]:
    counting = Counting(home, arms, work)
    head = next(arm for arm in arms if arm.name == "head")
    found = counting.everywhere()
    report: dict[str, Any] = {
        "vaults": VAULTS, **found, "unplanned": counting.unplanned,
        "ceilings": {"base": _ceilings(home), "head": _ceilings(head.root)},
        "removed": sorted({*counting.trusted} - {*counting.cases["head"]}),
    }
    report["counted_again"] = []
    for _ in range(RECOUNTS):
        # A change that moves many cases is no accident of one count, so only a few are worth counting again.
        doubtful = frozenset(judge.doubtful(report))
        if not 0 < len(doubtful) <= len(report["head"]) // 4:
            break
        report["counted_again"].append(sorted(doubtful))
        for arm, cases in counting.everywhere(doubtful).items():
            for case, sizes in cases.items():
                for size, row in sizes.items():
                    report[arm][case][size] = judge.lower(report[arm][case].get(size), row)
    report["missing"] = {arm.name: missing(arm.root, _flat(report[arm.name])) for arm in arms}
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="core_work.gate")
    commands = parser.add_subparsers(dest="command", required=True)
    counting = commands.add_parser("count", help="count the base and the head, and write a report")
    counting.add_argument("--base", type=Path, help="the base checkout; leave it out for a queue run")
    counting.add_argument("--head", type=Path, required=True)
    for name in ("base", "head"):
        counting.add_argument(f"--{name}-python", type=Path, default=Path(sys.executable))
        counting.add_argument(f"--{name}-engine", type=Path)
    counting.add_argument("--work", type=Path, help="an empty directory; a memory-backed one is three times as fast")
    counting.add_argument("--report", type=Path, required=True)
    judging = commands.add_parser("judge", help="decide on a report")
    judging.add_argument("--report", type=Path, required=True)
    source = judging.add_mutually_exclusive_group(required=True)
    source.add_argument("--body-file", type=Path, help="the pull request body")
    source.add_argument("--queue", action="store_true", help="check the ceilings and the growth bounds only")
    arming = commands.add_parser("arm", help="write the ceilings of a report's head")
    arming.add_argument("--report", type=Path, required=True)
    arming.add_argument("--only", nargs="*", help="the cases to arm again; every other limit stays")
    arming.add_argument("--ceilings", type=Path, default=Path(judge.CEILINGS))
    return parser


def main(argv: Sequence[str]) -> int:
    arguments = _parser().parse_args(argv)
    if arguments.command == "count":
        home = Path(__file__).resolve().parents[2]
        arms = [Arm(name, root.resolve(), python.absolute(), engine and engine.resolve())
                for name, root, python, engine in (("base", arguments.base, arguments.base_python, arguments.base_engine),
                                                   ("head", arguments.head, arguments.head_python, arguments.head_engine)) if root]
        work = arguments.work or Path(tempfile.mkdtemp(prefix="core-work-"))
        try:
            report = count(home, arms, work.resolve())
        except GateError as error:
            print(f"::error title=Core work::{error}")
            return 2
        arguments.report.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        again = "; ".join(", ".join(cases) for cases in report["counted_again"]) or "none"
        print(f"counted {len(report['head'])} cases; counted again: {again}")
        return 0
    report = json.loads(arguments.report.read_text(encoding="utf-8"))
    if arguments.command == "arm":
        armed = judge.limits(report["head"], arguments.only or report["head"])
        kept = json.loads(arguments.ceilings.read_text(encoding="utf-8")) if arguments.only and arguments.ceilings.exists() else {}
        arguments.ceilings.write_text(json.dumps({**kept, **armed}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    body = None if arguments.queue else arguments.body_file.read_text(encoding="utf-8")
    verdict = judge.judge(report, body, datetime.now(UTC).date())
    for note in verdict.notes:
        print(f"note: {note}")
    for failure in verdict.failures:
        print(f"::error title=Core work::{failure}")
    print(f"{len(report['head'])} cases, {len(verdict.failures)} failures")
    return 1 if verdict.failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
