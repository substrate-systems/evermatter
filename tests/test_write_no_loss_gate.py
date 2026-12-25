"""An error without a public code keeps its input, and the commit gate says whether the save may have landed.

Before the gate nothing was written, so the error is a refusal with a redeem. After it, with no commit proven, and for
a batch that could not take all of its files back, nobody can tell: the reply leads "Not confirmed" and no redeem runs
(OpenSpec keep-every-write-attempt, decision 20).
"""

from __future__ import annotations

import functools
import json
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
import test_collection_store_service
import test_link_acquisition
import test_write_intake
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_collection_store_service import CID, call, titles
from test_write_intake import _remember_kwargs, _send
from test_write_no_loss import _command, _mcp, _mcp_call, _owner_attempt
from test_write_no_loss_late import _APPEND

from evermatter import (
    cli_ops,
    mutation_lock,
    request_budget,
    write_intake,
    write_intake_kept,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store.governance import ReleaseCache
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.authorization_session_lifecycle import AuthorizationSessionContext
from evermatter.governance.principal import local_owner_principal, request_scope
from evermatter.vault import BatchTargetSummary, BatchWriteError

drainer = test_write_intake.drainer
managers = test_write_intake.managers
_short_intake_wait = test_write_intake._short_intake_wait  # noqa: SLF001
service = test_collection_store_service.service
origin = test_link_acquisition.origin
upload_env = test_link_acquisition.upload_env

_LEFT = "Notes/left-behind.md"


def _page_changed(*_args, **_kwargs):
    raise RuntimeError("the page changed since it was read")


def _disk_error(*_args, **_kwargs):
    raise OSError("the disk returned an error")


def _after_the_gate(*_args, **_kwargs):
    writer_lease.validate_active_write_fence()
    raise OSError("the disk returned an error")


def _rollback_incomplete(*_args, **_kwargs):
    writer_lease.validate_active_write_fence()
    raise BatchWriteError("BATCH_ROLLBACK_INCOMPLETE", BatchTargetSummary(1, (_LEFT,), 0), False)


def _rows(vault: Path) -> list[dict]:
    if not write_intake.store_path(vault).exists():
        return []
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT id, state, error_code, arguments, outcome, commit_reached, origin FROM intake ORDER BY seq")]


@pytest.fixture
def leaf():
    """Serve a command with another leaf, as every surface resolves it, until the test ends."""
    replaced = []

    def serve(name: str, other) -> None:
        command = _command(name)
        replaced.append((command, command.leaf))
        object.__setattr__(command, "leaf", functools.wraps(command.leaf)(other))

    yield serve
    for command, real in reversed(replaced):
        object.__setattr__(command, "leaf", real)


def _note() -> dict:
    return {"title": "Retry policy", "type": "insight", "content": (
        "# Retry policy\n\n## Observations\n\n- [operating constraint] Cap retries at 30 s #reliability\n\n"
        "## Relations\n\n- refines [[Retry with exponential backoff and full jitter]]\n")}


def _redeem(mcp, ref: str) -> dict:
    return _mcp_call(mcp, "manage_memory", {"operation": "review.redeem_save", "arguments": {"ref": ref}})


# --------------------------------------------------------------------------- before the gate


@pytest.mark.parametrize("fault", [_page_changed, _disk_error])
def test_an_error_without_a_code_before_the_gate_is_a_refusal_whose_redeem_lands(vault, monkeypatch, leaf, fault) -> None:
    """Defect: a conflict or a disk error that a leaf raised as a plain exception kept nothing and said nothing."""
    sent, real = _note(), _command("remember").leaf
    broken = [True]
    leaf("remember", lambda *args, **kwargs: fault() if broken else real(*args, **kwargs))
    mcp = _mcp(monkeypatch)

    error = _mcp_call(mcp, "create_note", sent)["error"]

    assert error["message"].startswith("Not saved: "), error
    assert write_intake_kept.INPUT_KEPT in error["message"]
    (row,) = _rows(vault)
    assert row["state"] == "kept" and json.loads(row["arguments"])["content"] == sent["content"]
    ref = error["kept"]["ref"]
    assert error["kept"]["redeem"]["arguments"]["arguments"] == {"ref": ref}
    broken.clear()
    assert "error" not in _redeem(mcp, ref)
    assert [row["state"] for row in _rows(vault)] == ["applied"]


def test_a_page_that_changed_before_the_commit_says_so_and_keeps_the_edit(vault, monkeypatch, leaf) -> None:
    leaf("remember", _page_changed)
    error = _mcp_call(_mcp(monkeypatch), "create_note", _note())["error"]
    assert "the page changed since it was read" in error["message"].lower()
    assert error["kept"]["redeem"]


def test_the_error_that_reaches_a_caller_in_the_process_stays_the_leafs_own(vault) -> None:
    """Only its public form gains a code: a caller that catches the type still does."""
    with pytest.raises(OSError, match="the disk returned an error") as raised:
        _send(replace(_command("remember"), leaf=_disk_error), vault, _remember_kwargs(vault, 73))
    assert cli_ops.public_refusal(raised.value)["code"] == "INTERNAL"
    assert raised.value.kept["redeem"]


def test_a_delegated_sessions_error_without_a_code_says_not_saved_and_keeps_nothing(vault) -> None:
    owner = local_owner_principal(surface="mcp")
    context = AuthorizationSessionContext(
        session_id="authorization-session:0123456789abcdef0123456789abcdef",
        principal_id=owner.audience_id, issuer_family=owner.issuer_family,
        cell_id="fixture-cell", logical_vault_id="fixture-vault", keyring_id="fixture-keyring",
        credential_generation=1, expires_at=int(time.time()) + 600,
    )
    delegated = owner.with_verified_authorization_session(context, issuer_family=context.issuer_family)
    setup_ledger_collection(vault)
    sent = {"action": "append", "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(), "why": "a published entry"}
    for fault, code in ((_page_changed, "OP_ERROR"), (_after_the_gate, "MUTATION_OUTCOME_UNKNOWN")):
        with request_scope(delegated), pytest.raises(Exception) as raised:  # noqa: PT011 - the leaf's own error
            writer_lease.invoke_command(replace(_command("record_memory"), leaf=fault), vault, **sent)
        assert cli_ops.public_refusal(raised.value)["code"] == code
        assert not hasattr(raised.value, "kept")
        if fault is _after_the_gate:
            assert "Not confirmed:" in str(raised.value)
    assert _rows(vault) == []


def test_an_authority_refusal_stays_as_it_is(vault) -> None:
    """A route that no authority admits is the transport's to answer. It is no error of the save itself."""
    from evermatter.governance.authorization_request import AuthorizationRouteUnclassified

    def unclassified(*_args, **_kwargs):
        raise AuthorizationRouteUnclassified

    with pytest.raises(AuthorizationRouteUnclassified) as raised:
        _send(replace(_command("remember"), leaf=unclassified), vault, _remember_kwargs(vault, 75))
    assert cli_ops.public_refusal(raised.value) is None
    assert _rows(vault) == []


# --------------------------------------------------------------------------- after the gate


@pytest.mark.parametrize(("fault", "first_code"), [(_after_the_gate, "OSError"),
                                                   (_rollback_incomplete, "BATCH_ROLLBACK_INCOMPLETE")])
def test_an_error_after_the_gate_is_not_confirmed_and_no_redeem_runs_it(
        vault, monkeypatch, leaf, fault, first_code) -> None:
    """Defect: an incomplete rollback offered a redeem over files that may remain, and a plain error said nothing."""
    sent, calls = _note(), []

    def failing(*args, **kwargs):
        calls.append(kwargs)
        fault()

    leaf("remember", failing)
    mcp = _mcp(monkeypatch)

    error = _mcp_call(mcp, "create_note", sent)["error"]

    assert error["code"] == "MUTATION_OUTCOME_UNKNOWN"
    assert error["message"].startswith("Not confirmed: "), error["message"]
    assert "redeem" not in error["kept"]
    assert first_code in json.dumps(error["diagnostics"]) and first_code not in error["message"]
    (row,) = _rows(vault)
    assert (row["state"], row["error_code"], json.loads(row["outcome"])) == (
        "failed", "MUTATION_OUTCOME_UNKNOWN", {"outcome_unknown": True})
    assert json.loads(row["arguments"])["content"] == sent["content"]
    assert "error" in _redeem(mcp, error["kept"]["ref"])
    assert len(calls) == 1


def _append_whose_mark_breaks(monkeypatch):
    """An append whose transaction commits, and then fails before anything marks the commit."""
    append, finish, armed = CollectionWriter.append_record, ReleaseCache.finish, []

    def appending(writer, *args, **kwargs):
        armed.append(True)
        return append(writer, *args, **kwargs)

    def broken_mark(cache, committed):
        if committed and armed:
            armed.clear()
            raise RuntimeError("the store stopped before it marked the commit")
        return finish(cache, committed)

    monkeypatch.setattr(ReleaseCache, "finish", broken_mark)
    return appending


def test_a_fault_between_the_stores_commit_and_its_mark_is_not_confirmed(service, monkeypatch) -> None:
    """The row is in the store, and the error that follows proves nothing about it."""
    monkeypatch.setattr(CollectionWriter, "append_record", _append_whose_mark_breaks(monkeypatch))
    with pytest.raises(OpError) as raised:
        call(service.root, "record_memory", **_APPEND)

    assert raised.value.code == "MUTATION_OUTCOME_UNKNOWN"
    assert raised.value.kept["ref"] and "redeem" not in raised.value.kept
    assert titles(service.root, CID).count("Late refused") == 1
    (row,) = _rows(service.root)
    assert row["state"] in ("failed", "applied") and json.loads(row["arguments"])["item"] == {"title": "Late refused"}


def test_an_error_after_a_proven_commit_keeps_todays_answer(vault, monkeypatch) -> None:
    """A commit that the service proved is no unknown outcome, so the error stays and no row lists the save as failed."""
    note = []

    def committed(*_args, **_kwargs):
        writer_lease.validate_active_write_fence()
        writer_lease.commit_note().committed = True
        note.append(True)
        raise OSError("the reply could not be built")

    with pytest.raises(OSError, match="the reply could not be built") as raised:
        _send(replace(_command("remember"), leaf=committed), vault, _remember_kwargs(vault, 77))
    assert note and cli_ops.public_refusal(raised.value) is None
    assert _rows(vault) == []


def test_each_try_of_a_busy_save_starts_before_the_gate(vault, monkeypatch) -> None:
    """A first try that reached the gate and was refused as busy says nothing about the try that then failed."""
    tries = []

    def busy_then_broken(*_args, **_kwargs):
        tries.append(1)
        if len(tries) == 1:
            writer_lease.validate_active_write_fence()
            raise mutation_lock.planned_write_moved_busy()
        raise OSError("the disk returned an error")

    with pytest.raises(OSError, match="the disk returned an error") as raised:
        _send(replace(_command("remember"), leaf=busy_then_broken), vault, _remember_kwargs(vault, 78))
    assert len(tries) == 2 and raised.value.kept["redeem"]


# --------------------------------------------------------------------------- the other readers of `commit_answer`


@pytest.mark.parametrize("code_first", [False, True])
def test_a_redeem_whose_rollback_is_incomplete_ends_unknown_and_never_runs_again(
        vault, monkeypatch, leaf, code_first) -> None:
    mcp = _mcp(monkeypatch)
    sent, real = _note(), _command("remember").leaf
    fault, calls = [_disk_error], []

    def failing(*args, **kwargs):
        calls.append(1)
        return fault[0](*args, **kwargs)

    leaf("remember", failing)
    ref = _mcp_call(mcp, "create_note", sent)["error"]["kept"]["ref"]
    fault[0] = _rollback_incomplete if code_first else _after_the_gate

    error = _redeem(mcp, ref)["error"]

    assert error["code"] == "MUTATION_OUTCOME_UNKNOWN", error
    assert error["message"].startswith("Evermatter cannot tell whether this change was saved.")
    (row,) = _rows(vault)
    assert row["state"] == "failed" and json.loads(row["arguments"])["content"] == sent["content"]
    fault[0] = real
    assert "error" in _redeem(mcp, ref)
    assert len(calls) == 2


def test_a_save_whose_receipt_is_open_answers_an_unclear_end_with_that_receipt(
        vault, managers, drainer, monkeypatch) -> None:
    """The receipt holds the call already, so a second row would list one save twice."""
    calls = []

    def answered_then_broken(root, **kwargs):
        calls.append(1)
        writer_lease.commit_note().receipt = receipts[0]  # as `_write_open_receipt` leaves it
        _rollback_incomplete()

    receipts = [_queued_by_another_call(vault)]
    with pytest.raises(OpError) as raised:
        _send(replace(_command("remember"), leaf=answered_then_broken), vault, _remember_kwargs(vault, 80))

    assert raised.value.code == "MUTATION_OUTCOME_UNKNOWN"
    assert raised.value.kept["ref"] == write_intake.ref_for(receipts[0])
    assert len(_rows(vault)) == 1, "the open receipt is the save's one row"
    assert calls == [1]


def _queued_by_another_call(vault: Path) -> str:
    kept = write_intake_kept.keep(vault, _owner_attempt(title="Field notes"))
    return kept.intake_id


@pytest.mark.parametrize("fault", [_after_the_gate, _rollback_incomplete])
def test_the_link_acquirer_does_not_send_a_capture_again_after_an_unknown_outcome(
        upload_env, origin, monkeypatch, tmp_path, leaf, fault) -> None:
    """No claim holds a stored answer for this outcome, so the same key would store the page a second time."""
    calls, real = [], _command("capture_source").leaf

    def failing(*args, **kwargs):
        if kwargs.get("url"):
            return real(*args, **kwargs)  # the request for the page, which its fetched capture follows
        calls.append(1)
        fault()

    leaf("capture_source", failing)
    origin.serve("/article", test_link_acquisition.ARTICLE)

    reply = test_link_acquisition._save(  # noqa: SLF001
        upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["user_summary"].startswith("Not confirmed: "), reply
    assert calls == [1]


# --------------------------------------------------------------------------- after the caller left


@pytest.mark.parametrize(("after_gate", "state"), [(False, "kept"), (True, "applied")])
def test_an_error_without_a_code_after_the_caller_left_is_kept_by_the_gate(service, monkeypatch, after_gate, state) -> None:
    """Defect: the late error had no public code, so nothing kept the input and nobody was told."""
    ends = _append_whose_mark_breaks(monkeypatch) if after_gate else _page_changed

    _leave_then_raise(service, monkeypatch, ends)
    deadline = time.monotonic() + 10
    while not (rows := _rows(service.root)) and time.monotonic() < deadline:
        threading.Event().wait(0.05)

    (row,) = rows
    assert row["state"] == state  # after the gate the target check finds the row, so the save is inferred applied
    assert not after_gate or json.loads(row["outcome"])["inferred"] is True
    assert json.loads(row["arguments"])["item"] == {"title": "Late refused"}


def _leave_then_raise(service, monkeypatch, ends) -> None:
    release = threading.Event()

    def late(writer, *args, **kwargs):
        assert release.wait(10), "the test did not release the accepted save"
        return ends(writer, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(CollectionWriter, "append_record", late)
        token = request_budget.set_current(request_budget.RequestBudget(
            seconds=request_budget.DELIVERY_RESERVE_SECONDS + 2.0))
        try:
            with pytest.raises(OpError) as pending:
                call(service.root, "record_memory", idempotency_key="late-error", **_APPEND)
        finally:
            request_budget.reset_current(token)
            release.set()
        assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
