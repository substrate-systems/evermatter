"""A pack install whose answer the store stopped waiting for tells its caller to make the same call again."""

from __future__ import annotations

import threading

import pytest
from test_collection_store_service import call, service  # noqa: F401

from evermatter import request_budget
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.domain_packs import operations

WINDOW_SECONDS = 1.0


@pytest.mark.parametrize(
    ("arguments", "continues"),
    [
        ({"action": "install", "source": {"zip": "pack.zip"}, "plan_id": "a" * 32}, True),
        ({"action": "disable", "pack": "reading-list"}, False),
    ],
    ids=["a-confirmed-install", "a-disable"],
)
def test_a_pack_call_that_outruns_its_caller_says_whether_the_same_call_goes_on(
    service, monkeypatch: pytest.MonkeyPatch, arguments: dict, continues: bool  # noqa: F811
) -> None:
    """Failure caught: the caller of an install whose answer was lost was told to reconcile or to present a replay
    identity that it cannot present, so it did not simply repeat the call that finishes what is left. A call that
    does not continue keeps the replay-identity advice."""
    release, finished = threading.Event(), threading.Event()
    root, routed = service.root, runtime.route_with_proof

    def held_past_the_window(*_arguments, **_keywords):
        release.wait(30)
        finished.set()
        return {"outcome": "done"}

    def to_the_store_thread(command, vault_root, call_arguments, *, write=False):
        if command == "manage_packs" and write:
            return runtime.Routed(runtime._server(root))  # noqa: SLF001 -- the service's own store thread
        return routed(command, vault_root, call_arguments, write=write)

    monkeypatch.setattr(runtime, "route_with_proof", to_the_store_thread)
    monkeypatch.setattr(operations, "_dispatch", held_past_the_window)
    monkeypatch.setattr(operations, "_require_owner", lambda _root: None)
    budget = request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + WINDOW_SECONDS)
    token = request_budget.set_current(budget)
    try:
        with pytest.raises(OpError) as pending:
            call(root, "manage_packs", **arguments)
    finally:
        request_budget.reset_current(token)
        release.set()

    assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    remediation = pending.value.as_public_dict()["remediation"]
    assert ("same call" in remediation) is continues
    assert ("original replay identity" in remediation) is not continues
    assert finished.wait(10), "the store thread did not finish the accepted call"
