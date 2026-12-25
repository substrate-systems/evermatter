"""scripts/test_change.py: which tests a local run picks for a change."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(_SCRIPTS))
_SPEC = importlib.util.spec_from_file_location("test_change_script", _SCRIPTS / "test_change.py")
test_change = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(test_change)

CORE = "src/evermatter/orchard.py"


@pytest.fixture(autouse=True)
def no_published_times(monkeypatch):
    """No test asks GitHub for the times that CI measured."""
    test_change.recorded_seconds.cache_clear()
    monkeypatch.setattr(test_change, "recorded_times", lambda copy: {})


def test_changed_modules_come_first_then_those_that_history_and_names_tie_to_the_change():
    modules = {
        "tests/test_own.py": set(),
        "tests/test_history.py": set(),
        "tests/test_names.py": {"prune_branch"},
        "tests/test_other.py": {"unrelated_name"},
    }
    history = [[CORE, "tests/test_history.py"]] * 4

    order = test_change.rank([CORE, "tests/test_own.py"], "    prune_branch(tree)", history, modules)

    assert order[0] == "tests/test_own.py"
    assert set(order[1:]) == {"tests/test_history.py", "tests/test_names.py"}


def test_a_commit_that_changed_many_modules_ties_each_of_them_less():
    wide = [f"tests/test_wide_{number}.py" for number in range(30)]
    modules = {module: set() for module in ["tests/test_close.py", *wide]}
    history = [[CORE, "tests/test_close.py"], [CORE, *wide]]

    assert test_change.rank([CORE], "", history, modules)[0] == "tests/test_close.py"


def test_the_module_named_after_a_changed_file_comes_before_the_guesses():
    named = ["tests/test_note.py", "tests/test_vault_note.py"]
    # Many modules use the word, and other modules changed with the file more often.
    modules = {module: {"note"} for module in [*named, *(f"tests/test_common_{number}.py" for number in range(70))]}
    history = [["src/evermatter/vault/note.py", "tests/test_common_1.py"]] * 9

    order = test_change.rank(["src/evermatter/vault/note.py", "tests/test_common_2.py"], "", history, modules)

    assert order == ["tests/test_common_2.py", *named, "tests/test_common_1.py"]


def test_each_function_runs_once_before_any_function_runs_twice():
    items = ["m::a[1]", "m::a[2]", "m::a[3]", "m::b[1]", "m::slow"]
    seconds = {"m::a[1]": 1, "m::a[2]": 1, "m::a[3]": 1, "m::b[1]": 2, "m::slow": 50}

    chosen, spent = test_change.cheapest_first(items, seconds, 4)

    assert chosen == {"m::a[1]", "m::b[1]", "m::a[2]"}
    assert spent == 4


def test_the_plan_stops_at_the_budget():
    slow = [f"tests/test_slow_{number}.py" for number in range(100)]
    seconds = {f"{module}::t": 2.0 for module in slow}

    limits = test_change.plan(["tests/test_new.py", *slow], ["tests/test_new.py"], [], seconds, budget=100)

    assert limits["tests/test_new.py"] == 25
    assert len([module for module in limits if module in slow]) == 49


def test_every_changed_module_runs_however_many_there_are():
    own = [f"tests/test_own_{number}.py" for number in range(12)]
    seconds = {f"{module}::t[{case}]": 1.0 for module in own for case in range(100)}

    limits = test_change.plan(own, own, [], seconds, budget=60)

    assert set(limits) == set(own)
    assert all(limit >= 1 for limit in limits.values())


def test_every_short_guard_test_runs_whether_or_not_it_has_a_recorded_time():
    guard = "tests/test_guard.py"
    ids = [f"{guard}::unrecorded", f"{guard}::quick", f"{guard}::long", "tests/test_far.py::t"]
    seconds = {f"{guard}::quick": 1.0, f"{guard}::long": 90.0}

    # No budget is left for the guard module itself.
    limits = test_change.plan([], [], [guard], seconds, budget=0)

    assert guard in limits
    assert test_change.choose(ids, limits, [guard], seconds) == {f"{guard}::unrecorded", f"{guard}::quick"}


def test_the_choice_reads_no_time_measured_on_this_machine(tmp_path, monkeypatch):
    """A failing test that turned slow must stay in the next choice on the same tree."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    (tmp_path / "evermatter-tests").mkdir()
    (tmp_path / "evermatter-tests" / "durations.json").write_text('{"tests/test_x.py::local_only": 999.0}')
    monkeypatch.setattr(test_change, "recorded_times", lambda copy: {"tests/test_x.py::from_ci": 1.0})

    assert test_change.recorded_seconds() == {"tests/test_x.py::from_ci": 1.0}


def test_every_worker_chooses_by_the_times_of_the_plan(tmp_path, monkeypatch):
    """xdist stops a run whose workers collect different tests, so no worker reads the times again."""
    module = "tests/test_near.py"
    monkeypatch.setattr(test_change, "recorded_times", lambda copy: {f"{module}::test_a": 1.0, f"{module}::test_b": 9.0})
    test_change.write_choice(tmp_path / "choice.json", {module: 5.0})
    monkeypatch.setattr(test_change, "recorded_seconds", lambda: pytest.fail("a worker read the times again"))
    monkeypatch.setenv("EVERMATTER_TEST_CHOICE", str(tmp_path / "choice.json"))
    items = [SimpleNamespace(nodeid=f"{module}::test_{name}") for name in "ab"]

    test_change.pytest_collection_modifyitems(
        SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda items: None)), items)

    assert [item.nodeid for item in items] == [f"{module}::test_a"]


def test_a_module_that_needs_the_tui_extra_is_never_chosen():
    chosen = test_change.likely_modules("HEAD", ["src/evermatter/tui/app.py", "tests/tui/test_viewmodels.py"])

    assert (test_change.ROOT / "tests/tui/test_viewmodels.py").is_file()
    assert not [module for module in chosen if module.startswith("tests/tui/")]


def test_an_edited_test_runs_even_when_it_costs_more_than_its_module_may_take():
    ids = [f"tests/test_kills.py::{name}" for name in ("test_a[x]", "test_a[y]", "Group::test_b", "Other::test_b", "test_far")]
    seconds = dict(zip(ids, (90.0, 80.0, 70.0, 60.0, 50.0), strict=True))
    edited = ["tests/test_kills.py::test_a", "tests/test_kills.py::Group::test_b"]

    assert test_change.choose(ids, {"tests/test_kills.py": 5.0}, [], seconds, edited) == {ids[1], ids[2]}
    # pytest names an inherited test after the class that inherits it.
    assert test_change.choose(ids, {}, [], seconds, ["tests/test_kills.py::Base::test_b"]) == {ids[3]}


def test_short_memory_lowers_the_workers_and_not_the_choice(monkeypatch, capsys):
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: [f"tests/test_{number}.py" for number in range(500)])
    listed = []
    for free in (1, 2):
        monkeypatch.setattr(test_change, "workers", lambda wanted, free=free: free)
        assert test_change.main(["--base", "HEAD", "--list"]) == 0
        listed.append(capsys.readouterr().out)

    assert listed[0] == listed[1]


def test_a_rename_counts_as_both_paths(tmp_path):
    def run(*args: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "diff.renames=true")
        subprocess.run(["git", "-C", str(tmp_path), *identity, *args], check=True, capture_output=True)

    run("init", "-q")
    (tmp_path / "old.py").write_text("value = 1\n" * 20)
    run("add", ".")
    run("commit", "-qm", "base")
    run("mv", "old.py", "new.py")
    assert test_change.changed_files("HEAD", tmp_path) == ["new.py", "old.py"]


def test_every_way_to_edit_a_test_names_that_test(tmp_path):
    def run(*args: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        subprocess.run(["git", "-C", str(tmp_path), *identity, *args], check=True, capture_output=True)

    long = "test_" + "a_name_that_git_cuts_in_a_hunk_header_" * 3
    before = f"""import pytest


def {long}():
    assert 1


class TestGroup:
    def test_method(self):
        assert 2


def test_above():
    assert 3


@pytest.mark.parametrize("case", [1, 2])
def test_decorated(case):
    assert case


def test_shortened():
    first = 4
    assert first


if True:
    def test_conditional():
        assert 6


def test_untouched():
    helper = 5

    assert helper
"""
    module = tmp_path / "tests/test_mixed.py"
    module.parent.mkdir()
    module.write_text(before)
    run("init", "-q")
    run("add", ".")
    run("commit", "-q", "-m", "base")

    def edited(old: str, new: str) -> set[str]:
        module.write_text(before.replace(old, new))
        found = test_change.edited_tests("HEAD", test_change.changed_files("HEAD", tmp_path), tmp_path)
        return {test.removeprefix("tests/test_mixed.py::") for test in found}

    assert edited("assert 1", "assert 10") == {long}
    assert edited("assert 2", "assert 20") == {"TestGroup::test_method"}
    assert edited("[1, 2]", "[1, 2, 3]") == {"test_decorated"}
    assert edited("assert 6", "assert 60") == {"test_conditional"}
    assert "test_shortened" in edited("    assert first\n", "")
    assert "test_decorated" in edited('@pytest.mark.parametrize("case", [1, 2])\n', "")
    assert edited("    assert helper\n", "    assert helper\n\n\ndef test_added():\n    pass\n") == {"test_added"}

    # A file that git does not track yet counts whole.
    module.write_text(before)
    (tmp_path / "tests/test_new.py").write_text("def test_first():\n    pass\n")
    assert edited("", "") == {"tests/test_new.py::test_first"}


@pytest.mark.parametrize("fault", ("build", "cache"))
def test_a_library_that_cannot_be_built_leaves_the_syncs_on(tmp_path, monkeypatch, fault):
    compiler = tmp_path / "cc"
    compiler.write_text("#!/bin/sh\nexit 1\n")
    compiler.chmod(0o755)
    monkeypatch.setattr(test_change.sys, "platform", "linux")
    monkeypatch.setattr(test_change.shutil, "which", lambda _name: str(compiler))
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path if fault == "build" else blocked))
    assert test_change.nosync_library() is None


@pytest.mark.parametrize(
    "named",
    ("tests/tui", "./tests/tui/test_app_shell.py::test_x", str(test_change.ROOT / "tests" / "tui")),
    ids=("folder", "dotted", "absolute"),
)
def test_a_named_test_that_needs_the_tui_extra_is_refused_with_its_command(capsys, named):
    with pytest.raises(SystemExit):
        test_change.main([named])
    assert test_change.TUI_COMMAND in capsys.readouterr().err


def test_the_ci_job_leaves_out_what_other_jobs_run(monkeypatch):
    order = ["tests/test_own.py", "tests/test_guard.py", "tests/test_timed.py", "tests/test_free.py"]
    harness = next(line for line in (test_change.ROOT / "tests/harness_modules.txt").read_text().splitlines() if line.startswith("tests/"))
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: [*order, harness])
    monkeypatch.setattr(test_change, "recorded_seconds", dict)
    monkeypatch.setattr(test_change, "unrecorded_tests", lambda modules: {})
    monkeypatch.setenv("EXOMEM_SERIAL_EXAMPLE_MODULE", "tests/test_timed.py")

    assert list(test_change.ci_choice("base", ["tests/test_own.py"], ["tests/test_guard.py"])) == ["tests/test_free.py"]


def test_the_ci_job_charges_a_test_without_a_time_more_than_a_local_run_does(tmp_path, monkeypatch):
    order = [f"tests/test_new_{number}.py" for number in range(500)]
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: order)
    monkeypatch.setattr(test_change, "recorded_seconds", dict)
    monkeypatch.setattr(test_change, "unrecorded_tests", lambda modules: {
        f"{module}::test_{number}": test_change.CI_UNRECORDED_SECONDS for module in modules for number in range(8)})
    limits = test_change.ci_choice("base", [], [])
    assert sum(limits.values()) <= test_change.CI_BUDGET_SECONDS + max(limits.values())

    test_change.write_choice(tmp_path / "choice.json", limits, unrecorded=test_change.CI_UNRECORDED_SECONDS)
    monkeypatch.setenv("EVERMATTER_TEST_CHOICE", str(tmp_path / "choice.json"))
    items = [SimpleNamespace(nodeid=f"{order[0]}::test_{number}") for number in range(100)]
    test_change.pytest_collection_modifyitems(SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda items: None)), items)
    assert 0 < len(items) * test_change.CI_UNRECORDED_SECONDS <= limits[order[0]]


def test_the_ci_plan_counts_the_tests_without_a_time_in_a_partly_recorded_module(tmp_path, monkeypatch):
    (tmp_path / "test_mixed.py").write_text(
        "def test_known(): ...\ndef helper(): ...\nclass TestNew:\n    def test_new(self): ...\n")
    monkeypatch.setattr(test_change, "recorded_seconds", lambda: {"test_mixed.py::test_known[case]": 0.1})
    assert test_change.unrecorded_tests(["test_mixed.py"], root=tmp_path) == {
        "test_mixed.py::TestNew::test_new": test_change.CI_UNRECORDED_SECONDS}


def test_the_ci_job_skips_what_it_has_no_time_for(tmp_path):
    (tmp_path / "test_late.py").write_text("def test_late():\n    assert False\n")
    scripts = str(test_change.ROOT / "scripts")
    for limit, outcome in (("0", "1 skipped"), ("600", "1 failed")):
        summary = tmp_path / f"summary-{limit}"
        environment = {**os.environ, "PYTHONPATH": scripts, "EVERMATTER_TEST_CHOICE_LIMIT": limit,
                       "GITHUB_STEP_SUMMARY": str(summary)}
        environment.pop("EVERMATTER_TEST_CHOICE", None)
        command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "test_change", "-n", "1", "--rootdir", str(tmp_path), str(tmp_path)]
        run = subprocess.run(command, cwd=tmp_path, env=environment, capture_output=True, text=True)
        assert outcome in run.stdout, run.stdout + run.stderr
        assert summary.exists() == (limit == "0")
    assert "left 1 chosen tests" in (tmp_path / "summary-0").read_text(encoding="utf-8")


def test_the_ci_limit_ends_the_tests_before_the_session_timeout():
    workflow = (test_change.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    core = workflow.split("\n  core-tests:", 1)[1].split("\n  harness-tests:", 1)[0]
    session = int(core.split("--session-timeout=", 1)[1].split()[0])
    # The last test may run into its own timeout, and once more on its rerun.
    assert test_change.CI_LIMIT_SECONDS + 2 * 180 < session


def test_an_empty_ci_choice_never_opens_the_whole_tier(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: [])
    assert test_change.main(["--base", "HEAD", "--ci", str(tmp_path / "choice.json")]) == 0
    environment = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    named = environment["EXOMEM_CHANGED_TESTS"].split()
    assert named and not [name for name in named if (test_change.ROOT / name).exists()]


def test_the_test_step_reads_the_choice_that_the_ci_job_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: ["tests/test_near.py"])
    monkeypatch.setattr(test_change, "unrecorded_tests", lambda modules: {})
    choice = tmp_path / "choice.json"
    assert test_change.main(["--base", "HEAD", "--ci", str(choice)]) == 0
    environment = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    items = [SimpleNamespace(nodeid=f"{module}::test_a") for module in ("tests/test_near.py", "tests/test_far.py")]
    config = SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda items: None))

    test_change.pytest_collection_modifyitems(config, items)

    assert environment["EXOMEM_CHANGED_TESTS"] == "tests/test_near.py"
    assert [item.nodeid for item in items] == ["tests/test_near.py::test_a"]
