"""scripts/test_change.py: which tests a local run picks for a change."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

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
    diff = "\n".join([
        "+++ b/tests/test_kills.py",
        "@@ -10 +10 @@ def test_slow_edited(case):",
        "+    assert case",
        "@@ -40,0 +41,2 @@ def test_untouched_above():",
        "+async def test_added():",
    ])
    ids = [f"tests/test_kills.py::{name}" for name in ("test_slow_edited[a]", "test_slow_edited[b]", "Group::test_added", "test_far")]
    seconds = dict(zip(ids, (90.0, 80.0, 70.0, 60.0), strict=True))

    edited = test_change.edited_tests(diff)

    assert test_change.choose(ids, {"tests/test_kills.py": 5.0}, [], seconds, edited) == {ids[1], ids[2]}


def test_short_memory_lowers_the_workers_and_not_the_choice(monkeypatch, capsys):
    monkeypatch.setattr(test_change, "likely_modules", lambda base, changed: [f"tests/test_{number}.py" for number in range(500)])
    listed = []
    for free in (1, 2):
        monkeypatch.setattr(test_change, "workers", lambda wanted, free=free: free)
        assert test_change.main(["--base", "HEAD", "--list"]) == 0
        listed.append(capsys.readouterr().out)

    assert listed[0] == listed[1]


def test_a_test_file_that_git_does_not_track_yet_counts_as_edited(tmp_path):
    run = lambda *args: subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("commit", "-q", "--allow-empty", "-m", "base")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_new.py").write_text("def test_first():\n    pass\n")

    diff = test_change.diff_of_tests("HEAD", test_change.changed_files("HEAD", tmp_path), tmp_path)

    assert test_change.edited_tests(diff) == {"tests/test_new.py::test_first"}
