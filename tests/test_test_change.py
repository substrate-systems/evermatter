"""scripts/test_change.py: which tests a local run picks for a change."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "test_change_script", Path(__file__).resolve().parents[1] / "scripts" / "test_change.py"
)
test_change = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(test_change)

CORE = "src/evermatter/orchard.py"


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

    assert "tests/test_x.py::local_only" not in test_change.recorded_seconds()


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
    monkeypatch.setenv("EXOMEM_SERIAL_EXAMPLE_MODULE", "tests/test_timed.py")

    assert list(test_change.ci_choice("base", ["tests/test_own.py"], ["tests/test_guard.py"])) == ["tests/test_free.py"]


def test_an_empty_ci_choice_never_opens_the_whole_tier(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: [])
    assert test_change.main(["--base", "HEAD", "--ci", str(tmp_path / "choice.json")]) == 0
    environment = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    named = environment["EXOMEM_CHANGED_TESTS"].split()
    assert named and not [name for name in named if (test_change.ROOT / name).exists()]


def test_the_test_step_reads_the_choice_that_the_ci_job_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: ["tests/test_near.py"])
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
