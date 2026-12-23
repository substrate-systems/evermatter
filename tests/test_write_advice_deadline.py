"""A committed save's advice stops at the call's deadline and says it is unavailable."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import capture_sweep, request_budget, save_door, write_advice


class _Advice:
    owes_due = False

    def __init__(self, calls: list[str], name: str) -> None:
        self.calls, self.name = calls, name

    def before(self) -> None:
        return None

    def inside(self) -> dict[str, object]:
        self.calls.append(self.name + ":first")
        write_advice.stop_at_deadline()
        self.calls.append(self.name + ":second")
        return {"note": self.name}

    def due(self) -> dict[str, object]:
        return {}


def _run(tmp_path: Path, calls: list[str]) -> write_advice.Run:
    collector = write_advice.Collector(vault_root=tmp_path)
    collector.entries["a"] = _Advice(calls, "a")
    collector.entries["b"] = _Advice(calls, "b")
    return write_advice.Run(collector, {})


def test_advice_stops_after_its_first_step_at_the_deadline_and_is_marked_unavailable(tmp_path: Path) -> None:
    calls: list[str] = []
    run = _run(tmp_path, calls)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=0))
    try:
        run.inside()
    finally:
        request_budget.reset_current(token)

    assert calls == ["a:first", "b:first"]
    assert (run.inside_failed, run.inside_skipped) == (False, True)
    assert not any(run.inside_blocks.values())


def test_advice_inside_its_budget_runs_every_entry(tmp_path: Path) -> None:
    calls: list[str] = []
    run = _run(tmp_path, calls)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=60))
    try:
        run.inside()
    finally:
        request_budget.reset_current(token)

    assert calls == ["a:first", "a:second", "b:first", "b:second"]
    assert run.inside_failed is False


def test_a_step_between_advice_parts_stops_at_the_deadline() -> None:
    token = request_budget.set_current(request_budget.RequestBudget(seconds=0))
    try:
        with pytest.raises(write_advice.AdviceSkipped):
            write_advice.stop_at_deadline()
    finally:
        request_budget.reset_current(token)
    write_advice.stop_at_deadline()


def test_a_page_advice_past_the_deadline_keeps_its_first_steps_block_and_skips_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first step can append the ownership item of a created page, so it must run and reach the reply; the
    reads after it must not run."""
    from evermatter import capture_sweep, semantic_writes

    ran: list[str] = []
    monkeypatch.setattr(
        semantic_writes, "_structure_suggestion", lambda *a, **k: ran.append("structure") or {"kind": "split"}
    )
    monkeypatch.setattr(semantic_writes, "_routing_outcome", lambda *a, **k: ran.append("routing"))
    monkeypatch.setattr(capture_sweep, "advisory", lambda *a, **k: ran.append("sweep"))
    advice = semantic_writes._PageAdvice(
        vault_root=tmp_path, state=None, corpus=None, record=None, previous=None, referent_previous=None,
        created=True,
    )
    collector = write_advice.Collector(vault_root=tmp_path)
    collector.entries["a"] = advice
    run = write_advice.Run(collector, {})
    token = request_budget.set_current(request_budget.RequestBudget(seconds=0))
    try:
        run.inside()
    finally:
        request_budget.reset_current(token)

    assert ran == ["structure"]
    assert run.inside_blocks["a"]["structure_suggestion"] == {"kind": "split"}
    assert (run.inside_failed, run.inside_skipped) == (False, True)


def test_a_save_of_the_core_says_that_advice_is_missing_and_counts_for_the_next_one(tmp_path: Path) -> None:
    """A save of the core gets a part of the advice. Unmarked, the reply would pass for one with nothing more to advise, and
    the next save would ask for a page that this one has just written."""
    page = "evermatter://memory/11111111-1111-4111-8111-111111111111"
    capture_sweep.reset_state()
    with write_advice.collecting(tmp_path) as collector:
        save_door._advised(tmp_path, {"path": "Tide table.md", "leaf_result": {"unit_ref": f"{page}#obs-1"}}, {})
    run = write_advice.Run(collector, {
        "_terminal": "exomem.mutation-terminal", "version": 1, "ok": True, "state": "committed", "leaf_result": {},
    })
    run.before()
    run.inside()

    assert run.merged(with_due=True)["_worker_advice_unavailable"] == write_advice.ADVICE_SKIPPED
    assert capture_sweep.recent_writes(capture_sweep.ledger_key(tmp_path)) == [page]
    capture_sweep.reset_state()
