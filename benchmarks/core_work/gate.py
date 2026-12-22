"""The work gate. ``count`` compares the head of a pull request with its base and with the anchor, and ``judge`` decides.

``anchor`` prints the commit of a revision's anchor, and ``keep`` counts the anchor alone, for the CI cache. The checker
runs from the base revision, so that a pull request cannot change what judges it. No count leaves the run, apart from
that cache. See README.md.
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
from bisect import bisect_left
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import judge

CASES = "benchmarks/read_conformance/public_cases.jsonl"
ASKER = "benchmarks/core_work/asker.py"
ANCHOR = "benchmarks/core_work/anchor.txt"
CHECK = "benchmarks/core_work/gate.py"
CONTRACT = "src/evermatter/request_latency_contract.json"
STEP_SECONDS = 1200
LANES = 4  # as many as a hosted runner has processors
RECOUNTS = 3  # a real rise stays above its limit however often it is counted


@dataclass(frozen=True)
class Vault:
    """One kind of vault: the cases that run on it and its layout. A file vault has no store, and the core never serves it."""

    name: str
    fixture: str
    layout: str = "root"
    engine_only: bool = False


# The engine serves records on each vault, and declines page reads on the flat ones for now. So it gets a nested vault
# with the same pages and rows. That vault can go when the engine serves page reads on the flat ones too.
VAULTS = (Vault("open", "open"), Vault("governed", "governed"), Vault("nested", "open", "nested", engine_only=True))


class GateError(RuntimeError):
    """The gate could not measure. The message names the step and the end of its log."""


@dataclass(frozen=True)
class Arm:
    """One revision to count: its checkout, the Python that has its dependencies, and its engine when there is one."""

    name: str
    root: Path
    python: Path
    engine: Path | None


Found = dict[str, dict[str, dict[str, Any]]]  # arm, case, size: a row


def rows(text: str) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for line in text.splitlines() if line.strip() for row in [json.loads(line)]}


def anchor(repository: Path, revision: str) -> str | None:
    """The commit that ``revision`` compares each head with, or None before the first release that holds this check.

    The file names it, or else it is the oldest release that holds this check: the check counted that product itself.
    """
    def git(*command: str) -> str:
        return subprocess.run(["git", "-C", str(repository), *command], capture_output=True, text=True, check=True).stdout.strip()

    def holds(tree: str, path: str) -> bool:
        return bool(git("ls-tree", "--name-only", tree, "--", path))

    lines = git("show", f"{revision}:{ANCHOR}").splitlines() if holds(revision, ANCHOR) else []
    named = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    if named:
        if len(named) > 1 or not re.fullmatch(r"[0-9a-f]{40}", named[0]):
            raise GateError(f"{ANCHOR} must hold one full commit id, and it holds: {' '.join(named)[:80]}")
        return named[0]
    tags = git("tag", "--list", "v*", "--sort=version:refname").split()
    first = bisect_left(tags, True, key=lambda tag: holds(tag, CHECK))  # each later release holds it too
    return git("rev-parse", f"{tags[first]}^{{commit}}") if first < len(tags) else None


def missing(root: Path, counted: list[dict[str, Any]]) -> list[str]:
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
    covered = {row[key] for row in counted for key in ("command", "tool") if row.get(key)}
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


def _suffix(vault: Vault) -> str:
    return judge.ENGINE + ("-nested" if vault.engine_only else "")


class Counting:
    """Counts one or more revisions. The checker and its cases come from ``home``; each arm brings only the product."""

    def __init__(self, home: Path, arms: Sequence[Arm], work: Path) -> None:
        self.home, self.arms, self.work = home, list(arms), work
        self.work.mkdir(parents=True, exist_ok=True)
        self.trusted = rows((home / CASES).read_text(encoding="utf-8"))
        self.unplanned: dict[str, str] = {}
        engines = any(arm.engine for arm in arms)
        self.lanes = [(vault, size) for size in ("large", "small") for vault in VAULTS if engines or not vault.engine_only]

    def _env(self, arm: Arm) -> dict[str, str]:
        return {**os.environ, "PYTHONPATH": f"{arm.root / 'src'}{os.pathsep}{self.home / 'benchmarks'}",
                "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"}

    def _path(self, vault: Vault, size: str) -> Path:
        return self.work / f"{vault.name}-{size}"

    def start(self, arm: Arm) -> None:
        """Say within seconds, and not after the vault builds, that a revision is too old for this checker."""
        _run(f"loading the checker with {arm.name}'s product", [str(arm.python), "-c", "from read_conformance import engine, serve"],
             self._env(arm), self.work / "start.log")

    def build(self, vault: Vault, size: str) -> None:
        """Build a vault with the first arm's product, and keep a copy: its path is part of its state.

        The product refuses a save that a busy machine delays too long, so a failed build gets a second try.
        """
        first, path = self.arms[0], self._path(vault, size)
        for attempt in (1, 2):
            try:
                _run(f"the {vault.name} vault of {judge.SIZES[size]} pages",
                     [str(first.python), "-m", "core_work.vaults", "--work", str(path), "--pages", str(judge.SIZES[size]),
                      "--fixture", vault.fixture, "--layout", vault.layout],
                     self._env(first), self.work / f"build-{path.name}-{attempt}.log")
                break
            except GateError:
                if attempt == 2:
                    raise
                shutil.rmtree(path, ignore_errors=True)
        shutil.copytree(path, f"{path}.kept", symlinks=True)

    def _cases(self, arm: Arm) -> dict[str, dict[str, Any]]:
        """The base's cases, and at the head also those that the pull request adds."""
        return {**(rows((arm.root / CASES).read_text(encoding="utf-8")) if arm.name == "head" else {}), **self.trusted}

    def count(self, arm: Arm, vault: Vault, size: str, only: frozenset[str] | None = None) -> dict[str, Any]:
        """Each case's row on one vault. ``only`` names the cases to count again."""
        path, suffix = self._path(vault, size), _suffix(vault)
        cases = {name: row for name, row in self._cases(arm).items() if row["fixture"] == vault.fixture}
        jobs = [] if vault.engine_only else [("", ["core_work.count"])]
        if arm.engine is not None:
            # The frame changes with the engine, so the module that asks it comes from the same revision.
            asker = next(root / ASKER for root in (arm.root, self.home) if (root / ASKER).exists())
            jobs.append((suffix, ["core_work.engine_count", "--engine", str(arm.engine), "--asker", str(asker)]))
        found: dict[str, Any] = {"cases": {}, "unplanned": {}}
        for mark, module in jobs:
            wanted = [row for name, row in cases.items() if only is None or f"{name}{mark}" in only]
            if not wanted:
                continue
            label = f"{arm.name}-{path.name}{mark.replace(':', '-')}{'' if only is None else '-again'}"
            listed, out = self.work / f"{label}.jsonl", self.work / f"{label}.json"
            listed.write_text("".join(json.dumps(row) + "\n" for row in wanted), encoding="utf-8")
            shutil.rmtree(path)
            shutil.copytree(f"{path}.kept", path, symlinks=True)
            _run(f"counting the {arm.name}{' engine' if mark else ''} on the {vault.name} vault of {judge.SIZES[size]} pages",
                 [str(arm.python), "-m", *module, "--work", str(path), "--fixture", vault.fixture, "--cases", str(listed), "--out", str(out)],
                 self._env(arm), self.work / f"{label}.log")
            part = json.loads(out.read_text(encoding="utf-8"))
            found["cases"].update({f"{name}{mark}": row for name, row in part["cases"].items()})
            found["unplanned"].update(part["unplanned"])
        return found

    def _lane(self, vault: Vault, size: str, only: frozenset[str] | None) -> dict[str, dict[str, Any]]:
        if only is None:
            self.build(vault, size)
        return {arm.name: self.count(arm, vault, size, only) for arm in self.arms}

    def everywhere(self, only: frozenset[str] | None = None) -> Found:
        """The vaults run side by side, and the arms of one vault in turn."""
        found: Found = {arm.name: {} for arm in self.arms}
        with ThreadPoolExecutor(max_workers=LANES) as pool:
            for (_, size), lane in zip(self.lanes, pool.map(lambda lane: self._lane(*lane, only), self.lanes), strict=True):
                for arm, part in lane.items():
                    for case, row in part["cases"].items():
                        found[arm].setdefault(case, {})[size] = row
                    self.unplanned.update(part["unplanned"] if arm == "head" else {})
        return found

    def settle(self, doubtful: Callable[[Found], list[str]]) -> tuple[Found, list[list[str]]]:
        """Count everything once and each doubtful case up to RECOUNTS times more, and keep the lowest settled counts."""
        found, again = self.everywhere(), []
        for _ in range(RECOUNTS):
            # A change that moves many cases is no accident of one count, so only a few are worth counting again.
            names = frozenset(doubtful(found))
            if not 0 < len(names) <= max(map(len, found.values())) // 4:
                break
            again.append(sorted(names))
            for arm, cases in self.everywhere(names).items():
                for case, sizes in cases.items():
                    kept = found[arm].setdefault(case, {})
                    kept.update({size: judge.lower(kept.get(size), row) for size, row in sizes.items()})
        return found, again


def _unsettled(found: Found) -> list[str]:
    """The cases without a settled count on each size, such as one that the engine answered on one vault only."""
    return sorted({case for cases in found.values() for case, sizes in cases.items()
                   if len(sizes) < len(judge.SIZES) or any(row["count"] is None for row in sizes.values())})


def kept_counts(home: Path, arm: Arm | None, kept: Path, work: Path, doubtful: Callable[[Found], list[str]] = _unsettled) -> dict[str, Any]:
    """The settled counts of an anchor, which ``kept`` holds or gets now. Empty when it cannot be counted: the verdict names that.

    The anchor builds its own vaults, because it cannot open one that a newer revision made.
    """
    if kept.exists():
        return json.loads(kept.read_text(encoding="utf-8"))
    if arm is None:
        return {}
    try:
        counting = Counting(home, [arm], work / arm.name)
        counting.start(arm)
        found, _ = counting.settle(doubtful)
    except GateError as error:
        print(f"::error title=Core work::An anchor could not be counted. {error}")
        return {}
    counts = {case: {size: {"count": row["count"], "refused": row.get("refused")} for size, row in sizes.items()}
              for case, sizes in found[arm.name].items()}
    kept.write_text(json.dumps(counts, sort_keys=True), encoding="utf-8")
    return counts


def count(home: Path, base: Arm, head: Arm, held: dict[str, Any], work: Path) -> dict[str, Any]:
    """The report on the head, without its anchors. It holds ratios and no counts, because its artifact is public."""
    counting = Counting(home, [base, head], work)
    found, again = counting.settle(lambda found: judge.doubtful(found["base"], found["head"], held))
    served = {row["op"] for case, sizes in found["head"].items() if judge.ENGINE in case for row in sizes.values()}
    return {
        "cases": judge.compare(found["base"], found["head"], held),
        "removed": sorted({*counting.trusted} - {*rows((head.root / CASES).read_text(encoding="utf-8"))}),
        "missing": {arm.name: missing(arm.root, [row for sizes in found[arm.name].values() for row in sizes.values()]) for arm in (base, head)},
        "unserved": sorted({row["op"] for row in counting.trusted.values()} - served) if head.engine else [],
        "unplanned": counting.unplanned, "counted_again": again,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="core_work.gate")
    commands = parser.add_subparsers(dest="command", required=True)
    naming = commands.add_parser("anchor", help="print the commit of a revision's anchor, or nothing before the first one")
    naming.add_argument("revision")
    naming.add_argument("--repository", type=Path, default=Path())
    counting = commands.add_parser("count", help="count the base, the head and the anchor, and write a report")
    keeping = commands.add_parser("keep", help="count the anchor alone, and keep its counts")
    for command, arms in ((counting, ("base", "head", "anchor", "next")), (keeping, ("anchor",))):
        for name in arms:
            command.add_argument(f"--{name}", type=Path, required=name in ("base", "head"), help="its checkout")
            command.add_argument(f"--{name}-python", type=Path, default=Path(sys.executable))
            command.add_argument(f"--{name}-engine", type=Path)
        command.add_argument("--anchor-commit", help="the anchor of the base; it fails when it has no checkout and no kept counts")
        command.add_argument("--anchor-counts", type=Path, required=True, help="the kept counts; a missing file is written")
        command.add_argument("--work", type=Path, help="an empty directory; a memory-backed one is three times as fast")
    counting.add_argument("--next-commit", help="the anchor of the head, when the pull request changes it")
    counting.add_argument("--report", type=Path, required=True)
    judging = commands.add_parser("judge", help="decide on a report")
    judging.add_argument("--report", type=Path, required=True)
    judging.add_argument("--body-file", type=Path, required=True, help="the pull request body, or the bodies of a queue run")
    judging.add_argument("--queue", action="store_true", help="the head holds several pull requests, and each stated its own small rises")
    return parser


def _judge(arguments: argparse.Namespace) -> int:
    report = json.loads(arguments.report.read_text(encoding="utf-8"))
    verdict = judge.judge(report, arguments.body_file.read_text(encoding="utf-8"), datetime.now(UTC).date(), arguments.queue)
    for note in verdict.notes:
        print(f"note: {note}")
    for failure in verdict.failures:
        print(f"::error title=Core work::{failure}")
    for other, over in (("the base", lambda row: row["over_base"]), ("the anchor", lambda row: row["over_anchor"]["head"])):
        most, case = max(((rise, case) for case, row in report["cases"].items() for rise in over(row).values()), default=(None, None))
        if most is not None:
            print(f"most work over {other}: {case}, {most:.3f} times")
    print(f"{len(report['cases'])} cases, {len(verdict.failures)} failures")
    return 1 if verdict.failures else 0


def main(argv: Sequence[str]) -> int:
    arguments = _parser().parse_args(argv)
    if arguments.command == "judge":
        return _judge(arguments)
    if arguments.command == "anchor":
        try:
            print(anchor(arguments.repository, arguments.revision) or "")
        except GateError as error:
            print(f"::error title=Core work::{error}", file=sys.stderr)
            return 2
        return 0
    home = Path(__file__).resolve().parents[2]
    work = (arguments.work or Path(tempfile.mkdtemp(prefix="core-work-"))).resolve()

    def arm(name: str) -> Arm | None:
        root, python, engine = (getattr(arguments, f"{name}{part}", None) for part in ("", "_python", "_engine"))
        return root and Arm(name, root.resolve(), python.absolute(), engine and engine.resolve())

    held = kept_counts(home, arm("anchor"), arguments.anchor_counts, work)
    if arguments.command == "keep":
        return 0 if held else 2
    try:
        report = count(home, arm("base"), arm("head"), held, work)
    except GateError as error:
        print(f"::error title=Core work::{error}")
        return 2
    report["anchor"] = report["next_anchor"] = None
    if arguments.anchor_commit:
        report["anchor"] = {"commit": arguments.anchor_commit[:12], "counted": bool(held)}
    if arguments.next_commit:
        new = kept_counts(home, arm("next"), work / "next.json", work,
                          lambda found: sorted({*_unsettled(found), *judge.risen(held, found["next"])}))
        report["next_anchor"] = {"commit": arguments.next_commit[:12], "counted": bool(new), "risen": judge.risen(held, new)}
    arguments.report.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    again = "; ".join(", ".join(cases) for cases in report["counted_again"]) or "none"
    print(f"counted {len(report['cases'])} cases; counted again: {again}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
