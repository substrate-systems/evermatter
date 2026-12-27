"""A pull request runs a part of the read engine's tests. These checks hold what that part must have.

A page that the engine shows and Python withholds must not reach main, so a pull request runs every test that compares
access or visibility. `native/access_tests.txt` names them. The search below finds such a test by what it uses: the
access file, a governance store, a tombstone, a caller with fewer rights, a refusal over access, a page that another one
replaced; or by what its name or its first text says. It follows the fixtures, helpers and constants of the test through
the modules of `native/`. It finds too much rather than too little, so the list also says which found test is left out,
and why. A test that compares access in none of these ways is not found: add it to the list by hand.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native"

USES = re.compile(
    r"ACCESS_FILENAME|_access\.ya?ml|_Governance|governance_root|TOMBSTONE|tombstone|denied_scope_ids|superseded_by"
    r"|\b(?:write_rule|not_owner|supersedes)\b|\bconnector_boundary\s*="
    r"|[\"'](?:connector_boundary|governance|approval|replaced|held_fs)[\"']")
SAYS = re.compile(
    r"withh[eo]ld|hidden|\bhides?\b|secret|private|denied|\bcloses?d?\b|\block(?:s|ed)\b|may not|may no longer|fewer rights"
    r"|replace[sd]|deleted|removed|corrected|not the owner|\bpolicy\b|\baccess\b|leaves? the door", re.IGNORECASE)
#: Every test of their modules calls these, and each sends the governed frame of the owner whatever the test is about.
SENDS_ANY_FRAME = {"owner_frame", "engine_query", "page_read"}


def _runner():
    spec = importlib.util.spec_from_file_location("engine_run_tests", NATIVE / "run_tests.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _runner()


@functools.cache
def _module(folder: Path, stem: str) -> tuple[dict[str, tuple[ast.AST, str]], dict[str, tuple[str, str]]]:
    """What a module of `folder` defines at its top, with the source, and what it takes from another module there."""
    source = (folder / f"{stem}.py").read_text(encoding="utf-8")
    defined, taken = {}, {}
    for node in ast.parse(source).body:
        names = []
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names = [node.name]
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [name.id for target in targets for name in ast.walk(target) if isinstance(name, ast.Name)]
        elif isinstance(node, ast.ImportFrom) and node.module and (folder / f"{node.module}.py").is_file():
            taken.update({name.asname or name.name: (node.module, name.name) for name in node.names})
        # The segment leaves the decorators of a function out, and a parametrised case is a part of its test.
        lines = [ast.get_source_segment(source, node) or ""]
        lines += [ast.get_source_segment(source, one) or "" for one in getattr(node, "decorator_list", [])]
        defined.update({name: (node, "\n".join(lines)) for name in names})
    return defined, taken


def _reached(folder: Path, stem: str, name: str, seen: set[tuple[str, str]]) -> None:
    defined, taken = _module(folder, stem)
    if name in taken:
        return _reached(folder, *taken[name], seen)
    if name in SENDS_ANY_FRAME or name not in defined or (stem, name) in seen:
        return None
    seen.add((stem, name))
    for node in ast.walk(defined[name][0]):
        if isinstance(node, ast.Name):
            _reached(folder, stem, node.id, seen)
        elif isinstance(node, ast.arg):
            _reached(folder, stem, node.arg, seen)
    return None


def compares_access(folder: Path) -> dict[str, str]:
    """Each test of `folder` that the search finds, with what it was found by."""
    found = {}
    for path in sorted(folder.glob("test_*.py")):
        for name, (node, _source) in _module(folder, path.stem)[0].items():
            if not name.startswith("test_"):
                continue
            says = SAYS.search(name.replace("_", " ")) or SAYS.search(ast.get_docstring(node) or "")
            seen: set[tuple[str, str]] = set()
            _reached(folder, path.stem, name, seen)
            uses = next(
                (f"{match[0]} in {reached}" for stem, reached in sorted(seen, key=lambda one: one[1] != name)
                 if (match := USES.search(_module(folder, stem)[0][reached][1]))), None)
            if says or uses:
                found[f"native/{path.name}::{name}"] = uses or f"says {says[0]!r}"
    return found


def test_a_new_comparison_of_access_is_in_the_list_that_a_pull_request_runs() -> None:
    """Catches a new test of what a caller may see that would first run on main."""
    runs, left_out = runner.access_tests()
    known = {*runs, *left_out}
    # A module that runs whole on every pull request may stand without its tests.
    missing = {test: why for test, why in compares_access(NATIVE).items()
               if not {test, test.split("::", 1)[0]} & known}
    assert missing == {}, (
        "add each to native/access_tests.txt: 'run TEST' when it compares what a caller may see, else 'no TEST REASON'")


def test_the_list_names_tests_that_exist_once_and_gives_each_omission_a_reason() -> None:
    """Catches a renamed test that leaves the pull requests without a word."""
    runs, left_out = runner.access_tests()
    listed = [*runs, *left_out]
    assert len(listed) == len(set(listed)), sorted({one for one in listed if listed.count(one) > 1})
    for one in listed:
        module, _, name = one.partition("::")
        assert (ROOT / module).is_file(), one
        assert not name or name in _module(NATIVE, Path(module).stem)[0], one
    assert [one for one, reason in left_out.items() if not reason] == []


@pytest.mark.parametrize(("source", "found"), [
    ("def test_a_row(store):\n    store.write(ACCESS_FILENAME, 'x')\n", True),
    ("CASES = {'gone': {'superseded_by': 'x'}}\n\ndef helper():\n    return CASES\n\ndef test_a_row():\n    helper()\n", True),
    ("import pytest\n\n@pytest.mark.parametrize('why', ['governance'])\ndef test_a_row(why):\n    pass\n", True),
    ("def test_a_row_that_is_withheld():\n    pass\n", True),
    ("def test_a_row():\n    '''A page that its reader may not see.'''\n", True),
    ("def test_a_row_is_sorted():\n    assert sorted([2, 1]) == [1, 2]\n", False),
])
def test_the_search_finds_a_comparison_by_what_it_uses_or_says(tmp_path: Path, source: str, found: bool) -> None:
    """Catches a search that finds nothing, which would let every new test pass."""
    (tmp_path / "test_new.py").write_text(source, encoding="utf-8")
    assert bool(compares_access(tmp_path)) is found


def test_a_change_to_the_rules_of_access_builds_the_engine() -> None:
    """Catches a Python that starts to withhold a page while no job asks whether the engine still shows it."""
    source = (ROOT / "scripts/ci_change_scope.py").read_text(encoding="utf-8")
    prefixes = next(ast.literal_eval(node.value) for node in ast.parse(source).body
                    if isinstance(node, ast.Assign) and node.targets[0].id == "NATIVE_PATHS")
    for name in ("access", "governance/connector_boundary", "governance/policy", "governance/principal", "governance/raw_protection"):
        path = f"src/evermatter/{name}.py"
        assert (ROOT / path).is_file() and path.startswith(prefixes), path


def test_every_engine_test_module_is_in_one_part() -> None:
    """Catches a new module that no job runs, and one that two jobs run."""
    placed = [module for part in runner.PARTS for module in runner.modules(part)]
    placed += [f"native/test_{name}.py" for name in runner.IN_NO_PART]
    assert sorted(placed) == sorted(f"native/{path.name}" for path in NATIVE.glob("test_*.py"))


def test_the_workflow_runs_every_part_whole_on_a_full_run() -> None:
    """Catches a part that has no job, and a Full run that tests as little as a pull request does."""
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]["read-engine-tests"]
    assert sorted(job["strategy"]["matrix"]["part"]) == sorted(runner.PARTS)
    (step,) = [step for step in job["steps"] if "native/run_tests.py" in step.get("run", "")]
    # An empty word on every event but a pull request, and on a pull request the word that narrows the part.
    assert step["env"]["NARROW"] == "${{ needs.scope.outputs.full != 'true' && '--pull-request' || '' }}"
    assert step["run"].strip() == '.venv/bin/python native/run_tests.py "$PART" $NARROW'


def test_a_pull_request_runs_what_it_changes_and_every_access_test(monkeypatch) -> None:
    """Catches a selection that leaves out a changed module, the tests that a changed helper serves, or an access test."""
    listed = set(runner.access_tests()[0])
    chosen = {part: runner.selected(part, ["native/test_title_parity.py", "native/read_door_service.py"]) for part in runner.PARTS}
    everything = [one for part in chosen.values() for one in part]
    assert "native/test_title_parity.py" in chosen["pages and searches"]
    assert "native/test_read_door_search.py" in chosen["doors"], "it imports the changed helper"
    assert {one for one in listed if one not in everything and one.split("::", 1)[0] not in everything} == set()
    assert len(everything) == len(set(everything))
    assert "native/test_recall_day_hunt.py" not in everything, "neither changed nor about access"

    # A history that cannot be compared gives no narrower run.
    assert all(runner.selected(part, None) == runner.modules(part) for part in runner.PARTS)

    # A test of the debug build's clock runs once, on that build.
    monkeypatch.setenv("EVERMATTER_READ_ENGINE_DEBUG_BINARY", "debug-build")
    calls = runner.commands("pages and searches", runner.modules("pages and searches"))
    timed = [call for added, call in calls if added.get("EVERMATTER_READ_ENGINE_BINARY") == "debug-build"]
    assert [set(call) >= set(runner.TIMED) for call in timed] == [True]
    assert all(f"--deselect={node}" in calls[-1][1] for node in runner.TIMED)
