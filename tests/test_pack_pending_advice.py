"""A pack install whose answer the store stopped waiting for tells its caller to make the same call again."""

from __future__ import annotations

import threading

import pytest
from domain_pack_support import files_of, write_folder
from test_collection_store_service import call, service  # noqa: F401
from test_domain_packs_install import confirmed_install, install, preview

from evermatter import curation, request_budget
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.domain_packs import operations

WINDOW_SECONDS = 1.0


@pytest.mark.parametrize(
    ("arguments", "continues"),
    [
        ({"action": "install", "source": {"zip": "pack.zip"}, "plan_id": "a" * 32}, True),
        ({"action": "install", "source": {"zip": "pack.zip"}, "plan_id": "a" * 32, "resolutions": {"books": {"map": "Books"}}}, False),
        ({"action": "upgrade", "source": {"zip": "pack.zip"}, "plan_id": "a" * 32}, False),
        ({"action": "disable", "pack": "reading-list"}, False),
    ],
    ids=["a-confirmed-install", "an-install-with-resolutions", "a-confirmed-upgrade", "a-disable"],
)
def test_a_pack_call_that_outruns_its_caller_says_whether_the_same_call_goes_on(
    service, monkeypatch: pytest.MonkeyPatch, arguments: dict, continues: bool  # noqa: F811
) -> None:
    """Failure caught: the caller of an install whose answer was lost was told to reconcile or to present a replay
    identity that it cannot present, so it did not simply repeat the call that finishes what is left. An upgrade
    does not continue: its finished repeat is refused as not a higher version. A call that does not continue keeps
    the replay-identity advice."""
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
    # The fate and retryable fields are the structured answer; the remediation text is what the caller reads.
    details = pending.value.details
    assert (details.get("fate") == curation.CONTINUES_WHEN_REPEATED_FATE) is continues
    assert (pending.value.remediation == curation.CONTINUES_WHEN_REPEATED_REMEDIATION) is continues
    assert finished.wait(10), "the store thread did not finish the accepted call"


def test_a_finished_install_made_again_answers_that_nothing_changed(service, tmp_path) -> None:  # noqa: F811
    """Failure caught: the advice to make the same call again would send the caller into a refusal. The call that the
    advice names, a confirmed install without resolutions repeated after it finished, must answer, not refuse."""
    source = write_folder(tmp_path, files_of("v1"))
    plan_id = preview(service, source)["plan_id"]
    confirmed_install(service, source, plan_id=plan_id)

    repeat = install(service, source, None, plan_id)

    assert "nothing changed" in repeat["outcome"]
