"""One task source projection stops at the request's deadline, not seconds after it.

A projection reads the page, selects its units, asks the store which units the caller may see, and releases the
page, with a deadline check only at its entry and its end. A slow selection used to leave the verdicts and the
release to run on a spent budget.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_context_catalogue import _page
from test_context_views import OWNER

from evermatter import context_task, context_views, request_budget, semantic_index
from evermatter.governance import egress, principal


def test_a_projection_whose_selection_spends_the_budget_asks_the_store_nothing_more(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _page(vault, "slow-selection", body="Source data.\n")
    budget = request_budget.RequestBudget(seconds=50)
    select = semantic_index.selected_parent_index_state
    asked = []

    def slow_selection(*args, **kwargs):
        selected = select(*args, **kwargs)
        budget.deadline = time.monotonic()  # stands in for an index read that ran to the deadline
        return selected

    def ask_the_store(*args, **kwargs):
        asked.append(True)
        raise AssertionError("the unit verdicts ran after the deadline")

    monkeypatch.setattr(semantic_index, "selected_parent_index_state", slow_selection)
    monkeypatch.setattr(egress, "reader_view", ask_the_store)
    monkeypatch.setattr(egress, "classify_units", ask_the_store)

    token = request_budget.set_current(budget)
    try:
        with principal.request_scope(OWNER):
            caller = context_views.CallerView.current(vault)
            # A provider's view makes the projection take the guarded route that decides each unit.
            with pytest.raises(context_task.TaskDeadline):
                context_task.project_source(vault, path, caller, provider=OWNER)
    finally:
        request_budget.reset_current(token)

    assert asked == []
