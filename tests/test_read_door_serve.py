"""The read door's own checks on the engine's reply (design D4), each against a change that lands mid-request.

The service tests in ``native/test_read_door_service.py`` cannot reach them: the engine leaves a vault with a policy to
the worker. Here the engine is a stand-in that answers with a page the worker read earlier, then lets the change land.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner

from evermatter import (
    commands,
    read_door,
    read_door_serve,
    read_engine_client,
    read_gate,
    runtime_state,
)
from evermatter.governance import egress, principal
from evermatter.read_door_process import DOOR

PAGE = "Knowledge Base/Notes/Unrelated/deploy.md"
OTHER = "Knowledge Base/Notes/Insights/deploy.md"
#: The redaction of this credential is what makes a receipt due.
TEXT = "---\ntype: insight\ntitle: Deploy\n---\n\n# Deploy\n\nAuthorization: Bearer " + "abcdef0123456789" * 3 + "\n"
SERVED = ("store", "instance", 7)


@pytest.fixture
def door(vault, tmp_path, monkeypatch):
    """Ask the door for a page; ``meanwhile`` runs once the engine has read it, ``before_append`` once the door has
    decided to release it. Gives the way, the reply and what each receipt step did."""
    for page in (PAGE, OTHER):
        (vault / page).parent.mkdir(parents=True, exist_ok=True)
        (vault / page).write_text(TEXT, encoding="utf-8")
    (vault / "Knowledge Base/_Governance/scopes").mkdir(parents=True, exist_ok=True)
    (vault / "Knowledge Base/_Governance/rules").mkdir(exist_ok=True)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: runtime)
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")
    # A vault's first receipt creates the chain, which may take longer than the door waits for one.
    monkeypatch.setattr(read_door_serve, "RECEIPT_SECONDS", 60)
    read_gate.publish(vault, SERVED)
    monkeypatch.setattr(DOOR, "link", SimpleNamespace(lease=read_gate.Lease(2, time.monotonic() + 60, SERVED[2])))
    command = next(found for found in commands.product_commands_for("mcp") if found.name == "read_memory")
    receipts = []
    emit = egress.emit_boundary_receipt

    def ask(page=PAGE, meanwhile=lambda: None, before_append=lambda: None):
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            reply = command.leaf(vault, path=page)

            def request(*_args, **_kwargs):
                meanwhile()
                return read_engine_client.EngineReply("served", None, reply, records=[{"path": page}])

            def emitted(collector, *, admit):
                before_append()
                receipts.append(emit(collector, admit=admit))

            monkeypatch.setattr(egress, "emit_boundary_receipt", emitted)
            monkeypatch.setattr(
                read_engine_client, "client", lambda: SimpleNamespace(hard_bound_ms=100, request=request))
            attempt = read_door.Attempt(started=time.monotonic() + 60)
            token = read_door.ATTEMPT.set(attempt)
            try:
                return "served", read_door_serve.dispatch(command, vault, path=page), receipts
            except read_door_serve.Pass as passed:
                return passed.reason, None, receipts
            finally:
                read_door.ATTEMPT.reset(token)

    return ask


def test_a_reply_of_the_engine_leaves_scrubbed_and_receipted(door):
    way, reply, receipts = door()
    assert way == "served" and "# Deploy" in str(reply) and "abcdef0123456789" not in str(reply)
    assert len(receipts) == 1


def test_a_page_withheld_while_the_engine_read_it_does_not_leave(door, vault):
    """Catches a door that trusts the governance the engine was told, or a policy it loaded for an earlier request."""
    assert door()[0] == "served"
    way, _, receipts = door(meanwhile=lambda: _deny_unrelated_folder_to_owner(vault))
    assert way == "withheld" and len(receipts) == 1


@pytest.mark.parametrize("change", [("store", "other", 7), ("store", "instance", 8), None])
def test_a_store_that_moved_before_the_receipt_gets_no_receipt(door, vault, change):
    """Catches a receipt, and a reply, for a store that a restore, another writer or a takeover replaced."""
    move = lambda: read_gate.publish(vault, change)  # noqa: E731
    assert door(meanwhile=move)[::2] == ("gate_moved", [])
    read_gate.publish(vault, SERVED)
    _deny_unrelated_folder_to_owner(vault)  # A policy is what makes the released page's own receipt due.
    assert door(OTHER, before_append=move)[::2] == ("gate_moved", [])
