"""scripts/test_change.py: which tests a local run picks for a change."""

from __future__ import annotations

import importlib.util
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


def test_the_plan_stops_at_the_budget_and_keeps_only_short_guard_tests():
    slow = [f"tests/test_slow_{number}.py" for number in range(100)]
    seconds = {f"{module}::t": 2.0 for module in slow} | {"tests/test_guard.py::quick": 0.5, "tests/test_guard.py::long": 90}
    order = ["tests/test_new.py", *slow]

    limits = test_change.plan(order, ["tests/test_new.py"], ["tests/test_guard.py"], seconds, budget=100)

    assert limits["tests/test_guard.py"] == 0.5
    assert limits["tests/test_new.py"] == 25
    assert len([module for module in limits if module in slow]) == 49
