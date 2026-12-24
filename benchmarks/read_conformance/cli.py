"""Run the scoreboard: spawn one child per fixture, score what they return, write the table, hold the ratchet."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from recall_parity import private

from . import environment, report
from .cases import OPS, Case, CaseError, load
from .fixtures import in_each_layout
from .score import Scored, score

PACKAGE = Path(__file__).resolve().parent
PUBLIC_CASES = PACKAGE / "public_cases.jsonl"
CHILD_SECONDS = {"public": 1800, "private": 6 * 3600}
ENGINE_ENV = "EVERMATTER_READ_ENGINE_BINARY"
PRIVATE_FIXTURE = "private"


class RunError(RuntimeError):
    """A child failed or an input is unusable; the message says what to change."""


def corpus_cases(corpus: Path, limit: int | None) -> list[dict[str, Any]]:
    """The corpus rows as case rows: `{op, tool, args, ts}` becomes a case that names its tool."""
    rows = []
    with corpus.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream):
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("op") not in OPS or not isinstance(row.get("args"), dict):
                raise RunError(f"corpus row {number}: needs an op of {', '.join(OPS)} and object args")
            rows.append({"id": f"c{number:05d}", "op": row["op"], "principal": "owner", "args": row["args"],
                         "fixture": PRIVATE_FIXTURE, "tool": row.get("tool") or OPS[row["op"]]})
            if limit and len(rows) >= limit:
                break
    return rows


def _child(arguments: list[str], log: Path, seconds: int) -> None:
    """Run one fixture child; its stderr goes to ``log``, and a failure raises with that log's tail."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PACKAGE.parent), *filter(None, [os.environ.get("PYTHONPATH")])])}
    command = [sys.executable, "-m", "read_conformance", "child", *arguments]
    with log.open("w", encoding="utf-8") as stream:
        try:
            done = subprocess.run(command, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=seconds, check=False)
        except subprocess.TimeoutExpired:
            raise RunError(f"a fixture child ran past {seconds} s; see {log}") from None
    if done.returncode:
        tail = "\n".join(log.read_text(encoding="utf-8").splitlines()[-8:])
        raise RunError(f"a fixture child exited {done.returncode}; see {log}\n{tail}")


def _results(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def selected(cases: list[Case], ids: Sequence[str], cls: str | None, previous: Path | None) -> list[Case]:
    """The cases that porting work named: the ids it gave, plus every case that carried ``cls`` in ``previous``.

    ``previous`` is an earlier ``scoreboard.json``; its rows are the only place a diff class lists its cases.
    """
    wanted = set(ids)
    if cls:
        if not previous:
            raise RunError("--class needs --previous, the scoreboard.json of an earlier run that lists the class's cases")
        rows = json.loads(previous.read_text(encoding="utf-8"))["cases"]
        carrying = {row["id"] for row in rows if cls in row["classes"]}
        if not carrying:
            known = sorted({name for row in rows for name in row["classes"]})
            raise RunError(f"no case in {previous} carries the class {cls!r}; its classes: {', '.join(known) or 'none'}")
        wanted |= carrying
    unknown = sorted(wanted - {case.id for case in cases})
    if unknown:
        raise RunError(f"no such case in the case file: {', '.join(unknown[:5])}")
    return [case for case in cases if case.id in wanted]


def run_public(
    cases: list[Case], engine: str | None, out: Path, fixture: str | None = None, profile: str = environment.LEXICAL,
) -> list[Scored]:
    """Serve every case in its fixture's vault, in Python and in the engine, and score it.

    A fixture is built whole, however few of its cases are asked.
    """
    asked = out / "cases.jsonl"
    out.mkdir(parents=True, exist_ok=True)
    asked.write_text("".join(json.dumps(case.row(), sort_keys=True, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
    fixtures = list(dict.fromkeys(case.fixture for case in cases))
    if fixture:
        fixtures = [name for name in fixtures if name == fixture]
    scored: list[Scored] = []
    for name in fixtures:
        raw = out / "raw" / f"{name}.jsonl"
        raw.parent.mkdir(parents=True, exist_ok=True)
        arguments = ["--workdir", str(out / "work" / name), "--cases", str(asked), "--fixture", name, "--out", str(raw),
                     "--profile", profile]
        if engine:
            arguments += ["--engine", engine]
        _child(arguments, out / f"child-{name}.log", CHILD_SECONDS["public"])
        scored += [score(result) for result in _results(raw)]
    return scored


def run_private(
    corpus: Path, vault: Path, state_root: Path, engine: str | None, out: Path, limit: int | None,
    profile: str = environment.LEXICAL,
) -> list[Scored]:
    """Serve the corpus against ``vault`` (a snapshot, never a live vault) and score it; every output stays in ``out``."""
    rows = corpus_cases(corpus, limit)
    cases = out / "cases.jsonl"
    private.write_jsonl(cases, rows)
    raw = out / "raw" / f"{PRIVATE_FIXTURE}.jsonl"
    raw.parent.mkdir(parents=True, exist_ok=True)
    arguments = ["--workdir", str(out / "work"), "--cases", str(cases), "--fixture", PRIVATE_FIXTURE, "--out", str(raw),
                 "--vault", str(vault), "--state-root", str(state_root), "--profile", profile]
    if engine:
        arguments += ["--engine", engine]
    _child(arguments, out / "child.log", CHILD_SECONDS["private"])
    return [score(result) for result in _results(raw)]


def _arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="read_conformance", description=__doc__)
    parser.add_argument("--cases", type=Path, default=PUBLIC_CASES, help="the case file (default: the committed public half)")
    parser.add_argument("--engine", help=f"the evermatter-read binary (default: ${ENGINE_ENV}; none means every case is uncompared)")
    parser.add_argument("--out", type=Path, help="where scoreboard.json and scoreboard.md go (default: a new temporary directory)")
    parser.add_argument("--fixture", help="run one fixture only")
    parser.add_argument("--profile", choices=environment.PROFILES, default=environment.LEXICAL,
                        help="the oracle's ranking: lexical (default, what CI runs) or production (encoder on, from the local cache)")
    parser.add_argument("--case", action="append", default=[], metavar="ID", help="run only this case id (repeatable)")
    parser.add_argument("--class", dest="cls", metavar="CLASS", help="run only the cases that carried this diff class in --previous")
    parser.add_argument("--previous", type=Path, metavar="SCOREBOARD_JSON", help="an earlier run's scoreboard.json, which --class reads")
    parser.add_argument("--compare", type=Path, metavar="BASELINE", help="exit nonzero when the run is worse than this baseline")
    parser.add_argument("--write-baseline", type=Path, metavar="FILE", help="write this run's ratchet baseline to FILE")
    parser.add_argument("--corpus", type=Path, help="the private half: a JSONL of real client calls (needs --vault, --state-root, --out)")
    parser.add_argument("--vault", type=Path, help="private half: the vault snapshot to serve, never a live vault")
    parser.add_argument("--state-root", type=Path, help="private half: an isolated state root holding the snapshot's store")
    parser.add_argument("--limit", type=int, help="private half: stop after this many corpus rows")
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = _arguments(argv)
    engine = args.engine or os.environ.get(ENGINE_ENV)
    engine_name = Path(engine).name if engine else None
    try:
        picking = bool(args.case or args.cls or args.fixture)
        if picking and (args.compare or args.write_baseline):
            raise RunError("the ratchet judges the whole case file: drop --case, --class and --fixture, "
                           "or drop --compare and --write-baseline")
        if args.corpus:
            if picking:
                raise RunError("--case, --class and --fixture pick public cases; the private half takes --limit")
            if not (args.vault and args.state_root and args.out):
                raise RunError("the private half needs --vault, --state-root and --out")
            os.umask(0o077)  # every file this run and its children write holds real content
            out = private.private_root(args.out)
            scored = run_private(args.corpus, args.vault, args.state_root, engine, out, args.limit, args.profile)
            source: dict[str, Any] = {"cases": f"private corpus, {len(scored)} rows", "engine": engine_name,
                                      "profile": args.profile}
        else:
            out = (args.out or Path(tempfile.mkdtemp(prefix="rc-"))).resolve()
            cases = in_each_layout(load(args.cases))
            if args.case or args.cls:
                cases = selected(cases, args.case, args.cls, args.previous)
            scored = run_public(cases, engine, out, args.fixture, args.profile)
            source = {"cases": args.cases.name, "engine": engine_name, "profile": args.profile}
            shutil.rmtree(out / "work", ignore_errors=True)
    except (RunError, CaseError, private.PrivateDirError, OSError) as error:
        print(f"read_conformance: {error}", file=sys.stderr)
        return 2
    board = report.build(scored, source)
    data, table = report.write(board, out)
    print(table.read_text(encoding="utf-8"))
    print(f"scoreboard: {data}")
    failures = []
    if args.write_baseline:
        # A run that fails against its own cases would leave a baseline that no run can hold, or one that holds nothing.
        failures = report.ratchet(board, report.baseline_of(board))
        if not failures:
            args.write_baseline.write_text(json.dumps(report.baseline_of(board), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if args.compare:
        baseline = json.loads(args.compare.read_text(encoding="utf-8"))
        failures += report.ratchet(board, baseline)
        for case_id in report.compared_now(board, baseline):
            print(f"ratchet: {case_id} matches now: take it off the baseline's not_compared list")
    for failure in dict.fromkeys(failures):
        print(f"ratchet: {failure}", file=sys.stderr)
    return 1 if failures else 0
