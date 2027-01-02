"""Run one part of the read engine's Python tests, each part in a job of its own in `ci.yml`.

The job `engine-saves` runs the modules that compare its saves. `test_every_engine_test_module_is_in_one_part` fails when a
module of `native/` is in no part and not in that job, or in two of them.

Usage, from the repository root, with the engine that `EVERMATTER_READ_ENGINE_BINARY` names installed and its debug
build in `EVERMATTER_READ_ENGINE_DEBUG_BINARY`:

    python native/run_tests.py PART [--collect-only]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: The tests of a service share one service for a module, so a worker takes a whole module of `doors`. The modules are
#: divided so that no part takes much longer than the slowest module of `doors`, which cannot be divided.
PARTS = {
    "pages and searches": ("worksteal", (
        "approval_list_generated", "approval_list_parity", "cited_by_parity", "cover_folder_lists", "cover_page_missing",
        "cover_page_names", "cover_page_shown", "cover_page_units", "cover_record_queries", "cover_record_sums",
        "cover_record_title_names", "cover_search_filters", "cover_search_hits", "cover_search_listing", "cover_search_pages",
        "equal_many_languages", "equal_page_links", "equal_record_titles", "equal_search_excerpts",
        "equal_search_filters", "equal_search_vectors", "folded_names_parity", "missing_names_parity",
        "operand_proof", "page_links_parity", "page_roles_parity", "query_records_parity", "read_page_hunt",
        "read_page_parity", "read_units_parity", "recheck_L1", "review_L1", "review_R4",
        "root_layout_pages_parity", "search_hunt", "search_paging_parity", "search_parity", "title_parity",
        "vector_search_parity",
    )),
    "recalls": ("worksteal", (
        "cover_recall_agenda", "cover_recall_day_rows", "cover_recall_leads", "cover_recall_method",
        "cover_recall_near", "cover_recall_routing", "cover_recall_session_units", "cover_recall_subject",
        "equal_recall_days", "equal_recall_names", "equal_recall_size", "equal_recall_turns", "recall_behind",
        "recall_contained", "recall_conversation_parity", "recall_day_hunt", "recall_day_parity", "recall_drawn",
        "recall_hunt", "recall_parity", "recall_referential_cue", "recall_units_parity", "recall_work_parity",
        "review_B1", "review_R1", "review_R2", "review_R3",
    )),
    "doors": ("loadfile", (
        "cell_read_engine", "read_door_faults", "read_door_recall", "read_door_search", "read_door_service", "read_engine",
        "read_engine_store_swap", "recheck_H1", "review_H1", "damaged_stores", "save_protocol",
    )),
}
#: These two measure time, so only `latency-measurements.yml` runs them, each night.
IN_NO_PART = ("recall_day_time", "read_times")

#: These modules have their own fixtures and run without those of the service tests.
ALONE = ("native/test_read_engine.py", "native/test_save_protocol.py")
#: The installed engine is a release build and has the real clock alone. These tests end a read at a chosen look at the
#: clock (`store.rs`), so they run on a debug build.
TIMED = (
    "native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole",
    "native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them",
)


def modules(part: str) -> list[str]:
    return [f"native/test_{name}.py" for name in PARTS[part][1]]


def commands(part: str) -> list[tuple[dict[str, str], list[str]]]:
    """The pytest calls for `part`, each with what it adds to the environment."""
    every = modules(part)
    shared = {"PYTHONPATH": "tests"}
    timed = [node for node in TIMED if node.split("::", 1)[0] in every]
    calls: list[tuple[dict[str, str], list[str]]] = []
    if alone := [module for module in every if module in ALONE]:
        calls.append(({}, alone))
    if timed:
        debug = os.environ["EVERMATTER_READ_ENGINE_DEBUG_BINARY"]
        calls.append(({**shared, "EVERMATTER_READ_ENGINE_BINARY": debug}, ["-p", "conftest", *timed]))
    calls.append((shared, [
        "-p", "conftest", "-n", "auto", "--dist", PARTS[part][0],
        *(f"--deselect={node}" for node in timed), *(module for module in every if module not in ALONE)]))
    return calls


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("part", choices=PARTS)
    parser.add_argument("--collect-only", action="store_true", help="name the tests and run none")
    args = parser.parse_args()
    failed = 0
    for added, call in commands(args.part):
        extra = ["--collect-only"] if args.collect_only else ["--durations=10"]
        # Every call runs, so that one run shows every failure.
        failed |= subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *extra, *call], cwd=ROOT, env={**os.environ, **added}).returncode
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
