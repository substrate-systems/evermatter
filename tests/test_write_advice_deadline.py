"""A committed save's advice stops at the call's deadline and says it is unavailable."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import request_budget, write_advice


class _Advice:
    owes_due = False

    def __init__(self, calls: list[str], name: str) -> None:
        self.calls, self.name = calls, name

    def before(self) -> None:
        return None

    def inside(self) -> dict[str, object]:
        self.calls.append(self.name)
        return {"note": self.name}

    def due(self) -> dict[str, object]:
        return {}


def _run(tmp_path: Path, calls: list[str]) -> write_advice.Run:
    collector = write_advice.Collector(vault_root=tmp_path)
    collector.entries["a"] = _Advice(calls, "a")
    collector.entries["b"] = _Advice(calls, "b")
    return write_advice.Run(collector, {})


def test_advice_that_has_not_started_at_the_deadline_is_marked_unavailable(tmp_path: Path) -> None:
    calls: list[str] = []
    run = _run(tmp_path, calls)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=0))
    try:
        run.inside()
    finally:
        request_budget.reset_current(token)

    assert calls == []
    assert run.inside_failed is True


def test_advice_inside_its_budget_runs_every_entry(tmp_path: Path) -> None:
    calls: list[str] = []
    run = _run(tmp_path, calls)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=60))
    try:
        run.inside()
    finally:
        request_budget.reset_current(token)

    assert calls == ["a", "b"]
    assert run.inside_failed is False


def test_a_step_between_advice_parts_stops_at_the_deadline() -> None:
    token = request_budget.set_current(request_budget.RequestBudget(seconds=0))
    try:
        with pytest.raises(write_advice.AdviceSkipped):
            write_advice.stop_at_deadline()
    finally:
        request_budget.reset_current(token)
    write_advice.stop_at_deadline()
