"""Run the save cases on two twins of each fixture vault, compare what they stored, and write the report.

The exit code is 0 only when no step differs, no case is broken and the daily audit finds each page of the engine's
equal, 1 when one of these fails, and 2 when a run could not be made at all.
"""

from __future__ import annotations

import argparse
import json
import os
import pickle
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from read_conformance.fixtures import LAYOUTS, ROOT
from recall_parity import private

from . import change_capture, histories, report
from .cases import BY_ID, CASES, CaseError, saves
from .score import OPENING, Run, idle, misdeclared, score
from .sources import START

PACKAGE = Path(__file__).resolve().parent
CHILD_SECONDS = 1800
#: What a twin of a history may take beyond that, for each of its saves.
SAVE_SECONDS = 60
#: What a twin on a real store may take when nothing says when the run has to end, and what it may take beyond the time
#: after which it begins no save: for the one that it is at, and for its proofs.
REAL_SECONDS, LAST_SECONDS = 12 * 3600, 1500
COPY = "copy"
PYTHON, DOCTORED, PLANNED, SERVED = "python", "doctored", "planned", "served"
# The twins hash strings differently, so an order that leaks from a set shows up as a difference.
_HASH_SEEDS = {"reference": "1", "candidate": "2"}


class RunError(RuntimeError):
    """A process of the run failed; the message says which, and where its log is."""


def _child(arguments: list[str], log: Path, hash_seed: str, seconds: int = CHILD_SECONDS) -> None:
    path = os.pathsep.join([str(PACKAGE.parent), *filter(None, [os.environ.get("PYTHONPATH")])])
    env = {**os.environ, "PYTHONPATH": path, "PYTHONHASHSEED": hash_seed}
    command = [sys.executable, "-m", "write_conformance", "child", *arguments]
    with log.open("w", encoding="utf-8") as stream:
        try:
            done = subprocess.run(command, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=seconds, check=False)
        except subprocess.TimeoutExpired:
            raise RunError(f"{log.stem} ran past {seconds} s; see {log}") from None
    if done.returncode:
        tail = "\n".join(log.read_text(encoding="utf-8").splitlines()[-12:])
        raise RunError(f"{log.stem} exited {done.returncode}; see {log}\n{tail}")


def run_fixture(
    fixture: str, layout: str, cases: list[str], candidate: str, out: Path, *,
    history: histories.History | None = None, fault: str | None = None,
) -> Run:
    """Build the fixture once in this layout, then serve the cases on two copies of it, one after the other at one path.
    A ``history`` is served in place of the cases, and its doctored core has this ``fault``.

    The path has to be the same: the product names a vault's state after it.
    """
    work, base = out / "run", out / "base"
    _child(["--work", str(work), "--build", fixture, "--layout", layout], out / "build.log", "0")
    work.rename(base)
    recorded = {}
    for role, seed in _HASH_SEEDS.items():
        shutil.copytree(base, work, symlinks=True)
        file = out / f"{role}.pickle"
        arguments = ["--work", str(work), "--out", str(file), *(part for name in cases for part in ("--case", name))]
        seconds = CHILD_SECONDS
        if history:
            arguments += ["--history", str(history.seed), "--steps", str(len(history.saves))]
            seconds += SAVE_SECONDS * len(history.saves)
        if candidate == SERVED:
            arguments += ["--unadvised"]
        if role == "candidate" and candidate != PYTHON:
            arguments += [f"--{candidate}", "--reference", str(out / "reference.pickle"), *(["--fault", fault] if fault else [])]
        _child(arguments, out / f"{role}.log", seed, seconds)
        recorded[role] = pickle.loads(file.read_bytes())
        shutil.rmtree(work)
    shutil.rmtree(base)
    return score(fixture, recorded["reference"], recorded["candidate"], candidate, layout)


def _copy_store(vault: Path, state_root: Path) -> Path:
    """The store of the copy, asked of the product in a process of its own, so that this one never takes on its state.

    A run drops the store's log and puts files back. On a live store that would undo other people's saves, so the
    state roots that the product uses on this machine are refused.
    """
    code = (
        "import os, sys; from pathlib import Path; from evermatter import state_paths; "
        "from evermatter.collection_store import connection; "
        "live = {state_paths.platform_default_state_root().resolve(), state_paths.state_store_root().resolve()}; "
        "os.environ['EVERMATTER_STATE_ROOT'] = sys.argv[2]; "
        "print('live' if Path(sys.argv[2]).resolve() in live else connection.store_path(Path(sys.argv[1])))"
    )
    told = subprocess.run([sys.executable, "-c", code, str(vault), str(state_root)],
                          capture_output=True, text=True, check=False)
    if told.returncode:
        raise RunError(f"the product could not name the copy's store: {told.stderr.strip().splitlines()[-1:]}")
    if told.stdout.strip() == "live":
        raise RunError("this state root is the one that Evermatter uses on this machine: give the run a copy")
    store = Path(told.stdout.strip())
    if not store.is_file():
        raise RunError(f"the state root holds no store for this vault: expected {store}")
    return store


def run_copy(
    selection: list[str], vault: Path, state_root: Path, out: Path, *, check: bool, layout: str = "as copied",
    candidate: str = PYTHON, real: bool = False, ends: float | None = None,
) -> Run:
    """Serve the cases twice on one copy of a vault, reading only what each save changes, and undo each run.

    ``selection`` is the child's arguments that name the cases. ``check`` also reads a whole image at the start and at
    the end of each twin, which only a small vault allows, and reports each row that the capture missed. A ``real`` store gets the time that its size needs. No
    save begins after ``ends``, on the clock of `time.monotonic`: Python's twin gets half of the time until then, and
    the candidate the cases that Python came to.
    """
    store = _copy_store(vault, state_root)
    keep, work, admitted = out / "kept", out / "run", out / "admitted"
    # Every step is later than everything in the store.
    first = int(time.time() - START.timestamp()) + 1
    place = ["--work", str(work), "--vault", str(vault), "--state-root", str(state_root), *(["--real"] if real else [])]
    most = REAL_SECONDS if real else CHILD_SECONDS
    _child([*place, "--admit", "--first", str(first)], out / f"{COPY}-admit.log", "0", most)
    work.rename(admitted)
    if candidate == SERVED:
        change_capture.note(store)
    undo = change_capture.Undo([vault, state_root], store, keep)
    undo()
    recorded = {}
    for role, seed in _HASH_SEEDS.items():
        shutil.copytree(admitted, work, symlinks=True)
        file = out / f"{COPY}-{role}.pickle"
        arguments = [*place, "--keep", str(keep), "--first", str(first + 1), "--out", str(file),
                     *(["--check"] if check else []), *selection]
        if candidate == SERVED:
            arguments += ["--unadvised"]
            if role == "candidate":
                arguments += ["--served", "--reference", str(out / f"{COPY}-reference.pickle")]
        if ends is not None:
            left = max((ends - time.monotonic()) * (0.5 if role == "reference" else 1), 1)
            arguments += ["--seconds", str(left)]
            most = int(left) + LAST_SECONDS
        try:
            with undo.blocked():
                _child(arguments, out / f"{COPY}-{role}.log", seed, most)
        finally:
            undo()
            shutil.rmtree(work, ignore_errors=True)
        recorded[role] = pickle.loads(file.read_bytes())
    undo.prove()
    shutil.rmtree(keep)
    shutil.rmtree(admitted)
    return score(COPY, recorded["reference"], recorded["candidate"], candidate, layout)


def _fixtures(args: argparse.Namespace, out: Path) -> list[Run]:
    chosen = [case for case in CASES
              if (not args.case and not args.command) or case.id in args.case or case.command in args.command]
    if unknown := sorted(set(args.case) - BY_ID.keys()):
        raise RunError(f"no such case: {', '.join(unknown)}")
    if args.candidate == DOCTORED:
        from . import doctored

        chosen = doctored.cases()
    if not chosen:
        raise RunError(f"no case saves with {', '.join(args.command)}")

    def served(layout: str) -> list[Run]:
        """All cases in vaults of this layout. A vault that cannot be served leaves the others standing."""
        runs = []
        for fixture in dict.fromkeys(case.fixture for case in chosen):
            place = out / layout / fixture
            place.mkdir(parents=True)
            names = [case.id for case in chosen if case.fixture == fixture]
            try:
                if args.captured:
                    built = place / "built"
                    _child(["--work", str(built), "--build", fixture, "--layout", layout], place / "build.log", "0")
                    selection = [part for name in names for part in ("--case", name)]
                    runs.append(run_copy(selection, built / "vault", built / "state", place, check=True, layout=layout,
                                         candidate=args.candidate))
                else:
                    runs.append(run_fixture(fixture, layout, names, args.candidate, place))
            except RunError as error:
                runs.append(Run(fixture, layout, broken=[f"{layout} {fixture}: {error}"]))
        if args.candidate in (PLANNED, SERVED) and not any(run.commits["core"] for run in runs):
            runs[-1].broken.append(f"{layout}: the core made no commit, so the run proves nothing about this layout")
        if args.candidate == SERVED:
            runs[-1].broken += [f"{layout} {line}" for line in (*idle(runs), *misdeclared(runs))]
        return runs

    # The doctored cores and the capture judge this package, not a core, and one layout is enough for that.
    layouts = [args.layout] if args.layout else [ROOT] if args.captured or args.candidate == DOCTORED else LAYOUTS
    with ThreadPoolExecutor(len(layouts)) as pool:
        runs = [run for each in pool.map(served, layouts) for run in each]
    if not any(run.steps for run in runs):
        raise RunError(runs[0].broken[0])
    return runs


def _histories(args: argparse.Namespace, out: Path) -> int:
    """Run each history in each layout, print what each showed, and return the exit code."""
    if args.case or args.command or args.saves or args.draw or args.captured or args.candidate == PLANNED:
        raise RunError("a history runs alone, and with the candidates python, served and doctored")
    made = {seed: histories.history(seed, args.steps) for seed in dict.fromkeys(args.history)}
    commands: list[str] = []
    if args.candidate == SERVED:
        from evermatter import save_route

        commands = save_route.commands()
    doctored = args.candidate == DOCTORED
    faults = [*histories.FAULTS] if doctored else [None]
    if absent := [name for name in faults if name and not all(histories.FAULTS[name].saves(each) for each in made.values())]:
        raise RunError(f"no save of a history of {args.steps} has the fault {', '.join(absent)}: ask for more --steps")

    def served(job: tuple[int, str, str | None]) -> Run:
        seed, layout, fault = job
        place = out / layout / "-".join(filter(None, ("history", str(seed), fault)))
        place.mkdir(parents=True)
        try:
            return run_fixture(made[seed].case.fixture, layout, [], args.candidate, place, history=made[seed], fault=fault)
        except RunError as error:
            return Run(made[seed].case.fixture, layout, broken=[f"seed {seed}, layout {layout}: {error}"])

    layouts = [args.layout] if args.layout else [ROOT] if doctored else LAYOUTS
    jobs = [(seed, layout, fault) for seed in made for layout in layouts for fault in faults]
    with ThreadPoolExecutor(2) as pool:
        runs = [*pool.map(served, jobs)]
    if not any(run.steps for run in runs):
        raise RunError(runs[0].broken[0])
    told = [report.history(made[seed], run, args.candidate, commands) for (seed, _, _), run in zip(jobs, runs, strict=True)]
    text = report.histories_markdown(told, args.candidate)
    (out / "histories.json").write_text(json.dumps(told, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "histories.md").write_text(text, encoding="utf-8")
    report.write(report.build(runs, {"candidate": args.candidate, "fixtures": list(dict.fromkeys(run.fixture for run in runs))}), out)
    print(text)
    print(f"report: {out / 'histories.json'}")
    if not doctored:
        return 1 if any(one["red"] for one in told) else 0
    missed = False
    for (seed, _, fault), one in zip(jobs, told, strict=True):
        first = histories.FAULTS[str(fault)].saves(made[seed])[0]
        found = one["first"] and one["first"]["window"] == made[seed].window(first.step) + 1
        missed |= not found
        print(f"seed {seed}, {histories.FAULTS[str(fault)].name}, first at save {first.number}: "
              + (f"named in comparison {one['first']['window']}" if found else "NOT CAUGHT there"))
    return 1 if missed else 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="write_conformance", description=__doc__)
    parser.add_argument("--candidate", choices=(PYTHON, DOCTORED, PLANNED, SERVED), default=PYTHON,
                        help="what is judged against Python: Python again, cores with one known fault each, "
                             "the core's transaction with the plans that Python made, or the engine itself")
    parser.add_argument("--case", action="append", default=[], metavar="ID", help="run only this case (repeatable)")
    parser.add_argument("--command", action="append", default=[], help="run only the cases of this command (repeatable)")
    parser.add_argument("--history", action="append", default=[], type=int, metavar="SEED",
                        help="run the long history of this seed instead of the cases (repeatable)")
    parser.add_argument("--steps", type=int, default=200, help="how many saves each --history has (default: 200)")
    parser.add_argument("--layout", choices=LAYOUTS,
                        help="where the fixture vaults keep their pages: at the root or in a folder (default: a run of each)")
    parser.add_argument("--captured", action="store_true",
                        help="read the changed rows by key, as on a real copy, and check them against two whole images")
    parser.add_argument("--saves", type=Path, metavar="JSONL",
                        help="run these cases on a copy of a real store (needs --vault, --state-root, --out)")
    parser.add_argument("--draw", type=int, metavar="COUNT",
                        help="in place of --saves: run this many cases with invented texts, on pages and collections of the copy")
    parser.add_argument("--seed", type=int, default=1, help="with --draw: which of them it picks (default: 1)")
    parser.add_argument("--only", action="append", default=[], metavar="KIND",
                        help="with --draw: only the cases of this kind, such as move or pack_export (repeatable)")
    parser.add_argument("--seconds", type=float, help="with --saves or --draw: begin no save after this time")
    parser.add_argument("--check", action="store_true",
                        help="with --saves or --draw: also read two whole images, which only a small copy allows")
    parser.add_argument("--vault", type=Path, help="the copy's vault, never a live one")
    parser.add_argument("--state-root", type=Path, help="the copy's state root, which holds its store")
    parser.add_argument("--out", type=Path, help="a new directory for the report and the raw twins (default: a temporary one)")
    args = parser.parse_args(argv)
    try:
        if (args.captured or args.saves or args.draw) and args.candidate not in (PYTHON, SERVED):
            raise RunError("only Python itself and the engine run on a copy; the others run on the fixture vaults, read whole")
        if args.saves or args.draw:
            if args.layout:
                raise RunError("a copy keeps the layout that it has")
            return _private(args)
        out = (args.out or Path(tempfile.mkdtemp(prefix="wc-"))).resolve()
        out.mkdir(parents=True, exist_ok=True)
        if args.history:
            return _histories(args, out)
        runs = _fixtures(args, out)
    except (RunError, change_capture.CopySpent, private.PrivateDirError, CaseError, OSError) as error:
        print(f"write_conformance: {error}", file=sys.stderr)
        return 2
    board = report.build(runs, {"candidate": args.candidate, "fixtures": list(dict.fromkeys(run.fixture for run in runs))})
    data, table = report.write(board, out)
    print(table.read_text(encoding="utf-8"))
    print(f"report: {data}")
    if args.candidate == DOCTORED:
        from . import doctored

        verdicts = doctored.caught(runs)
        for fault, diff in verdicts:
            print(f"{fault.name}: " + (f"caught as {diff.cls}: {diff.example}" if diff else "NOT CAUGHT"))
        return 1 if board["broken"] or not all(diff for _, diff in verdicts) else 0
    return 1 if report.failed(board) else 0


def _private(args: argparse.Namespace) -> int:
    """The run on a copy of a real store. Its report quotes private text, so it stays in ``--out`` and only counts print."""
    if not (args.vault and args.state_root and args.out):
        raise RunError("--saves and --draw need --vault, --state-root and --out")
    ends = time.monotonic() + args.seconds if args.seconds else None
    out = private.private_root(args.out)
    os.umask(0o077)
    out.mkdir(parents=True, exist_ok=True)
    vault, state_root = args.vault.resolve(), args.state_root.resolve()
    file = args.saves.resolve() if args.saves else out / "cases.jsonl"
    if args.draw:
        from . import drawn

        if unknown := {*args.only} - {*drawn.KINDS}:
            raise RunError(f"--only takes one of {', '.join(drawn.KINDS)}, not {', '.join(sorted(unknown))}")
        drawn.write(_copy_store(vault, state_root), args.seed, args.draw, file, args.only)
    asked = len(saves(file))  # a fault in the file is worth more before the copy is made than after
    run = run_copy(["--saves", str(file)], vault, state_root, out, check=args.check, candidate=args.candidate, real=True, ends=ends)
    compared = {step.at.case for step in run.steps} - {OPENING.case}
    if args.candidate == SERVED and not any(step.python_made is None for step in run.steps if step.at != OPENING):
        run.broken.append("the engine made none of the saves that were compared")
    board = report.build([run], {"candidate": args.candidate, "fixtures": [run.fixture]})
    data, _ = report.write(board, out)
    print(f"cases: {len(compared)} of {asked}; steps: {board['steps']}; different: {board['different']}; "
          f"broken: {len(board['broken'])}")
    print(f"cases in which the candidate made every save itself: {board['kept']} of {asked}")
    for command, row in board["commands"].items():
        print(f"{command}: {row['matched']} equal, {row['different']} different, {row['uncompared']} made by Python in both")
    for reason, names in board["uncompared_reasons"].items():
        print(f"{reason}: {len(names)}")
    for cls, entry in board["classes"].items():
        print(f"{cls}: {entry['diffs']}")
    print(f"report: {data}")
    return 1 if report.failed(board) else 0
