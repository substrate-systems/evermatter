"""Run one part of the read engine's Python tests: the whole part, or what a pull request needs of it.

`ci.yml` runs each part of `PARTS` in a job of its own, with one worker for each processor. A Full run, which main and
a release are judged by, runs every test. A pull request runs `--pull-request`: the modules under `native/` that it
changes, and every test that `native/access_tests.txt` names, because a page that the engine shows and Python withholds
must not reach main. A pull request whose history cannot be compared runs every test.

`tests/test_engine_test_tiers.py` fails when a module is in no part or in two, and when a test that compares access is
not in that list.

Usage, from the repository root, with the engine that `EVERMATTER_READ_ENGINE_BINARY` names installed and its debug
build in `EVERMATTER_READ_ENGINE_DEBUG_BINARY`:

    python native/run_tests.py PART [--pull-request] [--collect-only]
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACCESS_TESTS = ROOT / "native/access_tests.txt"

#: The tests of a service share one service for a module, so a worker takes a whole module of `doors`. The modules are
#: divided so that no part takes much longer than the slowest module of `doors`, which cannot be divided.
PARTS = {
    "pages and searches": ("worksteal", (
        "cited_by_parity", "folded_names_parity", "operand_proof", "page_links_parity", "page_roles_parity",
        "query_records_parity", "read_page_parity", "read_units_parity", "recheck_L1", "review_L1", "review_R4",
        "search_hunt", "search_parity", "title_parity", "vector_search_parity",
    )),
    "recalls": ("worksteal", (
        "recall_behind", "recall_conversation_parity", "recall_day_hunt", "recall_day_parity", "recall_hunt",
        "recall_parity", "recall_units_parity", "recall_work_parity", "review_B1", "review_R1", "review_R2", "review_R3",
    )),
    "doors": ("loadfile", (
        "read_door_recall", "read_door_search", "read_door_service", "read_engine", "read_engine_store_swap",
        "recheck_H1", "review_H1",
    )),
}
#: `test_recall_day_time.py` measures time on an idle computer, and no workflow runs it.
IN_NO_PART = ("recall_day_time",)

#: This module has its own fixtures and runs without those of the service tests.
ALONE = "native/test_read_engine.py"
#: The installed engine is a release build and has the real clock alone. These tests end a read at a chosen look at the
#: clock (`store.rs`), so they run on a debug build.
TIMED = (
    "native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole",
    "native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them",
)


def access_tests(path: Path = ACCESS_TESTS) -> tuple[list[str], dict[str, str]]:
    """The tests that a pull request always runs, and those that were looked at and left out, each with its reason."""
    runs, left_out = [], {}
    for line in path.read_text(encoding="utf-8").splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "run":
            runs.append(rest.strip())
        elif kind == "no":
            node, _, reason = rest.strip().partition(" ")
            left_out[node] = reason.strip()
        elif line.strip() and not line.startswith("#"):
            raise ValueError(f"{path.name}: a line starts with 'run', 'no' or '#', not {line!r}")
    return runs, left_out


def modules(part: str) -> list[str]:
    return [f"native/test_{name}.py" for name in PARTS[part][1]]


def changed_modules(paths: list[str], every: list[str]) -> set[str]:
    """The modules of `every` that a change to `paths` changes, or that import a helper under `native/` that it changes."""
    helpers = [Path(path).stem for path in paths if re.fullmatch(r"native/(?!test_)\w+\.py", path)]
    imports = re.compile(rf"^\s*(?:from|import)\s+(?:{'|'.join(helpers)})\b", re.MULTILINE) if helpers else None
    return {
        module for module in every
        if module in paths or (imports and imports.search((ROOT / module).read_text(encoding="utf-8")))
    }


def selected(part: str, paths: list[str] | None) -> list[str]:
    """The modules and tests of `part` that run: all of them where `paths` is None, else those a pull request needs."""
    every = modules(part)
    if paths is None:
        return every
    whole = changed_modules(paths, every)
    named = [node for node in access_tests()[0] if node.split("::", 1)[0] in every]
    return sorted(whole) + [node for node in named if node.split("::", 1)[0] not in whole]


def commands(part: str, chosen: list[str]) -> list[tuple[dict[str, str], list[str]]]:
    """The pytest calls for `chosen`, each with what it adds to the environment."""
    shared = {"PYTHONPATH": "tests"}
    timed = [node for node in TIMED if node in chosen or node.split("::", 1)[0] in chosen]
    alone = [one for one in chosen if one.split("::", 1)[0] == ALONE]
    rest = [one for one in chosen if one not in timed and one not in alone]
    calls: list[tuple[dict[str, str], list[str]]] = []
    if alone:
        calls.append(({}, alone))
    if timed:
        debug = os.environ["EVERMATTER_READ_ENGINE_DEBUG_BINARY"]
        calls.append(({**shared, "EVERMATTER_READ_ENGINE_BINARY": debug}, ["-p", "conftest", *timed]))
    if rest:
        workers = ["-n", "auto", "--dist", PARTS[part][0]]
        calls.append((shared, ["-p", "conftest", *workers, *(f"--deselect={node}" for node in timed), *rest]))
    return calls


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("part", choices=PARTS)
    parser.add_argument("--pull-request", action="store_true", help="run the changed modules and the access tests only")
    parser.add_argument("--collect-only", action="store_true", help="name the tests and run none")
    args = parser.parse_args()
    paths = None
    if args.pull_request:
        sys.path.insert(0, str(ROOT / "scripts"))
        from ci_change_scope import changed_paths

        paths = changed_paths()
    chosen = selected(args.part, paths)
    print(f"{args.part}: {'every test' if chosen == modules(args.part) else f'{len(chosen)} modules and tests'}", flush=True)
    failed = 0
    for added, call in commands(args.part, chosen):
        extra = ["--collect-only"] if args.collect_only else ["--durations=10"]
        # Every call runs, so that one run shows every failure.
        failed |= subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *extra, *call], cwd=ROOT, env={**os.environ, **added}).returncode
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
