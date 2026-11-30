"""A relocation that runs on the store thread answers before the store stops waiting for it.

A store-mode write runs on the store thread while its caller waits until an acknowledgement
deadline, then hears that the outcome is unconfirmed (`MUTATION_ACKNOWLEDGEMENT_PENDING`). Each
case drives the real dispatcher, the real service and its store thread. Pages are invented, and
a slow step stands for a corpus that the request budget cannot cover.
"""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT
from test_collection_store_service import call, service  # noqa: F401
from test_name_drift import AREA, _page, _put

from exomem import curation, relocate, request_budget, writer_lease
from exomem.cli_ops import OpError
from exomem.collection_store import runtime

#: The acknowledgement window of a call: its request budget less the delivery reserve. The call's
#: own start comes later than the budget's, after the dispatcher has taken the request.
WINDOW_SECONDS = 2.0


@pytest.fixture
def pier_pages(service, monkeypatch: pytest.MonkeyPatch) -> list[str]:  # noqa: F811
    """Two pages whose names drift from their titles, in the served vault, and the store routing
    that sends a relocation to the store thread as a store-mode vault does."""
    root = service.root
    shutil.copytree(FIXTURE_VAULT / "Knowledge Base/_Schema", root / "Knowledge Base/_Schema", dirs_exist_ok=True)
    pages = []
    for number in (1, 2):
        pages.append(f"{AREA}/pier-note-{number}.md")
        _put(root, pages[-1], _page(f"Pier note {number}", number=60 + number))
    routed = runtime.route_with_proof

    def to_the_store_thread(command, vault_root, arguments, *, write=False):
        if command == "maintain_memory" and write:
            return runtime.Routed(runtime._server(root))  # noqa: SLF001 -- the service's own store thread
        return routed(command, vault_root, arguments, write=write)

    monkeypatch.setattr(runtime, "route_with_proof", to_the_store_thread)
    return pages


def _slow(monkeypatch: pytest.MonkeyPatch, owner: object, name: str, seconds: float, *, done=None):
    """Make each call of `owner.name` take `seconds` longer, and set `done` when one has finished."""
    original = getattr(owner, name)

    def slowed(*arguments, **keywords):
        time.sleep(seconds)
        try:
            return original(*arguments, **keywords)
        finally:
            if done is not None:
                done.set()

    monkeypatch.setattr(owner, name, slowed)


def _derive_until_inside_the_pause_room(monkeypatch: pytest.MonkeyPatch, room: float) -> None:
    """Make the first derivation end half of `room` before the store stops waiting for its call:
    a corpus read that spent the window, wherever the call started inside it."""
    derive = relocate._derive  # noqa: SLF001
    first = []

    def late(*arguments, **keywords):
        if not first:
            first.append(1)
            time.sleep(max(0.0, writer_lease.acknowledgement_budget_deadline() - room / 2 - time.monotonic()))
        return derive(*arguments, **keywords)

    monkeypatch.setattr(relocate, "_derive", late)


def _relocate(root: Path, action: str = "relocate", **arguments: object) -> dict:
    """One MCP-shaped call: a request budget that the store thread's caller waits inside."""
    budget = request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + WINDOW_SECONDS)
    token = request_budget.set_current(budget)
    try:
        return call(root, "maintain_memory", mode="curation", curation_action=action, **arguments)
    finally:
        request_budget.reset_current(token)


def test_a_relocation_that_spent_the_window_answers_preparing_and_the_next_call_goes_on(
    service, pier_pages, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a relocation whose derivation spent the acknowledgement window ran its first
    step anyway, because its check for the time left asked only for the delivery reserve, which the
    store's wait had already spent. The store gave up first, the caller heard that the outcome was
    unconfirmed, and no `preparing` answer arrived."""
    monkeypatch.setattr(relocate, "PAUSE_ROOM_SECONDS", 1.0)
    _derive_until_inside_the_pause_room(monkeypatch, room=1.0)
    _slow(monkeypatch, curation, "_prepare_step", 0.4)

    answers = [_relocate(service.root, pages=pier_pages)]
    while answers[-1].get("phase") == "preparing" and len(answers) < 8:
        answers.append(_relocate(service.root, pages=pier_pages))

    *paused, sealed = answers
    assert len(paused) >= 2 and all(answer["next_action"] == "relocate" for answer in paused)
    assert sealed["sealed"] is True and sealed["next_action"] == "apply"


@pytest.mark.parametrize(("action", "continues"), [("relocate", True), ("propose", False)])
def test_a_store_call_that_outruns_its_caller_says_whether_the_same_call_goes_on(
    service, pier_pages, monkeypatch, action: str, continues: bool  # noqa: F811
) -> None:
    """Failure caught: a caller of a store-mode `relocate` whose first step outlasted the store's
    wait was told to retry only with a replay identity that it cannot present, because the text
    that names the same call was set only on the in-process route. A call that does not continue
    keeps the replay-identity advice."""
    finished = threading.Event()
    monkeypatch.setattr(relocate, "PAUSE_ROOM_SECONDS", 0.1)  # the first step starts inside the window
    _slow(monkeypatch, curation, "_prepare_step", WINDOW_SECONDS + 1.5, done=finished)
    plan = {
        "version": 1,
        "title": "Rename one page",
        "steps": [{"step_id": "move-0001", "kind": "move",
                   "args": {"old_path": pier_pages[0], "new_path": f"{AREA}/pier-note-one.md"}}],
    }
    arguments = {"pages": pier_pages} if continues else {"plan": plan}

    with pytest.raises(OpError) as pending:
        _relocate(service.root, action, **arguments)

    assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    remediation = pending.value.as_public_dict()["remediation"]
    assert ("same call" in remediation) is continues
    assert ("original replay identity" in remediation) is not continues
    assert finished.wait(10), "the store thread did not finish the accepted call"
