"""Run the tests that a change is most likely to break, in about two minutes.

    uv run python scripts/test_change.py              # the branch against origin/main, uncommitted work included
    uv run python scripts/test_change.py --list       # show the choice and run nothing
    uv run python scripts/test_change.py tests/test_x.py::test_y   # run exactly these, all cases

The choice starts with the edited tests, the changed test modules and the short
tests of the guard modules in `tests/pr_guard_modules.txt`. Next come the modules that earlier
commits changed together with the same source files, and those that use the rare
names on the changed source lines. Each module gets a share of the time, and
runs the cheapest case of each test function first. The choice depends only on
the commit, the change, the budget and the times that CI measured, never on what
an earlier run measured here or on the free memory. `gh` fetches CI's times when
the last copy is a day old; without any, each test counts as one without a time.

It is a fast local answer, not merge evidence: CI and the merge queue run the
rest. The run does not wait for disk syncs (`NOSYNC_SOURCE`); CI does.
Fewer workers run when memory is short, and the run then takes longer.

`--ci FILE` makes the choice for the pull request's likely-tests job in `ci.yml`
and runs nothing: it leaves out what the other jobs run, writes the choice to
FILE and prints the job's environment lines.
"""

from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from refresh_test_durations import recorded_times

ROOT = Path(__file__).resolve().parents[1]
#: Few enough for a machine that other work shares.
DEFAULT_WORKERS = 2
#: Free memory that one worker needs before the run adds it.
WORKER_BYTES = 2 * 1024**3
#: The share of the budget that one module may take: a changed test module, and any other.
#: Many changed modules divide `CHANGED_TOTAL` evenly, so that each of them runs.
CHANGED_SHARE = 0.25
CHANGED_TOTAL = 0.75
MODULE_SHARE = 0.02
#: Guard tests up to this long always run; CI runs all of them on each pull request.
GUARD_SECONDS = 1.0
#: Seconds charged where CI recorded nothing.
UNRECORDED_SECONDS = 0.5
UNRECORDED_MODULE_SECONDS = 3.0
#: Recorded CI seconds that one worker gets through in a second, without disk syncs.
CI_SECONDS_PER_SECOND = 1.25
#: Its tests need the `tui` extra, and one of its modules stops a run that lacks it.
TUI_TESTS = "tests/tui/"
TUI_COMMAND = f"uv run --extra tui --group tui-dev python -m pytest {TUI_TESTS}"
#: Recorded test seconds that the likely-tests job of a pull request may take, over its four workers.
CI_BUDGET_SECONDS = 1200
#: What that job charges for a test without a recorded time. Such a test is new, and a new test is often a slow one.
CI_UNRECORDED_SECONDS = 3.0
#: That job starts no test later than this after its worker started, so slow tests cannot fail it at the
#: session timeout in `ci.yml`. The merge queue runs what it leaves out.
CI_LIMIT_SECONDS = 900
_WORKER_STARTED = time.monotonic()
#: Preloaded so that a run does not wait for the disk. A killed process still leaves its written
#: data to the kernel, so only a power cut would differ.
NOSYNC_SOURCE = """
#include <fcntl.h>
int fsync(int fd) { return fcntl(fd, F_GETFD) < 0 ? -1 : 0; }
int fdatasync(int fd) { return fcntl(fd, F_GETFD) < 0 ? -1 : 0; }
"""
_CHOICE_ENV = "EVERMATTER_TEST_CHOICE"
_LIMIT_ENV = "EVERMATTER_TEST_CHOICE_LIMIT"
_OUT_OF_TIME = "left to the merge queue: the likely-tests job is out of time"
_TEST_MODULE = re.compile(r"tests/(?:\w+/)*test_\w+\.py")
_WORD = re.compile(r"[A-Za-z_]\w{3,}")


def git(*args: str, root: Path = ROOT) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=True, encoding="utf-8", errors="replace"
    ).stdout


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text))


def changed_files(base: str, root: Path = ROOT) -> list[str]:
    # A rename counts as both paths: the tests that name the old one are the likeliest to break.
    tracked = git("diff", "--no-renames", "--name-only", base, root=root).splitlines()
    return sorted({*tracked, *git("ls-files", "--others", "--exclude-standard", root=root).splitlines()})


def rank(
    changed: Iterable[str],
    changed_lines: str,
    history: Iterable[list[str]],
    modules: dict[str, set[str]],
) -> list[str]:
    """Test modules, the likeliest to break first.

    `history` holds the files of each earlier commit, `modules` the words of each test module.
    """
    source = {path for path in changed if path.startswith("src/")}
    score: Counter[str] = Counter({module: 1000.0 for module in changed if module in modules})

    together: Counter[tuple[str, str]] = Counter()
    commits: Counter[str] = Counter()
    for files in history:
        tests = [path for path in files if path in modules]
        # A commit that changes many modules says little about each of them.
        for path in source.intersection(files) if tests else ():
            commits[path] += 1
            for module in tests:
                together[path, module] += 1 / math.log2(2 + len(tests))
    for (path, module), weight in together.items():
        score[module] += weight / (3 + commits[path])

    # The module named after a changed file tests it, even when its name is too common a word to count below.
    named = {
        f"test_{name}.py" for path in map(Path, source) if path.suffix == ".py" for name in (path.stem, f"{path.parent.name}_{path.stem}")
    }
    for module in modules:
        if Path(module).name in named:
            score[module] += 10.0

    used_by = Counter(word for words in modules.values() for word in words)
    names = _words(changed_lines) | {Path(path).stem for path in source}
    names = {word for word in names if 0 < used_by[word] < 60 and ("_" in word or word != word.lower())}
    for module, words in modules.items():
        score[module] += 0.15 * math.sqrt(sum(1 / used_by[word] for word in names & words))
    return [module for module, value in sorted(score.items(), key=lambda item: (-item[1], item[0])) if value > 0]


def cheapest_first(
    items: Iterable[str], seconds: dict[str, float], limit: float, unrecorded: float = UNRECORDED_SECONDS
) -> tuple[set[str], float]:
    """The ids of one module that fit the limit, one case per function before any second case."""
    functions: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for item in items:
        functions[item.split("[")[0]].append((seconds.get(item, unrecorded), item))
    cases = [(turn, *case) for group in functions.values() for turn, case in enumerate(sorted(group))]
    chosen: set[str] = set()
    spent = 0.0
    for _turn, cost, item in sorted(cases):
        if spent + cost <= limit:
            spent += cost
            chosen.add(item)
    return chosen, spent


def plan(
    order: list[str], changed: Iterable[str], guards: Iterable[str], seconds: dict[str, float], budget: float
) -> dict[str, float]:
    """The seconds each module may take, changed modules first.

    A guard module may have no seconds of its own: its short tests run in any case (`choose`).
    """
    recorded: dict[str, list[str]] = defaultdict(list)
    for item in seconds:
        recorded[item.split("::")[0]].append(item)
    own = set(changed).intersection(order)
    changed_limit = budget * min(CHANGED_SHARE, CHANGED_TOTAL / max(1, len(own)))
    limits: dict[str, float] = dict.fromkeys(guards, 0.0)
    left = budget - sum(seconds[item] for guard in limits for item in recorded[guard] if seconds[item] <= GUARD_SECONDS)
    for module in order:
        if left <= 0 and module not in own:
            break
        limit = limits[module] = changed_limit if module in own else budget * MODULE_SHARE
        left -= cheapest_first(recorded[module], seconds, limit)[1] or UNRECORDED_MODULE_SECONDS
    return limits


def _tests(parent: ast.AST, prefix: str = "") -> Iterator[tuple[str, int, int]]:
    """Name, first line (decorators included) and last line of each test in a module or class."""
    for node in ast.iter_child_nodes(parent):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if node.name.startswith("test"):
                yield prefix + node.name, min([node.lineno, *(mark.lineno for mark in node.decorator_list)]), node.end_lineno
        else:
            yield from _tests(node, f"{prefix}{node.name}::" if isinstance(node, ast.ClassDef) else prefix)


def edited_tests(base: str, changed: Iterable[str], root: Path = ROOT) -> set[str]:
    """The id, without its case, of each test that the change adds or edits."""
    edited: set[str] = set()
    for module in changed:
        if not _TEST_MODULE.fullmatch(module) or not (root / module).is_file():
            continue
        try:
            tests = list(_tests(ast.parse((root / module).read_bytes())))
        except SyntaxError:
            continue  # pytest reports it when it collects the module.
        if git("ls-files", module, root=root):
            diff = git("diff", "--no-ext-diff", "--no-color", "-U0", base, "--", module, root=root)
            hunks = []
            for at, size in re.findall(r"^@@ \S+ \+(\d+),?(\d*) @@", diff, re.MULTILINE):
                # A hunk that only deletes stands between two lines, and either may belong to the edited test.
                lines = 2 if size == "0" else int(size or 1)
                hunks.append((int(at), int(at) + lines - 1))
        else:
            hunks = [(1, sys.maxsize)]
        edited |= {f"{module}::{name}" for name, first, last in tests if any(at <= last and first <= end for at, end in hunks)}
    return edited


def choose(
    ids: Iterable[str], limits: dict[str, float], guards: Iterable[str], seconds: dict[str, float],
    edited: Iterable[str] = (), unrecorded: float = UNRECORDED_SECONDS,
) -> set[str]:
    """The chosen ids: what fits each module's seconds, and whatever its cost, one case of each
    edited test and every short test of a guard module."""
    modules: dict[str, list[str]] = defaultdict(list)
    for item in ids:
        modules[item.split("::")[0]].append(item)
    chosen = {item for module, own in modules.items() for item in cheapest_first(own, seconds, limits.get(module, 0), unrecorded)[0]}
    short = {item for guard in guards for item in modules[guard] if seconds.get(item, UNRECORDED_SECONDS) <= GUARD_SECONDS}
    cases: dict[str, list[str]] = defaultdict(list)
    inherited: dict[str, list[str]] = defaultdict(list)
    for own in modules.values():
        for item in own:
            test = item.split("[")[0]
            cases[test].append(item)
            # A test that a class inherits has the id of that class, so its bare name finds it too.
            inherited[f"{item.split('::')[0]}::{test.split('::')[-1]}"].append(item)
    first = set()
    for test in edited:
        if own := cases.get(test) or inherited.get(f"{test.split('::')[0]}::{test.split('::')[-1]}"):
            first.add(min(own, key=lambda item: seconds.get(item, UNRECORDED_SECONDS)))
    return chosen | short | first


def pytest_collection_modifyitems(config, items) -> None:  # noqa: ANN001
    """Loaded with `-p test_change`: keep the chosen items only."""
    if not (raw := os.environ.get(_CHOICE_ENV)):
        return
    choice = json.loads(Path(raw).read_text(encoding="utf-8"))
    chosen = choose([item.nodeid for item in items], choice["limits"], guard_modules(), choice["seconds"],
                    choice["edited"], choice["unrecorded"])
    dropped = [item for item in items if item.nodeid not in chosen]
    config.hook.pytest_deselected(items=dropped)
    items[:] = [item for item in items if item.nodeid in chosen]


def pytest_runtest_setup(item) -> None:  # noqa: ANN001
    """Skip the tests that the likely-tests job has no time left for."""
    limit = float(os.environ.get(_LIMIT_ENV) or math.inf)
    if time.monotonic() - _WORKER_STARTED > limit:
        import pytest

        pytest.skip(_OUT_OF_TIME)


def pytest_terminal_summary(terminalreporter) -> None:  # noqa: ANN001
    """Name the number of tests left out in the job summary: the job passes without them."""
    left = sum(_OUT_OF_TIME in str(report.longrepr) for report in terminalreporter.stats.get("skipped", []))
    if left and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
        with open(summary, "a", encoding="utf-8") as file:
            file.write(f"The likely-tests job ran out of time and left {left} chosen tests to the merge queue.\n")


def cache() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "evermatter-tests"


@functools.cache
def recorded_seconds() -> dict[str, float]:
    """The times that CI measured. Times measured here would let a failing test that turned slow drop out of the next choice."""
    return recorded_times(cache() / "test-times.json")


def guard_modules() -> list[str]:
    lines = (ROOT / "tests/pr_guard_modules.txt").read_text(encoding="utf-8").splitlines()
    return [line for line in lines if _TEST_MODULE.fullmatch(line) and (ROOT / line).is_file()]


def likely_modules(base: str, changed: list[str]) -> list[str]:
    # These measure time on a quiet machine, so a shared one gives them no meaning.
    measured = (ROOT / ".github/workflows/latency-measurements.yml").read_text(encoding="utf-8")
    skipped = set(_TEST_MODULE.findall(measured)) - set(changed)
    modules = {
        path: _words((ROOT / path).read_text(encoding="utf-8"))
        for path in git("ls-files", "-co", "--exclude-standard", "tests").splitlines()
        if _TEST_MODULE.fullmatch(path) and path not in skipped and not path.startswith(TUI_TESTS) and (ROOT / path).is_file()
    }
    log = git("log", "--first-parent", "--no-merges", "--format=%x01", "--name-only", base, "--", "src", "tests")
    history = [block.replace("src/exomem/", "src/evermatter/").split("\n") for block in log.split("\x01")[1:]]
    diff = git("diff", "--no-renames", "-U0", base, "--", "src")
    lines = [line[1:] for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")]
    # A hunk header names the function that the lines stand in.
    lines += re.findall(r"^@@ .*? @@(.*)", diff, re.MULTILINE)
    lines += [(ROOT / path).read_text(encoding="utf-8") for path in changed if path.startswith("src/")
              and path.endswith(".py") and (ROOT / path).is_file() and not git("ls-files", path)]
    return rank(changed, "\n".join(lines), history, modules)


def ci_choice(base: str, changed: list[str], guards: Iterable[str]) -> dict[str, float]:
    """The likely core tests outside the changed, guard, harness and serial timing modules."""
    elsewhere = {*changed, *guards, *(ROOT / "tests/harness_modules.txt").read_text(encoding="utf-8").splitlines()}
    # The serial jobs own these modules; core-tests names them in its environment.
    elsewhere |= {value for name, value in os.environ.items() if re.fullmatch(r"EXOMEM_SERIAL_\w+_MODULE", name)}
    order = [module for module in likely_modules(base, changed) if module not in elsewhere]
    return plan(order, (), (), {**unrecorded_tests(order), **recorded_seconds()}, CI_BUDGET_SECONDS)


def unrecorded_tests(modules: Iterable[str], root: Path = ROOT) -> dict[str, float]:
    """The CI charge of each test function without a recorded time, so `plan` counts it too."""
    known = {item.split("[")[0] for item in recorded_seconds()}
    names = (f"{module}::{name}" for module in modules
             for name, _first, _last in _tests(ast.parse((root / module).read_bytes())))
    return {name: CI_UNRECORDED_SECONDS for name in names if name not in known}


def write_choice(
    path: Path, limits: dict[str, float], edited: Iterable[str] = (), unrecorded: float = UNRECORDED_SECONDS
) -> None:
    """The file that `pytest_collection_modifyitems` reads. It holds the times too, so each worker chooses the same tests."""
    choice = {"limits": limits, "edited": sorted(edited), "unrecorded": unrecorded, "seconds": recorded_seconds()}
    path.write_text(json.dumps(choice), encoding="utf-8")


def workers(wanted: int) -> int:
    """At most `wanted`, and fewer when memory or processors are short."""
    try:
        meminfo = Path("/proc/meminfo").read_text(encoding="ascii")
        free = int(re.search(r"^MemAvailable:\s+(\d+) kB", meminfo, re.MULTILINE)[1]) * 1024
    except (OSError, TypeError):
        free = wanted * WORKER_BYTES
    return max(1, min(wanted, os.cpu_count() or 1, free // WORKER_BYTES))


def nosync_library() -> str | None:
    """The compiled preload library, or None where this machine cannot build one."""
    compiler = shutil.which("cc")
    if not sys.platform.startswith("linux") or compiler is None:
        return None
    try:
        library = cache() / f"nosync-{hashlib.sha256(NOSYNC_SOURCE.encode()).hexdigest()[:16]}.so"
        library.parent.mkdir(parents=True, exist_ok=True)
        if not library.exists():
            partial = library.with_suffix(f".{os.getpid()}")
            build = [compiler, "-O2", "-shared", "-fPIC", "-x", "c", "-", "-o", str(partial)]
            subprocess.run(build, input=NOSYNC_SOURCE, text=True, check=True)
            partial.replace(library)
    except (OSError, subprocess.CalledProcessError):
        return None  # A sandbox may refuse the cache folder, and a compiler may lack its headers.
    return str(library)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tests", nargs="*", help="run exactly these test ids instead of a choice")
    parser.add_argument("--base", default="origin/main", help="compare with the merge base of this ref")
    parser.add_argument("--minutes", type=float, default=2, help="how long the run may take (default 2)")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="at most this many workers (default %(default)s)")
    parser.add_argument("--list", action="store_true", help="print the chosen modules and stop")
    parser.add_argument("--ci", metavar="FILE", type=Path, help="write the likely-tests job's choice and stop")
    args = parser.parse_args(argv)

    if any((ROOT / item.split("::")[0]).resolve().is_relative_to(ROOT / TUI_TESTS) for item in args.tests):
        parser.error(f"{TUI_TESTS} needs the tui extra: {TUI_COMMAND}")
    wanted = max(1, args.workers)
    count = workers(wanted)
    limits: dict[str, float] = {}
    changed: list[str] = []
    if not args.tests:
        base = git("merge-base", args.base, "HEAD").strip()
        changed = changed_files(base)
        budget = args.minutes * 60 * wanted * CI_SECONDS_PER_SECOND
        if args.ci:
            limits = ci_choice(base, changed, guard_modules())
            write_choice(args.ci, limits, unrecorded=CI_UNRECORDED_SECONDS)
            # An empty list would collect the whole tier; a name that no module has collects nothing.
            modules = " ".join(limits) or "none"
            print(f"{_CHOICE_ENV}={args.ci}\n{_LIMIT_ENV}={CI_LIMIT_SECONDS}\nEXOMEM_CHANGED_TESTS={modules}\nPYTHONPATH={ROOT / 'scripts'}")
            return 0
        limits = plan(likely_modules(base, changed), changed, guard_modules(), recorded_seconds(), budget)
        if any(path.startswith((TUI_TESTS, "src/evermatter/tui/")) for path in changed):
            print(f"This run leaves out {TUI_TESTS}: {TUI_COMMAND}")
        if args.list:
            print("\n".join(limits))
            return 0

    scratch = Path(tempfile.mkdtemp(prefix="evt-"))
    (scratch / "state").mkdir()
    # The product keeps its state under XDG_STATE_HOME, and under LOCALAPPDATA on Windows.
    state = dict.fromkeys(("XDG_STATE_HOME", "LOCALAPPDATA"), str(scratch / "state"))
    environment = {**os.environ, "TMPDIR": str(scratch), **state}
    if limits:
        choice = scratch / "choice.json"
        write_choice(choice, limits, edited_tests(base, changed))
        environment[_CHOICE_ENV] = str(choice)
        environment["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "scripts"), os.environ.get("PYTHONPATH")]))
    selected = args.tests or list(limits)
    if library := nosync_library():
        environment["LD_PRELOAD"] = " ".join(filter(None, [library, os.environ.get("LD_PRELOAD")]))
    else:
        print("This machine cannot build the library that skips disk syncs, so this run waits for them and takes longer.")

    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", str(count), "--dist", "worksteal",
               "-o", "timeout=180", *(["-p", "test_change"] if limits else []), *selected]
    print(f"{len(selected)} test modules or ids, {count} workers", flush=True)
    if count < wanted:
        print("Memory or processors are short, so this run takes longer than planned.", flush=True)
    code = subprocess.run(command, cwd=ROOT, env=environment).returncode
    if code:
        print(f"Test files kept in {scratch}")
    else:
        shutil.rmtree(scratch, ignore_errors=True)
    print("CI and the merge queue run the tests that this run left out, with disk syncs on.")
    if own := [module for module in changed if module in limits]:
        print(f"A changed test module may have run in part. To run all of it: uv run python scripts/test_change.py {' '.join(own)}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
