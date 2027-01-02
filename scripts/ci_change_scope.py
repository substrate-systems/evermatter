"""Choose the core and harness test jobs for this CI run.

A pull request runs no core or harness shard. It runs its own changed test
modules instead, and the repository-wide guard modules that
`tests/pr_guard_modules.txt` lists: core modules on every runtime that Full
covers, and harness modules (those listed in `tests/harness_modules.txt`) on
the floor runtime, the first one listed. A push to main runs every shard of
both tiers on the floor runtime, unless the merge queue (`scripts/merge_queue.py`)
already passed every shard on the same tree, and a Full run (`release_evidence.FULL_EVENTS`)
runs every shard on every runtime. A pull request whose history this script
cannot compare runs every shard on the floor runtime.

A pull request, draft or ready, that changes only prose and specifications
runs only the docs tests: `docs/`, `openspec/`, or Markdown at the repository
root other than `README.md`. None of these paths is a package input (the wheel
builds from `src/` only, and the sdist adds `README.md`, `LICENSE` and
`pyproject.toml`), and no runtime code reads them. Tests can read them, so a
docs-only change still runs every test that carries the `reads_repository_docs`
marker, in shard 1 of each tier, and `tests/repository_docs_reads.py` fails any
test that reads these paths without the marker.

`changed_tests` names the test modules that the pull request runs: those it adds
or changes, plus the guard modules unless it is docs-only. Each changed-tests
entry runs enough groups that each carries at most `_GROUP_SECONDS` of measured
test time. A pull request that changes `src/` also gets one likely-tests entry,
shard 0 of the core matrix: `scripts/test_change.py --ci` picks its tests inside
the job, from the other core modules that the change is most likely to break.

Run from a merge checkout with at least two commits of history, naming what
the calling job leaves out on a docs-only change. It writes `docs_only`,
`pytest_args` and `changed_tests` to `$GITHUB_OUTPUT` and reports the omission
in the job summary. The caller that sets `FULL_PYTHON_VERSIONS` (a JSON list,
floor first), `CORE_SHARDS` and `HARNESS_SHARDS` also gets `python_versions`
(the runtimes of this run's full test jobs) and `core_matrix` and
`harness_matrix`: JSON lists of matrix include entries with `python-version`,
`shard` and `splits`, plus `selection` on a changed-tests entry.

Usage: ci_change_scope.py "<what this job omits on a docs-only change>"
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

DOCS_MARKER = "reads_repository_docs"

#: The shape of a pytest module path under tests/. It checks the path's format,
#: not its meaning, and keeps a newline in a file name from adding a line to
#: `$GITHUB_OUTPUT` or `$GITHUB_ENV`.
_TEST_MODULE = re.compile(r"tests/(?:[A-Za-z0-9_]+/)*test_[A-Za-z0-9_]+\.py")

#: The modules that the harness tier runs; every other changed module is core.
_HARNESS_MODULES = Path("tests/harness_modules.txt")
#: The modules that guard a repository-wide invariant, which a change elsewhere can break.
#: A pull request that is not docs-only runs them whatever else it changes.
_GUARD_MODULES = Path("tests/pr_guard_modules.txt")
#: The recorded test time that sizes one changed-tests group; the jobs then split by the number of tests. `--dist loadfile`
#: can run one module's share on a single worker, so this stays below the core
#: job's `--session-timeout` (1400 s) with room for one 180 s test and new tests.
#: The harness tier caps a worker at 1320 s, which holds while no single harness
#: module's measured share exceeds it; the full harness shards enforce the same bound.
_GROUP_SECONDS = 1000
#: The core-tests steps know the likely-tests entry by its shard, which no other entry uses.
_LIKELY_TESTS = {"shard": 0, "splits": 1, "selection": "likely tests"}

#: Repository layout, not vocabulary: these trees hold prose and specifications,
#: and the package build never includes them (pyproject wheel and sdist inputs).
_DOCS_TREES = ("docs", "openspec")
# A change here can alter the native read engine, the frame it reads by, the files it shares with the worker, what it is
# scored against, the door that serves its replies, the route of its saves with the history, tokens and times that Python
# stores and verifies for a collection, which it writes too, the modules that decide what a read may show, or this list
# itself, so it builds the engine. The workflow and the modules that only supply a value of the frame are left out: they
# change in too many pull requests for a Rust build in each. Full on main and before a release builds the engine after any
# change.
# `test_a_change_to_what_the_engine_embeds_or_its_frame_is_built_from_builds_the_engine` and
# `test_a_change_to_an_access_rule_that_the_engines_tests_use_builds_the_engine` name a path that is missing. The modules
# whose rules the engine repeats for a save are not in the list: `builds_the_engine` finds them.
NATIVE_PATHS = (
    "native/", "benchmarks/read_conformance/", "benchmarks/write_conformance/", "scripts/ci_change_scope.py",
    "src/evermatter/cell_read_", "src/evermatter/cloud_cell.py", "src/evermatter/read_door", "src/evermatter/read_engine", "src/evermatter/read_gate.py", "src/evermatter/reply_",
    "src/evermatter/save_", "src/evermatter/collection_store/history.py", "src/evermatter/collection_store/timeline.py",
    "src/evermatter/collection_store/tokens.py", "src/evermatter/collection_store/writer.py",
    # Decides what a read may show.
    "src/evermatter/access.py", "src/evermatter/governance/", "src/evermatter/collection_store/governance.py",
    "src/evermatter/collection_store/ownership.py", "src/evermatter/find_corpus.py", "src/evermatter/provenance.py",
    "src/evermatter/published_admission.py", "src/evermatter/record_governance.py", "src/evermatter/reserved_paths.py",
    "src/evermatter/sensitivity_classes.py", "src/evermatter/source_corrections.py",
    "src/evermatter/vault_store/ownership.py", "src/evermatter/vault_store/sensitivity_lineage.py",
    # Carries the frame, or a value or file of it.
    "src/evermatter/collection_store/connection.py", "src/evermatter/collection_store/title_lookup.py",
    "src/evermatter/deferred_index.py", "src/evermatter/held_uploads.py", "src/evermatter/kbdir.py", "src/evermatter/originals.py",
    "src/evermatter/record_formats.py", "src/evermatter/row_name_index.py", "src/evermatter/runtime_state.py",
    "src/evermatter/session_emission.py", "src/evermatter/approvals_frame.py", "src/evermatter/procedure_approval.py", "src/evermatter/review_state.py",
    "src/evermatter/vocabulary/packs/core/note-types.yaml", "src/evermatter/vocabulary/packs/core/recall-grammar.json",
    "tests/fixtures/row_name_spellings.json", "tests/fixtures/row_names.json",
    # Writes a settings file of one value, which the engine writes too. Its code names both modules without a rule of theirs.
    "src/evermatter/reporting_detail.py", "src/evermatter/time_zone_setting.py",
    # The two readers of links in a preview, and the cases that both must read alike.
    "src/evermatter/preview_links.py", "tests/fixtures/preview_links.json",
)
#: The folders of the engine's source that serve a recall or a search. The code for saves is in the others.
_READS_ALONE = ("recall", "search")
#: The one root Markdown file that is a package input (the sdist readme).
_PACKAGED_MARKDOWN = "README.md"


def is_docs_path(path: str) -> bool:
    """True for a repository-relative POSIX path that only docs tests can read."""
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    if parts[0] in _DOCS_TREES:
        return True
    return len(parts) == 1 and parts[0].endswith(".md") and parts[0] != _PACKAGED_MARKDOWN


def builds_the_engine(paths: list[str], root: Path = Path(".")) -> bool:
    """Whether the change can alter the native engine, or a rule of Python's that the engine repeats for a save.

    Python and the engine write the same pages. When only one of them has a new rule, a save can lose text that a person
    wrote. The engine's comments name what they repeat, as in `edit.apply_section_edit`, or in (`edit`) for a whole file.
    """
    if any(path.startswith(NATIVE_PATHS) for path in paths):
        return True
    engine = root / "native/read-engine/src"
    sources = (source for source in engine.rglob("*.rs") if source.relative_to(engine).parts[0] not in _READS_ALONE)
    rules = "".join(source.read_text(encoding="utf-8") for source in sources)

    def is_repeated(path: str) -> bool:
        if not path.startswith("src/evermatter/") or not path.endswith(".py"):
            return False
        parts = PurePosixPath(path.removesuffix("/__init__.py").removesuffix(".py")).parts[2:]
        names = [".".join(parts[start:]) for start in range(len(parts))]
        return any(f"`{name}." in rules or f"(`{name}`)" in rules for name in names)

    return any(map(is_repeated, paths))


def changed_paths() -> list[str] | None:
    """Every path the pull request changes, or None when history is missing.

    `HEAD` is the merge commit and `HEAD^1` its base, so this is the complete
    change. `--no-renames` reports a rename as both of its paths.
    """
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return [path for path in result.stdout.split("\0") if path]


def docs_only(paths: list[str] | None) -> bool:
    # An empty merge diff changes nothing that a test could observe.
    return paths is not None and all(is_docs_path(path) for path in paths)


def changed_test_modules(paths: list[str], root: Path = Path(".")) -> list[str]:
    """The test modules among `paths` that exist in the merge checkout, sorted.

    A deleted module, a helper that pytest does not collect, and a path outside
    the module format are left out.
    """
    return sorted(
        path for path in set(paths) if _TEST_MODULE.fullmatch(path) and (root / path).is_file()
    )


def pull_request_modules(paths: list[str], root: Path = Path(".")) -> list[str]:
    """The test modules a pull request runs: its changed ones plus the guard modules, sorted.

    A docs-only pull request adds no guard module; its docs tests run by marker instead.
    A missing guard file fails the job; it never drops the guards silently.
    """
    modules = set(changed_test_modules(paths, root))
    if not docs_only(paths):
        lines = (root / _GUARD_MODULES).read_text(encoding="utf-8").splitlines()
        guards = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
        modules.update(changed_test_modules(guards, root))
    return sorted(modules)


def changed_test_groups(
    modules: list[str], python: str, durations: dict[str, float], shards: int,
    *, unchanged_guards: frozenset[str] = frozenset(),
) -> list[dict]:
    """Size the matrix for one runtime while keeping an allowance for unmeasured tests.

    Each unmeasured changed module gets a group's allowance. Unchanged guards
    share one allowance for missing measurements because the guard list admits
    only cheap checks. Use their measured total if it exceeds that allowance.
    """
    chosen = set(modules)
    guards = chosen & unchanged_guards
    changed = chosen - guards
    seconds, guard_seconds = 0.0, 0.0
    measured = set()
    for node, elapsed in durations.items():
        module = node.split("::", 1)[0]
        if module not in chosen:
            continue
        measured.add(module)
        if module in guards:
            guard_seconds += elapsed
        else:
            seconds += elapsed
    if guards - measured:
        guard_seconds = max(guard_seconds, _GROUP_SECONDS)
    seconds += guard_seconds + _GROUP_SECONDS * len(changed - measured)
    groups = min(shards, max(1, math.ceil(seconds / _GROUP_SECONDS)))
    return [
        {"python-version": python, "shard": group, "splits": groups, "selection": f"changed tests {group}/{groups}"}
        for group in range(1, groups + 1)
    ]


def _shards(runtimes: list[str], splits: int) -> list[dict]:
    return [
        {"python-version": python, "shard": shard, "splits": splits}
        for python in runtimes
        for shard in range(1, splits + 1)
    ]


def job_matrices(
    paths: list[str] | None,
    *,
    full: bool,
    runtimes: list[str],
    core_shards: int,
    harness_shards: int,
    durations: dict[str, float],
    root: Path = Path("."),
) -> tuple[list[dict], list[dict]]:
    """The core and harness matrix include entries for this run.

    `paths` is the pull request's change, or None for any other event and for
    a pull request whose history cannot be compared. `runtimes` is Full's
    runtime list, floor first. `durations` are the recorded test times that size
    the changed-test groups; no shard splits by them.
    """
    floor = runtimes[:1]
    if paths is None:
        chosen = runtimes if full else floor
        return _shards(chosen, core_shards), _shards(chosen, harness_shards)
    if docs_only(paths):
        # pytest_args selects every marked test in shard 1 of 1.
        return _shards(floor, 1), _shards(floor, 1)
    modules = pull_request_modules(paths, root)
    if not modules:
        return [], []
    listed = {line.strip() for line in (root / _HARNESS_MODULES).read_text(encoding="utf-8").splitlines()}
    harness = [module for module in modules if module in listed]
    core = [module for module in modules if module not in listed]
    unchanged_guards = frozenset(set(modules) - set(changed_test_modules(paths, root)))

    def entries(chosen: list[str], pythons: list[str], shards: int) -> list[dict]:
        if not chosen:
            return []
        return [
            entry for python in pythons for entry in changed_test_groups(
                chosen, python, durations, shards, unchanged_guards=unchanged_guards,
            )
        ]

    likely = [{"python-version": python, **_LIKELY_TESTS} for python in floor if any(p.startswith("src/") for p in paths)]
    return entries(core, runtimes, core_shards) + likely, entries(harness, floor, harness_shards)


def main(omitted: str) -> int:
    event = os.environ.get("EVENT_NAME", "")
    paths = changed_paths() if event == "pull_request" else None
    only_docs = docs_only(paths)
    # The matrix and pytest consume this same decision so a single shard covers the whole docs tier.
    pytest_args = f"-m {DOCS_MARKER} --splits=1 --group=1" if only_docs else ""
    modules = pull_request_modules(paths) if paths is not None else []
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"docs_only={'true' if only_docs else 'false'}\n")
        output.write(f"pytest_args={pytest_args}\n")
        output.write(f"changed_tests={' '.join(modules)}\n")
        # Only the scope job builds the test matrices; other callers read the docs decision.
        if "FULL_PYTHON_VERSIONS" in os.environ:
            # release_evidence.py scope owns the Full decision; the workflow passes it here.
            # A missing or unexpected value must stop the job: a silent False would drop Full's runtimes.
            full = {"true": True, "false": False}[os.environ["FULL"]]
            # Rust builds run on Full and on pull requests that can alter what the engine does, never on other pushes.
            native = full or (event == "pull_request" and (paths is None or builds_the_engine(paths)))
            output.write(f"native={str(native).lower()}\n")
            runtimes = json.loads(os.environ["FULL_PYTHON_VERSIONS"])
            durations = {}
            if modules:
                # Imported here: the other callers of this module need no times.
                from test_change import recorded_seconds

                durations = recorded_seconds()
            core, harness = job_matrices(
                paths,
                full=full,
                runtimes=runtimes,
                core_shards=int(os.environ["CORE_SHARDS"]),
                harness_shards=int(os.environ["HARNESS_SHARDS"]),
                durations=durations,
            )
            # The merge queue already ran every shard on this exact tree (scripts/merge_queue.py tested).
            queue_tested = os.environ.get("QUEUE_TESTED") == "true" and not full
            if queue_tested:
                core, harness = [], []
            output.write(f"python_versions={json.dumps(runtimes if full else runtimes[:1])}\n")
            output.write(f"core_matrix={json.dumps(core, separators=(',', ':'))}\n")
            output.write(f"harness_matrix={json.dumps(harness, separators=(',', ':'))}\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and os.environ.get("QUEUE_TESTED") == "true" and os.environ.get("FULL") == "false":
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(
                "The merge queue passed every core and harness shard on this exact tree, "
                "so this run skips them.\n"
            )
    if only_docs and summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(
                f"Docs-only change: {omitted} did not run. Every change is in docs, "
                "OpenSpec or root Markdown, so this job makes no claim about them.\n"
                "Core and harness shard 1 each run all their marked tests; "
                "CI omits the other core and harness shard jobs.\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
