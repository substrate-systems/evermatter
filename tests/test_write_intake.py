"""A save that meets a busy mutation boundary is queued durably and lands once.

Before the intake, an eligible save that waited out its bounded wait returned
`MUTATION_BUSY` and wrote nothing; it survived only if the agent sent it again.
These tests drive `invoke_command` against a boundary that another manager
holds, with the serving process's drainer running.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import inspect
import json
import logging
import os
import sqlite3
import threading
import time
import tracemalloc
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import replace
from functools import wraps
from pathlib import Path

import pytest
from _public_call import public_call
from conftest import _drain_background_threads
from fastmcp import Client
from record_fixtures import (
    LEDGER_COLLECTION_PATH,
    LEDGER_MANIFEST_TEXT,
    ledger_item,
    setup_ledger_collection,
)
from test_governance_egress import _receipt_records, write_scope
from test_planning_mutation import _manifest as planning_manifest

from evermatter import (
    auth_sessions,
    call_ledger,
    capabilities,
    cli_ops,
    client_artifacts,
    cloud_cell,
    cloud_origin,
    commands,
    envelope,
    episode_capture,
    mutation_journal,
    observe_memory,
    page_names,
    prominence,
    relation_options,
    relation_registry,
    request_budget,
    save_answer,
    semantic_contract,
    semantic_index,
    server_transfer,
    write_intake,
    write_intake_access,
    write_intake_kept,
    write_intake_notice,
    write_intake_settle,
    writer_lease,
)
from evermatter import find as find_module
from evermatter import record_memory as record_memory_module
from evermatter import schema as schema_module
from evermatter import server as server_module
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.commands import op_remember
from evermatter.edit_operations import ReplaceStringOperation
from evermatter.governance import (
    authorization_custody,
    authorization_request,
    authorization_transport,
    egress,
)
from evermatter.governance import principal as principal_module
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    RequestPrincipal,
    local_owner_principal,
    request_scope,
)
from evermatter.plan_memory import plan_memory
from evermatter.record_memory import value_refusal

_HOLD_SECONDS = 30.0
_LAND_SECONDS = 30.0


@pytest.fixture(autouse=True)
def _short_intake_wait(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.3")
    yield
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def managers(vault: Path, monkeypatch: pytest.MonkeyPatch):
    """The dispatcher's manager with a short acquire budget, and a separate holder of the boundary."""
    config = writer_lease.LeaseConfig(state_dir=vault.parent / "state")
    writer = writer_lease.LeaseManager(config, mutation_timeout_seconds=0.05)
    holder = writer_lease.LeaseManager(config)
    monkeypatch.setattr(writer_lease, "get_manager", lambda: writer)
    return writer, holder


@pytest.fixture
def drainer(vault: Path, managers):
    drainer = write_intake.start(vault)
    yield drainer
    write_intake.stop(vault)


class _Hold:
    """Hold the vault boundary from another manager until released."""

    def __init__(self, holder: writer_lease.LeaseManager, vault: Path) -> None:
        self.release = threading.Event()
        self.holding = threading.Event()

        def hold() -> None:
            with holder.mutation_guard(vault, request_id="long-writer", operation="semantic edit"):
                self.holding.set()
                assert self.release.wait(_HOLD_SECONDS)

        self.thread = threading.Thread(target=hold)

    def __enter__(self) -> _Hold:
        self.thread.start()
        assert self.holding.wait(_HOLD_SECONDS)
        return self

    def __exit__(self, *exc) -> None:
        self.release.set()
        self.thread.join(timeout=_HOLD_SECONDS)


def _command(name: str):
    return next(c for c in commands.product_commands_for("mcp") if c.name == name)


def _remember_kwargs(vault: Path, number: int, title: str | None = None) -> dict:
    kwargs = {
        "content": (
            f"# Queued save {number}\n\n## Observations\n\n"
            "- [operating constraint] A busy vault must not lose a save #reliability\n"
        ),
        "title": title or f"Queued save {number}",
        "slug": f"queued-save-{number}",
        "suggestions": False,
    }
    validation = op_remember(vault, validate_only=True, **kwargs)
    kwargs.update(
        draft_id=validation["draft_id"],
        draft_hash=validation["draft_hash"],
        draft_token=validation["draft_token"],
        relation_disposition="reviewed_none",
        relation_review_hash=validation["draft_hash"],
        relation_review_reason="No honest relation exists in the isolated fixture.",
    )
    return kwargs


def _queue_listing(vault: Path) -> list[dict]:
    """The listed saves apart from kept ones. A refused save keeps its input as a `kept` row, which
    never queues, so "never queued" reads this listing."""
    return [item for item in write_intake.read(vault)["items"]
            if item["state"] not in write_intake_kept.KEPT_STATES]


def _send(command, vault: Path, kwargs: dict, *, scope: str | None = "principal:session-a",
          principal: RequestPrincipal | None = None, injected: tuple = ()):
    with request_scope(principal or local_owner_principal(surface="mcp")):
        return writer_lease.invoke_command(
            command, vault, *injected, implicit_idempotency_scope=scope, **kwargs
        )


def _send_past_busy(*args, **kwargs):
    """Send a save, and send it again while the service answers that it cannot check the earlier one yet, as a client does.

    The `managers` fixture's short mutation budget bounds the wait for the store's identity domain, and a drainer that
    has just started opens the store several times in a row.
    """
    deadline = time.monotonic() + _LAND_SECONDS
    while True:
        try:
            return _send(*args, **kwargs)
        except OpError as error:
            if error.code not in ("QUEUED_WRITE_STATUS_UNAVAILABLE", "MUTATION_BUSY") or time.monotonic() >= deadline:
                raise
        time.sleep(0.05)


def _read_past_busy(vault: Path, ref: str) -> dict:
    """Read a queued write, repeating a read that meets the store's busy identity domain.

    The `managers` fixture's short mutation budget also bounds this read's wait for that domain, so
    the drainer opening the store can refuse it: a refusal here is a read to repeat, not a failure.
    """
    deadline = time.monotonic() + _LAND_SECONDS
    while True:
        try:
            return write_intake.read(vault, ref=ref)
        except OpError as error:
            if error.code != "MUTATION_BUSY" or time.monotonic() >= deadline:
                raise
        time.sleep(0.05)


def _wait_for_state(vault: Path, ref: str, state: str) -> dict:
    deadline = time.monotonic() + _LAND_SECONDS
    view: dict = {}
    while time.monotonic() < deadline:
        view = _read_past_busy(vault, ref)["queued_write"]
        if view["state"] == state:
            return view
        time.sleep(0.1)
    raise AssertionError(f"{ref} never reached {state}: last read {view}")


def _wait_for_drainer_recount(vault: Path, *, deadline: float | None = None) -> None:
    """A resend queues behind a failed save until the drainer recounts its open saves."""
    deadline = time.monotonic() + _LAND_SECONDS if deadline is None else deadline
    while True:
        drainer = write_intake.drainer_for(vault)
        assert drainer is not None, "the running drainer disappeared before the recount"
        if not drainer.has_backlog():
            return
        assert time.monotonic() < deadline, "the drainer still counted an open save"
        time.sleep(0.05)


def _failed_and_drained(vault: Path, ref: str) -> dict:
    """Wait for the failed state and the drainer's recount before sending another save."""
    view = _wait_for_state(vault, ref, "failed")
    _wait_for_drainer_recount(vault)
    return view


def _pages_titled(vault: Path, title: str) -> list[Path]:
    return [path for path in vault.rglob("*.md") if f"title: {title}" in path.read_text(encoding="utf-8")
            or path.read_text(encoding="utf-8").startswith(f"# {title}")]


def test_a_save_during_a_long_hold_comes_back_queued_and_lands_once_after_it(
    vault: Path, managers, drainer
) -> None:
    _writer, holder = managers
    with _Hold(holder, vault):
        receipt = _send(_command("remember"), vault, _remember_kwargs(vault, 1))
        assert receipt["state"] == "queued"
        assert receipt["committed"] is False
        assert receipt["queued_write"]["status"] == "accepted"
        assert "title" not in receipt and "id" not in receipt
        ref = receipt["queued_write"]["ref"]
        assert write_intake.read(vault, ref=ref)["queued_write"]["state"] in {"queued", "applying"}
    applied = _wait_for_state(vault, ref, "applied")
    assert applied["outcome"]["user_summary"].startswith("Saved")
    assert "arguments" not in applied
    assert len(_pages_titled(vault, "Queued save 1")) == 1


def test_a_queued_create_note_answer_names_the_note_by_the_title_the_caller_gave(
    vault: Path, managers, drainer
) -> None:
    """Defect: the answer carried only the queued reference, so a caller holding several receipts could not tell
    which note each one was for."""
    _writer, holder = managers
    with _Hold(holder, vault):
        first = _send(_command("remember"), vault, _remember_kwargs(vault, 1))
        second = _send(_command("remember"), vault, _remember_kwargs(vault, 2), scope="principal:session-b")
    assert [first["queued_write"]["title"], second["queued_write"]["title"]] == ["Queued save 1", "Queued save 2"]
    assert "\u201cQueued save 1\u201d" in first["user_summary"]
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    _wait_for_state(vault, second["queued_write"]["ref"], "applied")


def test_a_queued_note_that_needs_a_vocabulary_decision_fails_with_its_text_and_the_question(
    vault: Path, managers, drainer
) -> None:
    """Defect: the queue settled such a note as applied, dropped its text and never told anybody."""
    registry = vault / "Knowledge Base" / "_Schema" / "source-taxonomy.yaml"
    registry.parent.mkdir(exist_ok=True)
    registry.write_text(
        "domains:\n  development:\n    description: Software engineering practice and delivery work\n", encoding="utf-8")
    kwargs = {
        "note_type": "experiment", "title": "Queued kiln trial", "domain": "software-engineering",
        "started": "2026-01-02", "duration": "1 day", "hypothesis": "A slower ramp cracks fewer mugs.",
        "content": "# Queued kiln trial\n\n## Observations\n\n- [result] A slower ramp cracked fewer mugs #kiln\n",
        "relation_review_reason": "No honest relation exists in the isolated fixture.", "suggestions": False,
    }
    _writer, holder = managers
    with _Hold(holder, vault):
        # A save behind an earlier one is queued before the note is read, so the question comes up in the replay.
        _send(_command("remember"), vault, _remember_kwargs(vault, 1))
        ref = _send(_command("remember"), vault, kwargs)["queued_write"]["ref"]
    failed = _wait_for_state(vault, ref, "failed")
    assert failed["error"]["code"] == "VOCABULARY_DECISION_REQUIRED"
    assert failed["error"]["vocabulary_preparation"]["candidates"][0]["canonical"] == "development"
    assert failed["error"]["vocabulary_preparation"]["evidence_fingerprint"]
    assert failed["arguments"]["content"] == kwargs["content"]
    assert _pages_titled(vault, "Queued kiln trial") == []
    assert [item["ref"] for item in write_intake.read(vault)["items"]] == [ref]


def test_a_queued_source_whose_header_would_not_read_back_fails_with_its_text(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Realistic failure: the last check before the page is stored ends as an unknown outcome, or drops the text."""
    from evermatter import add as add_module

    kwargs = {"content": "The kiln stayed at 900 degrees.", "title": "Kiln reading", "source_kind": "session"}
    _writer, holder = managers
    with _Hold(holder, vault):
        _send(_command("remember"), vault, _remember_kwargs(vault, 1))
        schema = schema_module.load_source_schema(vault)
        ref = _send(_command("capture_source"), vault, kwargs, injected=(schema,))["queued_write"]["ref"]
        monkeypatch.setattr(add_module, "yaml_flow_list", lambda values: "[")
    failed = _wait_for_state(vault, ref, "failed")
    assert failed["error"]["code"] == "INVALID_FRONTMATTER"
    assert "nothing was stored" in failed["error"]["message"]
    assert failed["arguments"]["content"] == kwargs["content"]
    assert _pages_titled(vault, "Kiln reading") == []


def test_a_save_whose_new_term_was_put_off_is_not_told_to_use_choices_that_its_answer_lacks() -> None:
    refusal = write_intake._awaits_vocabulary_decision({
        "mutated": False, "vocabulary_decision": "deferred",
        "vocabulary_preparation": {"family": "domain", "requested": "kilns"},
    })
    assert "was put off" in refusal["message"]
    assert "candidates" not in refusal["remediation"] and "evidence_fingerprint" not in refusal["remediation"]


def test_a_stop_during_a_replay_that_waits_on_a_busy_boundary_ends_promptly_and_loses_nothing(
    vault: Path, managers, drainer
) -> None:
    """Defect: a replay waited up to 40 s for the boundary, so a stop spent the supervisor's whole 10 s allowance."""
    _writer, holder = managers
    with _Hold(holder, vault):
        ref = _send(_command("remember"), vault, _remember_kwargs(vault, 30))["queued_write"]["ref"]
        _wait_for_state(vault, ref, "applying")
        started = time.monotonic()
        write_intake.stop(vault)
        elapsed = time.monotonic() - started
        assert not drainer.alive
        assert elapsed < 3.0, elapsed
        assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "queued"
    write_intake.start(vault)
    _wait_for_state(vault, ref, "applied")
    assert len(_pages_titled(vault, "Queued save 30")) == 1


def test_a_stop_during_a_replay_that_waits_out_a_warm_up_ends_promptly_and_loses_nothing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a replay waited up to 40 s for the warm-up to end, so a stop during start-up overran its allowance."""
    from evermatter import readiness

    warming = threading.Event()
    warming.set()
    real_defer = readiness.should_defer
    monkeypatch.setattr(
        readiness, "should_defer",
        lambda component: (component == "graph_handoff" and warming.is_set()) or real_defer(component),
    )
    ref = _send(_command("remember"), vault, _remember_kwargs(vault, 31))["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applying")
    started = time.monotonic()
    write_intake.stop(vault)
    elapsed = time.monotonic() - started
    assert not drainer.alive
    assert elapsed < 3.0, elapsed
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "queued"
    warming.clear()
    write_intake.start(vault)
    _wait_for_state(vault, ref, "applied")
    assert len(_pages_titled(vault, "Queued save 31")) == 1


def test_a_stop_ends_a_store_route_replay_that_waits_for_the_store_thread(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: in a store-mode vault a replay waited out a busy store thread, past the stop allowance."""
    from types import SimpleNamespace

    from evermatter.collection_store import runtime as store_runtime

    writer, _holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "10")
    # Its thread does nothing, so it never takes the request: a store thread busy for the whole wait.
    monkeypatch.setattr(store_runtime.StoreServer, "_run", lambda _server: None)
    server = store_runtime.StoreServer(vault, writer)
    stop = threading.Event()
    token = write_intake._REPLAY.set(write_intake._Replay(vault, SimpleNamespace(), stop=stop))
    threading.Timer(0.3, stop.set).start()
    started = time.monotonic()
    try:
        with pytest.raises(OpError) as refused:
            writer._attempt_store_write(
                lambda *_args, **_kwargs: pytest.fail("the store ran a write it never took"),
                _command("remember"), (vault,), {"mutation_request_id": "replay-store-wait"}, server,
            )
    finally:
        write_intake._REPLAY.reset(token)
    assert refused.value.code in write_intake.ACCEPTED_REFUSALS
    assert time.monotonic() - started < 3.0


def test_a_refusal_that_a_stop_caused_keeps_the_save_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a stop that cut episode reference re-planning short failed the queued save for good."""
    _writer, holder = managers
    real_claim, real_invoke = write_intake._claim_head, writer_lease.invoke_command
    paused = threading.Event()
    paused.set()
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        ref = _send(_command("remember"), vault, _remember_kwargs(vault, 32))["queued_write"]["ref"]
    stop = threading.Event()

    def stopped_while_planning(*_args, **_kwargs):
        stop.set()
        # What episode re-planning raises when its wait ends before the references are proved.
        raise OpError("REFERENCE_PREPARATION_UNAVAILABLE", "Reference ownership could not be validated; nothing was written.",
                      details={"status": "retryable", "committed": False})

    monkeypatch.setattr(writer_lease, "invoke_command", stopped_while_planning)
    write_intake._apply(vault, real_claim(vault), stop=stop)
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "queued"

    monkeypatch.setattr(writer_lease, "invoke_command", real_invoke)
    paused.clear()
    _wait_for_state(vault, ref, "applied")
    assert len(_pages_titled(vault, "Queued save 32")) == 1


def test_a_resend_while_queued_returns_the_same_receipt_and_commits_once(
    vault: Path, managers, drainer
) -> None:
    _writer, holder = managers
    remember = _command("remember")
    kwargs = _remember_kwargs(vault, 2)
    with _Hold(holder, vault):
        first = _send(remember, vault, kwargs)
        second = _send(remember, vault, kwargs)
        assert second["queued_write"]["ref"] == first["queued_write"]["ref"]
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    # A resend after it landed answers with the queued outcome instead of writing again.
    third = _send(remember, vault, kwargs)
    assert third["queued_write"] == {
        "ref": first["queued_write"]["ref"], "state": "applied", "status": "committed",
    }
    assert len(_pages_titled(vault, "Queued save 2")) == 1


_REMARK = {
    "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
    "operation": "add", "category": "operating_constraint", "content": "A resent save lands once",
}


def _times_on_its_page(vault: Path, remark: dict) -> int:
    return (vault / remark["path"]).read_text(encoding="utf-8").count(remark["content"])


@pytest.mark.parametrize(("way", "claim"), [
    *(("queue", claim) for claim in ("saved", "still_runs", "unknown", "unreadable")),
    # An unknown save that nothing holds runs again once the line is free (OpenSpec settle-unknown-save-outcomes).
    *(("line_clears", claim) for claim in ("saved", "still_runs", "unreadable")),
    *(("line_stays", claim) for claim in ("saved", "still_runs", "unknown", "unreadable")),
])
def test_a_resend_that_meets_a_queue_or_a_busy_line_is_no_second_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, way: str, claim: str
) -> None:
    """Defect: a remark stood on its page twice. The client sent a saved remark again while another save waited in the
    queue, or while other saves stood in line for the boundary, and the call was queued as a new save, because nothing
    asked whether its key had one already."""
    writer, holder = managers
    observe = _command("observe_memory")
    begun, release = threading.Event(), threading.Event()

    def held_leaf(root: Path, *injected, **kwargs):
        with holder.mutation_guard(root, request_id="other-process", operation="semantic edit"):
            begun.set()
            assert release.wait(_HOLD_SECONDS)
            return observe.leaf(root, *injected, **kwargs)

    def save_in_another_process() -> None:
        """The save of a process that this one shares no memory with, only the claims."""
        with request_scope(local_owner_principal(surface="mcp")):
            holder.invoke(replace(observe, leaf=held_leaf), (vault,), dict(_REMARK),
                          implicit_idempotency_scope="principal:session-a")

    original, first = threading.Thread(target=save_in_another_process), {}
    if claim == "still_runs":
        original.start()
        assert begun.wait(_HOLD_SECONDS)
    else:
        first = _send(observe, vault, _REMARK)
        assert "queued_write" not in first
    if claim == "unknown":
        with writer.idempotency._connect() as conn:
            marked = conn.execute("UPDATE mutations SET result = ? WHERE state = 'completed'",
                                  (writer_lease._OUTCOME_UNKNOWN_PAYLOAD,))
            assert marked.rowcount == 1

    line = writer._capture_queue
    ahead = None if way == "queue" else line.enter_line()
    waiting = None
    with ExitStack() as held:
        if ahead is not None:
            held.callback(line.leave, ahead)
        elif claim != "still_runs":
            held.enter_context(_Hold(holder, vault))
        if way == "queue":
            waiting = _send(_command("remember"), vault, _remember_kwargs(vault, 62))
            assert waiting["state"] == "queued" and drainer.has_backlog()
        if claim == "unknown" or way == "line_stays":
            monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.5")
        with monkeypatch.context() as during:
            if claim == "unreadable":
                def unreadable(*_args, **_kwargs):
                    raise OSError("invented: the claims cannot be read")

                during.setattr(writer.idempotency, "_foreground_row", unreadable)
            if way == "line_clears":
                asked = writer.idempotency.claim_state

                def clear_the_line(origin):
                    line.leave(ahead)
                    return asked(origin)

                during.setattr(writer.idempotency, "claim_state", clear_the_line)
            try:
                answer = _send(observe, vault, _REMARK)
            except OpError as error:
                answer = {"code": error.code, "committed": error.details.get("committed")}
        release.set()
    if claim == "still_runs":
        original.join(_HOLD_SECONDS)

    if claim in ("unknown", "unreadable"):
        assert answer["state"] == "queued" and answer["committed"] is None, answer
    elif claim == "still_runs":
        assert answer["committed"] is None and answer.get("code") != "MUTATION_BUSY", answer
    elif way == "line_stays":
        assert answer["committed"] is True and "an identical save already landed" in answer["user_summary"], answer
    else:
        assert "queued_write" not in answer and answer.get("user_summary") == first["user_summary"], answer
    if waiting is not None:
        _wait_for_state(vault, waiting["queued_write"]["ref"], "applied")
    _wait_for_drainer_recount(vault)
    # Nobody knows that the unknown save landed, so the resend runs, and its reply names the possible second copy.
    assert _times_on_its_page(vault, _REMARK) == (2 if claim == "unknown" else 1)
    if claim == "unknown":
        applied = _wait_for_state(vault, answer["queued_write"]["ref"], "applied")
        assert "twice" in json.dumps(applied), applied


def test_a_queue_keeps_its_rules_for_a_new_key_and_for_a_key_with_other_arguments(
    vault: Path, managers, drainer
) -> None:
    """Realistic failure: the look at the claim stops a first send from being queued, or the queue saves a second text
    under a key that already named another one."""
    _, holder = managers
    observe = _command("observe_memory")
    other = {**_REMARK, "content": "Another text under a used key"}
    fresh = {**_REMARK, "content": "A first send behind the queue"}

    def send(key: str, remark: dict) -> dict:
        with request_scope(local_owner_principal(surface="mcp")):
            return writer_lease.invoke_command(observe, vault, idempotency_key=key, **remark)

    assert "queued_write" not in send("remark-1", _REMARK)
    with _Hold(holder, vault):
        waiting = _send(_command("remember"), vault, _remember_kwargs(vault, 63))
        assert waiting["state"] == "queued" and drainer.has_backlog()
        with pytest.raises(OpError) as reused:
            send("remark-1", other)
        queued = send("remark-2", fresh)
    assert reused.value.code == "IDEMPOTENCY_KEY_REUSED"
    assert queued["state"] == "queued"
    _wait_for_state(vault, queued["queued_write"]["ref"], "applied")
    _wait_for_drainer_recount(vault)
    assert [_times_on_its_page(vault, remark) for remark in (_REMARK, other, fresh)] == [1, 0, 1]


def test_a_saved_call_sent_again_for_an_early_receipt_is_answered_from_its_claim(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Realistic failure: a login that gets its receipt before the save runs sends a saved remark again behind a queue,
    and the remark is accepted as a new save."""
    _, holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    observe = _command("observe_memory")
    with monkeypatch.context() as another_process:
        another_process.setattr(writer_lease, "get_manager", lambda: holder)
        another_process.setattr(write_intake, "drainer_for", lambda _root: None)
        first = _send(observe, vault, _REMARK, principal=caller, scope=retry)
    with _Hold(holder, vault):
        waiting = _send(_command("remember"), vault, _remember_kwargs(vault, 64))
        assert waiting["state"] == "queued" and drainer.has_backlog()
        with write_intake.receipt_delivery(managed_receipts=True):
            answer = _send(observe, vault, _REMARK, principal=caller, scope=retry)
    assert "queued_write" not in answer and answer.get("user_summary") == first["user_summary"], answer
    _wait_for_drainer_recount(vault)
    assert _times_on_its_page(vault, _REMARK) == 1


def _paused_drainer(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Queued saves wait, although the boundary is free, until the returned event is set."""
    resume, claim_head = threading.Event(), write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: claim_head(root) if resume.is_set() else 0.05)
    return resume


def _answered(send) -> dict:
    try:
        return send()
    except OpError as error:
        return {"code": error.code, "committed": error.details.get("committed")}


@contextmanager
def _unread_claims(monkeypatch: pytest.MonkeyPatch):
    """The claims file answers no foreground read in time, as in a loaded process."""
    with monkeypatch.context() as unread:
        unread.setattr(writer_lease, "_FOREGROUND_CLAIM_READ_SECONDS", 0.0)
        yield


@contextmanager
def _another_process(monkeypatch: pytest.MonkeyPatch, holder: writer_lease.LeaseManager):
    """Sends in this block come from a process that this one shares no memory with, only the claims."""
    with monkeypatch.context() as other:
        other.setattr(writer_lease, "get_manager", lambda: holder)
        other.setattr(write_intake, "drainer_for", lambda _root: None)
        yield


def _sent_before(vault: Path, holder: writer_lease.LeaseManager, monkeypatch: pytest.MonkeyPatch, remark: dict, claim: str,
                 *, principal: RequestPrincipal | None = None, scope: str | None = "principal:session-a") -> None:
    """Another process sent `remark`: its save landed ("unread"), wrote nothing and ended unknown, or "still_runs"."""
    observe = _command("observe_memory")
    if claim != "unread":
        observe = replace(observe, leaf=lambda *_args, **_kwargs: {"path": remark["path"]})
    with _another_process(monkeypatch, holder):
        _send(observe, vault, remark, principal=principal, scope=scope)
    with holder.idempotency._connect() as conn:
        if claim == "unknown":
            conn.execute("UPDATE mutations SET result = ?", (writer_lease._OUTCOME_UNKNOWN_PAYLOAD,))
        elif claim == "still_runs":  # an owner that cannot be probed counts as alive for its grace
            conn.execute("UPDATE mutations SET state = 'executing', result = NULL, owner = NULL, attempt_id = NULL, "
                         "updated_at = ?", (time.time(),))


def _kept_rows(vault: Path) -> list[dict]:
    return [item for item in write_intake.read(vault)["items"] if item["state"] in write_intake_kept.KEPT_STATES]


def _status_edit(value: str) -> dict:
    return {"path": _REMARK["path"], "why": "set the status",
            "operation": {"kind": "patch_frontmatter", "field": "status", "value": value}}


def _status_line(vault: Path) -> str:
    text = (vault / _REMARK["path"]).read_text(encoding="utf-8")
    return next(line for line in text.splitlines() if line.startswith("status:"))


@pytest.mark.parametrize("later", ["edit_after_edit", "observation_after_create"])
def test_a_first_send_whose_claim_stays_unread_passes_no_queued_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, later: str
) -> None:
    """Defect: behind a queue, a first send whose claim could not be read in time ran at once. The older edit that
    waited then wrote over the newer one, and an observation on a page that still waited found no page."""
    _, holder = managers
    resume = _paused_drainer(monkeypatch)
    if later == "edit_after_edit":
        name, arguments = "edit_memory", _status_edit("active")
        ahead, waits = "edit_memory", _status_edit("draft")
    else:
        name, arguments = "observe_memory", {**_REMARK, "path": "Queued save 65"}
        ahead, waits = "remember", _remember_kwargs(vault, 65)

    def send() -> dict:
        return _answered(lambda: _send(_command(name), vault, arguments, scope="principal:session-b"))

    before = _status_line(vault)
    with _Hold(holder, vault):
        assert _send(_command(ahead), vault, waits)["state"] == "queued"
    with _unread_claims(monkeypatch):
        answer = send()
    assert answer["state"] == "queued" and answer["committed"] is None, answer
    assert _status_line(vault) == before and _kept_rows(vault) == []

    again = send()
    # The row waits, but nobody has read yet whether an earlier send landed, so the second answer denies nothing either.
    assert (again["queued_write"]["ref"], again["committed"]) == (answer["queued_write"]["ref"], None), again
    resume.set()
    _wait_for_drainer_recount(vault)
    if later == "edit_after_edit":
        assert _status_line(vault) == "status: active"
    else:
        (page,) = _pages_titled(vault, "Queued save 65")
        assert page.read_text(encoding="utf-8").count(_REMARK["content"]) == 1


def test_a_first_send_with_an_unread_claim_passes_no_save_that_queued_while_it_waited(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Realistic failure: a call meets a busy store and no queue, another save queues while it waits, and the call,
    whose claim cannot be read, then runs ahead of that save or is lost."""
    writer, _ = managers
    resume, read = _paused_drainer(monkeypatch), writer.idempotency.claim_state
    line, queued = writer._capture_queue, []
    ahead = line.enter_line()

    def another_save_queues(origin):
        if threading.current_thread() is not sender:
            return read(origin)
        if not queued:
            with ThreadPoolExecutor(1) as other:
                queued.append(other.submit(
                    _send, _command("remember"), vault, _remember_kwargs(vault, 68), scope="principal:session-b").result())
            line.leave(ahead)
        raise TimeoutError("invented: the read took too long")

    sender = threading.current_thread()
    monkeypatch.setattr(writer.idempotency, "claim_state", another_save_queues)
    answer = _answered(lambda: _send(_command("observe_memory"), vault, _REMARK))
    assert [item["state"] for item in queued] == ["queued"]
    assert answer["state"] == "queued" and answer["committed"] is None, answer
    assert _times_on_its_page(vault, _REMARK) == 0
    resume.set()
    _wait_for_drainer_recount(vault)
    assert len(_pages_titled(vault, "Queued save 68")) == 1 and _times_on_its_page(vault, _REMARK) == 1


def test_a_claim_that_reads_only_at_the_third_attempt_queues_a_first_send(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Realistic failure: one missed read of a loaded process refuses a save that the queue would have taken."""
    writer, holder = managers
    resume = _paused_drainer(monkeypatch)
    read, attempts = writer.idempotency.claim_state, []

    def late(origin):
        attempts.append(origin)
        if len(attempts) < 3:
            raise TimeoutError("invented: the read took too long")
        return read(origin)

    with _Hold(holder, vault):
        assert _send(_command("remember"), vault, _remember_kwargs(vault, 66))["state"] == "queued"
        monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "20")
        monkeypatch.setattr(writer.idempotency, "claim_state", late)
        assert _send(_command("observe_memory"), vault, _REMARK)["state"] == "queued"
    assert len(attempts) == 3
    resume.set()
    _wait_for_drainer_recount(vault)
    assert _times_on_its_page(vault, _REMARK) == 1


@pytest.mark.parametrize("claim", ["unread", "unknown", "still_runs"])
@pytest.mark.parametrize("early", [False, True], ids=["after_the_run", "before_the_run"])
def test_a_full_queue_denies_no_save_that_its_claim_may_hold(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch, early: bool, claim: str
) -> None:
    """Defect: a save had landed and was sent again, its claim could not be read, and the queue was full. The answer said
    that it was not saved and kept its input, so a redeem of that input wrote the text a second time."""
    _, holder = managers
    caller, scope = (_remote_owner(tmp_path, monkeypatch) if early
                     else (local_owner_principal(surface="mcp"), "principal:session-a"))
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_MAX_OPEN", "1")
    resume, observe = _paused_drainer(monkeypatch), _command("observe_memory")
    _sent_before(vault, holder, monkeypatch, _REMARK, claim, principal=caller, scope=scope)

    def send() -> dict:
        with write_intake.receipt_delivery(managed_receipts=True) if early else nullcontext():
            return _send(observe, vault, _REMARK, principal=caller, scope=scope)

    write_intake.start(vault)
    try:
        ahead = _queued_past_the_capacity_check(vault, holder, _remember_kwargs(vault, 74))
        with _unread_claims(monkeypatch) if claim == "unread" else nullcontext(), pytest.raises(OpError) as refused:
            send()
        assert refused.value.details["committed"] is None, refused.value.as_public_dict()
        if claim == "still_runs":
            assert refused.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
        else:
            assert (refused.value.code, refused.value.details["cause"]) == ("WRITE_INTAKE_BUSY", "write_intake_full")
            assert "not known whether an earlier send" in refused.value.message
            assert "this send saved nothing, no copy of it is kept" in refused.value.message
        with request_scope(caller):
            write_intake_kept.keep_exit(vault, observe, _REMARK, refused.value)
        assert _kept_rows(vault) == [] and [item["ref"] for item in _queue_listing(vault)] == [ahead]
        resume.set()
        _wait_for_state(vault, ahead, "applied")
        _wait_for_drainer_recount(vault)
        if claim == "still_runs":
            return
        # The same call sent again is judged by its claim: the landed save stands once, the other one is saved now.
        send()
        _wait_for_drainer_recount(vault)
        assert _times_on_its_page(vault, _REMARK) == 1
    finally:
        write_intake.stop(vault)


def _queued_past_the_capacity_check(vault: Path, holder: writer_lease.LeaseManager, arguments: dict) -> str:
    """Queue a save on a queue with a limit, once the drainer has counted what that queue holds."""
    deadline = time.monotonic() + _LAND_SECONDS
    with _Hold(holder, vault):
        while True:
            try:
                return _send(_command("remember"), vault, arguments)["queued_write"]["ref"]
            except OpError as error:
                # The drainer still counts, or holds the queue's file: a client sends the same call again.
                unchecked = error.code in ("QUEUED_WRITE_STATUS_UNAVAILABLE", "MUTATION_BUSY") or (
                    error.details.get("cause") == "write_intake_capacity_unavailable")
                if not unchecked or time.monotonic() > deadline:
                    raise
            time.sleep(0.05)


@pytest.mark.parametrize("landed", [False, True], ids=["never_landed", "landed"])
@pytest.mark.parametrize("early", [False, True], ids=["after_the_run", "before_the_run"])
def test_a_resend_of_an_unknown_save_runs_in_its_turn_in_the_queue(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, early: bool, landed: bool
) -> None:
    """Defect: a save of unknown outcome that was sent again behind a queue was never saved, because its receipt could
    only read the claim. Run at once, it would pass the older saves that wait."""
    writer, holder = managers
    caller, scope = _remote_owner(tmp_path, monkeypatch) if early else (None, "principal:session-a")
    resume = _paused_drainer(monkeypatch)
    observe = _command("observe_memory")
    first = observe if landed else replace(observe, leaf=lambda *_args, **_kwargs: {"path": _REMARK["path"]})
    with _another_process(monkeypatch, holder):
        _send(first, vault, _REMARK, principal=caller, scope=scope)
    assert _times_on_its_page(vault, _REMARK) == landed
    with writer.idempotency._connect() as conn:
        assert conn.execute("UPDATE mutations SET result = ? WHERE state = 'completed'",
                            (writer_lease._OUTCOME_UNKNOWN_PAYLOAD,)).rowcount == 1
    with _Hold(holder, vault):
        assert _send(_command("remember"), vault, _remember_kwargs(vault, 67))["state"] == "queued"
    with write_intake.receipt_delivery(managed_receipts=True) if early else nullcontext():
        answer = _send(observe, vault, _REMARK, principal=caller, scope=scope)
    assert answer["state"] == "queued" and answer["committed"] is None, answer
    assert _pages_titled(vault, "Queued save 67") == [] and _times_on_its_page(vault, _REMARK) == landed
    resume.set()
    settled = _wait_for_state(vault, answer["queued_write"]["ref"], "applied")
    assert "twice" in json.dumps(settled), settled
    assert len(_pages_titled(vault, "Queued save 67")) == 1
    assert _times_on_its_page(vault, _REMARK) == landed + 1


@pytest.mark.parametrize(("meanwhile", "copies"), [
    ("landed_before", 1), ("another_process_saves_it", 1), ("stops_before_its_commit", 1),
    ("stops_after_its_commit_began", 0), ("the_key_has_other_arguments", 0),
])
def test_a_save_queued_on_an_unread_claim_runs_only_if_that_claim_holds_no_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, meanwhile: str, copies: int
) -> None:
    """Realistic failure: the queue runs a call whose claim it could not read under a key of its own, so a save that had
    landed, or that another process makes before the call's turn, is written a second time."""
    writer, holder = managers
    resume, observe = _paused_drainer(monkeypatch), _command("observe_memory")
    keyed = {**_REMARK, "idempotency_key": "one-key"}
    if meanwhile == "landed_before":
        _send(observe, vault, keyed)
    elif meanwhile == "the_key_has_other_arguments":
        _send(observe, vault, {**keyed, "content": "Another text under the same key"})
    with _Hold(holder, vault):
        assert _send(_command("remember"), vault, _remember_kwargs(vault, 69))["state"] == "queued"
    with _unread_claims(monkeypatch):
        answer = _send(observe, vault, keyed)
    assert answer["state"] == "queued" and answer["committed"] is None, answer
    ref = answer["queued_write"]["ref"]
    if meanwhile == "another_process_saves_it":
        with _another_process(monkeypatch, holder):
            assert "queued_write" not in _send(observe, vault, keyed)
    elif meanwhile.startswith("stops"):
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            key, digest = conn.execute("SELECT replay_key, replay_digest FROM intake WHERE replay_runs = 1").fetchone()
            conn.execute("UPDATE intake SET state = 'applying', owner = 'dead-owner', commit_reached = ? "
                         "WHERE replay_runs = 1", (int(meanwhile == "stops_after_its_commit_began"),))
        with writer.idempotency._connect() as conn:
            conn.execute("INSERT INTO mutations(key, digest, state, updated_at, owner, attempt_id, commit_token, "
                         "commit_secret) VALUES (?, ?, 'executing', ?, 'dead-attempt', 'dead-attempt', 'token', ?)",
                         (key, digest, time.time() - 60, b"x" * 32))
    resume.set()
    settled = _wait_for_state(vault, ref, "applied" if copies else "failed")
    _wait_for_drainer_recount(vault)
    assert len(_pages_titled(vault, "Queued save 69")) == 1
    assert _times_on_its_page(vault, _REMARK) == copies
    if meanwhile == "the_key_has_other_arguments":
        assert settled["error"]["code"] == "IDEMPOTENCY_KEY_REUSED", settled
        return
    if copies:
        _send(observe, vault, keyed)
    else:
        # Nobody knows what the stopped run saved, so nothing repeats it by itself; the sender's next call does. The
        # key still says so: the answer of that call must not deny a save that may stand on the page.
        assert settled["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN", settled
        with _Hold(holder, vault):
            assert _send(_command("remember"), vault, _remember_kwargs(vault, 73))["state"] == "queued"
            answer = _send(observe, vault, keyed)
        assert answer["state"] == "queued" and answer["committed"] is None, answer
        settled = _wait_for_state(vault, answer["queued_write"]["ref"], "applied")
        assert "twice" in json.dumps(settled), settled
    assert _times_on_its_page(vault, _REMARK) == 1


@pytest.mark.parametrize(("age", "waits", "gone", "copies"), [
    (700.0, 0.0, False, 2), (500.0, 200.0, False, 1),
    (500.0, 200.0, True, 2),  # nothing shows any more that the save had landed
], ids=["repeated_after_the_window", "window_ends_in_the_queue", "another_save_removed_the_expired_claim"])
def test_the_retry_window_of_an_unread_claim_ends_at_the_acceptance(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, age: float, waits: float, gone: bool, copies: int
) -> None:
    """Realistic failure: the queue answers a text that the person saved again on purpose from a claim of long ago, and
    says that it is saved. A wait in the queue must not turn a resend into such a repeat either."""
    writer, holder = managers
    resume, observe = _paused_drainer(monkeypatch), _command("observe_memory")

    def claims_age(seconds: float) -> None:
        with writer.idempotency._connect() as conn:
            assert conn.execute("UPDATE mutations SET updated_at = updated_at - ?", (seconds,)).rowcount == 1

    _send(observe, vault, _REMARK)
    with _Hold(holder, vault):
        assert _send(_command("remember"), vault, _remember_kwargs(vault, 70))["state"] == "queued"
    claims_age(age)  # only now: any other save removes the expired claims
    with _unread_claims(monkeypatch):
        ref = _send(observe, vault, _REMARK)["queued_write"]["ref"]
    if waits:
        claims_age(waits)
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            conn.execute("UPDATE intake SET accepted_at = accepted_at - ? WHERE replay_runs = 1", (waits,))
    if gone:
        with writer.idempotency._connect() as conn:
            conn.execute("DELETE FROM mutations")
    resume.set()
    _wait_for_state(vault, ref, "applied")
    assert _times_on_its_page(vault, _REMARK) == copies


def test_a_refused_save_that_ran_through_its_claim_leaves_its_key_free(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Realistic failure: the queue refuses a save and leaves the refusal under the caller's own key. The same call is
    then refused for good, also once its page exists and its queued row no longer answers for it."""
    monkeypatch.setattr(writer_lease, "_IMPLICIT_RETRY_TTL_SECONDS", 1.0)
    _, holder = managers
    resume, observe = _paused_drainer(monkeypatch), _command("observe_memory")
    remark = {**_REMARK, "path": "Queued save 72"}
    with _Hold(holder, vault):
        assert _send(_command("remember"), vault, _remember_kwargs(vault, 71))["state"] == "queued"
    with _unread_claims(monkeypatch):
        ref = _send(observe, vault, remark)["queued_write"]["ref"]
    resume.set()
    _failed_and_drained(vault, ref)
    time.sleep(1.1)  # past the retry window, in which the row itself answers the call
    _send(_command("remember"), vault, _remember_kwargs(vault, 72))
    answer = _send(observe, vault, remark)
    (page,) = _pages_titled(vault, "Queued save 72")
    assert page.read_text(encoding="utf-8").count(remark["content"]) == 1, answer


def test_an_answer_budget_bounds_the_reads_of_an_unread_claim(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a call that must answer within its budget read an unreadable claim again for two seconds. Its refusal
    named a receipt that the call never got, and did not say that this send saved nothing."""
    writer, _ = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "5")
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "300")
    ahead = writer._capture_queue.enter_line()
    try:
        with _unread_claims(monkeypatch), pytest.raises(OpError) as refused:
            started = time.monotonic()
            _send(_command("observe_memory"), vault, _REMARK)
        waited = time.monotonic() - started
    finally:
        writer._capture_queue.leave(ahead)
    assert waited < 1.5, waited
    assert (refused.value.code, refused.value.details["committed"]) == ("QUEUED_WRITE_STATUS_UNAVAILABLE", None)
    assert "this send saved nothing" in refused.value.message and "receipt" not in refused.value.remediation
    assert _queue_listing(vault) == [] and _kept_rows(vault) == []


@pytest.mark.parametrize("landed", [False, True])
def test_a_source_whose_claim_stays_unread_keeps_its_file_and_lands_once(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, landed: bool
) -> None:
    """Realistic failure: a Source that is accepted before it runs loses its file, or is captured twice, when nobody
    could read whether an earlier send had landed."""
    _, holder = managers
    monkeypatch.setattr(write_intake, "_ATTACHMENT_RECEIPT_SQL_SECONDS", 1.0)
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    fetched = _fetch_figures(monkeypatch, tmp_path)
    capture, schema = _command("capture_source"), schema_module.load_source_schema(vault)

    def send() -> dict:
        return _send(capture, vault, _FIGURES_CAPTURE, principal=caller, scope=retry, injected=(schema,))

    def stored() -> int:
        """How many files of the vault hold the fetched bytes."""
        return sum(path.read_bytes() == b"quarterly figures" for path in vault.rglob("*.bin"))

    if landed:
        with _another_process(monkeypatch, holder):
            send()
    assert stored() == landed
    with _unread_claims(monkeypatch), write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
        receipt = send()
    assert receipt["queued_write"]["status"] == "accepted" and receipt["committed"] is None, receipt
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert stored() == 1 and fetched == ["file-a"] * (1 + landed)


@pytest.mark.parametrize(("way", "claim"), [
    (way, claim) for way in ("queues", "early_receipt", "answer_budget", "receipted_file", "intake_off")
    for claim in ("saved", "other_arguments", "canonically_committed", "committed_failure")
    # An early receipt goes only to a call without a key of its own, and its arguments are then part of its key.
    if (way, claim) != ("early_receipt", "other_arguments")
])
def test_a_line_that_stays_busy_tells_a_used_key_what_its_claim_says(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, way: str, claim: str
) -> None:
    """Defect: a resend that met a full line was told "not saved" and its input was kept, although its first send had
    saved it, so a redeem of the kept input wrote it twice. A key of other arguments was told to send again, and a
    committed save was told both to retry and that it had committed."""
    writer, holder = managers
    caller, scope = (_remote_owner(tmp_path, monkeypatch) if way == "early_receipt"
                     else (local_owner_principal(surface="mcp"), "principal:session-a"))
    command, arguments, text, page = _command("observe_memory"), dict(_REMARK), "content", vault / _REMARK["path"]
    if way == "receipted_file":
        command, page = _command("manage_memory_file"), vault / "Knowledge Base/Capture/lines.md"
        arguments = {"operation": "append", "path": "Knowledge Base/Capture/lines.md", "content": "One appended line\n"}
        _send(command, vault, {**arguments, "operation": "create", "content": "# Lines\n\nStart.\n"})

    key = {} if way == "early_receipt" else {"idempotency_key": "one-key"}

    def send(sent: dict) -> dict:
        with request_scope(caller):
            return writer_lease.invoke_command(command, vault, implicit_idempotency_scope=scope, **key, **sent)

    with monkeypatch.context() as another_process:
        another_process.setattr(writer_lease, "get_manager", lambda: holder)
        another_process.setattr(write_intake, "drainer_for", lambda _root: None)
        send(arguments)
    if claim.startswith("c"):
        with writer.idempotency._connect() as conn:
            assert conn.execute("UPDATE mutations SET state = ?, result = NULL WHERE rowid = "
                                "(SELECT max(rowid) FROM mutations)", (claim,)).rowcount == 1
    # Where the claim is read before the line, its answer does not wait out the line.
    at_once = way in ("queues", "early_receipt")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "40" if at_once else "0.5")
    if way == "answer_budget":
        monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
        monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "300")
    if way == "intake_off":
        monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    sent = {**arguments, text: "Another text under a used key"} if claim == "other_arguments" else arguments
    ahead, started = writer._capture_queue.enter_line(), time.monotonic()
    try:
        with write_intake.receipt_delivery(managed_receipts=True) if way == "early_receipt" else nullcontext():
            answer = _answered(lambda: send(sent))
    finally:
        writer._capture_queue.leave(ahead)
    assert time.monotonic() - started < 20
    if claim == "saved":
        assert answer["committed"] is True and "an identical save already landed" in answer["user_summary"], answer
    elif claim == "other_arguments":
        assert answer["code"] == "IDEMPOTENCY_KEY_REUSED", answer
    else:
        assert answer == {"code": "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", "committed": True}
    if claim != "other_arguments":
        assert _kept_rows(vault) == []
    assert _queue_listing(vault) == []
    assert page.read_text(encoding="utf-8").count(arguments["content"].strip()) == 1


def test_disabling_intake_stops_new_acceptance_and_keeps_existing_retries(
    vault, managers, drainer, monkeypatch,
):
    _, holder = managers
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 2)
    with _Hold(holder, vault):
        original = _send(remember, vault, arguments)["queued_write"]["ref"]
        monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
        monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
        assert _send(remember, vault, arguments)["queued_write"]["ref"] == original
        with pytest.raises(OpError) as busy:
            _send(remember, vault, _remember_kwargs(vault, 3))
        assert busy.value.code == "MUTATION_BUSY"
    _wait_for_state(vault, original, "applied")
    assert len(_pages_titled(vault, "Queued save 2")) == 1


@pytest.mark.parametrize("activation", ["before-thread", "failed-load"])
def test_a_restart_with_unreadable_intake_cannot_repeat_an_unresolved_effect(
    vault, managers, drainer, monkeypatch, activation,
):
    from evermatter.server_runtime import LocalRuntimeActivation

    _, holder = managers
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 22)
    with _Hold(holder, vault):
        ref = _send(remember, vault, arguments)["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    write_intake.stop(vault)
    key = ref.removeprefix(write_intake.REF_PREFIX)
    with write_intake._write(vault) as database:
        # Model an earlier attempt with neither retained arguments nor a replay terminal for its generation.
        database.execute(
            "UPDATE intake SET state='failed', commit_reached=1, error_code='MUTATION_OUTCOME_UNKNOWN', "
            "outcome=NULL, generation=generation+1, finished_at=accepted_at-origin_ttl-1 WHERE id=?",
            (key,),
        )

    def unreadable(*_args, **_kwargs):
        raise RuntimeError("fixture could not retain the private SQLite path")

    owner = LocalRuntimeActivation(vault, deferred=True)
    owner.enable_http()
    if activation == "failed-load":
        monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
        monkeypatch.setattr(write_intake.Drainer, "_loop", lambda self: self._stop.wait())
        with monkeypatch.context() as outage:
            outage.setattr(write_intake.Drainer, "_load", unreadable)
            owner._start_write_intake(vault)
        assert owner.write_intake.running
    else:
        assert not owner.write_intake.running
    with monkeypatch.context() as outage:
        outage.setattr(write_intake, "_bounded_receipt_snapshot", unreadable)
        with pytest.raises(OpError) as withheld:
            _send(remember, vault, arguments)
        assert withheld.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        assert withheld.value.details["committed"] is None
    # The seeded row holds no call to read, so it reads as read-first: its identical call runs nothing (OpenSpec
    # settle-unknown-save-outcomes, decision 3).
    with pytest.raises(OpError) as held:
        _send(remember, vault, arguments)
    assert held.value.code == "SAVE_HELD_READ_FIRST"
    assert held.value.as_public_dict()["kept_diagnostics"] == {"ref": ref}
    assert len(_pages_titled(vault, "Queued save 22")) == 1


def test_a_v1_intake_reopens_uncertain_history_without_rebuilding_its_indexes(
    vault, managers, drainer, monkeypatch,
):
    _, holder = managers
    remember = _command("remember")
    old_args = _remember_kwargs(vault, 23)
    with _Hold(holder, vault):
        ref = _send(remember, vault, old_args)["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    write_intake.stop(vault)
    key = ref.removeprefix(write_intake.REF_PREFIX)
    with write_intake._write(vault) as database:
        # Leave no terminal for the uncertain generation that the earlier schema contains.
        database.execute(
            "UPDATE intake SET state='failed', commit_reached=1, error_code='MUTATION_OUTCOME_UNKNOWN', "
            "outcome=NULL, generation=generation+1, finished_at=accepted_at-origin_ttl-1 WHERE id=?",
            (key,),
        )
        # A newer, confirmed refusal keeps the unknown effect outside the one-row startup sample.
        database.execute(
            "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
            "next_attempt_at, finished_at, error_code) "
            "SELECT ?, 'newer-origin', origin_ttl, command, principal, 'failed', accepted_at, updated_at, "
            "next_attempt_at, finished_at, 'SCHEMA_ENUM' FROM intake WHERE id=?",
            ("4" * 32, key),
        )

    def no_rebuild(_database):
        pytest.fail("the published retry indexes already cover this intake")

    # Strip derived scope state on this isolated fixture to reopen the released raw v1 schema.
    with write_intake._write(vault) as database:
        for action in ("insert", "update", "delete"):
            database.execute(f"DROP TRIGGER intake_project_{action}")
        for table in ("intake_scoped_receipts", "intake_receipt_counts", "intake_legacy_aliases",
                      "intake_scope_progress"):
            database.execute(f"DROP TABLE {table}")
        assert not write_intake_access.indexed(database)
    monkeypatch.setattr(write_intake, "_UNRESOLVED_CACHE_LIMIT", 1)
    monkeypatch.setattr(write_intake, "_add_retry_indexes", no_rebuild)
    monkeypatch.setattr(write_intake.Drainer, "_loop", lambda self: self._stop.wait())
    write_intake.start(vault)
    assert _send(remember, vault, _remember_kwargs(vault, 24))["path"]
    # The seeded row holds no call to read, so it reads as read-first: its identical call runs nothing (OpenSpec
    # settle-unknown-save-outcomes, decision 3).
    with pytest.raises(OpError) as held:
        _send(remember, vault, old_args)
    assert held.value.code == "SAVE_HELD_READ_FIRST"
    assert len(_pages_titled(vault, "Queued save 23")) == 1


@pytest.mark.parametrize("settled", [False, True])
def test_a_verified_authorization_session_cannot_repeat_or_read_an_existing_claim(
    vault, managers, drainer, settled,
):
    from evermatter.governance.authorization_session_lifecycle import AuthorizationSessionContext

    _, holder = managers
    owner = local_owner_principal(surface="mcp")
    context = AuthorizationSessionContext(
        session_id="authorization-session:0123456789abcdef0123456789abcdef",
        principal_id=owner.audience_id, issuer_family=owner.issuer_family,
        cell_id="fixture-cell", logical_vault_id="fixture-vault", keyring_id="fixture-keyring",
        credential_generation=1, expires_at=int(time.time()) + 600,
    )
    delegated = owner.with_verified_authorization_session(context, issuer_family=context.issuer_family)
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 26)

    def resend():
        with pytest.raises(OpError) as withheld:
            _send(remember, vault, arguments, principal=delegated)
        assert withheld.value.code == "SAVE_ALREADY_SENT"
        assert withheld.value.details["committed"] is None
        assert original not in json.dumps(withheld.value.as_public_dict())

    with _Hold(holder, vault):
        original = _send(remember, vault, arguments, principal=owner)["queued_write"]["ref"]
        if not settled:
            resend()
    _wait_for_state(vault, original, "applied")
    if settled:
        # The landed save answers by its state alone: no reference and no stored outcome (OpenSpec
        # settle-unknown-save-outcomes, task 3.1).
        answer = _send(remember, vault, arguments, principal=delegated)
        assert answer["state"] == "applied" and original not in json.dumps(answer), answer
    assert len(_pages_titled(vault, "Queued save 26")) == 1


def test_a_warm_intake_keeps_confirmed_failure_history_off_a_fresh_save(vault, managers, drainer, monkeypatch):
    write_intake.stop(vault)
    with write_intake._write(vault, create=True) as database:
        write_intake._add_retry_indexes(database)
        assert write_intake_access.ensure_index(database)
        database.executemany(
            "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
            "next_attempt_at, finished_at, error_code) VALUES (?, ?, 600, 'remember', ?, 'failed', 1, 1, 1, ?, 'SCHEMA_ENUM')",
            [(f"{seq:032x}", f"fixture-{seq}", json.dumps(write_intake.principal_record(
                local_owner_principal(surface="mcp"),
            )), time.time()) for seq in range(2)],
        )

    def refuse_unnecessary_lookup(*_args):
        pytest.fail("a fresh identity opened the intake to inspect confirmed failures")

    monkeypatch.setattr(write_intake, "_UNRESOLVED_CACHE_LIMIT", 1)
    monkeypatch.setattr(write_intake.Admission, "_durable_claim", refuse_unnecessary_lookup)
    write_intake.start(vault)
    assert _send(_command("remember"), vault, _remember_kwargs(vault, 25))["path"]


@pytest.mark.parametrize("case", ["open", "settled", "signed-list", "issuer-start"])
def test_acceptance_keeps_a_claim_created_after_the_scout(vault, managers, drainer, monkeypatch, case):
    _, holder = managers
    original_insert = write_intake.Admission._insert
    existing = "5" * 32
    settled = case != "open"
    sender = None
    claim_written = False
    if case in {"signed-list", "issuer-start"}:
        sender = replace(local_owner_principal(surface="mcp"),
                         client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                         origin_session=OriginSessionBinding("login-a", "1", "mcp"))
        monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                            lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)

    if case == "issuer-start":
        bounded_call = request_budget.bounded_blocking_call

        def fail_issuer_start(*args, **kwargs):
            if claim_written and isinstance(kwargs.get("slots"), write_intake_access._IssuerReleaseSlot):
                raise RuntimeError("fixture issuer worker could not start")
            return bounded_call(*args, **kwargs)

        monkeypatch.setattr(request_budget, "bounded_blocking_call", fail_issuer_start)
        monkeypatch.setattr(drainer, "has_backlog", lambda: True)

    def claim_before_insert(admission, reason, *, create, **options):
        nonlocal claim_written
        now = time.time()
        with write_intake._write(vault, create=True) as database:
            database.execute(
                "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, "
                "updated_at, next_attempt_at, finished_at, error_code, commit_reached) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'MUTATION_OUTCOME_UNKNOWN', 1)",
                (existing, admission.origin, admission.origin_ttl, admission.command.name,
                 json.dumps(admission.principal), "failed" if settled else "queued", now, now,
                 now + 600, now if settled else None),
            )
        claim_written = True
        return original_insert(admission, reason, create=create, **options)

    monkeypatch.setattr(write_intake.Admission, "_insert", claim_before_insert)
    ref = write_intake.ref_for(existing)
    with ExitStack() as active:
        if case != "issuer-start":
            active.enter_context(_Hold(holder, vault))
        command = _command("remember")
        arguments = _remember_kwargs(vault, 25)
        if case == "issuer-start":
            with pytest.raises(OpError) as retry:
                _send(command, vault, arguments, principal=sender)
            assert retry.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
            assert retry.value.details == {"status": "retryable", "committed": None}
        else:
            if case == "signed-list":
                list_slot = write_intake_access.reserve_receipt_reader(sender)
                assert list_slot is not None
                active.callback(list_slot.close)
            with write_intake.receipt_delivery() as delivery:
                if settled:
                    # The older receipt has no stored call from which to prove an identical resend is safe.
                    with pytest.raises(OpError) as refused:
                        _send(command, vault, arguments, principal=sender)
                    assert refused.value.code == "SAVE_HELD_READ_FIRST"
                    assert refused.value.details == {"committed": False, "kept_diagnostics": {"ref": ref}}
                else:
                    retry = _send(command, vault, arguments, principal=sender)
                    assert retry["queued_write"]["ref"] == ref and retry["committed"] is None
                    assert retry["state"] == "queued"
                if sender is not None:
                    assert delivery.uses_bounded_issuer
                    assert delivery.check_release(sender, has_unsettled=False)
    assert [row["ref"] for row in write_intake.read(vault)["items"]] == [ref]
    assert not _pages_titled(vault, "Queued save 25")


@pytest.mark.parametrize("legacy_marked", [False, True])
def test_a_cleanup_refusal_keeps_its_original_local_diagnostics(vault, managers, drainer, monkeypatch, legacy_marked):
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    command = _command("remember")
    arguments = _remember_kwargs(vault, 31)
    with _Hold(holder, vault):
        ref = _send(command, vault, arguments)["queued_write"]["ref"]

    code = "BATCH_CLEANUP_INCOMPLETE"
    failure = vault_module.BatchWriteError(
        code, vault_module.BatchTargetSummary(1, ("Notes/queued-save-31.md",), 0), False,
    ).as_public_dict()
    write_intake._finish_failed(vault, claim_head(vault), code, failure)
    if legacy_marked:
        with write_intake._write(vault) as db:
            db.execute("UPDATE intake SET commit_reached = 1 WHERE id = ?", (ref.removeprefix(write_intake.REF_PREFIX),))

    local = write_intake.read(vault, ref=ref)["queued_write"]
    if legacy_marked:
        assert local["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
        assert local["diagnostics"]["recorded_refusal"] == failure
        remote = write_intake.read(vault, ref=ref, principal=local_owner_principal(surface="mcp"))["queued_write"]
        assert remote["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN" and "diagnostics" not in remote
    else:
        assert local["error"] == failure
    assert local["arguments"]["title"] == "Queued save 31"
    assert not _pages_titled(vault, "Queued save 31")
    monkeypatch.setattr(write_intake, "_claim_head", claim_head)
    retried = _send(command, vault, arguments)
    if legacy_marked:
        if replacement := retried.get("queued_write"):
            assert replacement["ref"] != ref
            _wait_for_state(vault, replacement["ref"], "applied")
        assert len(_pages_titled(vault, "Queued save 31")) == 1
    else:
        assert retried["queued_write"]["ref"] == ref and retried["committed"] is False


@pytest.mark.parametrize("restart_with_legacy_terminal", [False, True])
def test_activation_bookkeeping_cleanup_does_not_confirm_a_page(
    vault, managers, drainer, monkeypatch, restart_with_legacy_terminal,
):
    from evermatter import activation_manifest, relation_review

    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    command = _command("remember")
    arguments = _remember_kwargs(vault, 30)
    with _Hold(holder, vault):
        ref = _send(command, vault, arguments)["queued_write"]["ref"]

    manifest = activation_manifest.manifest_path(vault)
    assert not manifest.exists()
    cleanup = vault_module._cleanup_batch_workspaces
    faulted = []

    def fail_manifest_cleanup(workspaces, **kwargs):
        retained = cleanup(workspaces, **kwargs)
        if manifest.exists() and not faulted:
            faulted.append(True)
            return True
        return retained

    monkeypatch.setattr(vault_module, "_cleanup_batch_workspaces", fail_manifest_cleanup)
    claim = claim_head(vault)
    if restart_with_legacy_terminal:
        translate = relation_review._translate

        def retain_raw_batch_failure(error):
            return error if isinstance(error, vault_module.BatchWriteError) else translate(error)

        def interrupt_settlement(*_args, **_kwargs):
            raise SystemExit("worker stopped with a legacy writer terminal")

        with monkeypatch.context() as legacy:
            legacy.setattr(relation_review, "_translate", retain_raw_batch_failure)
            legacy.setattr(write_intake, "_finish_failed", interrupt_settlement)
            with pytest.raises(SystemExit):
                write_intake._apply(vault, claim)
        write_intake.stop(vault)
        write_intake.start(vault)
        recovered = claim_head(vault)
        assert recovered.generation == claim.generation and recovered.commit_reached
        write_intake._apply(vault, recovered)
    else:
        write_intake._apply(vault, claim)
    assert manifest.exists() and faulted == [True]
    failed = _wait_for_state(vault, ref, "failed")
    assert failed["error"].get("outcome", {}).get("committed") is not True
    assert not _pages_titled(vault, "Queued save 30")
    if restart_with_legacy_terminal:
        assert failed["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
        assert failed["diagnostics"]["recorded_refusal"]["code"] == "BATCH_CLEANUP_INCOMPLETE"
        remote = write_intake.read(vault, ref=ref, principal=local_owner_principal(surface="mcp"))["queued_write"]
        assert "diagnostics" not in remote and "diagnostics" not in remote["error"]
        monkeypatch.setattr(write_intake, "_claim_head", claim_head)
        retried = _send(command, vault, arguments)
        if replacement := retried.get("queued_write"):
            assert replacement["ref"] != ref
            _wait_for_state(vault, replacement["ref"], "applied")
        assert len(_pages_titled(vault, "Queued save 30")) == 1


def test_a_first_row_lost_after_its_markdown_collection_was_made_stays_with_its_input(vault, managers, drainer, monkeypatch):
    """Defect: the collection's own commit counted as the save, so a queued first row that a fault kept out of the new
    collection ended as saved, and its input went."""
    import importlib

    records = importlib.import_module("evermatter.record_memory")
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    arguments = {"action": "append", "collection": "Fixture ledger", "item": {"title": "First record"},
                 "why": "preserve the first record", "new_collection": {"natural_key": ["title"]}}
    with _Hold(holder, vault):
        ref = _send(_command("record_memory"), vault, arguments)["queued_write"]["ref"]
    real, faulted = records.record_memory, []

    def fault_the_row(root, action, *args, **kwargs):
        if action == "append" and str(kwargs.get("collection")).endswith("_collection.md"):
            faulted.append(True)
            raise RuntimeError("the row was not written")
        return real(root, action, *args, **kwargs)

    monkeypatch.setattr(records, "record_memory", fault_the_row)
    write_intake._apply(vault, claim_head(vault))
    monkeypatch.setattr(write_intake, "_claim_head", claim_head)

    row = _wait_for_state(vault, ref, "failed")
    assert faulted and list(vault.glob("Knowledge Base/Records/**/_collection.md"))
    assert row["arguments"]["item"] == {"title": "First record"}, row


def test_collection_setup_cleanup_does_not_confirm_an_append(vault, managers, drainer, monkeypatch):
    from evermatter import automatic_collection

    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    command = _command("record_memory")
    item = {"title": "First record"}
    arguments = {"action": "append", "collection": "Fixture ledger", "item": item,
                 "why": "preserve the first record", "new_collection": {"natural_key": ["title"]}}
    draft = automatic_collection.minimal_manifest(vault, arguments["collection"], item, ["title"])
    path = vault / draft.manifest_path
    with _Hold(holder, vault):
        ref = _send(command, vault, arguments)["queued_write"]["ref"]

    cleanup = vault_module._cleanup_batch_workspaces
    faulted = []

    def fail_setup_cleanup(workspaces, **kwargs):
        retained = cleanup(workspaces, **kwargs)
        if path.exists() and not faulted:
            faulted.append(True)
            return True
        return retained

    def interrupt_settlement(*_args, **_kwargs):
        raise SystemExit("worker stopped before settling the append")

    monkeypatch.setattr(vault_module, "_cleanup_batch_workspaces", fail_setup_cleanup)
    claim = claim_head(vault)
    with monkeypatch.context() as crash:
        crash.setattr(write_intake, "_finish_failed", interrupt_settlement)
        with pytest.raises(SystemExit):
            write_intake._apply(vault, claim)
    write_intake.stop(vault)
    write_intake.start(vault)
    # Startup maintenance can hold the intake store while the drainer's claim is paused.
    recovered = write_intake._with_store_retry(lambda: claim_head(vault))
    assert recovered.generation == claim.generation and recovered.commit_reached
    write_intake._apply(vault, recovered)

    assert path.exists() and faulted == [True]
    assert not any((path.parent / "Items").iterdir())
    assert _wait_for_state(vault, ref, "failed")["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
    monkeypatch.setattr(write_intake, "_claim_head", claim_head)
    retried = _send(command, vault, arguments)
    if replacement := retried.get("queued_write"):
        assert replacement["ref"] != ref
        _wait_for_state(vault, replacement["ref"], "applied")
    with request_scope(local_owner_principal(surface="mcp")):
        found = commands.op_record_memory(vault, action="query", collection="Fixture ledger")
    assert [row["title"] for row in found["rows"]] == ["First record"]


@pytest.mark.parametrize("recovery", ["live", "writer-terminal", "signed-receipt"])
def test_cleanup_failure_preserves_the_confirmed_commit(vault, managers, drainer, monkeypatch, recovery):
    from evermatter import access
    from evermatter import vault as vault_module

    writer, holder = managers
    sender = replace(
        local_owner_principal(surface="mcp"), client_binding=ClientBinding("https://issuer.invalid", "fixture-client"),
        origin_session=OriginSessionBinding("fixture-login", "1", "mcp"),
    )
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    command = _command("remember")
    arguments = _remember_kwargs(vault, 28)
    with _Hold(holder, vault):
        ref = _send(command, vault, arguments, principal=sender)["queued_write"]["ref"]

    cleanup = vault_module._cleanup_batch_workspaces
    faulted = []

    def report_cleanup_failure(workspaces, **kwargs):
        retained = cleanup(workspaces, **kwargs)
        if write_intake._REPLAY.get() is not None and _pages_titled(vault, "Queued save 28") and not faulted:
            faulted.append(True)
            return True
        return retained

    def interrupt_settlement(*_args, **_kwargs):
        raise SystemExit("worker stopped before recording the cleanup outcome")

    monkeypatch.setattr(vault_module, "_cleanup_batch_workspaces", report_cleanup_failure)
    claim = claim_head(vault)
    if recovery != "live":
        with monkeypatch.context() as crash:
            if recovery == "signed-receipt":
                def fail_local_terminal(*_args, **_kwargs):
                    raise sqlite3.OperationalError("worker lost the local terminal after signing")
                crash.setattr(writer.idempotency, "_persist_canonically_committed", fail_local_terminal)
                write_intake._apply(vault, claim)
                assert _wait_for_state(vault, ref, "queued")["last_wait_reason"] == (
                    "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
                )
                retry = _send(command, vault, arguments, principal=sender)
                assert retry["queued_write"]["ref"] == ref and retry["committed"] is None
                pending = write_intake.read(vault, ref=ref, principal=sender)
                assert "unconfirmed" in pending["user_summary"].lower()
                with write_intake._write(vault) as connection:
                    connection.execute("UPDATE intake SET next_attempt_at = 0 WHERE id = ?", (claim.id,))
            else:
                crash.setattr(write_intake, "_finish_failed", interrupt_settlement)
                with pytest.raises(SystemExit):
                    write_intake._apply(vault, claim)
        write_intake.stop(vault)
        write_intake.start(vault)
        recovered = claim_head(vault)
        assert recovered.generation == claim.generation and recovered.commit_reached
        if recovery == "signed-receipt":
            from evermatter.epistemic_graph import EpistemicGraphIndex

            def fail_if_rebuilding(_index):
                pytest.fail("intake settlement waited for a graph rebuild")

            monkeypatch.setattr(EpistemicGraphIndex, "rebuild_all", fail_if_rebuilding)
        write_intake._apply(vault, recovered)
    else:
        write_intake._apply(vault, claim)
    received = _wait_for_state(vault, ref, "failed")
    assert received["error"]["code"] == "BATCH_CLEANUP_INCOMPLETE"
    assert received["error"]["outcome"]["committed"] is True
    same = _send(command, vault, arguments, principal=sender)
    assert same["queued_write"]["ref"] == ref and same["committed"] is True
    assert same["user_summary"].startswith("Saved earlier")
    access.access_config_path(vault).write_text("excluded: ['Notes/**']\n", encoding="utf-8")
    opaque = write_intake.read(vault, ref=ref, principal=sender)
    assert opaque["user_summary"].startswith("Saved:")
    assert "arguments" not in opaque["queued_write"]
    assert opaque["queued_write"]["error"] == {
        "code": "BATCH_CLEANUP_INCOMPLETE", "outcome": {"committed": True},
    }
    assert len(_pages_titled(vault, "Queued save 28")) == 1
    assert faulted == [True]


def test_excluded_receipt_details_stay_opaque_while_the_governance_store_is_locked(vault):
    """An access exclusion decides what a receipt may show even while the governance store is busy."""
    from evermatter import access
    from evermatter.governance import store
    from evermatter.governance.principal import effective_principal, library_scope

    access.access_config_path(vault).write_text("excluded: ['Notes/**']\n", encoding="utf-8")
    with library_scope(), closing(store.open_connection(vault)) as held:
        held.execute("PRAGMA journal_mode=DELETE").fetchone()
        held.execute("BEGIN EXCLUSIVE")
        checkpoint = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=0.25))
        with request_budget.checking(checkpoint):
            assert not write_intake.stored_receipt_details_admitted(vault, effective_principal())


@pytest.mark.parametrize("terminal", ["private", "legacy", "expired", "blocked-before-dispatch", "unreadable-terminal"])
def test_a_replay_after_a_stop_that_followed_the_commit_writes_nothing_new(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, terminal,
) -> None:
    writer, holder = managers
    real_claim, real_finish = write_intake._claim_head, write_intake._finish_applied
    paused = threading.Event()
    paused.set()
    # Hold the drainer, so the test can stop a replay between its commit and its record.
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if paused.is_set() else real_claim(root))
    command = _command("remember")
    arguments = _remember_kwargs(vault, 3)
    with _Hold(holder, vault):
        ref = _send(command, vault, arguments)["queued_write"]["ref"]

    def stop_after_commit(*_args, **_kwargs):
        raise SystemExit("service stopped after the commit, before the intake row was marked")

    monkeypatch.setattr(write_intake, "_finish_applied", stop_after_commit)
    claim = real_claim(vault)
    with monkeypatch.context() as old_release:
        if terminal == "legacy":
            derive = writer_lease._namespaced_idempotency_key
            old_release.setattr(writer_lease, "_namespaced_idempotency_key", lambda kind, *parts:
                                derive("explicit" if kind == "intake" else kind, *parts))
        with pytest.raises(SystemExit):
            write_intake._apply(vault, claim)
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applying"
    assert len(_pages_titled(vault, "Queued save 3")) == 1

    with pytest.raises(OpError) as reserved:
        _send(command, vault, {
            **arguments, "idempotency_key": write_intake.replay_identity(claim.id, claim.generation),
            "idempotency_principal_scope": local_owner_principal(surface="mcp").audience_id,
        }, scope=None)
    assert reserved.value.code == "INVALID_IDEMPOTENCY_KEY"
    if terminal == "expired":
        now = time.time()
        monkeypatch.setattr(writer.idempotency, "clock", lambda: now + writer_lease._EXPLICIT_RETRY_TTL_SECONDS + 1)
    if terminal == "blocked-before-dispatch":
        def blocked(*_args, **_kwargs):
            raise OpError("DISPATCH_BLOCKED", "the call cannot run", details={"committed": False})

        monkeypatch.setattr(writer_lease, "invoke_command", blocked)
    if terminal == "unreadable-terminal":
        def unreadable(*_args, **_kwargs):
            raise sqlite3.OperationalError("writer receipt database unavailable")

        monkeypatch.setattr(writer.idempotency, "has_identity", unreadable)

    monkeypatch.setattr(write_intake, "_finish_applied", real_finish)
    paused.clear()
    unknown = terminal in {"expired", "blocked-before-dispatch", "unreadable-terminal"}
    result = _wait_for_state(vault, ref, "failed" if unknown else "applied")
    assert result["attempts"] == 2
    if unknown:
        assert result["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
        assert result["error"]["committed"] is None
        assert result["arguments"]["content"] == arguments["content"]
        with pytest.raises(OpError) as retained:
            write_intake.dismiss(vault, ref)
        assert retained.value.code == "QUEUED_WRITE_EFFECT_RETAINED"
    if terminal == "blocked-before-dispatch":
        # A previous release could store the later refusal beside the earlier commit marker.
        with write_intake._write(vault) as database:
            database.execute("UPDATE intake SET error_code='CLOUD_CELL_READ_ONLY' WHERE id=?", (claim.id,))
        with pytest.raises(OpError) as marked:
            write_intake.dismiss(vault, ref)
        assert marked.value.code == "QUEUED_WRITE_EFFECT_RETAINED"
    assert len(_pages_titled(vault, "Queued save 3")) == 1


def test_a_file_edit_waits_for_the_managed_identity_catalogue(vault, managers, drainer, monkeypatch):
    from evermatter import readiness, reserved_paths

    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    old, new = "1%, 5%, 25%, 100%", "1%, 10%, 50%, 100%"
    args = {
        "path": page,
        "why": "A source corrected the cohort steps.",
        "operation": {"kind": "replace_string", "old_string": old, "new_string": new},
    }
    edit = _command("edit_memory")
    reserved_paths.invalidate_identity_catalogue(vault)
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    warm = reserved_paths.schedule_identity_catalogue_warm
    monkeypatch.setattr(reserved_paths, "schedule_identity_catalogue_warm", lambda _vault: None)

    queued = _send(edit, vault, args)
    assert queued["state"] == "queued"
    assert queued["queued_write"]["status"] == "accepted"
    ref = queued["queued_write"]["ref"]
    assert old in (vault / page).read_text(encoding="utf-8")
    assert _send(edit, vault, args)["queued_write"]["ref"] == ref

    # The service's own warm: it retries while the drainer holds the gate.
    warm(vault)
    _wait_for_state(vault, ref, "applied")
    updated = (vault / page).read_text(encoding="utf-8")
    assert old not in updated and updated.count(new) == 1


@pytest.mark.parametrize("promotion", [False, True], ids=["managed", "promotion"])
def test_a_save_during_the_managed_identity_warm_is_queued_before_it_writes(
    vault, managers, drainer, monkeypatch, promotion,
):
    from evermatter import readiness, reserved_paths

    remember = _command("remember")
    arguments = _remember_kwargs(vault, 41)
    reserved_paths.invalidate_identity_catalogue(vault)
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    warm = reserved_paths.schedule_identity_catalogue_warm
    monkeypatch.setattr(reserved_paths, "schedule_identity_catalogue_warm", lambda *_args, **_kwargs: None)
    if promotion:
        monkeypatch.setitem(
            reserved_paths._PROMOTION_IDENTITY_PROOFS, reserved_paths._vault_identity_key(vault), object(),
        )

    # The reply's disclosure check needs the inventory, so a save admitted cold could not acknowledge its write.
    receipt = _send(remember, vault, arguments)
    assert (receipt["state"], receipt["committed"]) == ("queued", False)
    assert receipt["queued_write"]["status"] == "accepted"
    assert not _pages_titled(vault, "Queued save 41")

    # The service's own warm: it retries while the drainer holds the gate.
    warm(vault)
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 41")) == 1


def test_a_resent_save_during_the_managed_identity_warm_still_reports_its_commit(
    vault, managers, drainer, monkeypatch,
):
    """Defect: a client that resends a save it already committed, while the private path check
    warms, heard that the save's outcome was unknown, and could save it a second time."""
    from evermatter import readiness, reserved_paths

    remember = _command("remember")
    arguments = _remember_kwargs(vault, 42)
    assert _send(remember, vault, arguments)["user_summary"].startswith("Saved")
    reserved_paths.invalidate_identity_catalogue(vault)
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    warm = reserved_paths.schedule_identity_catalogue_warm
    monkeypatch.setattr(reserved_paths, "schedule_identity_catalogue_warm", lambda *_args, **_kwargs: None)

    token = request_budget.set_current(request_budget.RequestBudget(seconds=3))
    try:
        with pytest.raises(OpError) as warming:
            _send(remember, vault, arguments)
    finally:
        request_budget.reset_current(token)
    assert warming.value.code == "MUTATION_WARMING"
    assert warming.value.details["committed"] is True

    warm(vault)
    assert reserved_paths.await_identity_catalogue_warm(vault, _LAND_SECONDS)
    assert _send(remember, vault, arguments)["user_summary"].startswith("Saved")
    assert len(_pages_titled(vault, "Queued save 42")) == 1


def test_a_resent_save_that_committed_and_then_failed_is_not_queued_during_the_identity_warm(
    vault, managers, drainer, monkeypatch,
):
    """Defect: the resend heard `committed: false`, so intake queued it, and the queue runs a save again under
    its own key, which would save the committed page a second time."""
    from evermatter import readiness, reserved_paths

    writer, _holder = managers
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 43)
    assert _send(remember, vault, arguments)["user_summary"].startswith("Saved")
    with writer.idempotency._connect() as conn:
        # The first attempt committed and then failed after its commit.
        assert conn.execute("UPDATE mutations SET state = 'committed_failure' WHERE state = 'completed'").rowcount == 1
    reserved_paths.invalidate_identity_catalogue(vault)
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    warm = reserved_paths.schedule_identity_catalogue_warm
    monkeypatch.setattr(reserved_paths, "schedule_identity_catalogue_warm", lambda *_args, **_kwargs: None)

    token = request_budget.set_current(request_budget.RequestBudget(seconds=3))
    try:
        with pytest.raises(OpError) as warming:
            _send(remember, vault, arguments)
    finally:
        request_budget.reset_current(token)

    assert warming.value.code == "MUTATION_WARMING"
    assert warming.value.details["committed"] is True
    assert write_intake.read(vault)["items"] == []
    warm(vault)
    assert reserved_paths.await_identity_catalogue_warm(vault, _LAND_SECONDS)
    assert len(_pages_titled(vault, "Queued save 43")) == 1


def test_a_queued_edit_whose_page_changed_fails_visibly_with_its_arguments(
    vault: Path, managers, drainer
) -> None:
    _writer, holder = managers
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    kwargs = {
        "path": page,
        "why": "A source corrected the cohort steps.",
        "operation": {"kind": "replace_string", "old_string": "1%, 5%, 25%, 100%", "new_string": "1%, 10%, 50%, 100%"},
    }
    with _Hold(holder, vault):
        ref = _send(_command("edit_memory"), vault, kwargs)["queued_write"]["ref"]
        # Another writer changes the page while the edit is queued: its anchor text is gone.
        target = vault / page
        target.write_text(target.read_text(encoding="utf-8").replace("1%, 5%, 25%, 100%", "2%, 20%, 100%"),
                          encoding="utf-8")
    failed = _wait_for_state(vault, ref, "failed")
    assert failed["error"]["code"]
    assert failed["arguments"]["operation"] == kwargs["operation"]
    assert "2%, 20%, 100%" in (vault / page).read_text(encoding="utf-8")
    assert [item["ref"] for item in write_intake.read(vault)["items"]] == [ref]
    with pytest.raises(OpError):
        write_intake.dismiss(vault, "0" * 32)
    write_intake.dismiss(vault, ref)
    assert write_intake.read(vault)["items"] == []


def test_an_incomplete_first_rollback_preserves_the_execution_claim(vault, managers, drainer, monkeypatch):
    from evermatter.vault import BatchTargetSummary, BatchWriteError

    _, holder = managers
    remember = _command("remember")
    args = _remember_kwargs(vault, 24)
    target = "Knowledge Base/Notes/partial-commit.md"

    def interrupted_batch(root, **_kwargs):
        writer_lease.validate_active_write_fence()
        (root / target).write_text("part of the batch remained", encoding="utf-8")
        raise BatchWriteError("BATCH_ROLLBACK_INCOMPLETE", BatchTargetSummary(1, (target,), 0), False)

    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(remember, vault, args), monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(write_intake, "command_named",
                                         lambda _name: replace(remember, leaf=interrupted_batch)),
    )
    ref = receipt["queued_write"]["ref"]
    failed = _wait_for_state(vault, ref, "failed")
    assert failed["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
    assert failed["error"]["committed"] is None
    assert (vault / target).read_text(encoding="utf-8") == "part of the batch remained"
    with pytest.raises(OpError) as retained:
        write_intake.dismiss(vault, ref)
    assert retained.value.code == "QUEUED_WRITE_EFFECT_RETAINED"
    # A new note states no target to overwrite, so its identical call runs once and closes the row (OpenSpec
    # settle-unknown-save-outcomes, task 1.1).
    resent = _send(remember, vault, args)
    assert "queued_write" not in resent, resent
    _wait_for_state(vault, ref, "kept")
    assert len(_pages_titled(vault, "Queued save 24")) == 1


def _unsettled_refs(reply: dict) -> list[str]:
    return [save["ref"] for save in reply.get("unsettled_writes", {}).get("saves", [])]


def test_an_unsettled_save_that_names_its_note_is_named_by_that_note(vault: Path, managers, drainer) -> None:
    """Defect: the block named an edit that carried no title only by its tool, so the person could not tell which
    note it was about."""
    _writer, holder = managers
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    with _Hold(holder, vault):
        ref = _send(_command("edit_memory"), vault, {
            "path": page, "why": "A source corrected the cohort steps.",
            "operation": {"kind": "replace_string", "old_string": "1%, 5%, 25%, 100%",
                          "new_string": "1%, 10%, 50%, 100%"},
        })["queued_write"]["ref"]
        time.sleep(0.4)  # longer than the intake wait
        waiting = _send(_command("remember"), vault, _remember_kwargs(vault, 43), scope="principal:session-c")
    (save,) = [save for save in waiting["unsettled_writes"]["saves"] if save["ref"] == ref]
    name = "percentage-based-feature-flag-rollout.md"
    assert save["title"] == name and "command" not in save
    assert name in waiting["user_summary"]
    _wait_for_state(vault, ref, "applied")
    _wait_for_state(vault, waiting["queued_write"]["ref"], "applied")


def test_unsettled_saves_stay_on_every_reply_until_they_settle(vault: Path, managers, drainer, monkeypatch) -> None:
    # A notice named once was lost with a reply that never arrived. Every later reply of the login
    # must name a save that is still queued or failed, until it is applied or the owner dismisses it.
    _writer, holder = managers
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    kwargs = {
        "path": page,
        "why": "A source corrected the cohort steps.",
        "operation": {"kind": "replace_string", "old_string": "1%, 5%, 25%, 100%", "new_string": "1%, 10%, 50%, 100%"},
    }
    remember = _command("remember")
    assert "unsettled_writes" not in _send(remember, vault, _remember_kwargs(vault, 40))
    with _Hold(holder, vault):
        ref = _send(_command("edit_memory"), vault, kwargs)["queued_write"]["ref"]
        time.sleep(0.4)  # longer than the intake wait
        waiting = _send(remember, vault, _remember_kwargs(vault, 43), scope="principal:session-c")
        assert waiting["state"] == "queued"
        assert ref in _unsettled_refs(waiting)
        assert waiting["unsettled_writes"]["saves"][0]["state"] in ("queued", "applying")
        target = vault / page
        target.write_text(target.read_text(encoding="utf-8").replace("1%, 5%, 25%, 100%", "2%, 20%, 100%"),
                          encoding="utf-8")
    _wait_for_state(vault, ref, "failed")
    _wait_for_state(vault, waiting["queued_write"]["ref"], "applied")

    lost = _send(remember, vault, _remember_kwargs(vault, 41), scope="principal:session-b")
    assert lost["user_summary"].startswith("Saved")
    assert _unsettled_refs(lost) == [ref]
    # The caller never receives `lost`; the next reply still names the same save.
    later = _send(remember, vault, _remember_kwargs(vault, 42), scope="principal:session-b")
    assert _unsettled_refs(later) == [ref]
    assert later["unsettled_writes"]["failed"] == 1
    # The refusal is known, so the reply does not call the save "not confirmed".
    assert "1 earlier save failed and is not saved: percentage-based-feature-flag-rollout.md." in later["user_summary"]
    assert "not confirmed" not in later["user_summary"]
    assert later["unsettled_writes"]["summary"].count(write_intake_settle.DISMISSAL_GATHER) == 1
    assert "evermatter" not in later["user_summary"]
    assert later["unsettled_writes"]["diagnostics"]["dismiss_command"] == "evermatter intake dismiss <ref>"
    recalled = _send(_command("activate_context"), vault, {"turn": "What changed in the rollout plan?"}, scope=None)
    assert _unsettled_refs(recalled) == [ref]

    write_intake.stop(vault)
    recovered = threading.Event()
    continue_recovery = threading.Event()
    reclaim = write_intake._reclaim_source_inputs

    def finish_first_recovery(vault_root, **kwargs):
        reclaim(vault_root, **kwargs)
        recovered.set()
        continue_recovery.wait(_LAND_SECONDS)

    # Read after startup and between recovery passes. A busy read reports unknown by contract.
    monkeypatch.setattr(write_intake, "_reclaim_source_inputs", finish_first_recovery)
    try:
        write_intake.start(vault)
        assert recovered.wait(_LAND_SECONDS)
        restarted = _send(remember, vault, _remember_kwargs(vault, 44), scope="principal:session-b")
        assert _unsettled_refs(restarted) == [ref]
    finally:
        continue_recovery.set()

    write_intake.dismiss(vault, ref)
    dismissed = _send(remember, vault, _remember_kwargs(vault, 45), scope="principal:session-b")
    assert "unsettled_writes" not in dismissed
    assert "not confirmed" not in dismissed["user_summary"]


def _remote_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[RequestPrincipal, str]:
    """A signed owner login, the caller that acceptance before dispatch covers, and its retry scope."""
    from fastmcp.server import dependencies
    from test_session_oauth import _proxy

    from evermatter import command_surface, server_auth

    issuer = "https://memory.example"
    monkeypatch.setenv("EVERMATTER_BASE_URL", issuer)
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "42")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "github:42")
    authority = auth_sessions.SessionAuthority.local(
        directory=tmp_path / "receipt-issuer", signing_root="disposable-issuer-key",
        issuer=issuer, audience=f"{issuer}/mcp", allowed_github_user_id=42,
    )
    monkeypatch.setattr(server_auth, "build_session_authority", lambda **_kwargs: authority)
    proxy = _proxy(authority=authority)

    async def token():
        access, _, _ = await authority.issue_offline(
            client_id="reader", scopes=("offline_access", "exomem:read", "exomem:write"),
            identity=auth_sessions.SessionIdentity(42, "fixture-owner"),
        )
        return await proxy.load_access_token(access)

    loaded = asyncio.run(token())
    monkeypatch.setattr(dependencies, "get_access_token", lambda: loaded)
    caller = principal_module.resolve_mcp_principal()
    retry = command_surface.mcp_retry_scope()
    assert caller.remote_owner and retry is not None
    return caller, retry


def test_a_resend_during_an_inline_source_capture_answers_as_before_when_no_attachment_receipt_waits(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: with no attachment receipt to settle, recovery held the resend a minute, then named a receipt that did not exist."""
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    fetched = _fetch_figures(monkeypatch, tmp_path)
    stage, staging, release = client_artifacts.stage_artifact, threading.Event(), threading.Event()

    def held_stage(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        staging.set()
        assert release.wait(_HOLD_SECONDS)
        return stage(*args, **kwargs)

    monkeypatch.setattr(client_artifacts, "stage_artifact", held_stage)
    capture, schema = _command("capture_source"), schema_module.load_source_schema(vault)
    first: dict = {}

    def send_first() -> None:
        with write_intake.receipt_delivery(managed_receipts=True, source_mode="recover"):
            first["reply"] = _send(capture, vault, _FIGURES_CAPTURE, principal=caller, scope=retry, injected=(schema,))

    sender = threading.Thread(target=send_first)
    sender.start()
    try:
        assert staging.wait(_HOLD_SECONDS)
        started = time.monotonic()
        with write_intake.receipt_delivery(managed_receipts=True, source_mode="recover"), \
                pytest.raises(OpError) as resent:
            _send(capture, vault, _FIGURES_CAPTURE, principal=caller, scope=retry, injected=(schema,))
        waited = time.monotonic() - started
    finally:
        release.set()
        sender.join(_HOLD_SECONDS)
    assert resent.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    assert waited < 10
    assert "queued_write" not in first["reply"] and fetched == ["file-a"]


def test_an_acknowledgement_pending_source_receipt_keeps_no_signed_link_and_settles_once(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a Source resent while its identical claim ran kept the caller's signed download links in its receipt."""
    writer, holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    fetched = _fetch_figures(monkeypatch, tmp_path)
    stage, staging, release = client_artifacts.stage_artifact, threading.Event(), threading.Event()
    monkeypatch.setattr(writer.idempotency, "wait_seconds", 0.3)
    capture, schema = _command("capture_source"), schema_module.load_source_schema(vault)
    real_drainer_for = write_intake.drainer_for
    first: list = []

    def other_process_send() -> None:
        first.append(_send(capture, vault, _FIGURES_CAPTURE, principal=caller, scope=retry, injected=(schema,)))

    # The first claim runs as another process would: its own lease manager, outside this process's intake.
    other_process = threading.Thread(target=other_process_send)

    def held_stage(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        if threading.current_thread() is other_process:
            staging.set()
            assert release.wait(_HOLD_SECONDS)
        return stage(*args, **kwargs)

    monkeypatch.setattr(client_artifacts, "stage_artifact", held_stage)
    monkeypatch.setattr(writer_lease, "get_manager",
                        lambda: holder if threading.current_thread() is other_process else writer)
    monkeypatch.setattr(write_intake, "drainer_for",
                        lambda root: None if threading.current_thread() is other_process else real_drainer_for(root))
    other_process.start()
    try:
        assert staging.wait(_HOLD_SECONDS)
        with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
            receipt = _send(capture, vault, _FIGURES_CAPTURE, principal=caller, scope=retry, injected=(schema,))
        assert receipt["state"] == "queued" and receipt["committed"] is None, receipt
        # Inspect the open receipt before the first claim lands and the drainer clears its arguments.
        ref = receipt["queued_write"]["ref"].removeprefix(write_intake.REF_PREFIX)
        # The drainer may hold the intake store right now; this read waits for it on the holder's
        # full budget, since the dispatcher's 50 ms budget would refuse it with MUTATION_BUSY.
        inspector = threading.current_thread()
        with monkeypatch.context() as inspecting:
            inspecting.setattr(writer_lease, "get_manager", lambda: holder if threading.current_thread() in (
                other_process, inspector) else writer)
            with write_intake._store(vault, mode="read") as database:
                stored = database.execute("SELECT arguments FROM intake WHERE id = ?", (ref,)).fetchone()["arguments"]
        assert isinstance(stored, str)
        assert "download_url" not in stored and "files.example" not in stored, stored
    finally:
        release.set()
        other_process.join(_HOLD_SECONDS)
    # The receipt settles through the first claim, which fetched the file once; it never fetches a link itself.
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert fetched == ["file-a"]


def test_a_source_whose_class_the_vault_declares_later_is_accepted_and_applied(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: acceptance refused a Source whose sensitivity class an earlier queued save was about to declare."""
    from evermatter.governance.principal import library_scope

    # This proves declaration ordering. The interrupted-receipt case checks the deadline separately.
    monkeypatch.setattr(write_intake, "_ATTACHMENT_RECEIPT_SQL_SECONDS", 1.0)
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    fetched = _fetch_figures(monkeypatch, tmp_path)
    allow_apply = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: real_claim(root) if allow_apply.is_set() else 0.05)
    capture = {**_FIGURES_CAPTURE, "sensitivity": ["contract-terms"]}
    with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
        receipt = _send(_command("capture_source"), vault, capture, principal=caller, scope=retry,
                        injected=(schema_module.load_source_schema(vault),))
    assert receipt["queued_write"]["status"] == "accepted", receipt
    assert fetched == ["file-a"]
    with library_scope():
        commands.op_schema_memory(
            vault, subject="sensitivity-classes", operation="save", expected_hash="none", why="contract scans",
            proposal={"upsert": {"contract-terms": {"label": "Contract terms",
                                                    "description": "the terms of a signed agreement"}}},
        )
    allow_apply.set()
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert [path.read_bytes() for path in vault.rglob("*.bin")] == [b"quarterly figures"]
    assert len([page for page in vault.rglob("*.md") if "contract-terms" in page.read_text(encoding="utf-8")]) == 1


def test_a_source_with_no_kind_is_accepted_and_its_replay_saves_it_with_an_open_kind(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The replay gives what the direct save gives: the page is there, and its kind is still open."""
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    _fetch_figures(monkeypatch, tmp_path)
    kindless = {key: value for key, value in _FIGURES_CAPTURE.items() if key not in ("source_kind", "source_type")}
    with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
        receipt = _send(_command("capture_source"), vault, kindless, principal=caller, scope=retry,
                        injected=(schema_module.load_source_schema(vault),))
    assert receipt["queued_write"]["status"] == "accepted", receipt
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    (page,) = [path for path in (vault / "Knowledge Base" / "Sources" / "Unclassified").rglob("*.md")
               if path.name != "index.md"]
    assert "source_type: unclassified" in page.read_text(encoding="utf-8")


def test_a_source_with_two_kinds_is_refused_before_it_is_accepted(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: an accepted receipt promised a Source that every replay then refused."""
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    _fetch_figures(monkeypatch, tmp_path)
    with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"), \
            pytest.raises(ValueError, match="source_kind"):
        _send(_command("capture_source"), vault, {**_FIGURES_CAPTURE, "source_kind": "article"},
              principal=caller, scope=retry, injected=(schema_module.load_source_schema(vault),))
    # The refused input may be kept for a corrected retry, but no receipt promises the save.
    assert all(item["status"] == "failed" for item in write_intake.read(vault)["items"])


def test_an_interrupted_source_receipt_write_can_retry_the_same_save(vault, tmp_path, drainer, monkeypatch):
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    _fetch_figures(monkeypatch, tmp_path)
    capture = _command("capture_source")
    schema = schema_module.load_source_schema(vault)
    insert = write_intake.Admission._insert_row

    def interrupt_insert(self, conn, *args, **kwargs):
        conn.set_progress_handler(lambda: 1, 1)
        return insert(self, conn, *args, **kwargs)

    with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
        with monkeypatch.context() as fault:
            fault.setattr(write_intake.Admission, "_insert_row", interrupt_insert)
            with pytest.raises(OpError) as refused:
                _send(capture, vault, _FIGURES_CAPTURE, principal=caller, scope=retry, injected=(schema,))
        assert refused.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        assert refused.value.details == {"status": "retryable", "committed": None}
        receipt = _send(capture, vault, _FIGURES_CAPTURE, principal=caller, scope=retry, injected=(schema,))
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert [path.read_bytes() for path in vault.rglob("*.bin")] == [b"quarterly figures"]


def test_a_source_can_be_accepted_when_another_sign_ins_refusal_arrives_during_the_fetch(
    vault, tmp_path, drainer, monkeypatch,
):
    """A refused identical save can become visible after the next caller has fetched the attachment."""
    # The product's 0.15 s receipt limit is not under test here; a loaded CI runner overran it.
    monkeypatch.setattr(write_intake, "_ATTACHMENT_RECEIPT_SQL_SECONDS", 5.0)
    earlier, _ = _remote_owner(tmp_path, monkeypatch)
    earlier_record = write_intake.principal_record(earlier)
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    fetched = _fetch_figures(monkeypatch, tmp_path)
    publish = write_intake.Admission._publish_source
    inserted = False

    def publish_beside_refusal(admission, *args, **kwargs):
        nonlocal inserted
        if not inserted:
            inserted = True
            now = time.time()
            with write_intake._write(vault) as db:
                assert write_intake_access.ensure_index(db)
                db.execute(
                    "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
                    "next_attempt_at, finished_at, error_code) VALUES (?, ?, ?, ?, ?, 'failed', ?, ?, ?, ?, ?)",
                    ("d" * 32, admission.origin, admission.origin_ttl, admission.command.name,
                     json.dumps(earlier_record), now, now, now, now, "INTAKE_LOGIN_REVOKED"),
                )
        return publish(admission, *args, **kwargs)

    monkeypatch.setattr(write_intake.Admission, "_publish_source", publish_beside_refusal)
    with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
        receipt = _send(_command("capture_source"), vault, _FIGURES_CAPTURE, principal=caller, scope=retry,
                        injected=(schema_module.load_source_schema(vault),))

    assert receipt["queued_write"]["status"] == "accepted", receipt
    assert fetched == ["file-a"]
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert [path.read_bytes() for path in vault.rglob("*.bin")] == [b"quarterly figures"]


@pytest.mark.parametrize("signed", [False, True], ids=["local-command", "owner-login"])
def test_failed_saves_list_newest_first_and_open_saves_keep_their_positions(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signed: bool,
) -> None:
    """Defect: the list showed the oldest failures first, so a new failure hid behind fifty old ones."""
    caller, _retry = _remote_owner(tmp_path, monkeypatch)
    # The local command reads the whole store; a login reads through its scope rows.
    principal = caller if signed else None
    record = json.dumps(write_intake.principal_record(caller))
    with write_intake._write(vault, create=True) as database:
        assert write_intake_access.ensure_index(database)
        for name, state in (("f1", "failed"), ("q1", "queued"), ("f2", "failed"), ("q2", "queued"),
                            ("f3", "failed"), ("q3", "queued"), ("f4", "failed")):
            database.execute(
                "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at, "
                "finished_at) VALUES (?, 'remember', ?, ?, 1, 1, 1, ?)",
                (name, record, state, None if state == "queued" else 2),
            )
    pages, continuation = [], None
    while True:
        page = write_intake.read(vault, limit=2, principal=principal, continuation=continuation)
        pages.append(page)
        assert page["counts"]["queued"] == 3 and page["counts"]["failed"] == 4
        continuation = page.get("continuation")
        assert page["truncated"] is (continuation is not None)
        if continuation is None:
            break
    listed = [(item["ref"].removeprefix(write_intake.REF_PREFIX), item.get("position"))
              for page in pages for item in page["items"]]
    assert listed == [("q1", 1), ("q2", 2), ("q3", 3), ("f4", None), ("f3", None), ("f2", None), ("f1", None)]
    # A continuation past SQLite's integer range raised an internal error instead of the review refusal.
    for invalid in ("x1", "o" + "9" * 25, "f" + "1" * 5000):
        with pytest.raises(OpError) as refused:
            write_intake.read(vault, principal=principal, continuation=invalid)
        assert refused.value.code == "INVALID_REVIEW"


def test_an_acknowledgement_pending_save_gets_a_receipt_that_settles_through_the_first_claim(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a covered save that met an identical claim still executing got a refusal with nothing to check."""
    from evermatter import vocabulary_gate

    writer, holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setattr(writer.idempotency, "wait_seconds", 0.3)
    observe = _command("observe_memory")
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    save = {"path": page, "operation": "add", "category": "operating_constraint",
            "content": "A pending claim settles once"}
    entered, release = threading.Event(), threading.Event()
    first: list = []
    real_context = vocabulary_gate.operation_context
    real_drainer_for = write_intake.drainer_for

    def other_process_send() -> None:
        first.append(_send(observe, vault, save, principal=caller, scope=retry))

    # The first claim runs as another process would: its own lease manager, outside this process's intake.
    other_process = threading.Thread(target=other_process_send)

    @contextmanager
    def held_leaf(*args, **kwargs):
        if threading.current_thread() is other_process:
            entered.set()
            assert release.wait(10)
        with real_context(*args, **kwargs) as context:
            yield context

    monkeypatch.setattr(vocabulary_gate, "operation_context", held_leaf)
    monkeypatch.setattr(writer_lease, "get_manager",
                        lambda: holder if threading.current_thread() is other_process else writer)
    monkeypatch.setattr(write_intake, "drainer_for",
                        lambda root: None if threading.current_thread() is other_process else real_drainer_for(root))
    other_process.start()
    try:
        assert entered.wait(10)
        with write_intake.receipt_delivery(managed_receipts=True):
            receipt = _send(observe, vault, save, principal=caller, scope=retry)
        assert receipt["state"] == "queued" and receipt["committed"] is None, receipt
        assert "unconfirmed" in receipt["user_summary"]
    finally:
        release.set()
        other_process.join(10)
    assert first and first[0].get("success") is not False and "error" not in first[0]
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert (vault / page).read_text(encoding="utf-8").count("A pending claim settles once") == 1


def test_a_save_sent_after_a_queued_one_runs_after_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    remember = _command("remember")
    paused = threading.Event()
    real_claim = write_intake._claim_head

    def claim_when_unpaused(root):
        if not paused.is_set():
            return 0.05
        return real_claim(root)

    monkeypatch.setattr(write_intake, "_claim_head", claim_when_unpaused)
    with _Hold(holder, vault):
        first = _send(remember, vault, _remember_kwargs(vault, 4))
    # The boundary is free now, but the first save is still queued: the second must not overtake it.
    second = _send(remember, vault, _remember_kwargs(vault, 5), scope="principal:session-b")
    assert second["state"] == "queued"
    assert second["queued_write"]["position"] == 2
    paused.set()
    one = _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    two = _wait_for_state(vault, second["queued_write"]["ref"], "applied")
    assert one["finished_at"] <= two["finished_at"]


def test_a_save_held_at_the_head_past_the_head_wait_fails_with_its_input_kept_and_the_next_save_applies(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a dependency that stayed down held the head save, and every save behind it, without end."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    real_invoke = write_intake.invoke_in_background

    def collection_store_down_for_observations(principal, descriptor, command, *args, **kwargs):
        if command.name == "observe_memory":
            raise OpError("COLLECTION_STORE_BUSY", "the collection store is busy", "Retry shortly.",
                          details={"committed": False, "status": "retryable"})
        return real_invoke(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", collection_store_down_for_observations)
    observation = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A busy vault must not lose a save",
    }
    with _Hold(holder, vault):
        head = _send(_command("observe_memory"), vault, observation)
        behind = _send(_command("remember"), vault, _remember_kwargs(vault, 41), scope="principal:session-b")
    assert (head["state"], behind["state"]) == ("queued", "queued")
    failed = _wait_for_state(vault, head["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "COLLECTION_STORE_BUSY"
    assert failed["error"]["committed"] is False
    assert failed["arguments"]["content"] == observation["content"]
    _wait_for_state(vault, behind["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 41")) == 1


def test_a_queued_save_whose_prepared_basis_moved_is_retried_and_applies(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: another write that committed while a queued Records save prepared ended that save as failed, though the
    refusal proved nothing was saved and the same call would run against the new state."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    real_invoke = write_intake.invoke_in_background
    moved = []

    def basis_moved_once(principal, descriptor, command, *args, **kwargs):
        if command.name == "record_memory" and not moved:
            moved.append(True)
            raise OpError("COLLECTION_STORE_BASIS_MOVED", "record candidate basis changed", "Send the same call again.",
                          details={"committed": False, "status": "retryable"})
        return real_invoke(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", basis_moved_once)
    with _Hold(holder, vault):
        receipt = _send(_command("record_memory"), vault, _status_call(collection, "append", "draft"))
    assert receipt["state"] == "queued", receipt
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert moved == [True]


def _observation_that_gives_up_at_the_head(vault, holder, monkeypatch, refusal: str, committed: bool | None,
                                           principal: RequestPrincipal | None = None, sent_before: str | None = None):
    """Queue an observation whose every attempt meets `refusal` until it gives up; return what the resend needs.

    `sent_before` is the claim of an earlier send of it (`_sent_before`), if there was one.
    """
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    real_invoke = write_intake.invoke_in_background
    available, attempts = threading.Event(), []

    def refused_until_available(principal, descriptor, command, *args, **kwargs):
        if command.name == "observe_memory":
            attempts.append(kwargs["idempotency_key"])
            if not available.is_set():
                raise OpError(refusal, "the dependency is busy", "Retry shortly.",
                              details={"committed": committed, "status": "retryable"})
        return real_invoke(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", refused_until_available)
    observation = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A resent save lands exactly once",
    }
    if sent_before is not None:
        _sent_before(vault, holder, monkeypatch, observation, sent_before, principal=principal)
    resume = _paused_drainer(monkeypatch) if sent_before == "unread" else None
    with _Hold(holder, vault):
        if resume is not None:  # without a save ahead, the call's own way answers from the landed claim
            assert _send(_command("remember"), vault, _remember_kwargs(vault, 75))["state"] == "queued"
        with nullcontext() if resume is None else _unread_claims(monkeypatch):
            answer = _send(_command("observe_memory"), vault, observation, principal=principal)
    assert answer["state"] == "queued" and answer["committed"] is (None if sent_before else False), answer
    ref = answer["queued_write"]["ref"]
    if resume is not None:
        resume.set()
    failed = _failed_and_drained(vault, ref)
    available.set()
    return observation, ref, failed, attempts


def test_a_resend_of_a_save_that_gave_up_with_no_effect_queues_it_again_under_the_same_reference(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the give-up told the caller to send the save again, but the resend only returned the failure."""
    _writer, holder = managers
    observation, ref, failed, attempts = _observation_that_gives_up_at_the_head(
        vault, holder, monkeypatch, "COLLECTION_STORE_BUSY", False)
    assert failed["error"]["committed"] is False
    resent = _send(_command("observe_memory"), vault, observation)
    assert (resent["state"], resent["queued_write"]["ref"]) == ("queued", ref)
    _wait_for_state(vault, ref, "applied")
    page = vault / observation["path"]
    assert page.read_text(encoding="utf-8").count(observation["content"]) == 1
    # The fresh attempt runs under a new replay identity, never the one whose refusals ended the save.
    assert attempts[-1] not in attempts[:-1]


@pytest.mark.parametrize("claim", ["unread", "unknown"])
def test_a_give_up_denies_no_save_that_its_claim_may_hold(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, claim: str
) -> None:
    """Defect: the queue gave up a call before its turn could ask the claim, and said that it was not saved, although an
    earlier send of it had landed. The next send of it said the same, also when it met a full queue."""
    _, holder = managers
    observation, ref, failed, _ = _observation_that_gives_up_at_the_head(
        vault, holder, monkeypatch, "COLLECTION_STORE_BUSY", False, sent_before=claim)
    assert failed["error"]["committed"] is None and "not known whether" in failed["error"]["message"], failed
    # The claim of the earlier send can end before the queue gives up, so the target is asked first.
    assert failed["error"]["remediation"].startswith("Read the target"), failed
    observe, page = _command("observe_memory"), vault / observation["path"]

    def full(*_args):
        raise write_intake._intake_capacity_refusal(ready=True)

    if claim == "unknown":
        with monkeypatch.context() as no_room:
            no_room.setattr(write_intake.Admission, "_enforce_capacity", full)
            refused = _answered(lambda: _send(observe, vault, observation))
        assert refused == {"code": "WRITE_INTAKE_BUSY", "committed": None}
        assert _read_past_busy(vault, ref)["queued_write"]["state"] == "failed" and _kept_rows(vault) == []
    resent = _send(observe, vault, observation)
    if claim == "unread":  # the claim can be read now, and it holds the save
        assert resent["committed"] is True and "already landed" in resent["user_summary"], resent
    else:
        assert (resent["state"], resent["queued_write"]["ref"], resent["committed"]) == ("queued", ref, None), resent
        _wait_for_state(vault, ref, "applied")
    assert page.read_text(encoding="utf-8").count(observation["content"]) == 1


def test_a_resend_long_after_a_no_effect_give_up_still_queues_it_again_under_the_same_reference(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: past the implicit retry window the resend landed as a new save and the failed receipt stayed forever."""
    _writer, holder = managers
    observation, ref, _failed, _attempts = _observation_that_gives_up_at_the_head(
        vault, holder, monkeypatch, "COLLECTION_STORE_BUSY", False)
    wall = time.time
    monkeypatch.setattr(time, "time", lambda: wall() + 700)
    resent = _send(_command("observe_memory"), vault, observation)
    assert (resent["state"], resent["queued_write"]["ref"]) == ("queued", ref)
    _wait_for_state(vault, ref, "applied")
    page = vault / observation["path"]
    assert page.read_text(encoding="utf-8").count(observation["content"]) == 1


def test_the_same_call_after_a_queued_save_ended_unknown_commits_once_and_closes_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: every identical call got the failed receipt back, so a save whose outcome nobody knew could never run
    again and was lost for good (OpenSpec settle-unknown-save-outcomes, task 1.1)."""
    _writer, holder = managers
    observation, ref, failed, attempts = _observation_that_gives_up_at_the_head(
        vault, holder, monkeypatch, "MUTATION_ACKNOWLEDGEMENT_PENDING", None)
    assert failed["error"]["committed"] is None
    page = vault / observation["path"]
    assert observation["content"] not in page.read_text(encoding="utf-8")
    wall = time.time
    monkeypatch.setattr(time, "time", lambda: wall() + 10)

    resent = _send(_command("observe_memory"), vault, observation)

    assert "queued_write" not in resent and "code" not in resent, resent
    _wait_for_state(vault, ref, "kept")
    assert page.read_text(encoding="utf-8").count(observation["content"]) == 1
    assert ref not in _unsettled_refs(_send(_command("remember"), vault, _remember_kwargs(vault, 61)))


def test_an_identical_save_from_a_new_sign_in_after_an_unknown_outcome_runs_and_closes_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a new sign-in that sent the same save again was told it was already sent, so a save whose outcome
    nobody knew could not run from any sign-in (OpenSpec settle-unknown-save-outcomes, task 3.1)."""
    _writer, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    new_sign_in = replace(sender, origin_session=OriginSessionBinding("login-c", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    real_invoke = write_intake.invoke_in_background
    attempts = []

    def unacknowledged_once(principal, descriptor, command, *args, **kwargs):
        if command.name == "observe_memory" and not attempts:
            attempts.append(kwargs["idempotency_key"])
            raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "the store did not confirm the save", "Retry shortly.",
                          details={"committed": None, "status": "retryable"})
        return real_invoke(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", unacknowledged_once)
    observation = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A save sent twice lands once",
    }
    with _Hold(holder, vault):
        ref = _send(_command("observe_memory"), vault, observation, principal=sender)["queued_write"]["ref"]
    assert _failed_and_drained(vault, ref)["error"]["committed"] is None
    page = vault / observation["path"]
    assert observation["content"] not in page.read_text(encoding="utf-8")

    answer = _send(_command("observe_memory"), vault, observation, principal=new_sign_in)

    assert ref not in json.dumps(answer), answer
    assert page.read_text(encoding="utf-8").count(observation["content"]) == 1
    # The earlier save leaves the notice: the call it sent has landed.
    assert ref not in _unsettled_refs(_send(_command("remember"), vault, _remember_kwargs(vault, 62), principal=sender))


def _sign_ins_of_one_client(monkeypatch: pytest.MonkeyPatch, *, ended: set[str] | None = None):
    """Two sign-ins of one client registration that share a token subject; a login in `ended` reads as ended."""
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    later = replace(sender, origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    gone = ended if ended is not None else set()
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda who, **_kwargs: (
        auth_sessions.OriginLogin.NOT_VALID if who.origin_session.session_id in gone
        else auth_sessions.OriginLogin.VALID))
    return sender, later


def _runs_nothing(answer: dict, ref: str) -> None:
    """An answer that runs nothing names no earlier reference and invites no retry."""
    text = json.dumps(answer)
    assert ref not in text and "retry_after_ms" not in text and answer.get("status") != "retryable", answer


def test_another_sign_ins_identical_call_while_the_earlier_save_is_queued_runs_nothing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The earlier save is still queued under a valid login: the later sign-in's call is held (task 3.1)."""
    _writer, holder = managers
    sender, later = _sign_ins_of_one_client(monkeypatch)
    remember, arguments = _command("remember"), _remember_kwargs(vault, 981)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        ref = _send(remember, vault, arguments, principal=sender)["queued_write"]["ref"]
        assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "queued"
        with pytest.raises(OpError) as held:
            _send(remember, vault, arguments, principal=later)
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    answer = held.value.as_public_dict()
    assert answer["code"] == "SAVE_ALREADY_SENT" and "is queued" in answer["message"]
    _runs_nothing(answer, ref)
    _wait_for_state(vault, ref, "applied")
    assert len(_pages_titled(vault, "Queued save 981")) == 1


def test_another_sign_ins_identical_call_while_the_earlier_save_is_applying_runs_nothing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a save being applied was answered as if it were missing, so the later sign-in's call could write it a
    second time (task 3.1)."""
    _writer, holder = managers
    sender, later = _sign_ins_of_one_client(monkeypatch)
    remember, arguments = _command("remember"), _remember_kwargs(vault, 982)
    real_invoke, entered, go_on = write_intake.invoke_in_background, threading.Event(), threading.Event()

    def held_in_its_replay(principal, descriptor, command, *args, **kwargs):
        if command.name == "remember" and not entered.is_set():
            entered.set()
            assert go_on.wait(_HOLD_SECONDS)
        return real_invoke(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", held_in_its_replay)
    with _Hold(holder, vault):
        ref = _send(remember, vault, arguments, principal=sender)["queued_write"]["ref"]
    assert entered.wait(_HOLD_SECONDS)
    try:
        assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applying"
        with pytest.raises(OpError) as held:
            _send(remember, vault, arguments, principal=later)
    finally:
        go_on.set()
    answer = held.value.as_public_dict()
    assert answer["code"] == "SAVE_ALREADY_SENT" and "being applied" in answer["message"]
    _runs_nothing(answer, ref)
    _wait_for_state(vault, ref, "applied")
    assert len(_pages_titled(vault, "Queued save 982")) == 1


def test_another_sign_ins_identical_call_after_the_earlier_save_landed_is_told_saved_with_its_outcome(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a later sign-in was told the landed save was already sent, with no outcome to work from (task 3.1)."""
    _writer, holder = managers
    sender, later = _sign_ins_of_one_client(monkeypatch)
    remember, arguments = _command("remember"), _remember_kwargs(vault, 983)
    with _Hold(holder, vault):
        ref = _send(remember, vault, arguments, principal=sender)["queued_write"]["ref"]
    landed = _wait_for_state(vault, ref, "applied")

    answer = _send(remember, vault, arguments, principal=later)

    assert answer["user_summary"] == "Saved: an identical save already landed."
    assert (answer["state"], answer["committed"]) == ("applied", True)
    assert answer["path"] == landed["outcome"]["path"]
    _runs_nothing(answer, ref)
    assert len(_pages_titled(vault, "Queued save 983")) == 1


def test_a_restricted_sign_in_learns_only_that_the_earlier_save_landed(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sign-in that may not read stored details gets the state and no stored outcome (task 3.1)."""
    _writer, holder = managers
    sender, later = _sign_ins_of_one_client(monkeypatch)
    remember, arguments = _command("remember"), _remember_kwargs(vault, 984)
    with _Hold(holder, vault):
        ref = _send(remember, vault, arguments, principal=sender)["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    monkeypatch.setattr(write_intake, "stored_receipt_details_admitted", lambda *_args: False)

    answer = _send(remember, vault, arguments, principal=later)

    assert answer == {"success": True, "committed": True, "replayed": True, "state": "applied",
                      "user_summary": "Saved: an identical save already landed."}
    assert len(_pages_titled(vault, "Queued save 984")) == 1


def test_another_sign_ins_identical_call_after_the_earlier_save_was_refused_runs_and_closes_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a save refused because its login ended still held the later sign-in's identical call (task 3.1)."""
    _writer, holder = managers
    ended: set[str] = set()
    sender, later = _sign_ins_of_one_client(monkeypatch, ended=ended)
    remember, arguments = _command("remember"), _remember_kwargs(vault, 985)
    with _Hold(holder, vault), monkeypatch.context() as before_replay:
        # This case requires revocation before the drainer checks the login.
        before_replay.setattr(write_intake, "_claim_head", lambda _vault: 0.05)
        ref = _send(remember, vault, arguments, principal=sender)["queued_write"]["ref"]
        ended.add("login-a")
    assert _failed_and_drained(vault, ref)["error"]["code"] == "INTAKE_LOGIN_REVOKED"

    answer = _send(remember, vault, arguments, principal=later)

    assert "queued_write" not in answer and ref not in json.dumps(answer), answer
    assert len(_pages_titled(vault, "Queued save 985")) == 1
    assert ref not in _unsettled_refs(_send(remember, vault, _remember_kwargs(vault, 986), principal=later))


@pytest.mark.parametrize("claim", ["free", "unread"])
def test_another_sign_ins_identical_call_meets_a_queued_save_whose_login_ended_ends_it_and_runs_once(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, claim: str
) -> None:
    """Defect: the later sign-in was told the save was queued, though its login had ended and it could never run
    (task 3.2). The failure also denied a save whose claim nobody had read."""
    _writer, holder = managers
    ended: set[str] = set()
    sender, later = _sign_ins_of_one_client(monkeypatch, ended=ended)
    # No drainer takes the row: the later call alone meets the earlier save while it is queued.
    real_loop = write_intake.Drainer._loop
    monkeypatch.setattr(write_intake.Drainer, "_loop", lambda self: self._stop.wait())
    write_intake.start(vault)
    try:
        remember, arguments = _command("remember"), _remember_kwargs(vault, 987)
        with _Hold(holder, vault), _unread_claims(monkeypatch) if claim == "unread" else nullcontext():
            ref = _send(remember, vault, arguments, principal=sender)["queued_write"]["ref"]
        ended.add("login-a")

        answer = _send(remember, vault, arguments, principal=later)

        assert ref not in json.dumps(answer), answer
        refused = write_intake.read(vault, ref=ref)["queued_write"]
        assert (refused["state"], refused["error"]["code"]) == ("failed", "INTAKE_LOGIN_REVOKED")
        assert refused["error"]["committed"] is (None if claim == "unread" else False), refused
    finally:
        write_intake.stop(vault)
    # The stopped drainer never recounted its queue, so the new save waits behind that count for a running drainer.
    monkeypatch.setattr(write_intake.Drainer, "_loop", real_loop)
    write_intake.start(vault)
    try:
        _wait_for_state(vault, answer["queued_write"]["ref"], "applied")
        assert len(_pages_titled(vault, "Queued save 987")) == 1
        assert ref not in _unsettled_refs(_send(remember, vault, _remember_kwargs(vault, 988), principal=later))
    finally:
        write_intake.stop(vault)


def test_an_earlier_sign_ins_resend_after_its_give_up_meets_the_later_sign_ins_landing_and_writes_nothing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the earlier sign-in's resend queued its give-up again, so a save that had landed was written a second
    time (task 3.3)."""
    _writer, holder = managers
    sender, later = _sign_ins_of_one_client(monkeypatch)
    observation, ref, _failed, _attempts = _observation_that_gives_up_at_the_head(
        vault, holder, monkeypatch, "COLLECTION_STORE_BUSY", False, principal=sender)
    page = vault / observation["path"]
    _send(_command("observe_memory"), vault, observation, principal=later)
    assert page.read_text(encoding="utf-8").count(observation["content"]) == 1

    answer = _send(_command("observe_memory"), vault, observation, principal=sender)

    assert answer["user_summary"].startswith("Saved"), answer
    assert page.read_text(encoding="utf-8").count(observation["content"]) == 1


def _lost_in_the_replay(monkeypatch: pytest.MonkeyPatch, command_name: str, lost: Callable[[dict], bool]) -> list:
    """Make each replay of `command_name` whose arguments `lost` picks end outcome unknown and write nothing.

    Returns the list of the arguments of every call that reached the store, lost or not.
    """
    real, reached = write_intake.invoke_in_background, []

    def unknown(principal, descriptor, command, *args, **kwargs):
        if command.name == command_name:
            reached.append(kwargs)
            if lost(kwargs):
                raise OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer",
                              details={"status": "unknown", "committed": None})
        return real(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", unknown)
    return reached


def _next_step_of(reply: dict, ref: str) -> str:
    (save,) = [save for save in reply["unsettled_writes"]["saves"] if save["ref"] == ref]
    return save["next_step"]


def test_a_status_save_whose_record_changed_after_it_holds_its_identical_call_and_the_later_value_stays(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the identical "done" call ran again over a later "blocked", so the person's newer value was lost
    (OpenSpec settle-unknown-save-outcomes, task 2.1)."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault, "draft, done, blocked")
    guards, _row_id = _record_a_draft_entry(vault, collection)
    record, done = _command("record_memory"), _status_call(collection, "update", "done", **guards)
    reached = _lost_in_the_replay(monkeypatch, "record_memory", lambda call: call.get("changes") == {"status": "done"})
    with _Hold(holder, vault):
        ref = _send(record, vault, done)["queued_write"]["ref"]
    _failed_and_drained(vault, ref)
    # A later save of another session sets the same record to blocked.
    _send(record, vault, _status_call(collection, "update", "blocked", **guards), scope="principal:session-b")
    tried = len(reached)

    with pytest.raises(OpError) as held:
        _send(record, vault, done)

    assert held.value.code == "SAVE_HELD_READ_FIRST", held.value.as_public_dict()
    assert held.value.message.startswith("Not sent again:") and "superseded" in str(held.value.as_public_dict())
    assert held.value.as_public_dict()["kept_diagnostics"]["ref"] == ref
    assert "settle it as landed" in held.value.remediation
    assert "retry_after_ms" not in json.dumps(held.value.as_public_dict())
    assert len(reached) == tried
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["status"] == "blocked"
    step = _next_step_of(_send(_command("remember"), vault, _remember_kwargs(vault, 990)), ref)
    assert "you sent this save in this conversation" in step and "send the same call again" not in step

    wall = time.time
    monkeypatch.setattr(time, "time", lambda: wall() + 700)
    with pytest.raises(OpError) as after_the_window:
        _send(record, vault, done)
    # Past the hold window, the record's version guard still protects the newer value.
    assert after_the_window.value.code == "STALE_RECORD", after_the_window.value.as_public_dict()
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["status"] == "blocked"


def test_another_sign_ins_identical_call_meets_a_read_first_save_and_runs_nothing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the later sign-in's identical call ran a save whose record may have changed after it (task 3.1)."""
    _writer, holder = managers
    sender, later = _sign_ins_of_one_client(monkeypatch)
    collection = _ledger_declaring_a_status(vault, "draft, done, blocked")
    guards, _row_id = _record_a_draft_entry(vault, collection)
    record, done = _command("record_memory"), _status_call(collection, "update", "done", **guards)
    reached = _lost_in_the_replay(monkeypatch, "record_memory", lambda call: call.get("changes") == {"status": "done"})
    with _Hold(holder, vault):
        ref = _send(record, vault, done, principal=sender)["queued_write"]["ref"]
    _failed_and_drained(vault, ref)
    _send(record, vault, _status_call(collection, "update", "blocked", **guards), scope="principal:session-b")
    tried = len(reached)

    with pytest.raises(OpError) as held:
        _send(record, vault, done, principal=later)

    answer = held.value.as_public_dict()
    assert answer["code"] == "SAVE_HELD_READ_FIRST" and answer["message"].startswith("Not sent again:"), answer
    _runs_nothing(answer, ref)
    assert "decide_review_item" not in answer["remediation"]
    assert len(reached) == tried
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["status"] == "blocked"


@pytest.mark.parametrize("earlier_claim_open", [False, True])
def test_a_matching_record_settles_an_uncertain_queued_edit_only_after_its_claim_stops(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, earlier_claim_open,
) -> None:
    """A matching value can prove a finished save, but an open claim could still write."""
    from evermatter import write_intake_unknown

    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    record, published = _command("record_memory"), _status_call(collection, "update", "published", **guards)
    real = write_intake.invoke_in_background

    def landed_but_unanswered(principal, descriptor, command, *args, **kwargs):
        answer = real(principal, descriptor, command, *args, **kwargs)
        if command.name == "record_memory" and kwargs.get("action") == "update":
            raise OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer",
                          details={"status": "unknown", "committed": None})
        return answer

    monkeypatch.setattr(write_intake, "invoke_in_background", landed_but_unanswered)
    if earlier_claim_open:
        monkeypatch.setattr(write_intake_unknown, "stands", lambda *_args: ("open", None))
    with _Hold(holder, vault):
        ref = _send(record, vault, published)["queued_write"]["ref"]

    if earlier_claim_open:
        unresolved = _wait_for_state(vault, ref, "failed")
        assert unresolved["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN", unresolved
        matching = _send(record, vault, {"action": "query", "collection": collection})["rows"]
        assert matching[0]["status"] == "published"
        resent = _send(record, vault, published)
        assert resent["state"] == "applying" and resent["committed"] is None, resent
        return
    _wait_for_state(vault, ref, "applied")
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        (outcome,) = conn.execute("SELECT outcome FROM intake WHERE id = ?",
                                  (ref.removeprefix(write_intake.REF_PREFIX),)).fetchone()
    assert json.loads(outcome)["inferred"] is True
    assert ref not in _unsettled_refs(_send(_command("remember"), vault, _remember_kwargs(vault, 991)))


def _observation_unit(vault: Path):
    """A note with one observation; returns the unit as the semantic index reads it."""
    from test_observe_memory import PAGE, _page_source, _write_page

    _write_page(vault, source=_page_source("# Observe\n\n## Observations\n\n- [rule] Use a tray ^first\n"))
    return next(unit for unit in semantic_index.current_parent_index_state(vault, PAGE).document.units
                if unit.anchor == "first")


def test_an_observation_edit_by_unit_reference_that_ended_unknown_is_read_first(vault: Path, managers, drainer) -> None:
    """Defect: an edit that named its unit by reference alone was told to resend, though the unit may have changed
    after it (task 2.1). Its window and its run after the window are the status edit's above."""
    from test_observe_memory import PAGE

    unit = _observation_unit(vault)
    # A vault whose store keeps its relations takes this edit with no drift guard; this vault refuses it before the
    # store, so the seam keeps it here as that vault's seam keeps its unknown end.
    edit = {"path": PAGE, "operation": "update", "unit_ref": str(unit.unit_ref), "category": "rule",
            "content": "Use a tray under the filters"}
    lost = OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer",
                   details={"status": "uncertain", "committed": None})
    with request_scope(local_owner_principal(surface="mcp")):
        ref = write_intake_kept.keep_exit(vault, _command("observe_memory"), edit, lost).kept["ref"]

    step = _next_step_of(_send(_command("remember"), vault, _remember_kwargs(vault, 991)), ref)

    assert "you sent this save in this conversation" in step and "send the same call again" not in step


def test_an_observation_edit_by_versioned_unit_id_that_ended_unknown_keeps_its_resend_step(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A unit id states the version the call saw, so the edit cannot overwrite a later change: it may be sent again
    (task 2.1)."""
    from test_observe_memory import PAGE

    _writer, holder = managers
    unit = _observation_unit(vault)
    edit = {"path": PAGE, "operation": "update", "unit": observe_memory.unit_id(unit), "category": "rule",
            "content": "Use a tray under the filters"}
    _lost_in_the_replay(monkeypatch, "observe_memory", lambda _call: True)
    with _Hold(holder, vault):
        ref = _send(_command("observe_memory"), vault, edit)["queued_write"]["ref"]
    _failed_and_drained(vault, ref)

    step = _next_step_of(_send(_command("remember"), vault, _remember_kwargs(vault, 992)), ref)

    assert "send the same call again, unchanged" in step and "on your own" not in step


def test_a_kept_observation_edit_by_unit_reference_names_no_row_id_to_fill(vault: Path) -> None:
    """Defect: the unit guard read as a collection row key, so the redeem asked the agent for a row id that an
    observation does not have (task 2.1)."""
    from test_observe_memory import PAGE

    unit = _observation_unit(vault)
    with pytest.raises((ValueError, OpError)) as refused:
        _send(_command("observe_memory"), vault, {
            "path": PAGE, "operation": "update", "unit_ref": str(unit.unit_ref),
            "content": "Use a tray under the filters", "category": "Decision", "verdict": "confirmed",
        })

    kept = refused.value.kept
    assert "overrides" not in kept["redeem"]["arguments"]["arguments"], kept
    assert "current id" not in str(getattr(refused.value, "kept_fate", ""))


def test_a_replace_that_ended_unknown_and_could_not_be_kept_is_not_sent_again_on_the_agents_own(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: with no row kept, the first reply told the agent to send a whole-note replacement again, though the
    note may have changed after it (task 2.1)."""
    from test_replace import _compact_content, _make_insight

    from evermatter import agent_refusal

    old_path = _make_insight(vault, "Existing filter note")
    leaf = {"old_path": old_path, "content": _compact_content("Revised filter note", body="Use a finer filter."),
            "title": "Revised filter note"}
    error = OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer",
                    details={"status": "uncertain", "committed": None})
    # The intake store is unavailable, so no row holds the save.
    monkeypatch.setattr(write_intake_kept, "keep_with_files",
                        lambda *_args, **_kwargs: write_intake_kept.Keeping(None, not_kept="unavailable"))
    with request_scope(local_owner_principal(surface="mcp")):
        write_intake_kept.keep_exit(vault, _command("replace_memory"), leaf, error)

    reply = agent_refusal.reply(
        cli_ops.public_refusal(error), error, command="replace_memory", called=leaf, parameters=(), write=True,
        full=False, envelope={},
    )["error"]
    text = json.dumps(reply)
    step = write_intake_settle.unknown_step("Revised filter note", read_first=True, kept=False)
    assert step in reply["message"] + reply.get("remediation", ""), reply
    assert "settle" not in text and "same call again" not in text and "Retry" not in text
    # A later "send the change" line read as leave to resend at once.
    assert "send the change" not in text.lower(), text


def test_a_resent_give_up_queues_behind_a_save_accepted_after_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a resent give-up took back its old place at the head, ahead of saves accepted after it, and could
    hold them for another whole head wait."""
    _writer, holder = managers
    observation, ref, _failed, _attempts = _observation_that_gives_up_at_the_head(
        vault, holder, monkeypatch, "COLLECTION_STORE_BUSY", False)
    applied, attempt = [], write_intake.invoke_in_background

    def record_order(principal, descriptor, command, *args, **kwargs):
        result = attempt(principal, descriptor, command, *args, **kwargs)
        applied.append(command.name)
        return result

    monkeypatch.setattr(write_intake, "invoke_in_background", record_order)
    paused = threading.Event()
    paused.set()
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if paused.is_set() else claim_head(root))
    with _Hold(holder, vault):
        later = _send(_command("remember"), vault, _remember_kwargs(vault, 43), scope="principal:session-b")
    resent = _send(_command("observe_memory"), vault, observation)
    assert (later["state"], resent["state"], resent["queued_write"]["ref"]) == ("queued", "queued", ref)
    paused.clear()
    _wait_for_state(vault, ref, "applied")
    _wait_for_state(vault, later["queued_write"]["ref"], "applied")
    assert applied == ["remember", "observe_memory"]


def test_neither_downtime_nor_a_machine_sleep_counts_toward_the_head_wait(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the head wait read the wall clock, so a save held before a stop, or before the machine slept,
    for longer than the wait failed on its next busy refusal."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "60")
    # A stop or a sleep moves the wall clock past the head wait; the monotonic clock does not move.
    wall, skipped = time.time, [0.0]
    monkeypatch.setattr(time, "time", lambda: wall() + skipped[0])
    real_invoke = write_intake.invoke_in_background
    held_before_stop, restarted, refused_after_restart = threading.Event(), threading.Event(), []

    def busy_until_two_refusals_after_the_restart(principal, descriptor, command, *args, **kwargs):
        if command.name == "observe_memory" and len(refused_after_restart) < 2:
            if not restarted.is_set():
                held_before_stop.set()
            else:
                refused_after_restart.append(True)
                if len(refused_after_restart) == 2:
                    skipped[0] += 120  # the machine sleeps for twice the head wait while the service runs
            raise OpError("COLLECTION_STORE_BUSY", "the collection store is busy", "Retry shortly.",
                          details={"committed": False, "status": "retryable"})
        return real_invoke(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", busy_until_two_refusals_after_the_restart)
    observation = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A stopped service must not end a save",
    }
    with _Hold(holder, vault):
        ref = _send(_command("observe_memory"), vault, observation)["queued_write"]["ref"]
    assert held_before_stop.wait(_LAND_SECONDS), "the first busy refusal never held the save at the head"
    _wait_for_state(vault, ref, "queued")  # its refusal has been recorded and no attempt is running
    write_intake.stop(vault)
    skipped[0] += 120  # the service stays stopped for twice the head wait
    restarted.set()
    write_intake.start(vault)
    _wait_for_state(vault, ref, "applied")
    assert len(refused_after_restart) == 2


def test_a_save_behind_queued_saves_is_queued_at_once_without_the_intake_wait(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a save behind a backlog waited the whole intake wait for a queue that rarely empties."""
    _writer, holder = managers
    remember = _command("remember")
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(remember, vault, _remember_kwargs(vault, 6))
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "30")
    started = time.monotonic()
    second = _send(remember, vault, _remember_kwargs(vault, 7), scope="principal:session-b")
    assert second["state"] == "queued"
    assert time.monotonic() - started < 5.0
    paused.set()
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    _wait_for_state(vault, second["queued_write"]["ref"], "applied")


def test_an_upload_arrival_save_that_meets_a_busy_store_runs_in_its_call_and_is_never_queued(
    vault: Path, managers, drainer
) -> None:
    """An upload's sender waits on its arrival save. A queued save would land after the sender reported the file as
    not saved, so the arrival path runs the save within its own call (`server_transfer._arrival_invoke`)."""
    _writer, holder = managers
    remember = _command("remember")
    hold = _Hold(holder, vault)
    with hold, request_scope(local_owner_principal(surface="mcp")):
        # The same keyed save, sent as an ordinary call, queues behind the hold: the store is busy enough to queue.
        queued = writer_lease.invoke_command(remember, vault, idempotency_key="upload-arrival:ordinary",
                                             **_remember_kwargs(vault, 40))
        assert queued["state"] == "queued", queued
        threading.Timer(0.5, hold.release.set).start()
        saved = server_transfer._arrival_invoke(remember, (vault,), _remember_kwargs(vault, 41),
                                                key="upload-arrival:sent", remember=None)
    assert saved["diagnostics"]["operational"]["state"] == "committed", saved
    assert len(_pages_titled(vault, "Queued save 41")) == 1
    # The ordinary save may have applied and left the listing by now; the arrival save never entered it.
    assert {item["ref"] for item in _queue_listing(vault)} <= {queued["queued_write"]["ref"]}
    _wait_for_state(vault, queued["queued_write"]["ref"], "applied")


def test_a_compact_save_with_governed_metadata_behind_the_queue_is_refused_at_once_and_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a save sent behind a backlog was accepted as queued and failed only at the replay."""
    _writer, holder = managers
    observe = _command("observe_memory")
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    plain = {
        "path": page, "operation": "add", "category": "operating_constraint",
        "content": "A busy vault must not lose a save",
    }
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(observe, vault, plain)
    # The boundary is free, but the first save is still queued, so the next one would queue behind it.
    with pytest.raises(ValueError, match="COMPACT_METADATA_REQUIRES_RICH_KIND") as refused:
        _send(observe, vault, {**plain, "content": "Checked constraint", "verdict": "confirmed"},
              scope="principal:session-b")
    assert [item["ref"] for item in _queue_listing(vault)] == [first["queued_write"]["ref"]]
    paused.set()
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    assert "verdict" in str(refused.value) and "`kind`" in str(refused.value)


def test_a_dated_save_behind_the_queue_is_queued_and_applied_as_a_record(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the intake refused a dated save before the page's registry could choose the default kind."""
    _writer, holder = managers
    observe = _command("observe_memory")
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    plain = {
        "path": page, "operation": "add", "category": "operating_constraint",
        "content": "A busy vault must not lose a save",
    }
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(observe, vault, plain)
    dated = _send(observe, vault, {**plain, "content": "Dated constraint", "as_of": "2026-11-25"},
                  scope="principal:session-b")
    assert dated["state"] == "queued"
    paused.set()
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    applied = _wait_for_state(vault, dated["queued_write"]["ref"], "applied")
    text = (vault / page).read_text(encoding="utf-8")
    assert "- as_of: 2026-11-25" in text and "Dated constraint" in text
    assert "Saved with its date." in json.dumps(applied), applied


def test_an_oversized_recap_behind_the_queue_is_refused_at_once_and_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a recap past its bound came back queued and failed only at the replay."""
    _writer, holder = managers
    observe = _command("observe_memory")
    plain = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A busy vault must not lose a save",
    }
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(observe, vault, plain)
    with pytest.raises(ValueError, match="EPISODE_TOO_LARGE") as refused:
        _send(_command("episode_memory"), vault, {
            "action": "record", "subject": "Rollout review", "summary": "Reviewed the rollout steps.",
            "decided": ["Keep the cohort steps " + "x" * episode_capture.MAX_BODY_BYTES],
        }, scope="principal:session-b")
    assert refused.value.kept is not None
    assert [item["ref"] for item in _queue_listing(vault)] == [first["queued_write"]["ref"]]
    paused.set()
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")


def test_a_long_recap_behind_the_queue_queues_and_lands_in_full(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lines past the earlier per-line caps fit the body bound, so the recap queues and lands whole."""
    _writer, holder = managers
    observe = _command("observe_memory")
    plain = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A busy vault must not lose a save",
    }
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(observe, vault, plain)
    decided = [f"Keep cohort step {index} " + "x" * 380 for index in range(8)]
    recap = _send(_command("episode_memory"), vault, {
        "action": "record", "subject": "Rollout review", "summary": "Reviewed the rollout steps. " + "s" * 400,
        "decided": decided,
    }, scope="principal:session-b", injected=(schema_module.load_source_schema(vault),))
    assert recap["state"] == "queued"
    paused.set()
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    _wait_for_state(vault, recap["queued_write"]["ref"], "applied")
    (page,) = (vault / "Knowledge Base" / "Sources" / "Episodes").glob("*.md")
    text = page.read_text(encoding="utf-8")
    assert all(f"- {line}" in text for line in decided)


def test_an_oversized_recap_sent_while_the_store_is_held_is_refused_not_queued(
    vault: Path, managers, drainer
) -> None:
    """A recap that its own arguments condemn gets its refusal on the held path too, never a queued receipt."""
    _writer, holder = managers
    with _Hold(holder, vault):
        with pytest.raises(ValueError, match="EPISODE_TOO_LARGE"):
            _send(_command("episode_memory"), vault, {
                "action": "record", "subject": "Rollout review", "summary": "Reviewed the rollout steps.",
                "decided": ["Keep the cohort steps " + "x" * episode_capture.MAX_BODY_BYTES],
            }, injected=(schema_module.load_source_schema(vault),))
    assert _queue_listing(vault) == []


def test_a_note_of_an_unsupported_type_behind_the_queue_is_refused_at_once_and_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a note whose type this release cannot write came back queued and failed only at the replay."""
    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(ValueError, match="INVALID_NOTE: note_type 'entity' is an entity page"):
            _send(_command("remember"), vault, {
                "content": "# Rollout\n\n## Observations\n\n- [operating constraint] Roll out in steps\n",
                "title": "Rollout", "note_type": "entity", "suggestions": False,
            }, scope="principal:session-b")
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_skill_sent_behind_the_queue_is_queued_and_saved(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a skill save refused as an unsupported note type only while another save waited, as the commit writes it."""
    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        ref = _send(_command("remember"), vault, {
            "content": "Water the fern when the top of the soil is dry.\n",
            "title": "fern-watering", "note_type": "skill", "summary": "Use when watering a fern.",
            "suggestions": False,
        }, scope="principal:session-b")["queued_write"]["ref"]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, ref, "applied")
    assert (vault / "Knowledge Base" / "Skills" / "fern-watering" / "SKILL.md").is_file()


_HUB = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout"
_OTHER = "Knowledge Base/Notes/Insights/rrf-fusion-beats-score-normalization"
_LINKED_PAGE = "Knowledge Base/Notes/Insights/rollout-links.md"


def _warm_the_corpus(vault: Path) -> None:
    """Leave the semantic corpus and the link resolver resident, as the serving process keeps them."""
    op_remember(vault, validate_only=True, **_NOTE)
    find_module.shared_resolver(vault)


def _write_a_page_that_links_the_hub(vault: Path) -> None:
    """A page whose `## Relations` already holds a plain link, as a page written before the barrier did."""
    (vault / _LINKED_PAGE).write_text(
        "---\ntype: insight\nstatus: active\ncreated: 2026-05-22\nupdated: 2026-05-22\nsources: []\n"
        "tags: [rollout]\n---\n\n# Rollout links\n\n## Claim\n\nStaged rollout limits blast radius.\n\n"
        f"## Relations\n\n- links_to [[{_HUB}]]\n",
        encoding="utf-8",
    )


def _refused_before_queueing(vault: Path, command: str, call: dict, *, first: str) -> ValueError | OpError:
    """The refusal of a save sent behind the queued `first`, with proof that nothing queued for it."""
    with pytest.raises((ValueError, OpError)) as refused:
        _send(_command(command), vault, call, scope="principal:session-b")
    assert [item["ref"] for item in _queue_listing(vault)] == [first]
    return refused.value


def test_a_note_that_adds_a_plain_link_to_an_existing_page_is_refused_at_once_and_never_queued(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a note whose `## Relations` bullet is a plain link to a page that exists came back queued,
    and the replay refused it with PLAIN_LINK_REFUSED where no caller could read it."""
    _writer, holder = managers
    call = {**_NOTE, "content": f"# Rollout\n\n## Relations\n\n- links_to [[{_HUB}]]\n"}
    _warm_the_corpus(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, "remember", call, first=first)
        with pytest.raises(ValueError) as committed:
            op_remember(vault, **call)
        assert str(refused).startswith("PLAIN_LINK_REFUSED:")
        assert str(refused) == str(committed.value)
        assert refused.__cause__.details == committed.value.__cause__.details
        assert refused.__cause__.details["options"]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_note_that_links_a_page_which_does_not_exist_yet_is_queued(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A forward reference commits, so the check that refuses a link to an existing page leaves it queued."""
    _writer, holder = managers
    call = {**_NOTE, "content": "# Rollout\n\n## Relations\n\n- links_to [[A page nobody has written yet]]\n"}
    _warm_the_corpus(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command("remember"), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_note_is_queued_when_no_corpus_is_resident_to_judge_its_link(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check never builds the corpus on the request thread: without a resident one, the replay judges the link."""
    _writer, holder = managers
    call = {**_NOTE, "content": f"# Rollout\n\n## Relations\n\n- links_to [[{_HUB}]]\n"}
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command("remember"), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_note_is_queued_when_no_link_resolver_is_resident_to_judge_its_link(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resident corpus is not enough: a preview over a cold resolver walks the vault on the request thread."""
    _writer, holder = managers
    call = {**_NOTE, "content": f"# Rollout\n\n## Relations\n\n- links_to [[{_HUB}]]\n"}
    _warm_the_corpus(vault)
    find_module._evict_resolver(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command("remember"), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize("operation", [
    {"kind": "edit_section", "heading": "Relations", "new_string": f"- links_to [[{_OTHER}]]"},
    {"kind": "patch_frontmatter", "field": "related", "value": [f"[[{_OTHER}]]"]},
], ids=["relations-bullet", "related-entry"])
def test_an_edit_that_adds_a_plain_link_to_an_existing_page_is_refused_at_once_and_never_queued(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, operation: dict,
) -> None:
    """Defect: an edit that added a plain link to a page that exists came back queued and failed at the replay."""
    _writer, holder = managers
    _write_a_page_that_links_the_hub(vault)
    call = {"path": _LINKED_PAGE, "why": "link the other page", "operation": operation}
    _warm_the_corpus(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, "edit_memory", call, first=first)
        with pytest.raises(ValueError) as committed:
            commands.op_edit_memory(vault, **call)
        assert str(refused).startswith("PLAIN_LINK_REFUSED:")
        assert str(refused) == str(committed.value)
        assert refused.__cause__.__cause__.details["options"]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_an_edit_that_leaves_an_existing_plain_link_untouched_is_queued(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The barrier judges only the edges an edit adds, so a page that already holds a plain link can still be edited."""
    _writer, holder = managers
    _write_a_page_that_links_the_hub(vault)
    call = {"path": _LINKED_PAGE, "why": "fix a word", "operation": {
        "kind": "replace_string", "old_string": "limits blast radius", "new_string": "limits the blast radius"}}
    _warm_the_corpus(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command("edit_memory"), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_an_edit_adding_a_plain_link_queues_behind_a_queued_edit_of_the_same_page(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a queued edit could set the page to a draft, which the barrier exempts, so the call-time refusal
    of a later edit's plain link refused what the replay would have committed."""
    _writer, holder = managers
    _write_a_page_that_links_the_hub(vault)
    draft = {"path": _LINKED_PAGE, "why": "park the page", "operation": {
        "kind": "patch_frontmatter", "field": "status", "value": "draft"}}
    link = {"path": _LINKED_PAGE, "why": "link the other page", "operation": {
        "kind": "edit_section", "heading": "Relations", "new_string": f"- links_to [[{_OTHER}]]"}}
    _warm_the_corpus(vault)
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(_command("edit_memory"), vault, draft)["queued_write"]["ref"]
        receipt = _send(_command("edit_memory"), vault, link, scope="principal:session-b")
    try:
        assert receipt["state"] == "queued"
        assert [item["ref"] for item in _queue_listing(vault)] == [first, receipt["queued_write"]["ref"]]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


_COHORT_PAGE = "Knowledge Base/Notes/Insights/cohort-steps.md"


def _write_the_cohort_page(vault: Path) -> None:
    (vault / _COHORT_PAGE).write_text(
        "---\ntype: insight\nstatus: active\ncreated: 2026-05-22\nupdated: 2026-05-22\nsources: []\n"
        "tags: [rollout]\n---\n\n# Cohort steps\n\n## Claim\n\nKeep the cohort small.\n\n"
        "## Notes\n\nKeep the cohort small.\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize(("old_string", "code"), [
    ("A sentence the page never held", "STRING_NOT_FOUND"),
    ("Keep the cohort small.", "AMBIGUOUS_MATCH"),
], ids=["absent", "twice"])
def test_an_edit_whose_text_does_not_match_once_is_refused_at_once_while_nothing_is_open(
    vault: Path, corpus_cache_on, managers, drainer, old_string: str, code: str,
) -> None:
    """The edit matches its text before it waits for the boundary; one that waited first would queue and fail late."""
    _writer, holder = managers
    _write_the_cohort_page(vault)
    call = {"path": _COHORT_PAGE, "why": "fix a sentence", "operation": {
        "kind": "replace_string", "old_string": old_string, "new_string": "Keep each cohort small."}}
    _warm_the_corpus(vault)
    with pytest.raises(ValueError) as committed:
        commands.op_edit_memory(vault, **call)
    with _Hold(holder, vault), pytest.raises(ValueError) as refused:
        _send(_command("edit_memory"), vault, call, scope="principal:session-b")
    assert str(refused.value).startswith(f"{code}:")
    assert str(refused.value) == str(committed.value)
    assert getattr(refused.value, "kept", None) is not None
    assert _queue_listing(vault) == []


def test_an_edit_of_text_not_on_the_page_queues_behind_an_open_save(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued save may add the text the edit looks for, so the replay judges the match."""
    _writer, holder = managers
    _write_the_cohort_page(vault)
    call = {"path": _COHORT_PAGE, "why": "fix a sentence", "operation": {
        "kind": "replace_string", "old_string": "A sentence the page never held", "new_string": "Keep it."}}
    _warm_the_corpus(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command("edit_memory"), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


_EVIDENCE_NOTE = {"scope": "case-1", "category": "notes", "filename": "n.txt", "content": "The first reading."}


def _build_the_duplicate_index(vault: Path) -> None:
    """The duplicate index as its background repair leaves it; without it no lookup can tell that a text is new."""
    from evermatter import lexstore

    assert lexstore.get_store(vault).rebuild_atomic()


def test_an_evidence_save_whose_name_is_taken_is_refused_at_once_while_nothing_is_open(
    vault: Path, managers, drainer,
) -> None:
    """Defect: a text preservation waited for a busy boundary, queued, and failed at its replay for a name that
    the vault already held when it was called."""
    _writer, holder = managers
    _build_the_duplicate_index(vault)
    _send(_command("preserve_evidence"), vault, _EVIDENCE_NOTE)
    other_text = {**_EVIDENCE_NOTE, "content": "A second reading."}
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("preserve_evidence"), vault, other_text, scope="principal:session-c")
    with _Hold(holder, vault), pytest.raises((ValueError, OpError)) as refused:
        _send(_command("preserve_evidence"), vault, other_text, scope="principal:session-b")
    assert _code_and_message(refused.value) == _code_and_message(committed.value)
    assert _code_and_message(refused.value)[0] == "ARTIFACT_EXISTS"
    assert "(missing: ['filename'])" in str(refused.value)
    assert getattr(refused.value, "kept", None) is not None
    assert _queue_listing(vault) == []


def test_an_evidence_save_of_the_same_text_under_a_taken_name_queues_to_be_reused(
    vault: Path, managers, drainer,
) -> None:
    """The commit reuses a page that holds the same text, so a resend under the same name is never refused."""
    _writer, holder = managers
    _build_the_duplicate_index(vault)
    _send(_command("preserve_evidence"), vault, _EVIDENCE_NOTE)
    with _Hold(holder, vault):
        receipt = _send(_command("preserve_evidence"), vault, _EVIDENCE_NOTE, scope="principal:session-b")
    assert receipt["state"] == "queued"
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


def test_an_evidence_save_whose_name_is_taken_queues_behind_an_open_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open save can store the same text first, which the commit would then reuse, so the replay judges the name."""
    _writer, holder = managers
    _build_the_duplicate_index(vault)
    _send(_command("preserve_evidence"), vault, _EVIDENCE_NOTE)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command("preserve_evidence"), vault, {**_EVIDENCE_NOTE, "content": "A second reading."},
                        scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


_A_SOURCE_PAGE = "Knowledge Base/Sources/Books/2026-05-03-elimination-diet.md"


@pytest.mark.parametrize(("command", "call"), [
    ("observe_memory", {"path": _A_SOURCE_PAGE, "operation": "add", "category": "operating_constraint",
                        "content": "Keep each step small"}),
    ("edit_memory", {"path": _A_SOURCE_PAGE, "why": "fix a sentence", "operation": {
        "kind": "edit_section", "heading": "Notes", "new_string": "A corrected sentence."}}),
], ids=["observation", "edit"])
def test_an_edit_of_a_source_page_behind_the_queue_is_refused_at_once(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, call: dict,
) -> None:
    """Defect: an edit of an append-only Source queued behind another save and failed at its replay. No save makes
    the page editable, so the call gets the commit's refusal, which names the Source's correction."""
    _writer, holder = managers
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command(command), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command(command), vault, call, scope="principal:session-b")
        assert _code_and_message(refused.value) == _code_and_message(committed.value)
        assert _code_and_message(refused.value)[0] == "INVALID_EDIT"
        assert "append-only" in str(refused.value)
        assert getattr(refused.value, "kept", None) is not None
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_slow_preview_of_a_busy_edit_queues_the_save_within_the_declared_budget(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a preview that read a large vault held the request thread past the budget before the save queued."""
    _writer, holder = managers
    _write_a_page_that_links_the_hub(vault)
    call = {"path": _LINKED_PAGE, "why": "link the other page", "operation": {
        "kind": "edit_section", "heading": "Relations", "new_string": f"- links_to [[{_OTHER}]]"}}
    _warm_the_corpus(vault)

    def endless_preview(_root, _arguments) -> None:
        while True:
            request_budget.checkpoint()
            time.sleep(0.01)

    real_check = commands.declared_refusal_before_queueing
    elapsed: list[float] = []

    def timed_check(*arguments):
        started = time.monotonic()
        try:
            return real_check(*arguments)
        finally:
            elapsed.append(time.monotonic() - started)

    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    monkeypatch.setattr(commands, "_RELATION_PREVIEWS", {"edit_memory": endless_preview})
    monkeypatch.setattr(commands, "declared_refusal_before_queueing", timed_check)
    monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", 0.4)
    try:
        receipt = _send(_command("edit_memory"), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
        assert elapsed[0] < 1.0
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def _read_that_outlasts_the_budget(*_arguments, **_keywords):
    """A read that never ends on its own, so the declared check's budget is what stops it (`ReadBudgetExhausted`)."""
    while True:
        request_budget.checkpoint()
        time.sleep(0.01)


@pytest.mark.parametrize(("command", "call", "slow_read"), [
    ("observe_memory", {"path": "No Such Page Title", "operation": "add", "category": "operating_constraint",
                        "content": "Keep each step small"}, (find_module, "writer_resolver_snapshot", False)),
    ("observe_memory", {"path": "Another Page Title", "operation": "add", "category": "operating_constraint",
                        "content": "Keep each step small"}, (find_module, "writer_resolver_snapshot", True)),
], ids=["unknown-page", "profile-page"])
def test_a_save_whose_declared_check_runs_out_of_budget_is_queued_not_lost(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, call: dict, slow_read: tuple,
) -> None:
    """Defect: a read past the declared check's budget raised `ReadBudgetExhausted`, a `BaseException`, out of the
    helpers that caught only `Exception`, so the save was neither queued nor refused and the request died."""
    _writer, holder = managers
    owner, name, profile_check_alone = slow_read
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with monkeypatch.context() as slow:
            # Slow only while the call waits: the replay's commit resolves the page too and must not hang.
            slow.setattr(owner, name, _read_that_outlasts_the_budget)
            slow.setattr(commands, "_DECLARED_REFUSAL_SECONDS", 0.3)
            if profile_check_alone:
                # The profile check is the second to read the resolver: leave it the first read in this case.
                slow.setattr(commands, "_unknown_observed_page_refusal", lambda *_args: None)
            receipt = _send(_command(command), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
        assert [item["ref"] for item in _queue_listing(vault)] == [first, receipt["queued_write"]["ref"]]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_an_evidence_save_whose_name_check_runs_out_of_budget_is_queued_not_lost(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The evidence name check reads only while no save is open, so it meets the held boundary with no queue."""
    _writer, holder = managers
    with _Hold(holder, vault), monkeypatch.context() as slow:
        # Slow only while the call waits: the replay's commit reads the same text and must finish.
        slow.setattr(commands, "_evidence_text", _read_that_outlasts_the_budget)
        slow.setattr(commands, "_DECLARED_REFUSAL_SECONDS", 0.3)
        receipt = _send(_command("preserve_evidence"), vault, _EVIDENCE_NOTE, scope="principal:session-b")
    assert receipt["state"] == "queued"
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


def test_a_declared_check_that_leaves_with_a_spent_budget_queues_the_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The intake reads the declared check once, and an escape of `ReadBudgetExhausted` from it must not lose the save."""
    _writer, holder = managers

    def spent(*_arguments):
        raise request_budget.ReadBudgetExhausted()

    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    monkeypatch.setattr(commands, "declared_refusal_before_queueing", spent)
    try:
        receipt = _send(_command("observe_memory"), vault, {**_ADD_TO_THE_FLAG_PAGE, "content": "Keep each step tiny"},
                        scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


_FLAG_PAGE = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
_ADD_TO_THE_FLAG_PAGE = {
    "path": _FLAG_PAGE, "operation": "add", "category": "operating_constraint", "content": "Keep each step small",
}
_BARE_PAGE = "Knowledge Base/Notes/Insights/bare-page.md"
_NOTE = {"content": "# Rollout\n\nRoll out in steps.\n", "title": "Rollout", "suggestions": False}
_SKILL = {"content": "Water the fern when the top of the soil is dry.\n", "title": "fern-watering", "note_type": "skill",
          "suggestions": False}
_SUCCESSOR = {"old_path": _FLAG_PAGE, "content": "# Rollout\n\nRoll out in steps.\n", "title": "Rollout"}
_A_RECORD_UUID = "6f1c3d52-8f0a-4b8e-9d57-2a0c6a1e4b11"


def _code_and_message(error: BaseException) -> tuple[str, str]:
    """The refusal's code and message, read from the leaf's `CODE: message` text or from a committed call's JSON error.

    A committed call's error carries the receipt and request ids of its own run, which no refusal in the reply has.
    """
    text = str(error)
    if text.startswith("{"):
        body = json.loads(text)
        return body["code"], body["message"]
    code, _, message = text.partition(": ")
    return code, message


@pytest.mark.parametrize(("command", "call"), [
    ("remember", {**_NOTE, "content": f"# Rollout\n\n## Relations\n\n- relates_to [[{_OTHER}]]\n"}),
    ("remember", {**_NOTE, "note_type": "note", "content": f"# Rollout\n\n## Relations\n\n- relates_to [[{_OTHER}]]\n"}),
    ("observe_memory", {"path": f"{_HUB}.md", "operation": "add", "kind": "finding", "category": "finding",
                        "content": "A staged rollout caught the regression early",
                        "relations": [{"kind": "relates_to", "target": _OTHER}]}),
], ids=["note", "note-alias", "observation"])
def test_a_save_that_names_the_generic_relation_is_refused_at_once_with_no_corpus_resident(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, call: dict,
) -> None:
    """Defect: a note or an observation that named the generic relation queued whenever no corpus was resident,
    and its replay refused it where no caller could read it. Its commit refuses it whatever the target, so the call
    gets the commit's refusal, which names relations to use instead."""
    _writer, holder = managers
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command(command), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        assert not semantic_contract.corpus_is_resident(vault)
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command(command), vault, call, scope="principal:session-b")
        assert _code_and_message(refused.value) == _code_and_message(committed.value)
        assert _code_and_message(refused.value)[0] == "GENERIC_RELATION_REFUSED"
        named = relation_options.named_relations(relation_registry.load_registry(vault))
        assert named and all(key in str(refused.value) for key in named)
        assert getattr(refused.value, "kept", None) is not None
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize(("command", "call", "code"), [
    ("remember", {**_NOTE, "summary": "s" * 1025}, "INVALID_NOTE"),
    ("remember", {**_NOTE, "summary": "s" * 1025, "sources": ["_Governance/control.md"]}, "RESERVED_PATH"),
    ("remember", {**_NOTE, "note_type": "entity"}, "INVALID_NOTE"),
    ("remember", {**_NOTE, "note_type": "experiment"}, "INVALID_NOTE"),
    ("remember", {**_NOTE, "note_type": "profile", "status": "draft", "topics": ["games"]}, "PROFILE_PREVIEW_REQUIRED"),
    ("remember", _SKILL, "INVALID_NOTE"),
    ("remember", {**_SKILL, "summary": "Use when watering a fern.", "tags": ["plants"]}, "INVALID_NOTE"),
    ("replace_memory", {**_SUCCESSOR, "note_type": "experiment"}, "INVALID_NOTE"),
    ("replace_memory", {**_SUCCESSOR, "note_type": "skill"}, "INVALID_NOTE"),
    ("replace_memory", {**_SUCCESSOR, "note_type": "profile", "status": "draft"}, "PROFILE_SUPERSESSION_REFUSED"),
    ("observe_memory", {"path": _FLAG_PAGE, "operation": "assess", "verdict": "confirmed"}, "INVALID_OBSERVE_INPUT"),
    ("observe_memory", {"path": _FLAG_PAGE, "operation": "add", "category": "operating_constraint"},
     "INVALID_OBSERVE_INPUT"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "verdict": "confirmed", "relation_disposition": "maybe"},
     "COMPACT_METADATA_REQUIRES_RICH_KIND"),
    ("observe_memory", {"path": "_Governance/control.md", "operation": "update"}, "RESERVED_PATH"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "path": "/etc/hosts"}, "INVALID_PATH"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "content": "   "}, "INVALID_OBSERVE_INPUT"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "content": "Keep each step\nsmall"}, "INVALID_COMPACT_CONTENT"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "content": "Keep each step\u2028small"}, "INVALID_SEMANTIC_UNIT"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "content": "Keep\u2028- [note] small"},
     "AMBIGUOUS_SEMANTIC_UNIT_CONTENT"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "tags": ["bad tag!"]}, "INVALID_SEMANTIC_TAG"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "category": "9 lives"}, "INVALID_SEMANTIC_CATEGORY"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "relations": [{"kind": "supports"}]}, "INVALID_SEMANTIC_RELATION"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "as_of": "2026-07-02", "until": "2026-07-01"},
     "INVALID_SEMANTIC_DATE_ORDER"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "kind": "no_such_kind", "check_by": "2026-09-01"},
     "UNSUPPORTED_SEMANTIC_KIND"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "path": _BARE_PAGE}, "FRONTMATTER_REQUIRED"),
    ("plan_memory", {"action": "add", "collection": "../outside/_collection.md", "item": {"title": "Ship it"},
                     "why": "plan it"}, "INVALID_COLLECTION_PATH"),
    ("record_memory", {"action": "append", "collection": "../outside/_collection.md",
                       "item": ledger_item(slug="keyed-note"), "why": "record an entry"}, "INVALID_COLLECTION_PATH"),
    ("record_memory", {"action": "append", "collection": "../outside/_collection.md", "new_fields": [],
                       "item": ledger_item(), "why": "record an entry"}, "INVALID_RECORD_ARGUMENTS"),
    ("record_memory", {"action": "append", "collection": "../outside/_collection.md", "response_detail": "full",
                       "item": ledger_item(slug="keyed-note"), "why": "record an entry"}, "INVALID_COLLECTION_PATH"),
], ids=[
    "note-with-an-overlong-summary", "note-with-a-reserved-source", "note-of-an-unsupported-type",
    "experiment-without-its-fields", "profile-without-its-preview", "skill-without-its-description",
    "skill-with-an-argument-a-skill-does-not-take", "successor-experiment-without-its-fields", "successor-of-a-skill-type",
    "profile-successor", "assess-without-a-target", "observation-without-content",
    "observation-compact-verdict-before-disposition", "reserved-observation-path", "observation-outside-the-kb",
    "observation-of-blank-text", "observation-across-two-lines", "observation-split-by-a-line-separator",
    "observation-split-into-a-second-unit",
    "observation-with-an-invalid-tag", "observation-with-an-invalid-category",
    "observation-with-an-invalid-relation", "observation-with-reversed-dates",
    "observation-of-an-unknown-kind", "observation-of-a-page-without-front-matter",
    "plan-collection-outside-the-vault",
    "record-collection-outside-the-vault", "record-facade-before-collection-path",
    "record-collection-outside-the-vault-with-full-detail",
])
def test_a_save_whose_own_arguments_its_commit_refuses_is_refused_behind_the_queue_and_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, call: dict, code: str,
) -> None:
    """Defect: a save with a mistake in its own arguments came back queued and failed only at the replay, hours later.
    Each case is refused in the reply, with the code and message that the commit gives the same call."""
    _writer, holder = managers
    setup_ledger_collection(vault)
    (vault / _BARE_PAGE).write_text("# Bare page\n\nPlain text.\n", encoding="utf-8")
    injected = (schema_module.load_source_schema(vault),) if command == "episode_memory" else ()
    # The commit of the call, on a free boundary, is the refusal that the busy reply must repeat.
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command(command), vault, call, injected=injected)
    assert code in str(committed.value)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command(command), vault, call, scope="principal:session-b", injected=injected)
        committed_code, committed_message = _code_and_message(committed.value)
        refused_code, refused_message = _code_and_message(refused.value)
        assert refused_code == committed_code
        if code == "COMPACT_METADATA_REQUIRES_RICH_KIND":
            # The live path can use the page's registered kinds when it writes the repair text.
            assert refused_message.partition(" Remediation: ")[0] == committed_message.partition(" Remediation: ")[0]
        else:
            assert refused_message == committed_message
        assert getattr(refused.value, "kept", None) is not None
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_ambiguous_titles_get_the_same_argument_check_before_lookup_and_before_queueing(
    vault, managers, drainer, monkeypatch,
):
    _, holder = managers
    for name in ("Daily notes", "Harbor notes"):
        page = vault / "Knowledge Base" / "Notes" / f"{name}.md"
        page.write_text("---\ntitle: Tide tables\ntype: insight\nstatus: active\n---\n# Tide tables\n")
    observe = _command("observe_memory")
    invalid = {"path": "Tide tables", "category": "rule", "operation": "add"}
    with pytest.raises(OpError, match="AMBIGUOUS_REFERENCE"):
        _send(observe, vault, {**invalid, "content": "Check the tide."})
    with pytest.raises(OpError) as direct:
        _send(observe, vault, invalid)

    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as busy:
            _send(observe, vault, invalid, scope="principal:session-b")
        assert direct.value.code == busy.value.code == "INVALID_OBSERVE_INPUT"
        assert direct.value.details["retry_with"] == busy.value.details["retry_with"] == {"content": "<text>"}
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize(("tool", "call", "code"), [
    ("observe_memory", {"path": _FLAG_PAGE, "operation": "update", "unit_ref": "current-unit"},
     "DRIFT_GUARDS_REQUIRED"),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "expected_revision": 9, "relation_disposition": "maybe"},
     "STALE_PAGE_REVISION"),
    ("plan_memory", {"action": "triage", "collection": "../outside/_collection.md", "transition": {},
                     "plan_id": _A_RECORD_UUID, "expected_container_hash": "guard", "expected_item_version": "guard",
                     "why": "triage this item"}, "INVALID_PLAN_ARGUMENTS"),
    ("record_memory", {"action": "update", "collection": LEDGER_COLLECTION_PATH, "item_key": "not-a-uuid",
                       "expected_container_hash": "guard", "expected_item_version": "guard",
                       "changes": {"status": "resolved"}, "why": "correct an entry"}, "INVALID_RECORD_ID"),
], ids=["file-drift-guards-before-content", "page-revision-before-relations", "plan-triage", "guarded-record-edit"])
def test_a_busy_save_with_an_earlier_state_dependent_check_keeps_its_replay_refusal(
    vault, managers, drainer, monkeypatch, tool, call, code,
):
    _, holder = managers
    setup_ledger_collection(vault)
    command = _command(tool)
    with pytest.raises((ValueError, OpError)) as direct:
        _send(command, vault, call)
    assert _code_and_message(direct.value)[0] == code

    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(command, vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    assert _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")["error"]["code"] == code


@pytest.mark.parametrize("selection", ["ambiguous title", "stale item"])
def test_new_fields_keeps_the_earlier_records_selection_refusal(vault, managers, drainer, monkeypatch, selection):
    _, holder = managers
    manifest = setup_ledger_collection(vault)
    record = _command("record_memory")
    add = {"action": "append", "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(), "why": "record an entry"}
    if selection == "ambiguous title":
        duplicate = manifest.parent.with_name("Other publications")
        (duplicate / "Entries").mkdir(parents=True)
        (duplicate / "_collection.md").write_text(
            LEDGER_MANIFEST_TEXT.replace("5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31", _A_RECORD_UUID), encoding="utf-8",
        )
        call = {**add, "collection": "Publications ledger", "new_fields": []}
        code = "AMBIGUOUS_COLLECTION"
    else:
        _send(record, vault, add)
        read = _send(record, vault, {"action": "query", "collection": LEDGER_COLLECTION_PATH})
        (row,) = read["rows"]
        update = {"action": "update", "collection": LEDGER_COLLECTION_PATH, "item_id": row["id"],
                  "changes": {"word_count": 43}, "why": "correct the count"}
        _send(record, vault, update)
        call = {**update, "new_fields": [], "changes": {"word_count": 44}}
        code = "STALE_ITEM"

    with pytest.raises(OpError, match=code):
        _send(record, vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        result = _send(record, vault, call, scope="principal:session-b")
        assert result["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    failed = _wait_for_state(vault, result["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == code


@pytest.mark.parametrize(("holding", "code"), [
    (True, "UNREPRESENTABLE_RECORD_BODY"),
    (False, "SCHEMA_ENUM"),
])
def test_log_body_precedes_a_value_refusal_only_when_the_candidate_can_be_held(
    vault, managers, drainer, monkeypatch, holding, code,
):
    _, holder = managers
    selector = _ledger_declaring_a_status(vault)
    manifest = vault / selector
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(
        "strategy: markdown-items\n  source: Entries", "strategy: markdown-log\n  source: Log.md",
    ), encoding="utf-8")
    command = _command("record_memory")
    call = {**_status_call(selector, "append", "undeclared"), "body": "A body the log cannot store.",
            "hold": holding}
    with pytest.raises(OpError) as direct:
        _send(command, vault, call)
    assert direct.value.code == code

    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        if holding:
            queued = _send(command, vault, call, scope="principal:session-b")
            assert queued["state"] == "queued"
        else:
            with pytest.raises(OpError) as early:
                _send(command, vault, call, scope="principal:session-b")
            assert early.value.code == code
            assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    if holding:
        assert _wait_for_state(vault, queued["queued_write"]["ref"], "failed")["error"]["code"] == code


def test_a_busy_add_record_refuses_a_short_held_id_now_and_queues_a_full_one(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect (2026-12-05): an agent resumed a held candidate by the first eight characters of its id. A busy
    store queued that save and returned a receipt, and only the replay refused it as HELD_NOT_FOUND."""
    _writer, holder = managers
    setup_ledger_collection(vault)
    record = _command("record_memory")
    call = {"action": "append", "collection": LEDGER_COLLECTION_PATH, "why": "resume the held row"}
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as early:
            _send(record, vault, {**call, "held": "0badc0de"}, scope="principal:session-b")
        assert early.value.code == "HELD_NOT_FOUND"
        assert "coverage.held_refs[].held_id" in early.value.remediation
        assert [item["ref"] for item in _queue_listing(vault)] == [first]

        queued = _send(record, vault, {**call, "held": "11111111-1111-4111-8111-111111111111"},
                       scope="principal:session-b")
        assert queued["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    assert _wait_for_state(vault, queued["queued_write"]["ref"], "failed")["error"]["code"] == "HELD_NOT_FOUND"


def test_a_busy_episode_save_with_an_unregistered_sensitivity_class_is_refused_now_and_a_registered_one_queues(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect (2026-12-18): a recap that named a sensitivity class the registry does not hold, such as a near
    spelling of a registered one, came back queued while another save was open and failed only at its replay."""
    _writer, holder = managers
    schema = (schema_module.load_source_schema(vault),)
    episode = _command("episode_memory")
    call = {"action": "record", "subject": "Harbour review", "summary": "A synthetic recap.",
            "decided": ["Keep the schedule."], "sensitivity": ["financ"]}
    with pytest.raises((ValueError, OpError)) as committed:
        _send(episode, vault, call, injected=schema)
    assert "SENSITIVITY_CLASS_UNKNOWN" in str(committed.value)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(episode, vault, call, scope="principal:session-b", injected=schema)
        assert str(refused.value) == str(committed.value)
        assert [item["ref"] for item in _queue_listing(vault)] == [first]

        queued = _send(episode, vault, {**call, "sensitivity": ["financial"]}, scope="principal:session-b",
                       injected=schema)
        assert queued["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_busy_create_entity_without_a_field_its_operation_requires_is_refused_before_queueing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect (2026-12-18): an entity creation that left out its type queued while another save was open, because the
    operation declared only its name as required, and the replay refused it for the missing type."""
    _writer, holder = managers
    connect = _command("connect_memory")
    call = {"operation": "create-entity", "name": "Kestrel", "summary": "A synthetic concept named Kestrel."}
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(connect, vault, call, scope="principal:session-b")
        assert "entity_type" in refused.value.message
        assert [item["ref"] for item in _queue_listing(vault)] == [first]

        queued = _send(connect, vault, {**call, "entity_type": "concept"}, scope="principal:session-b")
        assert queued["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_malformed_record_key_keeps_the_missing_collection_refusal(vault: Path, managers):
    record = _command("record_memory")
    call = {"action": "append", "collection": LEDGER_COLLECTION_PATH, "item_key": "not-a-uuid",
            "item": ledger_item(), "why": "record an entry"}

    with pytest.raises(OpError) as direct:
        _send(record, vault, call)
    assert direct.value.code == "COLLECTION_NOT_FOUND"
    assert commands.refusal_before_queueing(record, vault, call) is None
    # The collection that the key's own refusal would have outranked is refused as the direct call refuses it.
    declared = commands.declared_refusal_before_queueing(record, call, vault)
    assert (declared.code, declared.message) == (direct.value.code, direct.value.message)


@pytest.mark.parametrize(("command", "operation", "parameter", "patched", "call"), [
    ("remember", commands.op_remember, "summary", "s" * 1_025, _NOTE),
    ("observe_memory", commands.op_observe_memory, "operation", "assess",
     {"path": _FLAG_PAGE, "category": "operating_constraint", "content": "Keep each step small"}),
], ids=["remember-summary", "observe-operation"])
def test_a_busy_check_reads_an_omitted_argument_from_the_signature_the_replay_runs_with(
    vault: Path, monkeypatch: pytest.MonkeyPatch, command: str, operation, parameter: str, patched: str,
    call: dict,
) -> None:
    """Defect: the request checks restated the defaults of `remember` and `observe_memory`, and the surface
    drops an argument that equals its default, so a changed default would be judged by the old one.
    Both argument checks read only the request."""
    def busy_refusal() -> Exception | None:
        return commands.refusal_before_queueing(_command(command), vault, call) or (
            commands.declared_refusal_before_queueing(_command(command), call, vault)
        )

    assert busy_refusal() is None
    signature = inspect.signature(operation)
    monkeypatch.setattr(operation, "__signature__", signature.replace(parameters=[
        p.replace(default=patched) if p.name == parameter else p for p in signature.parameters.values()
    ]), raising=False)
    assert busy_refusal() is not None


def test_an_evidence_save_waits_for_a_sensitivity_class_declared_before_replay(vault, managers, drainer, monkeypatch):
    from evermatter.governance.principal import library_scope

    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        queued = _send(_command("preserve_evidence"), vault, {
            "scope": "case-1", "category": "notes", "filename": "n.txt", "content": "text",
            "sensitivity": ["test-class"],
        }, scope="principal:session-b")
        assert queued["state"] == "queued"
        with library_scope():
            commands.op_schema_memory(
                vault, subject="sensitivity-classes", operation="save", expected_hash="none", why="classify test data",
                proposal={"upsert": {"test-class": {"label": "Test class", "description": "Invented evidence."}}},
            )
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, queued["queued_write"]["ref"], "applied")


@pytest.mark.parametrize(("command", "call"), [
    ("remember", {**_NOTE, "note_type": "experiment", "domain": "release", "started": "2026-11-02",
                  "duration": "2 weeks", "sensitivity": ["identity"]}),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "tags": ["rollout"], "context": "from the review"}),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "path": "Sources/Citation standards"}),
    ("observe_memory", {**_ADD_TO_THE_FLAG_PAGE, "content": "Keep step #3 small"}),
    ("record_memory", {"action": "append", "collection": LEDGER_COLLECTION_PATH, "item_key": _A_RECORD_UUID,
                       "item": ledger_item(slug="keyed-note"), "why": "record an entry"}),
    ("preserve_evidence", {"scope": "case-1", "category": "notes", "filename": "n.txt", "content": "text",
                           "sensitivity": ["identity"]}),
], ids=["note-with-its-experiment-fields", "observation", "observation-of-a-title-in-a-sources-folder",
        "observation-with-a-hash-inside-its-text", "record-with-a-uuid-key",
        "evidence-with-a-known-class"])
def test_a_valid_save_behind_the_queue_is_still_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, call: dict,
) -> None:
    """The request checks refuse only what the commit refuses: a call that they pass is queued as before."""
    _writer, holder = managers
    setup_ledger_collection(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command(command), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
        assert len(write_intake.read(vault)["items"]) == 2
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_an_observation_of_a_page_that_a_queued_note_creates_is_queued_not_refused(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open save can create the page, so the observation of a page that is missing now waits for the replay."""
    _writer, holder = managers
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        note = _send(_command("remember"), vault, _remember_kwargs(vault, 8))
    created = "Knowledge Base/Notes/Insights/queued-save-8.md"
    assert not (vault / created).exists()
    observation = _send(_command("observe_memory"), vault, {**_ADD_TO_THE_FLAG_PAGE, "path": created},
                        scope="principal:session-b")
    assert observation["state"] == "queued"
    paused.set()
    _wait_for_state(vault, note["queued_write"]["ref"], "applied")
    _wait_for_state(vault, observation["queued_write"]["ref"], "applied")
    assert "Keep each step small" in (vault / created).read_text(encoding="utf-8")


def _queue_a_note_and_hold_the_replay(vault: Path, holder, monkeypatch: pytest.MonkeyPatch, number: int):
    """Queue a `remember` of "Queued save <number>" and keep its replay from running until the event is set."""
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        note = _send(_command("remember"), vault, _remember_kwargs(vault, number))
    assert note["state"] == "queued"
    return note["queued_write"]["ref"], paused


def test_an_observation_of_an_unknown_note_is_refused_behind_a_queued_note_that_cannot_create_it(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: any queued note kept an observation of a mistyped title queued, because the save might create that page,
    so the typo failed NOT_FOUND only at its replay. A queued note creates the page its own title names and no
    other, so a title that it does not name is refused at once with the commit's refusal."""
    _writer, holder = managers
    call = {**_ADD_TO_THE_FLAG_PAGE, "path": "Zebra migration ledger"}
    _warm_the_corpus(vault)
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("observe_memory"), vault, call)
    note, paused = _queue_a_note_and_hold_the_replay(vault, holder, monkeypatch, 8)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command("observe_memory"), vault, call, scope="principal:session-b")
        assert _code_and_message(refused.value)[0] == _code_and_message(committed.value)[0] == "NOT_FOUND"
        assert [item["ref"] for item in _queue_listing(vault)] == [note]
    finally:
        paused.set()
    _wait_for_state(vault, note, "applied")


def test_an_observation_that_names_a_queued_save_by_its_reference_is_refused_as_not_a_note_and_never_queued(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the reference a queued create_note answers with, passed as the observation's note, was answered
    NOT_FOUND ("no note has that title or path") or queued to fail so, though the caller had the note's reference
    kind wrong. It is refused at the call as INVALID_REFERENCE and names the input that names a note."""
    _writer, holder = managers
    _warm_the_corpus(vault)
    note, paused = _queue_a_note_and_hold_the_replay(vault, holder, monkeypatch, 8)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command("observe_memory"), vault, {**_ADD_TO_THE_FLAG_PAGE, "path": note},
                  scope="principal:session-b")
        code, message = _code_and_message(refused.value)
        assert code == "INVALID_REFERENCE"
        assert "queued save's reference, not a note" in message
        assert "evermatter://memory/<id> (read_page returns it), its title or its path" in message
        assert "wait until its receipt says it is applied" in message
        assert [item["ref"] for item in _queue_listing(vault)] == [note]
    finally:
        paused.set()
    _wait_for_state(vault, note, "applied")


@pytest.mark.parametrize(("command", "kwargs"), [
    ("edit_memory", {"operation": {"kind": "append", "content": "One more step."}, "why": "add a step"}),
    ("replace_memory", {k: v for k, v in _SUCCESSOR.items() if k != "old_path"}),
    ("connect_memory", {"operation": "add-relation", "target": _FLAG_PAGE, "requested_relation": "supports"}),
], ids=["edit", "replace", "connect"])
def test_an_edit_that_names_a_queued_save_by_its_reference_is_refused_as_not_a_note_and_never_queued(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, kwargs: dict,
) -> None:
    """Defect: only an observation's page was checked, so a busy edit, replacement or connection that named a
    queued save by its reference queued and failed later as a note that does not exist."""
    _writer, holder = managers
    _warm_the_corpus(vault)
    note, paused = _queue_a_note_and_hold_the_replay(vault, holder, monkeypatch, 8)
    page_argument = {"edit_memory": "path", "replace_memory": "old_path", "connect_memory": "path"}[command]
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command(command), vault, {**kwargs, page_argument: note}, scope="principal:session-b")
        code, message = _code_and_message(refused.value)
        assert code == "INVALID_REFERENCE"
        assert "queued save's reference, not a note" in message
        assert [item["ref"] for item in _queue_listing(vault)] == [note]
    finally:
        paused.set()
    _wait_for_state(vault, note, "applied")


@pytest.mark.parametrize("name", ["queued SAVE 8", "queued-save-8", "queued-save-8.md"],
                         ids=["title", "file-name", "file-name-with-suffix"])
def test_an_observation_of_a_name_a_queued_note_gives_its_page_is_queued_and_applies(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """The observation names the page by the queued note's title, written in another case, or by the file name that
    the note will get. The page does not exist yet, so the observation waits for the note and then lands on it.
    Defect: the check compared titles only, so the file name of a queued note was refused as an unknown page."""
    _writer, holder = managers
    _warm_the_corpus(vault)
    note, paused = _queue_a_note_and_hold_the_replay(vault, holder, monkeypatch, 8)
    try:
        observation = _send(_command("observe_memory"), vault, {**_ADD_TO_THE_FLAG_PAGE, "path": name},
                            scope="principal:session-b")
        assert observation["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, note, "applied")
    _wait_for_state(vault, observation["queued_write"]["ref"], "applied")
    created = vault / "Knowledge Base/Notes/Insights/queued-save-8.md"
    assert "Keep each step small" in created.read_text(encoding="utf-8")


def _note_citing_a_missing_source() -> dict:
    return {
        "content": "# Cites a source\n\n## Observations\n\n- [operating constraint] A cited source must exist #reliability\n",
        "title": "Cites a source", "slug": "cites-a-source", "suggestions": False,
        "sources": ["Knowledge Base/Sources/Nothing/missing.md"],
    }


def test_a_note_citing_a_source_that_does_not_exist_is_refused_behind_an_unrelated_save(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the check before queueing dropped the unresolved-source refusal, so a note citing a source the vault
    does not hold came back queued and failed only at its replay, though no open observation can add a source."""
    _writer, holder = managers
    call = _note_citing_a_missing_source()
    _warm_the_corpus(vault)
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("remember"), vault, call)
    assert _code_and_message(committed.value)[0] == "UNRESOLVED_SOURCE_CITATION"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command("remember"), vault, call, scope="principal:session-b")
        assert _code_and_message(refused.value) == _code_and_message(committed.value)
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_note_citing_a_source_waits_for_a_queued_note_that_may_add_it(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued note adds a page, which may be the source that the later note cites, so the citing note queues and its
    replay judges the citation against what the vault then holds."""
    _writer, holder = managers
    _warm_the_corpus(vault)
    note, paused = _queue_a_note_and_hold_the_replay(vault, holder, monkeypatch, 8)
    try:
        citing = _send(_command("remember"), vault, _note_citing_a_missing_source(), scope="principal:session-b")
        assert citing["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, note, "applied")
    failed = _wait_for_state(vault, citing["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "UNRESOLVED_SOURCE_CITATION"


def test_the_intake_command_without_a_vault_says_what_to_set_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Defect: `evermatter intake list` with no vault configured ended in a traceback."""
    from evermatter.__main__ import _intake_main

    monkeypatch.delenv("EVERMATTER_VAULT_PATH", raising=False)
    monkeypatch.setenv("EVERMATTER_MANAGED_INSTALL_MANIFEST", str(tmp_path / "absent.json"))
    assert _intake_main(["list"]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "evermatter intake: no vault found; pass --vault <vault root> or set EVERMATTER_VAULT_PATH to "
        "the vault the service uses",
    ]


def test_the_intake_command_reads_the_vault_the_managed_service_serves(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Defect: a login shell lacks the service's EVERMATTER_VAULT_PATH, so the next step failed."""
    from evermatter.__main__ import _intake_main

    manifest = tmp_path / "managed-install.json"
    recorded = {"schema_version": 1, "vault_root": str(vault)}
    manifest.write_text(json.dumps(recorded), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_MANAGED_INSTALL_MANIFEST", str(manifest))
    monkeypatch.delenv("EVERMATTER_VAULT_PATH")
    assert _intake_main(["list"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"] == {
        "queued": 0, "applying": 0, "failed": 0, "applied": 0, "kept": 0,
    }


def test_the_intake_list_while_the_service_holds_the_store_initialization_lock_says_to_try_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Defect: `evermatter intake list` while the service restarted ended in a traceback, `TimeoutError: idempotency
    initialization lock timed out`. The service holds that lock through its store's creation, and every open of the
    intake store waits on it, so the listing answers with the state and what to do within the lock's own wait."""
    from evermatter.__main__ import _intake_main

    created: list[Path] = []
    real_guard = writer_lease._idempotency_initialization_guard
    monkeypatch.setattr(writer_lease, "_idempotency_initialization_guard",
                        lambda path: (created.append(path), real_guard(path))[1])
    assert _intake_main(["--vault", str(vault), "list"]) == 0
    capsys.readouterr()
    (database,) = created
    monkeypatch.setattr(writer_lease, "_idempotency_initialization_guard", real_guard)
    monkeypatch.setattr(writer_lease, "_MANAGERS", {})  # a new process builds its store afresh
    monkeypatch.setattr(writer_lease, "_IDEMPOTENCY_SQLITE_TIMEOUT_SECONDS", 0.3)
    started = time.monotonic()
    with real_guard(database):
        assert _intake_main(["--vault", str(vault), "list"]) == 1
    assert time.monotonic() - started < 5
    error = json.loads(capsys.readouterr().err)
    assert (error["code"], error["message"]) == ("SERVICE_STARTING", "Evermatter is starting; try again shortly.")
    assert error["remediation"]


def test_a_timeout_that_is_not_the_store_initialization_lock_is_not_reported_as_starting(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: every `TimeoutError` of an intake command was answered "Evermatter is starting", so a slow disk or
    another lock told the person to wait for a restart. Only the store initialization lock's own timeout says so."""
    from evermatter.__main__ import _intake_main

    def slow_disk(*_arguments, **_keywords):
        raise TimeoutError("the disk did not answer")

    monkeypatch.setattr(write_intake, "read", slow_disk)
    with pytest.raises(TimeoutError, match="the disk did not answer"):
        _intake_main(["--vault", str(vault), "list"])


def test_a_record_call_with_arguments_its_action_refuses_behind_the_queue_is_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command that owns its argument rules is refused by them before queueing, not at the replay."""
    _writer, holder = managers
    observe = _command("observe_memory")
    plain = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A busy vault must not lose a save",
    }
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(observe, vault, plain)
    with pytest.raises(Exception, match="arguments do not match the selected record action"):
        _send(_command("record_memory"), vault, {"action": "append", "collection": "Reading list"},
              scope="principal:session-b")
    assert [item["ref"] for item in _queue_listing(vault)] == [first["queued_write"]["ref"]]
    paused.set()
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")


@pytest.mark.parametrize(("command", "call", "refusal"), [
    ("record_memory", {"action": "update", "collection": "Reading list", "item_id": "row-1",
                       "expected_item_version": "v1", "changes": {"status": "read"}, "why": "mark it read"},
     "item_id applies to update, retract or history and replaces item_key and both guards"),
    ("record_memory", {"action": "update", "collection": "Reading list", "item_key": "row-1",
                       "changes": {"status": "read"}, "why": "mark it read"},
     "update requires item_id, or item_key with expected_container_hash and expected_item_version"),
    ("plan_memory", {"action": "update", "collection": "Release plan", "item_id": "item-1", "plan_id": "P-1",
                     "changes": {"priority": "high"}, "why": "raise it"},
     "item_id applies to update and triage and replaces plan_id and both guards"),
    ("plan_memory", {"action": "update", "collection": "Release plan", "plan_id": "P-1",
                     "changes": {"priority": "high"}, "why": "raise it"},
     "update and triage need item_id, or plan_id with both guards; missing: expected_container_hash, "
     "expected_item_version"),
], ids=["record-id-beside-a-guard", "record-key-without-guards", "plan-id-beside-the-key", "plan-key-without-guards"])
def test_a_row_update_whose_row_selector_its_command_refuses_behind_the_queue_is_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, call: dict, refusal: str,
) -> None:
    """Defect: an edit by item_id that the command refuses came back queued and failed only at its replay. How an update
    names its row is the request's alone, so the refusal reads no page and comes before the save queues."""
    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(_command(command), vault, call, scope="principal:session-b")
        assert refusal in refused.value.message
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")



@pytest.mark.parametrize(("command", "row_id"), [
    ("record_memory", "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"),
    ("record_memory", "flag-rollout"),
    ("record_memory", "exomem://memory/11111111-2222-4333-8444-555555555555"),
    ("record_memory", "exomem://queued-write/3f2a9c1e5b7d4a60"),
    ("record_memory", '{"name": "flag-rollout"}'),
    ("plan_memory", "flag-rollout"),
    ("record_memory", None),
], ids=["page-path", "plain-word", "memory-reference", "queued-write-reference", "object-of-the-wrong-keys",
        "plan-item-plain-word", "the-rows-own-id"])
def test_an_edit_by_an_id_that_no_row_can_carry_is_refused_behind_the_queue_and_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, row_id: str | None,
) -> None:
    """Defect: an edit that named its row by a page path, a reference or a word came back queued and failed only at
    its replay with ITEM_NOT_FOUND. The binder finds a row by the head of its id, so such an id names no row whatever
    the collection holds, and no earlier queued save can add one. A row's own id still queues: only its rows judge it."""
    _writer, holder = managers
    record = _command("record_memory")
    if command == "plan_memory":
        collection, changes = _planning_collection(vault), {"status": "active"}
    else:
        setup_ledger_collection(vault)
        collection, changes = LEDGER_COLLECTION_PATH, {"word_count": 43}
    real = row_id is None
    if real:
        _send(record, vault, {"action": "append", "collection": collection, "item": ledger_item(),
                              "why": "record an entry"})
        row_id = _send(record, vault, {"action": "query", "collection": collection})["rows"][0]["id"]
    call = {"action": "update", "collection": collection, "item_id": row_id, "changes": changes,
            "why": "correct the entry"}
    if not real:
        with pytest.raises(OpError) as committed:
            _send(_command(command), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        if real:
            queued = _send(_command(command), vault, call, scope="principal:session-b")
            assert queued["state"] == "queued"
        else:
            with pytest.raises(OpError) as refused:
                _send(_command(command), vault, call, scope="principal:session-b")
            assert _code_and_message(refused.value) == _code_and_message(committed.value)
            assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    if real:
        _wait_for_state(vault, queued["queued_write"]["ref"], "applied")


def test_a_record_call_its_arguments_refuse_is_still_refused_when_the_egress_filter_faults(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a fault in the egress filter dropped the argument refusal, so the save was queued for the replay to
    refuse. That refusal quotes only the caller's own arguments, and was raised unfiltered before the filter ran."""
    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)

    def fault(*args, **kwargs):
        raise RuntimeError("the egress filter faulted")

    monkeypatch.setattr(egress, "postfilter_error", fault)
    with pytest.raises(Exception, match="arguments do not match the selected record action"):
        _send(_command("record_memory"), vault, {"action": "append", "collection": "Reading list"},
              scope="principal:session-b")
    assert [item["ref"] for item in _queue_listing(vault)] == [first]
    paused.set()
    _wait_for_state(vault, first, "applied")


def _ledger_declaring_a_status(vault: Path, values: str = "draft, published") -> str:
    """The ledger collection with one more field, whose declared values are `values`: `draft` and `published` unless given."""
    manifest = setup_ledger_collection(vault)
    text = manifest.read_text(encoding="utf-8")
    declared = f"    status:\n      type: enum\n      enum: [{values}]\n    exact_text:\n"
    manifest.write_text(text.replace("    exact_text:\n", declared, 1), encoding="utf-8")
    return LEDGER_COLLECTION_PATH


def _status_call(collection: str, action: str, status: str, **target: str) -> dict:
    """An append of a new entry, or an update of the entry that `target` names by its key and guards or its id."""
    if action == "append":
        return {"action": "append", "collection": collection, "item": ledger_item(status=status, **target),
                "why": "record an entry"}
    return {"action": "update", "collection": collection, **target, "changes": {"status": status},
            "why": "correct an entry"}


def _record_a_draft_entry(vault: Path, collection: str) -> tuple[dict, str]:
    """Save one draft entry directly; return its key and both guards as a query reports them, and its row id."""
    record = _command("record_memory")
    _send(record, vault, {"action": "append", "collection": collection, "why": "record a draft entry",
                          "item": ledger_item(slug="earlier-note", status="draft")})
    view = _send(record, vault, {"action": "query", "collection": collection})
    (row,) = view["rows"]
    guards = {"item_key": row["record_id"], "expected_container_hash": view["snapshot"],
              "expected_item_version": row["item_version"]}
    return guards, row["id"]


def _queue_one_save_and_hold_the_replay(vault: Path, holder, monkeypatch: pytest.MonkeyPatch):
    """Queue an ordinary save under a held boundary and keep the drainer from applying it, so a backlog stands."""
    plain = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A busy vault must not lose a save",
    }
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(_command("observe_memory"), vault, plain)
    return first["queued_write"]["ref"], paused


def test_an_undeclared_record_append_is_refused_behind_an_ordinary_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    call = _status_call(collection, "append", "resolved")
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(_command("record_memory"), vault, call, scope="principal:session-b")
        assert refused.value.code == "SCHEMA_ENUM"
        assert refused.value.message.endswith('allowed: "draft", "published"')
        assert refused.value.details["field"] == "status"
        assert "held" not in refused.value.details
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize(("item", "code", "field"), [
    ({"mystery": "not declared"}, "SCHEMA_UNKNOWN_FIELD", "mystery"),
    ({"exact_text": None}, "SCHEMA_REQUIRED_FIELD", "exact_text"),
], ids=["unknown-field", "missing-required-field"])
def test_a_file_backed_record_append_with_a_field_its_collection_refuses_is_refused_behind_an_ordinary_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, item: dict, code: str, field: str,
) -> None:
    """Defect: a file-backed collection's check ran only for a declared field's value, so an undeclared or missing
    required field queued as accepted and was refused only at its replay."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    candidate = {key: value for key, value in {**ledger_item(), **item}.items() if value is not None}
    call = {"action": "append", "collection": collection, "item": candidate, "why": "record an entry"}
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        commands.op_record_memory(vault, **call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(_command("record_memory"), vault, call, scope="principal:session-b")
        assert refused.value.code == code
        assert refused.value.details["field"] == field
        assert (refused.value.message, refused.value.remediation) == (direct.value.message, direct.value.remediation)
        # An undeclared field comes with its next step, as the direct call's refusal gives it.
        expected_retry = {"new_fields": [field]} if code == "SCHEMA_UNKNOWN_FIELD" else None
        assert refused.value.details.get("retry_with") == expected_retry
        assert {k: v for k, v in direct.value.details.get("retry_with", {}).items() if k != "held"} == (expected_retry or {})
        assert [row["ref"] for row in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


@pytest.fixture
def capture_is_silent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's setting at balanced prominence, on a config of its own."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.delenv("EVERMATTER_PROMINENCE", raising=False)
    monkeypatch.delenv("EVERMATTER_SURFACE", raising=False)
    prominence.write_prominence("balanced")
    assert envelope.active()["proactive_capture"] == "silent"


def _labelled_call(collection: str, item: dict, label: str = "health") -> dict:
    """The grouped call that `add_record` makes of a row with its own `sensitivity` argument."""
    from evermatter import public_surface, public_tools

    _command_name, leaf = public_tools.TOOLS["add_record"].translate(
        {"collection": collection, "item": item, "why": "record an entry", "sensitivity": [label]},
        public_surface._CONTEXT)  # noqa: SLF001
    return {name: value for name, value in leaf.items() if value is not None}


def test_a_queued_labelled_row_lands_with_its_label_in_a_collection_without_the_field(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, capture_is_silent,
) -> None:
    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(record, vault, _labelled_call(collection, ledger_item()), scope="principal:session-b")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["sensitivity"] == ["health"]


@pytest.mark.parametrize("labelled_before", [False, True], ids=["without-the-field", "with-the-field"])
@pytest.mark.parametrize(("item", "code"), [
    ({"mystery": "not declared"}, "SCHEMA_UNKNOWN_FIELD"), ({"status": "resolved"}, "SCHEMA_ENUM"),
])
def test_a_labelled_row_that_its_collection_refuses_is_refused_at_once_behind_an_ordinary_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, capture_is_silent, labelled_before: bool,
    item: dict, code: str,
) -> None:
    """The label's own field must not hide the refusals that a plain row gets before it is queued."""
    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    if labelled_before:
        _send(record, vault, _labelled_call(collection, ledger_item(slug="earlier-note")))
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(record, vault, _labelled_call(collection, {**ledger_item(), **item}), scope="principal:session-b")
        assert refused.value.code == code and refused.value.details["field"] == next(iter(item))
        assert [row["ref"] for row in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_label_that_the_registry_does_not_hold_is_refused_at_once_behind_an_ordinary_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, capture_is_silent,
) -> None:
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    call = _labelled_call(collection, ledger_item(), "passport-ish")
    with pytest.raises(OpError) as direct:
        _send(_command("record_memory"), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(_command("record_memory"), vault, call, scope="principal:session-b")
        assert (refused.value.code, refused.value.message) == (direct.value.code, direct.value.message)
        assert refused.value.code == "SENSITIVITY_CLASS_UNKNOWN"
        assert [row["ref"] for row in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_labelled_row_that_may_not_add_its_field_is_refused_at_once_behind_an_ordinary_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, capture_is_silent,
) -> None:
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    envelope.set_disposition("proactive_capture", "advisory")
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as refused:
            _send(_command("record_memory"), vault, _labelled_call(collection, ledger_item()),
                  scope="principal:session-b")
        assert refused.value.code == "SCHEMA_UNKNOWN_FIELD"
        assert list(refused.value.details["proposal"]["add_fields"]) == ["sensitivity"]
        assert [row["ref"] for row in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_record_field_a_queued_revision_declares_is_queued_behind_it_and_saved(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The queued revision adds the field before the append replays, so refusing the field at once would be wrong."""
    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    lifecycle = _send(record, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    manifest_text = (vault / collection).read_text(encoding="utf-8").replace(
        "    exact_text:\n", "    mystery:\n      type: string\n    exact_text:\n", 1)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(record, vault, {"action": "revise", "collection": collection, "manifest_text": manifest_text,
                                     **lifecycle, "why": "declare a mystery field"}, scope="principal:session-b")
    assert revision["state"] == "queued"
    append = {"action": "append", "collection": collection, "why": "record an entry",
              "item": {**ledger_item(), "mystery": "now declared"}}
    receipt = _send(record, vault, append, scope="principal:session-c")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


def test_an_undeclared_record_value_is_refused_while_an_edit_of_an_ordinary_note_is_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: any queued note edit hid the declared-value check, so a record that its collection refuses was
    accepted as queued and refused only at its replay, after the agent had told the person it was saved."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        edit = _send(_command("edit_memory"), vault, {
            "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md", "why": "tighten wording",
            "operation": {"kind": "replace_string", "old_string": "The flag is the throttle",
                          "new_string": "The flag is the only throttle"},
        })
    try:
        assert edit["state"] == "queued", edit
        with pytest.raises(OpError) as refused:
            _send(_command("record_memory"), vault, _status_call(collection, "append", "resolved"),
                  scope="principal:session-b")
        assert refused.value.code == "SCHEMA_ENUM"
        assert refused.value.details["field"] == "status"
        assert [row["ref"] for row in _queue_listing(vault)] == [edit["queued_write"]["ref"]]
    finally:
        paused.set()
    _wait_for_state(vault, edit["queued_write"]["ref"], "applied")


def test_a_refusal_that_kept_its_input_does_not_make_the_next_one_queue(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a kept row looked like a save that may change a declaration, so the second refusal of the same
    undeclared value queued instead of refusing."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    call = _status_call(collection, "append", "resolved")
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        for _ in range(2):
            with pytest.raises(OpError) as refused:
                _send(_command("record_memory"), vault, call, scope="principal:session-b")
            assert refused.value.code == "SCHEMA_ENUM"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


_BATCH_SOURCE = "Knowledge Base/Sources/Books/2026-05-03-elimination-diet.md"


def _queue_a_batch(vault: Path, holder, collection: str, rows: list[dict]) -> str:
    """Queue one `bulk_upsert` of `rows` under `on_reject: skip` behind a held boundary; return its reference."""
    record = _command("record_memory")
    snapshot = _send(record, vault, {"action": "inspect", "collection": collection})["snapshot"]
    with _Hold(holder, vault):
        receipt = _send(record, vault, {
            "action": "bulk_upsert", "collection": collection, "rows": rows, "on_reject": "skip",
            "source": _BATCH_SOURCE, "why": "record a batch of entries", "expected_container_hash": snapshot,
        })
    assert receipt["state"] == "queued", receipt
    return receipt["queued_write"]["ref"]


def test_a_bulk_write_with_malformed_rows_behind_the_queue_is_refused_at_once_and_never_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: bare rows and rows with no source were queued, and the replay rejected every row only after the
    vault freed up. A direct call keeps the writer's report of each row."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    record = _command("record_memory")
    snapshot = _send(record, vault, {"action": "inspect", "collection": collection})["snapshot"]
    plain = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A busy vault must not lose a save",
    }
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(_command("observe_memory"), vault, plain)
    rows = [ledger_item(slug="entry-0"), {"item": ledger_item(slug="entry-1")}, {"item": ledger_item(slug="entry-2")}]
    bare = {"action": "bulk_upsert", "collection": collection, "rows": rows, "why": "record a batch of entries",
            "expected_container_hash": snapshot}
    with pytest.raises(OpError, match=r"3 of 3 rows would be rejected .*INVALID_BULK_ROW: rows 0, row 0: ") as refused:
        _send(record, vault, bare, scope="principal:session-b")
    # A flat row names its own fields to move inside "item", and the missing source is named with it.
    message = refused.value.message
    assert 'the row has no "item": put its fields (' in message and "SOURCE_REQUIRED: rows 1, 2, row 1: " in message
    assert "neither the rows nor the batch name a source" in message
    # Past what any writer takes; a file collection's lower limit is its writer's to refuse.
    with pytest.raises(OpError) as oversized:
        _send(record, vault, {**bare, "rows": rows * 167}, scope="principal:session-b")
    assert (oversized.value.code, oversized.value.details["maximum"]) == ("BULK_UPSERT_TOO_MANY_ROWS", 500)
    assert [item["ref"] for item in _queue_listing(vault)] == [first["queued_write"]["ref"]]
    paused.set()
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    _wait_for_drainer_recount(vault)
    # Sent directly, with nothing queued, the same rows keep the writer's report of every row.
    direct = _send(record, vault, bare, scope="principal:session-c")
    assert direct["committed"] is False
    assert [row["code"] for row in direct["rows"]] == ["INVALID_BULK_ROW", "SOURCE_REQUIRED", "SOURCE_REQUIRED"]
    assert 'the row has no "item": put its fields (' in direct["rows"][0]["message"]


def test_a_queued_batch_that_skips_a_refused_row_fails_naming_it_and_keeps_every_row(
    vault: Path, managers, drainer,
) -> None:
    """Defect: the batch stored its accepted row and settled as applied with its arguments dropped, so the refused
    row's content was gone and nothing named it to send again."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    rows = [{"item": ledger_item(slug="kept-note", status="draft")},
            {"item": ledger_item(slug="refused-note", status="resolved")}]
    ref = _queue_a_batch(vault, holder, collection, rows)
    failed = _wait_for_state(vault, ref, "failed")
    assert (failed["error"]["code"], failed["error"]["committed"]) == ("SAVE_INCOMPLETE", True)
    assert failed["error"]["unapplied"] == {"count": 1, "positions": [1]}
    assert failed["error"]["rows"][1]["outcome"] == "rejected"
    assert failed["arguments"]["rows"] == rows
    assert write_intake.read(vault, ref=ref)["user_summary"].startswith("Partly saved: 1 of 2 rows was not saved.")
    # The next reply calls no save lost that stored a part: a person would send all of it once more.
    with request_scope(local_owner_principal(surface="mcp")):
        block = write_intake._pending_unsettled(vault, write_intake._unsettled_scopes(local_owner_principal(surface="mcp")))
    assert [(save["ref"], save.get("incomplete")) for save in block["saves"]] == [(ref, True)]
    for said in (block["summary"], block[write_intake._SPOKEN]):
        assert "not confirmed" in said and "not saved" not in said, said


def test_a_queued_batch_whose_result_was_lost_keeps_every_row_when_its_retry_resumes_from_the_receipt(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the batch skipped a row and then lost its result before the claim kept it. The drainer's retry resumed
    from the commit receipt, which omits the skipped rows, so the batch settled as applied with its rows dropped."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    rows = [{"item": ledger_item(slug="kept-note", status="draft")},
            {"item": ledger_item(slug="refused-note", status="resolved")}]
    persist = writer_lease.IdempotencyStore._persist_canonically_committed  # noqa: SLF001
    lost = []

    def lose_the_replay_result(self, *args, **kwargs):
        if not lost and write_intake._REPLAY.get() is not None:  # noqa: SLF001 - only the drainer's replay
            lost.append(True)
            raise sqlite3.OperationalError("disk I/O error")
        return persist(self, *args, **kwargs)

    monkeypatch.setattr(writer_lease.IdempotencyStore, "_persist_canonically_committed", lose_the_replay_result)

    failed = _wait_for_state(vault, _queue_a_batch(vault, holder, collection, rows), "failed")

    assert lost == [True]
    assert failed["arguments"]["rows"] == rows


def test_a_queued_batch_whose_reply_outgrows_the_receipt_still_names_its_refused_rows(
    vault: Path, managers, drainer,
) -> None:
    """Defect: past the receipt's outcome budget only the reply's top-level values stayed, so the per-row list that
    named the refused rows vanished from the receipt."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    # Each refused row names every field the collection does not declare, so the reply outgrows the budget.
    undeclared = {f"undeclared_{'x' * 100}_{number}": "value" for number in range(8)}
    rows = [{"item": ledger_item(slug="kept-note")}] + [
        {"item": ledger_item(slug=f"refused-note-{number}", **undeclared)} for number in range(30)]
    ref = _queue_a_batch(vault, holder, collection, rows)
    failed = _wait_for_state(vault, ref, "failed")
    assert "rows" not in failed["error"]
    assert failed["error"]["unapplied"] == {"count": 30, "positions": list(range(1, 31))}
    assert len(failed["arguments"]["rows"]) == 31


@pytest.mark.parametrize("stale", [False, True], ids=["current-guard", "stale-guard"])
def test_a_busy_file_record_edit_with_an_empty_queue_checks_the_writer_order(
    vault: Path, managers, drainer, stale: bool,
) -> None:
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    guards, _ = _record_a_draft_entry(vault, collection)
    if stale:
        guards["expected_item_version"] = "0" * 64
    call = _status_call(collection, "update", "resolved", **guards)
    record = _command("record_memory")
    with pytest.raises(OpError) as direct:
        _send(record, vault, call)
    assert direct.value.code == ("STALE_RECORD" if stale else "SCHEMA_ENUM")
    with _Hold(holder, vault):
        if not stale:
            with pytest.raises(OpError) as busy:
                _send(record, vault, call, scope="principal:session-b")
            assert (busy.value.code, busy.value.message, busy.value.remediation) == (
            direct.value.code, direct.value.message, direct.value.remediation)
            assert _queue_listing(vault) == []
            return
        receipt = _send(record, vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued"
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert (failed["error"]["code"], failed["error"]["message"]) == (direct.value.code, direct.value.message)


def test_a_busy_record_edit_keeps_its_guard_order_after_an_earlier_append(
    vault: Path, managers, drainer,
) -> None:
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    guards, _ = _record_a_draft_entry(vault, collection)
    record = _command("record_memory")
    edit = _status_call(collection, "update", "resolved", **guards)
    with _Hold(holder, vault):
        first = _send(record, vault, _status_call(collection, "append", "draft", slug="another-note"))
        later = _send(record, vault, edit, scope="principal:session-b")
        assert first["state"] == later["state"] == "queued"
    _wait_for_state(vault, first["queued_write"]["ref"], "applied")
    failed = _wait_for_state(vault, later["queued_write"]["ref"], "failed")
    # The terminal row can be visible before the drainer clears its backlog count.
    # A call without a retry identity exercises the direct refusal in that window.
    with pytest.raises(OpError) as direct:
        _send(record, vault, edit, scope=None)
    assert direct.value.code == "STALE_RECORD"
    assert (failed["error"]["code"], failed["error"]["message"]) == (direct.value.code, direct.value.message)


def test_a_record_edit_queues_when_another_save_enters_during_its_proof(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import MappingProxyType

    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    guards, _ = _record_a_draft_entry(vault, collection)
    record = _command("record_memory")
    earlier: dict = {}
    read = commands._DECLARED_VALUE_REFUSALS["record_memory"]

    def read_and_admit(root, arguments, budget):
        refusal = read(root, arguments, budget)
        if arguments["action"] == "update":
            assert refusal is not None and refusal.code == "SCHEMA_ENUM"
            append = _status_call(collection, "append", "draft", slug="another-note")
            sender = threading.Thread(target=lambda: earlier.update(_send(record, vault, append)))
            sender.start()
            sender.join(_LAND_SECONDS)
            assert earlier["state"] == "queued"
        return refusal

    monkeypatch.setattr(commands, "_DECLARED_VALUE_REFUSALS",
                        MappingProxyType({**commands._DECLARED_VALUE_REFUSALS, "record_memory": read_and_admit}))
    monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", _LAND_SECONDS)
    with _Hold(holder, vault):
        assert write_intake.read(vault)["items"] == []
        later = _send(record, vault, _status_call(collection, "update", "resolved", **guards),
                      scope="principal:session-b")
        assert later["state"] == "queued"
    _wait_for_state(vault, earlier["queued_write"]["ref"], "applied")
    failed = _wait_for_state(vault, later["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "STALE_RECORD"


@pytest.mark.parametrize("stat_allowance", [2, 10], ids=["capture", "recheck"])
def test_busy_file_update_stops_a_directory_census_at_its_deadline(
    vault: Path, monkeypatch: pytest.MonkeyPatch, stat_allowance: int,
) -> None:
    collection = _ledger_declaring_a_status(vault)
    entries = (vault / collection).parent / "Entries"
    for index in range(8):
        (entries / f"budget-item-{index}.txt").touch()
    inspected = 0

    def count_item_stat(read):
        def stat_item(path, *args, **kwargs):
            nonlocal inspected
            if isinstance(path, (str, Path)) and Path(path).name.startswith("budget-item-"):
                inspected += 1
            return read(path, *args, **kwargs)

        return stat_item

    class CensusBudget(request_budget.RequestBudget):
        def remaining(self) -> float:
            return 0.0 if inspected >= stat_allowance else self.seconds

    monkeypatch.setattr(os, "stat", count_item_stat(os.stat))
    monkeypatch.setattr(os, "lstat", count_item_stat(os.lstat))
    call = _status_call(collection, "update", "resolved", item_key="a9e7b9e3-38a8-4b5d-90e7-9b68946db899")
    with request_scope(local_owner_principal(surface="mcp")):
        refusal = value_refusal(vault, call, CensusBudget(seconds=0.5))

    assert refusal is None
    assert inspected == stat_allowance


_PLANNING_COLLECTION_PATH = "Knowledge Base/Planning/Work/_collection.md"


def _planning_collection(vault: Path) -> str:
    """A Planning collection whose statuses are the shipped Planning values, and which declares an `effort`."""
    manifest = planning_manifest().replace(
        "    parent:\n      type: string\n", "    parent:\n      type: string\n    effort:\n      type: enum\n"
        "      enum: [small, large]\n")
    _send(_command("plan_memory"), vault, {"action": "create", "manifest_path": _PLANNING_COLLECTION_PATH,
                                           "manifest_text": manifest, "why": "plan the work"})
    return _PLANNING_COLLECTION_PATH


def test_a_file_plan_add_with_an_undeclared_value_queues_and_its_replay_refuses_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file-backed save leaves the commit's collection checks to the replay."""
    _writer, holder = managers
    plan = _command("plan_memory")
    collection = _planning_collection(vault)
    call = {
        "action": "add", "collection": collection, "why": "plan the release",
        "item": {"title": "Ship the release", "kind": "outcome", "status": "active",
                 "commitment": "committed", "horizon": "week", "effort": "medium"},
    }
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    receipt = _send(plan, vault, call, scope="principal:session-b")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, first, "applied")
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        plan_memory(vault, **call)
    assert direct.value.code == "SCHEMA_ENUM"
    assert (failed["error"]["code"], failed["error"]["message"]) == (direct.value.code, direct.value.message)


def _file_plan_update(vault: Path, changes: dict) -> tuple[str, dict]:
    """A file-backed Planning collection holding one item, and an update of that item by its plan id and guards."""
    collection = _planning_collection(vault)
    plan = _command("plan_memory")
    _send(plan, vault, {"action": "add", "collection": collection, "why": "plan the release",
                        "item": {"title": "Ship the release", "kind": "outcome", "status": "active",
                                 "commitment": "committed", "horizon": "week"}})
    view = _send(plan, vault, {"action": "query", "collection": collection})
    (row,) = view["rows"]
    return collection, {
        "action": "update", "collection": collection, "plan_id": row["plan_id"], "changes": changes,
        "expected_container_hash": view["snapshot"], "expected_item_version": row["item_version"],
        "why": "correct the plan"}


@pytest.mark.parametrize("changes", [{"mystery": "x"}, {"title": None}, {"window_start": None}],
                         ids=["undeclared-field", "required-field-deleted", "window-field-deleted"])
def test_a_busy_file_plan_update_with_a_field_its_plan_refuses_is_refused_at_the_call_as_a_direct_one_is(
    vault, managers, drainer, monkeypatch, changes,
):
    """Defect: a file-backed Planning update was queued for its replay to refuse an undeclared or required field,
    and its refusal gave the resend remediation where the direct call gives the code's own."""
    _, holder = managers
    collection, call = _file_plan_update(vault, changes)
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        plan_memory(vault, **call)
    assert direct.value.code == "INVALID_PLAN"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        busy = _refused_before_queueing(vault, "plan_memory", call, first=first)
        assert (busy.code, busy.message, busy.remediation) == (
            direct.value.code, direct.value.message, direct.value.remediation)
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_busy_file_plan_update_with_an_undeclared_field_queues_where_the_snapshot_checks_are_off(
    vault, managers, drainer, monkeypatch,
):
    """A Cloud cell holds the checks that refuse before queueing until its switch is on, so its replay refuses."""
    _, holder = managers
    _, call = _file_plan_update(vault, {"mystery": "not declared"})
    monkeypatch.setattr(write_intake_kept, "person_parts_on", lambda: False)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    receipt = _send(_command("plan_memory"), vault, call, scope="principal:session-b")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, first, "applied")
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert failed["error"]["message"] == "changes include an undeclared field"


def test_a_busy_file_plan_update_with_a_field_a_queued_revision_declares_still_queues(
    vault, managers, drainer, monkeypatch,
):
    """The queued revision declares the field before the update replays, so refusing it at once would be wrong."""
    _, holder = managers
    collection, call = _file_plan_update(vault, {"mystery": "now declared"})
    plan = _command("plan_memory")
    lifecycle = _send(plan, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    manifest_text = (vault / collection).read_text(encoding="utf-8").replace(
        "    parent:\n      type: string\n", "    parent:\n      type: string\n    mystery:\n      type: string\n", 1)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(plan, vault, {"action": "revise", "collection": collection, "manifest_text": manifest_text,
                                   **lifecycle, "why": "declare a mystery field"}, scope="principal:session-b")
    assert revision["state"] == "queued"
    receipt = _send(plan, vault, call, scope="principal:session-c")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, revision["queued_write"]["ref"], "applied")
    # The revision moves the plan's container hash, so the update's guards are stale; its field is no longer refused.
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "STALE_PLAN_CONTAINER"


def _file_plan_add_with(collection: str, **extra: str) -> dict:
    return {
        "action": "add", "collection": collection, "why": "plan the release",
        "item": {"title": "Ship the release", "kind": "outcome", "status": "active", "commitment": "committed",
                 "horizon": "week", **extra},
    }


def test_a_busy_file_plan_add_with_a_field_its_plan_does_not_declare_is_refused_at_the_call_as_a_direct_one_is(
    vault, managers, drainer, monkeypatch,
):
    """Defect: a file-backed Planning add of an undeclared field was queued for its replay to refuse, though no
    queued save declares the field. The busy call carries the direct call's code, message and remediation."""
    _, holder = managers
    call = _file_plan_add_with(_planning_collection(vault), mystery="not declared")
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        plan_memory(vault, **call)
    assert direct.value.code == "SCHEMA_UNKNOWN_FIELD"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        busy = _refused_before_queueing(vault, "plan_memory", call, first=first)
        assert (busy.code, busy.message, busy.remediation) == (
            direct.value.code, direct.value.message, direct.value.remediation)
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_busy_file_plan_add_with_a_field_a_queued_revision_declares_still_queues_and_is_saved(
    vault, managers, drainer, monkeypatch,
):
    """The queued revision declares the field before the add replays, so refusing it at once would be wrong."""
    _, holder = managers
    collection = _planning_collection(vault)
    plan = _command("plan_memory")
    lifecycle = _send(plan, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    manifest_text = (vault / collection).read_text(encoding="utf-8").replace(
        "    parent:\n      type: string\n", "    parent:\n      type: string\n    mystery:\n      type: string\n", 1)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(plan, vault, {"action": "revise", "collection": collection, "manifest_text": manifest_text,
                                   **lifecycle, "why": "declare a mystery field"}, scope="principal:session-b")
    assert revision["state"] == "queued"
    receipt = _send(plan, vault, _file_plan_add_with(collection, mystery="now declared"),
                    scope="principal:session-c")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, revision["queued_write"]["ref"], "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


def test_a_busy_file_plan_add_with_an_undeclared_field_queues_where_the_snapshot_checks_are_off(
    vault, managers, drainer, monkeypatch,
):
    """A Cloud cell holds the checks that refuse before queueing until its switch is on, so its replay refuses."""
    _, holder = managers
    call = _file_plan_add_with(_planning_collection(vault), mystery="not declared")
    monkeypatch.setattr(write_intake_kept, "person_parts_on", lambda: False)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    receipt = _send(_command("plan_memory"), vault, call, scope="principal:session-b")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, first, "applied")
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "SCHEMA_UNKNOWN_FIELD"


def _ledger_entry_edit_by_id(vault: Path, **changes: str) -> dict:
    """A file-backed ledger holding one draft entry, and an edit of that entry by its row id."""
    collection = _ledger_declaring_a_status(vault)
    _guards, item_id = _record_a_draft_entry(vault, collection)
    return {"action": "update", "collection": collection, "item_id": item_id, "changes": changes,
            "why": "correct the entry"}


def test_a_busy_file_record_edit_by_id_with_an_undeclared_field_is_refused_at_the_call_as_a_direct_one_is(
    vault, managers, drainer, monkeypatch,
):
    """Defect: an edit by row id of a file-backed collection was queued for its replay to refuse a field that the
    collection does not declare. The busy call carries the direct call's code, message and remediation, and
    its `retry_with new_fields`; only the held candidate is the direct call's alone."""
    _, holder = managers
    call = _ledger_entry_edit_by_id(vault, mystery="not declared")
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        commands.op_record_memory(vault, **call)
    assert direct.value.code == "SCHEMA_UNKNOWN_FIELD"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        busy = _refused_before_queueing(vault, "record_memory", call, first=first)
        assert (busy.code, busy.message, busy.remediation) == (
            direct.value.code, direct.value.message, direct.value.remediation)
        assert busy.details["retry_with"] == {"new_fields": ["mystery"]}
        assert busy.details["field"] == direct.value.details["field"]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_busy_file_record_edit_that_deletes_a_field_is_checked_as_its_save_merges_it(
    vault, managers, drainer, monkeypatch,
):
    """The busy check reads the row as the edit leaves it, with the fields it deletes removed, as the edit's own save
    does: an edit that deletes a required field is refused at the call as the direct one is, and one that deletes an
    optional field beside a change queues and is saved."""
    _, holder = managers
    collection = _ledger_declaring_a_status(vault)
    guards, _item_id = _record_a_draft_entry(vault, collection)
    call = {"action": "update", "collection": collection, **guards, "changes": {"word_count": 50},
            "delete_fields": ["exact_text"], "why": "drop the text"}
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        commands.op_record_memory(vault, **call)
    assert (direct.value.code, direct.value.details["field"]) == ("INVALID_RECORD_CHANGES", "exact_text")
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        busy = _refused_before_queueing(vault, "record_memory", call, first=first)
        assert (busy.code, busy.message) == (direct.value.code, direct.value.message)
        receipt = _send(_command("record_memory"), vault, {**call, "delete_fields": ["published_at"]},
                        scope="principal:session-c")
        assert receipt["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    (row,) = _send(_command("record_memory"), vault, {"action": "query", "collection": collection})["rows"]
    assert row["word_count"] == 50 and row.get("published_at") is None


def test_a_busy_file_record_edit_by_id_with_a_field_a_queued_revision_declares_still_queues_and_is_saved(
    vault, managers, drainer, monkeypatch,
):
    """The queued revision declares the field before the edit replays, so refusing it at once would be wrong."""
    _, holder = managers
    call = _ledger_entry_edit_by_id(vault, mystery="now declared")
    record = _command("record_memory")
    collection = call["collection"]
    lifecycle = _send(record, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    manifest_text = (vault / collection).read_text(encoding="utf-8").replace(
        "    exact_text:\n", "    mystery:\n      type: string\n    exact_text:\n", 1)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(record, vault, {"action": "revise", "collection": collection, "manifest_text": manifest_text,
                                     **lifecycle, "why": "declare a mystery field"}, scope="principal:session-b")
    assert revision["state"] == "queued"
    receipt = _send(record, vault, call, scope="principal:session-c")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["mystery"] == "now declared"


def test_a_busy_file_record_edit_by_id_with_an_undeclared_field_queues_where_the_snapshot_checks_are_off(
    vault, managers, drainer, monkeypatch,
):
    """A Cloud cell holds the checks that refuse before queueing until its switch is on, so its replay refuses."""
    _, holder = managers
    call = _ledger_entry_edit_by_id(vault, mystery="not declared")
    monkeypatch.setattr(write_intake_kept, "person_parts_on", lambda: False)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    receipt = _send(_command("record_memory"), vault, call, scope="principal:session-b")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, first, "applied")
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "SCHEMA_UNKNOWN_FIELD"


@pytest.mark.parametrize(
    "revision_is", ["open-through-the-read", "queued-during-the-read", "open-at-the-mark-and-applied-during-the-read"])
def test_a_record_value_a_revision_declares_while_the_intake_reads_the_old_manifest_is_queued_and_saved(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, revision_is: str
) -> None:
    """Defect: the intake read the manifest, then looked for an open queued revision. A revision that committed
    between the two reads was no longer open, so the add was refused with the old options although it was valid.
    The revision is still open after the read, or is accepted and applied during it, or is open when the queue is
    marked and applied during the read."""
    from types import MappingProxyType

    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    lifecycle = _send(record, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    revise = {"action": "revise", "collection": collection, **lifecycle, "why": "declare a resolved status",
              "manifest_text": (vault / collection).read_text(encoding="utf-8").replace(
                  "[draft, published]", "[draft, published, resolved]")}
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision: dict = {}
    if revision_is != "queued-during-the-read":
        revision.update(_send(record, vault, revise, scope="principal:session-b"))

    def commit_the_revision():
        if not revision:
            sender = threading.Thread(target=lambda: revision.update(
                _send(record, vault, revise, scope="principal:session-b")))
            sender.start()
            sender.join(_LAND_SECONDS)
        paused.set()
        _wait_for_state(vault, revision["queued_write"]["ref"], "applied")

    read_the_declaration = commands._DECLARED_VALUE_REFUSALS["record_memory"]

    def read_then_commit(vault_root, arguments, budget):
        refusal = read_the_declaration(vault_root, arguments, budget)
        if arguments.get("action") == "append" and revision_is != "open-through-the-read":
            commit_the_revision()
        return refusal

    monkeypatch.setattr(commands, "_DECLARED_VALUE_REFUSALS",
                        MappingProxyType({**commands._DECLARED_VALUE_REFUSALS, "record_memory": read_then_commit}))
    monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", _LAND_SECONDS)  # the budget must not hide the race
    add = _send(record, vault, _status_call(collection, "append", "resolved"), scope="principal:session-c")
    assert add["state"] == "queued"
    paused.set()
    _wait_for_state(vault, add["queued_write"]["ref"], "applied")
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["status"] == "resolved"


def test_a_record_value_is_still_refused_when_an_ordinary_queued_save_applies_during_the_read(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: any Records save that applied between the two reads counted as a possible declaration change, because
    an applied save keeps no arguments. An ordinary append declares nothing, so the value it cannot carry is refused."""
    from types import MappingProxyType

    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    ordinary = _send(record, vault, _status_call(collection, "append", "published", slug="ship-the-patch"), scope="principal:session-b")
    assert ordinary["state"] == "queued"
    read_the_declaration = commands._DECLARED_VALUE_REFUSALS["record_memory"]

    def read_then_apply(vault_root, arguments, budget):
        refusal = read_the_declaration(vault_root, arguments, budget)
        paused.set()
        _wait_for_state(vault, ordinary["queued_write"]["ref"], "applied")
        return refusal

    monkeypatch.setattr(commands, "_DECLARED_VALUE_REFUSALS",
                        MappingProxyType({**commands._DECLARED_VALUE_REFUSALS, "record_memory": read_then_apply}))
    monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", _LAND_SECONDS)
    with pytest.raises(OpError) as refused:
        _send(record, vault, _status_call(collection, "append", "resolved"), scope="principal:session-c")
    assert refused.value.code == "SCHEMA_ENUM"
    assert _queue_listing(vault) == []


def _drop_the_declaration_marker(vault: Path) -> None:
    """Make the intake store one from before `declaration_change`."""
    with write_intake._write(vault) as conn:
        conn.execute("DROP TRIGGER intake_declaration_on_insert")
        conn.execute("DROP TRIGGER intake_declaration_on_move")
        conn.execute("DROP TABLE intake_declaration_state")
        conn.execute("ALTER TABLE intake DROP COLUMN declaration_change")


@pytest.mark.parametrize("upgraded", ["by-an-earlier-save", "during-the-read"])
def test_a_store_from_before_the_declaration_marker_keeps_a_save_behind_its_open_revision_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, upgraded: str
) -> None:
    """The upgrade leaves each save that the store already holds unclassified, which counts as a possible change,
    so the queued revision still queues the add, whether the store was upgraded before the check or during its
    read, after the revision applied."""
    from types import MappingProxyType

    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    lifecycle = _send(record, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    revise = {"action": "revise", "collection": collection, **lifecycle, "why": "declare a resolved status",
              "manifest_text": (vault / collection).read_text(encoding="utf-8").replace(
                  "[draft, published]", "[draft, published, resolved]")}
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(record, vault, revise, scope="principal:session-b")
    assert revision["state"] == "queued"
    _drop_the_declaration_marker(vault)
    if upgraded == "by-an-earlier-save":
        earlier = _send(record, vault, _status_call(collection, "append", "published", slug="ship-the-patch"), scope="principal:session-d")
        assert earlier["state"] == "queued"
    else:
        read_the_declaration = commands._DECLARED_VALUE_REFUSALS["record_memory"]

        def read_then_upgrade(vault_root, arguments, budget):
            refusal = read_the_declaration(vault_root, arguments, budget)
            paused.set()
            _wait_for_state(vault, revision["queued_write"]["ref"], "applied")
            with write_intake._write(vault) as conn:  # as another save's acceptance upgrades it
                write_intake._add_declaration_marker(conn)
            return refusal

        monkeypatch.setattr(commands, "_DECLARED_VALUE_REFUSALS",
                            MappingProxyType({**commands._DECLARED_VALUE_REFUSALS, "record_memory": read_then_upgrade}))
        monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", _LAND_SECONDS)
    add = _send(record, vault, _status_call(collection, "append", "resolved"), scope="principal:session-c")
    assert add["state"] == "queued"
    paused.set()
    _wait_for_state(vault, add["queued_write"]["ref"], "applied")
    rows = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert [row["status"] for row in rows if row["slug"] == ledger_item()["slug"]] == ["resolved"]


def _store_again_as_a_writer_without_the_marker(vault: Path, ref: str) -> None:
    """Store the queued save `ref` again as an earlier release's acceptance stores a save: its INSERT names these
    columns and leaves out `declaration_change`, as after a rollback."""
    columns = ("id", "origin", "origin_ttl", "command", "arguments", "principal", "surface", "state",
               "accepted_at", "updated_at", "next_attempt_at", "error_code")
    intake_id = ref.removeprefix(write_intake.REF_PREFIX)
    with write_intake._write(vault) as conn:
        row = conn.execute("SELECT * FROM intake WHERE id = ?", (intake_id,)).fetchone()
        conn.execute("DELETE FROM intake WHERE id = ?", (intake_id,))
        conn.execute(f"INSERT INTO intake ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                     [row[name] for name in columns])


def test_a_revision_that_an_earlier_release_queues_still_queues_a_save_with_the_value_it_declares(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: after a rollback, an earlier release queued a revision without the marker, the store gave it 0, and a
    busy add with the value that the revision declares was refused. A save that no acceptance classified counts."""
    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    lifecycle = _send(record, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(record, vault, {
        "action": "revise", "collection": collection, **lifecycle, "why": "declare a resolved status",
        "manifest_text": (vault / collection).read_text(encoding="utf-8").replace("[draft, published]", "[draft, published, resolved]"),
    }, scope="principal:session-b")
    assert revision["state"] == "queued"
    _store_again_as_a_writer_without_the_marker(vault, revision["queued_write"]["ref"])
    add = _send(record, vault, _status_call(collection, "append", "resolved"), scope="principal:session-c")
    assert add["state"] == "queued"
    paused.set()
    _wait_for_state(vault, add["queued_write"]["ref"], "applied")
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["status"] == "resolved"


def test_a_store_from_an_earlier_marker_build_keeps_a_save_behind_its_open_revision_queued(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: an unreleased build stored its marker in a column that defaults to 0. An earlier release queued a
    revision there, so its marker read 0, and a busy add with the value that the revision declares was refused. The
    marker now has a column of its own, which starts NULL on every save that the store already holds."""
    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    lifecycle = _send(record, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(record, vault, {
        "action": "revise", "collection": collection, **lifecycle, "why": "declare a resolved status",
        "manifest_text": (vault / collection).read_text(encoding="utf-8").replace("[draft, published]", "[draft, published, resolved]"),
    }, scope="principal:session-b")
    assert revision["state"] == "queued"
    _drop_the_declaration_marker(vault)
    with write_intake._write(vault) as conn:  # the unreleased build's marker
        conn.execute("ALTER TABLE intake ADD COLUMN may_change_declaration INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX intake_declaration ON intake(seq) WHERE may_change_declaration = 1")
    _store_again_as_a_writer_without_the_marker(vault, revision["queued_write"]["ref"])
    earlier = _send(record, vault, _status_call(collection, "append", "published", slug="ship-the-patch"), scope="principal:session-d")
    assert earlier["state"] == "queued"
    add = _send(record, vault, _status_call(collection, "append", "resolved"), scope="principal:session-c")
    assert add["state"] == "queued"
    paused.set()
    _wait_for_state(vault, add["queued_write"]["ref"], "applied")
    rows = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert [row["status"] for row in rows if row["slug"] == ledger_item()["slug"]] == ["resolved"]


def test_a_store_from_before_the_declaration_marker_upgrades_without_reading_its_queued_saves(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the upgrade loaded and decoded every open save inside the write transaction, up to 4 MiB each, so the
    first busy save after it could run the serving process out of memory. The upgrade reads no queued save."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05)
    long_text = "x" * (2 << 20)
    with _Hold(holder, vault):
        for number in range(4):
            receipt = _send(_command("record_memory"), vault, {
                "action": "append", "collection": collection, "why": "record a long entry",
                "item": ledger_item(slug=f"long-note-{number}", exact_text=long_text),
            }, scope=f"principal:session-{number}")
            assert receipt["state"] == "queued"
    _drop_the_declaration_marker(vault)
    tracemalloc.start()
    try:
        receipt = _send(_command("record_memory"), vault, _status_call(collection, "append", "published"),
                        scope="principal:session-b")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert receipt["state"] == "queued"
    assert peak < len(long_text), f"the upgrade held {peak} bytes while 4 saves of {len(long_text)} bytes waited"


def test_declaration_marker_upgrade_does_fixed_work_on_a_longer_intake_history() -> None:
    """The first busy save after upgrade must not scan or sort the old queue while holding its write lock."""
    import sqlite3
    from contextlib import closing

    def migration_steps(rows: int) -> int:
        steps = 0

        def count() -> int:
            nonlocal steps
            steps += 1
            return 0

        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE intake (seq INTEGER PRIMARY KEY AUTOINCREMENT, arguments TEXT)")
            conn.executemany("INSERT INTO intake (arguments) VALUES ('{}')", [() for _ in range(rows)])
            conn.set_progress_handler(count, 1)
            write_intake._add_declaration_marker(conn)
        return steps

    assert migration_steps(30) == migration_steps(30_000)


class _CountedQueueReads:
    """An intake connection that counts the SQLite steps of each query that a progress handler bounds."""

    def __init__(self, conn, steps: list[int]) -> None:
        self._conn, self._steps = conn, steps

    def set_progress_handler(self, handler, _every: int) -> None:
        def count() -> int:
            self._steps[0] += 1
            return handler()

        self._conn.set_progress_handler(count, 1)

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


def test_a_busy_save_reads_no_more_of_the_queue_behind_a_longer_backlog(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a busy save with a valid value scanned every open save before it read the declaration, and a refusal
    still read every open save after it, so the cost of a busy save grew with the queue exactly while the vault was
    busy. Each look at the queue is a seek, for a valid value and for a refusal alike. A save reply also names up to
    `_UNSETTLED_LIMIT` earlier saves, so both measurements stand behind a backlog that already fills that list."""
    from contextlib import contextmanager

    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)

    def queue_backlog(numbers: range) -> None:
        for number in numbers:
            _send(record, vault, _status_call(collection, "append", "draft", slug=f"backlog-{number}"), scope="principal:session-c")
        # A save still inside the intake wait is counted row by row; past it, every reply reads the same rows.
        time.sleep(write_intake.intake_wait_seconds() + 0.1)

    limit = write_intake._UNSETTLED_LIMIT
    queue_backlog(range(limit))
    steps = [0]
    real_store = write_intake._store

    @contextmanager
    def counted_store(vault_root, **options):
        with real_store(vault_root, **options) as conn:
            yield _CountedQueueReads(conn, steps) if options.get("mode") == "read" else conn

    monkeypatch.setattr(write_intake, "_store", counted_store)

    def queue_reads_of_a_valid_append(slug: str) -> int:
        steps[0] = 0
        # The measured save must count as old in both replies, regardless of runner timing.
        with monkeypatch.context() as measured:
            measured.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0")
            receipt = _send(record, vault, _status_call(collection, "append", "draft", slug=slug), scope="principal:session-b")
        assert receipt["state"] == "queued"
        assert len(_unsettled_refs(receipt)) == limit
        return steps[0]

    def queue_reads_of_a_refused_append() -> int:
        steps[0] = 0
        with pytest.raises(OpError) as refused:
            _send(record, vault, _status_call(collection, "append", "resolved", slug="ship-the-fix"), scope="principal:session-d")
        assert refused.value.code == "SCHEMA_ENUM"
        return steps[0]

    # A refused save keeps its input as a row of its own scope. The first one adds that scope to the receipt counts,
    # which a reply reads, so it comes before both measurements: they compare queue length alone. Its row then leaves
    # the intake wait, as the backlog's rows do, so neither measurement counts it row by row.
    queue_reads_of_a_refused_append()
    time.sleep(write_intake.intake_wait_seconds() + 0.1)
    behind_short = queue_reads_of_a_valid_append("ship-the-release")
    refused_behind_short = queue_reads_of_a_refused_append()
    queue_backlog(range(limit, limit + 25))
    assert len(_queue_listing(vault)) == limit + 27
    assert queue_reads_of_a_valid_append("ship-the-patch") == behind_short
    assert queue_reads_of_a_refused_append() == refused_behind_short


def test_the_unsettled_block_reads_no_stored_arguments_and_no_more_behind_a_longer_failed_backlog(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: every recall with a failure parsed up to five stored argument blobs, each up to 4 MiB, for titles."""
    _writer, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    remember = _command("remember")

    def fail_saves(numbers: range) -> None:
        with _Hold(holder, vault):
            for number in numbers:
                _send(remember, vault, _remember_kwargs(vault, number))
        for _ in numbers:
            write_intake._finish_failed(vault, claim_head(vault), "FIXTURE_REFUSAL", {"committed": False})

    limit = write_intake._UNSETTLED_LIMIT
    # The block reads up to `_AGE_SCAN` failed saves a scope to leave out week-old ones, so its cost grows only up to
    # that bound. Both backlogs below pass it, so they must cost the same.
    monkeypatch.setattr(write_intake_notice, "_AGE_SCAN", limit)
    fail_saves(range(100, 100 + limit))
    steps, columns_read = [0], set()
    real_store = write_intake._store

    def note_reads(action, table, column, *_rest):
        if action == sqlite3.SQLITE_READ:
            columns_read.add((table, column))
        return sqlite3.SQLITE_OK

    @contextmanager
    def counted_store(vault_root, **options):
        with real_store(vault_root, **options) as conn:
            if options.get("mode") != "read":
                yield conn
                return
            conn.set_authorizer(note_reads)
            yield _CountedQueueReads(conn, steps)

    monkeypatch.setattr(write_intake, "_store", counted_store)
    owner = local_owner_principal(surface="mcp")
    scopes = write_intake._unsettled_scopes(owner)

    def block_read() -> tuple[dict, int]:
        steps[0] = 0
        with request_scope(owner):
            block = write_intake._pending_unsettled(vault, scopes)
        return block, steps[0]

    short, short_steps = block_read()
    assert [save["title"] for save in short["saves"]] == [f"Queued save {n}" for n in range(99 + limit, 99, -1)]
    fail_saves(range(100 + limit, 130 + limit))
    long, long_steps = block_read()
    assert long["failed"] == limit + 30
    assert [save["title"] for save in long["saves"]] == [f"Queued save {n}" for n in range(129 + limit, 129, -1)]
    assert long_steps == short_steps
    assert ("intake", "arguments") not in columns_read

    # A failed save that a later save answered stays listed until the owner dismisses it, so marks pile up too.
    def mark(count: int) -> None:
        with write_intake_kept._transaction(vault, time.monotonic() + 5) as conn:
            conn.execute("UPDATE intake SET later_save_at = 1 WHERE seq IN (SELECT seq FROM intake "
                         "WHERE state = 'failed' AND later_save_at IS NULL ORDER BY seq LIMIT ?)", (count,))

    # The oldest rows only, so the listed newest saves read the same in both blocks.
    mark(limit)
    _, marked_short_steps = block_read()
    mark(30 - limit)
    marked_long, marked_long_steps = block_read()
    assert "30 earlier saves failed, and a later save wrote the same target" in marked_long["summary"]
    assert marked_long_steps == marked_short_steps


def test_a_first_keep_that_ran_out_of_time_leaves_no_store_that_every_later_reply_calls_unchecked(vault: Path) -> None:
    """The store kept the schema and lost its index, so each reply said earlier saves could not be checked."""
    class OutOfTime(Exception):
        pass

    with pytest.raises(OutOfTime), write_intake_kept._transaction(vault, time.monotonic() + 5, prepare=True):
        raise OutOfTime
    with write_intake_kept._transaction(vault, time.monotonic() + 5, prepare=True) as conn:
        assert write_intake_access.indexed(conn)


def test_a_reply_that_finds_the_intake_store_unindexed_gets_it_indexed(
    vault: Path, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a queued save asked for the index, so without one every reply until a restart said unknown."""
    monkeypatch.setattr(write_intake, "_SCOPE_INDEX_RETRY_SECONDS", 0.05)
    with write_intake._write(vault, create=True):
        pass
    scopes = write_intake._unsettled_scopes(local_owner_principal(surface="mcp"))

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        # A slow read answers unknown before it can ask, so each turn asks again, as replies do.
        write_intake._pending_unsettled(vault, scopes)
        with write_intake._store(vault, mode="read") as conn:
            if write_intake_access.indexed(conn):
                return
        time.sleep(0.05)
    pytest.fail("no reply asked for the index")


def test_an_index_request_that_lands_during_a_drain_pass_is_not_slept_through(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pass has already looked for a request, and the idle wait after it lasts minutes."""
    monkeypatch.setattr(write_intake, "_SCOPE_INDEX_RETRY_SECONDS", 0.05)
    drain_one, asked = write_intake.Drainer._drain_one, threading.Event()

    def drain_then_ask(self):
        due_in = drain_one(self)
        if not asked.is_set():
            with write_intake._write(vault, create=True):
                pass
            self.mark_scope_index_needed()
            asked.set()
        return due_in

    monkeypatch.setattr(write_intake.Drainer, "_drain_one", drain_then_ask)
    drainer = write_intake.start(vault)
    try:
        assert asked.wait(5)
        with drainer._condition:
            assert drainer._condition.wait_for(lambda: not drainer._scope_index_needed, timeout=10)
    finally:
        write_intake.stop(vault)


def test_unsettled_kept_saves_read_no_more_with_superseded_history(vault: Path, monkeypatch) -> None:
    """A recall scanned old superseded saves even when its visible kept saves stayed the same."""
    owner = local_owner_principal(surface="mcp")
    principal = json.dumps(write_intake.principal_record(owner))
    scopes = write_intake._unsettled_scopes(owner)
    (scope,) = scopes
    now = time.time()
    # Saves kept just now: a reply leaves out a kept save a week old (`write_intake_notice.RETIRE_SECONDS`).
    insert = ("INSERT INTO intake (id, command, principal, scope, state, accepted_at, updated_at, "
              "next_attempt_at, arguments, told_at, superseded_at, kept_custody) "
              "VALUES (?, 'remember', ?, ?, 'kept', ?, ?, 1, '{}', ?, ?, 1)")
    with write_intake._write(vault, create=True) as conn:
        assert write_intake_access.ensure_index(conn)
        conn.executemany(insert, [
            ("old", principal, scope, now, now, now - write_intake_kept.GRACE_SECONDS - 1, None),
            ("untold", principal, scope, now, now, None, None),
            ("recent", principal, scope, now, now, now, None),
        ])

    steps = [0]
    real_store = write_intake._store

    @contextmanager
    def counted_store(vault_root, **options):
        with real_store(vault_root, **options) as conn:
            yield _CountedQueueReads(conn, steps) if options.get("mode") == "read" else conn

    monkeypatch.setattr(write_intake, "_store", counted_store)
    with request_scope(owner):
        short = write_intake._pending_unsettled(vault, scopes)
        short_steps = steps[0]
        with write_intake._write(vault) as conn:
            conn.executemany(insert, ((f"superseded-{n}", principal, scope, now, now, None, now) for n in range(1000)))
        steps[0] = 0
        long = write_intake._pending_unsettled(vault, scopes)

    assert short["kept"] == 2
    assert [save["ref"] for save in short["saves"]] == [write_intake.ref_for(ref) for ref in ("untold", "old")]
    assert long == short
    assert steps[0] == short_steps


@pytest.mark.parametrize("hold_rollback_incomplete", [False, True])
def test_a_refusal_whose_queue_answers_after_the_budget_queues_the_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, hold_rollback_incomplete: bool,
) -> None:
    """Defect: the budget bounded only the query, not the wait to open the queue, so a slow open still gave a definite
    answer after the budget had run out, and the save was refused late."""
    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    real_open = write_intake._open
    request_thread = threading.current_thread()
    slow = threading.Event()

    def slow_open(root, path, retained, mode, **options):
        if mode == "read" and slow.is_set() and threading.current_thread() is request_thread:
            time.sleep(1.2)
        return real_open(root, path, retained, mode, **options)

    monkeypatch.setattr(write_intake, "_open", slow_open)
    # Each look at the queue waits 1.2 s to open: the mark answers within the budget, and the look after the
    # refusal answers after it.
    monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", 2.0)
    slow.set()
    receipt = _send(record, vault, _status_call(collection, "append", "resolved"), scope="principal:session-b")
    slow.clear()
    assert receipt["state"] == "queued"
    if hold_rollback_incomplete:
        from evermatter import records
        from evermatter.vault import BatchTargetSummary, BatchWriteError

        def preserve_partial_hold(*_args, **_kwargs):
            writer_lease.validate_active_write_fence()
            raise BatchWriteError("BATCH_ROLLBACK_INCOMPLETE",
                                  BatchTargetSummary(1, ("Records/pending.md",), 0), False)

        monkeypatch.setattr(records, "hold_candidate", preserve_partial_hold)
    paused.set()
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    if hold_rollback_incomplete:
        assert failed["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
        assert failed["error"]["committed"] is None
    else:
        assert failed["error"]["code"] == "SCHEMA_ENUM"
        write_intake.dismiss(vault, receipt["queued_write"]["ref"])


def test_a_refusal_whose_queue_open_spends_most_of_the_budget_queues_the_save_within_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a statement on a locked queue waited for as long as the budget was when the open began, so an open that
    spent most of the budget left the check waiting well past it before the save queued."""
    import sqlite3

    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    real_open = write_intake._open
    request_thread = threading.current_thread()
    slow = threading.Event()

    def slow_open(root, path, retained, mode, **options):
        conn = real_open(root, path, retained, mode, **options)
        if mode == "read" and slow.is_set() and threading.current_thread() is request_thread:
            time.sleep(1.8)
        return conn

    locker = sqlite3.connect(write_intake.store_path(vault), isolation_level=None)
    real_check = commands.declared_refusal_before_queueing
    elapsed: list[float] = []

    def timed_check(*arguments):
        started = time.monotonic()
        try:
            return real_check(*arguments)
        finally:
            elapsed.append(time.monotonic() - started)
            slow.clear()
            locker.close()

    monkeypatch.setattr(write_intake, "_open", slow_open)
    monkeypatch.setattr(commands, "declared_refusal_before_queueing", timed_check)
    # The open spends 1.8 s of a 2 s budget. A check that answers within it takes about 2 s, and one whose statement
    # waits as long as the budget was when the open began takes about 3.8 s.
    monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", 2.0)
    locker.execute("PRAGMA locking_mode=EXCLUSIVE")
    locker.execute("BEGIN EXCLUSIVE")  # every look at the queue waits on this lock until the check ends
    slow.set()
    receipt = _send(record, vault, _status_call(collection, "append", "resolved"), scope="principal:session-b")
    assert receipt["state"] == "queued"
    assert elapsed[0] < 2.9
    paused.set()
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "SCHEMA_ENUM"


def test_a_record_value_its_collection_declares_is_still_queued_behind_the_queue_and_lands(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    receipt = _send(_command("record_memory"), vault, _status_call(collection, "append", "published"),
                    scope="principal:session-b")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


def test_a_record_value_a_queued_manifest_revision_declares_is_queued_behind_it_and_saved(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queued revision declares the value before the update replays, so refusing it at once would be wrong.
    The update names its row by id: the container guard covers the manifest, so the revision changes it."""
    _writer, holder = managers
    record = _command("record_memory")
    collection = _ledger_declaring_a_status(vault)
    _guards, item_id = _record_a_draft_entry(vault, collection)
    lifecycle = _send(record, vault, {"action": "inspect", "collection": collection})["lifecycle_guards"]
    manifest_text = (vault / collection).read_text(encoding="utf-8").replace(
        "[draft, published]", "[draft, published, resolved]")
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    revision = _send(record, vault, {
        "action": "revise", "collection": collection, "manifest_text": manifest_text, **lifecycle,
        "why": "declare a resolved status",
    }, scope="principal:session-b")
    assert revision["state"] == "queued"
    update = _send(record, vault, _status_call(collection, "update", "resolved", item_id=item_id),
                   scope="principal:session-c")
    assert update["state"] == "queued"
    paused.set()
    _wait_for_state(vault, update["queued_write"]["ref"], "applied")
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["status"] == "resolved"


@pytest.mark.parametrize("named_as", ["Publications ledger", "exomem://memory/5E9D1E2F-8F0A-4B6C-9D21-6F0F4A2B7C31"])
def test_an_undeclared_record_value_behind_a_queued_edit_of_the_manifest_is_queued_not_refused(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, named_as: str
) -> None:
    """Defect: a queued edit that named the manifest by its title, or by its reference in capitals, left the value
    refused. The edit widens what the collection declares before this save replays, so only the replay can tell."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    widened = vault_module.parse_frontmatter((vault / collection).read_text(encoding="utf-8"))[0]["item_schema"]
    widened["fields"]["status"]["enum"].append("resolved")
    guards, _item_id = _record_a_draft_entry(vault, collection)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    with _Hold(holder, vault):
        edit = _send(_command("edit_memory"), vault, {
            "path": named_as,
            "why": "declare a resolved status",
            "operation": {"kind": "patch_frontmatter", "field": "item_schema", "value": widened},
        }, scope="principal:session-b")
    assert edit["state"] == "queued"
    receipt = _send(_command("record_memory"), vault, _status_call(collection, "update", "resolved", **guards),
                    scope="principal:session-c")
    assert receipt["state"] == "queued"
    paused.set()
    _wait_for_state(vault, edit["queued_write"]["ref"], "applied")
    declared = vault_module.parse_frontmatter((vault / collection).read_text(encoding="utf-8"))[0]
    assert declared["item_schema"]["fields"]["status"]["enum"] == ["draft", "published", "resolved"]


def test_a_busy_record_check_by_a_title_two_collections_carry_records_no_release(vault: Path) -> None:
    """Defect: the check's lookup of a title that two collections carry wrote a disclosure receipt releasing
    both manifests, for an ambiguity refusal that reached no caller."""
    setup_ledger_collection(vault)
    archive = vault / "Knowledge Base/Records/Archive/_collection.md"
    archive.parent.mkdir(parents=True)
    archive.write_text(LEDGER_MANIFEST_TEXT.replace(
        "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31", "0b6c7d2e-4f1a-4d3b-8e55-1a2b3c4d5e6f"), encoding="utf-8")
    write_scope(vault)  # a policy that is not empty, so a release is decided and recorded
    receipts_before = len(_receipt_records(vault))

    with request_scope(local_owner_principal(surface="mcp")):
        refusal = commands.declared_refusal_before_queueing(
            _command("record_memory"), _status_call("Publications ledger", "append", "resolved"), vault)
    assert refusal is None
    assert _receipt_records(vault)[receipts_before:] == []


def test_the_busy_record_check_holds_none_of_the_queued_arguments_in_memory(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the check loaded and decoded every open Records save on the request thread, up to 4 MiB each,
    and the queue has no cap on how many it holds."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05)
    long_text = "x" * (3 << 20)
    with _Hold(holder, vault):
        for number in range(4):
            receipt = _send(_command("record_memory"), vault, {
                "action": "append", "collection": collection, "why": "record a long entry",
                "item": ledger_item(slug=f"long-note-{number}", exact_text=long_text),
            }, scope=f"principal:session-{number}")
            assert receipt["state"] == "queued"
        # Tracing allocations can push the read past the ordinary request budget on a busy runner.
        monkeypatch.setattr(commands, "_DECLARED_REFUSAL_SECONDS", _LAND_SECONDS)
        tracemalloc.start()
        try:
            refusal = commands.declared_refusal_before_queueing(
                _command("record_memory"), _status_call(collection, "append", "resolved"), vault)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert refusal is not None and refusal.code == "SCHEMA_ENUM"
    assert peak < len(long_text), f"the check held {peak} bytes while 4 saves of {len(long_text)} bytes waited"


def _mcp_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The MCP server an agent calls, with no embeddings and the call ledger under `tmp_path`."""
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    return server_module.build_server(require_auth=False)


def _reply_text(result) -> str:
    """Everything an MCP reply shows its caller: its text blocks and its structured content."""
    texts = [getattr(block, "text", "") for block in result.content]
    return "\n".join([*texts, json.dumps(result.structured_content, sort_keys=True)])


_CREDENTIAL = "ghp_" + "A1b2" * 9


def test_a_busy_record_refusal_blocks_a_credential_in_the_declared_values_as_the_save_itself_does(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Defect: the refusal raised before queueing quoted the manifest's enum unfiltered, a credential included,
    while the same refusal from the save itself left through the egress filter, which blocks the credential."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault, f"draft, {_CREDENTIAL}")
    server = _mcp_server(monkeypatch, tmp_path)

    async def add(client: Client, why: str):
        return await client.call_tool(*public_call("add_record", {
            "collection": collection, "why": why, "item": ledger_item(status="resolved"),
        }), raise_on_error=False)

    # One session: the server's shutdown stops the vault's drainer.
    async def run():
        async with Client(server) as client:
            direct = await add(client, "record a published entry")
            first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
            busy = await add(client, "record a published entry again")
            assert [item["ref"] for item in _queue_listing(vault)] == [first]
            paused.set()
            _wait_for_state(vault, first, "applied")
        return direct, busy

    direct, busy = asyncio.run(run())
    busy_error = busy.structured_content["error"]
    assert write_intake_kept.INPUT_KEPT in busy_error["message"]
    assert busy_error["kept"]["ref"].startswith(write_intake.REF_PREFIX)
    for reply in (direct, busy):
        assert _CREDENTIAL not in _reply_text(reply)
        error = reply.structured_content["error"]
        assert error["code"] == "SCHEMA_ENUM"
        assert 'allowed: "draft", "[credential blocked by Evermatter egress policy]"' in error["message"]


def test_an_undeclared_record_value_by_title_over_mcp_is_refused_behind_an_ordinary_queued_add_record(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Defect: MCP stores every parameter of a queued `add_record`, an unset one as null, and the check read a
    present `manifest_text` key as a queued revision. One ordinary queued save turned the refusal off, and a wrong
    value came back "Queued, not saved yet"."""
    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    server = _mcp_server(monkeypatch, tmp_path)
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))

    async def run():
        async with Client(server) as client:
            with _Hold(holder, vault):
                ordinary = await client.call_tool(*public_call("add_record", {
                    "collection": collection, "why": "record a draft", "item": ledger_item(status="draft"),
                }), raise_on_error=False)
            wrong = await client.call_tool(*public_call("add_record", {
                "collection": "Publications ledger", "why": "record a resolved entry",
                "item": ledger_item(slug="second-note", status="resolved"),
            }), raise_on_error=False)
            queued = [item["ref"] for item in _queue_listing(vault)]
            paused.set()
            _wait_for_state(vault, ordinary.structured_content["queued_write"]["ref"], "applied")
        return ordinary.structured_content, wrong.structured_content, queued

    ordinary, wrong, queued = asyncio.run(run())
    assert queued == [ordinary["queued_write"]["ref"]]
    assert wrong["error"]["code"] == "SCHEMA_ENUM"
    assert wrong["error"]["message"].startswith(
        'Not saved: Field is outside its enum: status; allowed: "draft", "published"')


def test_a_natural_key_given_as_the_item_key_keeps_its_commit_refusal(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The direct writer keeps the repair hint. The intake leaves row identity to replay."""
    _writer, holder = managers
    setup_ledger_collection(vault)
    server = _mcp_server(monkeypatch, tmp_path)

    async def add(client: Client, why: str):
        return await client.call_tool(*public_call("add_record", {
            "collection": LEDGER_COLLECTION_PATH, "why": why, "item": ledger_item(),
            "options": {"item_key": "quarterly-note"},
        }), raise_on_error=False)

    async def run():
        async with Client(server) as client:
            direct = await add(client, "record a published entry")
            first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
            try:
                busy = await add(client, "record a published entry again")
                assert busy.structured_content["state"] == "queued"
                ref = busy.structured_content["queued_write"]["ref"]
                assert [item["ref"] for item in _queue_listing(vault)] == [first, ref]
            finally:
                paused.set()
            _wait_for_state(vault, first, "applied")
            failed = _wait_for_state(vault, ref, "failed")
        return direct, failed

    direct, failed = asyncio.run(run())
    assert direct.structured_content["error"]["code"] == failed["error"]["code"] == "INVALID_RECORD_ID"
    assert "internal UUID identity of an item" in _reply_text(direct)
    assert "omit item_key" in _reply_text(direct)


def test_a_revisit_save_with_relations_behind_a_backlog_is_refused_with_only_the_exit_that_lands(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A compact unit's own metadata condemns the save whatever its relations do, so the busy reply refuses it
    with the commit's code and message instead of queueing a save that fails at replay. Dropping the date alone
    would meet the page's relations refusal, so only a rich kind is offered."""
    observe = _command("observe_memory")
    call = {**_ADD_TO_THE_FLAG_PAGE, "content": "Constraint to revisit", "check_by": "2026-11-25",
            "relations": [{"kind": "supersedes", "target": "applied-export"}]}
    with pytest.raises((ValueError, OpError)) as direct:
        _send(observe, vault, call)

    _, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(observe, vault, call, scope="principal:session-b")
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")

    code, message = _code_and_message(refused.value)
    direct_code, direct_message = _code_and_message(direct.value)
    assert code == direct_code == "COMPACT_METADATA_REQUIRES_RICH_KIND"
    # The live path can use the page's registered kinds when it writes the repair text.
    assert message.partition(" Remediation: ")[0] == direct_message.partition(" Remediation: ")[0]
    remediation = message.partition(" Remediation: ")[2]
    assert "omit check_by" not in remediation
    assert "passing a rich kind" in remediation


def _send_after_deadline(command, vault: Path, kwargs: dict, **send) -> object:
    """Send a save whose call has used its whole budget by the time it would start saving."""
    budget = request_budget.RequestBudget(seconds=50)
    budget.deadline = time.monotonic() - 1.0
    token = request_budget.set_current(budget)
    try:
        return _send(command, vault, kwargs, **send)
    finally:
        request_budget.reset_current(token)


def test_a_save_that_used_its_call_time_preparing_is_queued_and_lands_once(
    vault: Path, managers, drainer
) -> None:
    """A starved host once spent 13 minutes preparing a save whose client gave up at 60 s. The save
    must come back queued while the client still listens, then land once, never be lost."""
    receipt = _send_after_deadline(_command("remember"), vault, _remember_kwargs(vault, 31))

    assert receipt["state"] == "queued"
    assert receipt["committed"] is False
    intake_id = receipt["queued_write"]["ref"].removeprefix(write_intake.REF_PREFIX)
    rows = [json.loads(line) for line in mutation_journal.journal_path().read_text(encoding="utf-8").splitlines()]
    # The journal row is how an operator counts saves queued because their call's time ran out.
    (row,) = [r for r in rows if r.get("outcome") == "queued" and r.get("receipt_id") == intake_id[:16]]
    assert row["error_code"] == "request_budget"
    assert _pages_titled(vault, "Queued save 31") == []
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 31")) == 1


def test_a_write_the_intake_cannot_queue_still_lands_when_its_call_time_is_spent(
    vault: Path, managers, drainer
) -> None:
    """A refusal could not queue this write, so refusing it would leave a slow write unable to land."""
    not_a_save = replace(_command("remember"), busy_intake=False)
    _send_after_deadline(not_a_save, vault, _remember_kwargs(vault, 32))

    assert len(_pages_titled(vault, "Queued save 32")) == 1


_FIGURES_CAPTURE = {
    "title": "Fetched figures",
    "source_type": "research-report",
    "files": [{"download_url": "https://files.example/a", "file_id": "file-a"}],
}


def _fetch_figures(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Stand in for the download of a caller's file link; returns the file ids fetched."""
    fetched: list[str] = []

    def stage(file, _budget, **_kwargs):  # noqa: ANN001, ANN202
        fetched.append(file["file_id"])
        staged = tmp_path / "staged-figures.bin"
        staged.write_bytes(b"quarterly figures")
        return client_artifacts.StagedArtifact(
            file_id=file["file_id"], path=staged, size=17,
            sha256=hashlib.sha256(b"quarterly figures").hexdigest(),
            content_type="application/octet-stream", filename="figures.bin",
        )

    monkeypatch.setattr(client_artifacts, "stage_artifact", stage)
    return fetched


def test_a_failed_sources_kept_file_refuses_an_over_cap_save_until_it_is_dismissed(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed save's kept original counts against the byte cap, and its dismissal returns the bytes at once."""
    figures = b"f" * 65536
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    # Room for one kept original and its receipt, not for two.
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_MAX_BYTES", str(len(figures) + 16384))

    def stage(file, _budget, **_kwargs):  # noqa: ANN001, ANN202
        content = file["file_id"].encode() + figures[len(file["file_id"]):]
        staged = tmp_path / f"staged-{file['file_id']}-{time.monotonic_ns()}.bin"
        staged.write_bytes(content)
        return client_artifacts.StagedArtifact(
            file_id=file["file_id"], path=staged, size=len(content), sha256=hashlib.sha256(content).hexdigest(),
            content_type="application/octet-stream", filename=f"{file['file_id']}.bin",
        )

    monkeypatch.setattr(client_artifacts, "stage_artifact", stage)
    real_invoke = write_intake.invoke_in_background
    refused_once = []

    def refuse_the_first_replay(*args, **kwargs):
        if not refused_once:
            refused_once.append(True)
            raise OpError("INVALID_SOURCE", "the capture is not valid", "Correct the capture.",
                          details={"committed": False})
        return real_invoke(*args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", refuse_the_first_replay)

    def capture(title, file_id):
        deadline = time.monotonic() + _LAND_SECONDS
        while True:
            try:
                with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
                    return _send(_command("capture_source"), vault, {
                        "title": title, "source_type": "research-report",
                        "files": [{"download_url": f"https://files.example/{file_id}", "file_id": file_id}],
                    }, principal=caller, scope=retry, injected=(schema_module.load_source_schema(vault),))
            except OpError as error:
                # While the drainer starts and enrolls its capacity accounting, the queue answers that it cannot
                # check yet or that its store is busy; a client retries those, and only those.
                unchecked = error.code in ("QUEUED_WRITE_STATUS_UNAVAILABLE", "MUTATION_BUSY") or (
                    error.details.get("cause") == "write_intake_capacity_unavailable")
                if not unchecked or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    write_intake.start(vault)
    try:
        failed = capture("First figures", "file-a")["queued_write"]["ref"]
        assert _wait_for_state(vault, failed, "failed")["error"]["code"] == "INVALID_SOURCE"
        with pytest.raises(OpError) as full:
            capture("Second figures", "file-b")
        assert (full.value.code, full.value.details["cause"]) == ("WRITE_INTAKE_BUSY", "write_intake_full")
        write_intake.dismiss(vault, failed)
        accepted = capture("Second figures", "file-b")
        assert accepted["queued_write"]["status"] == "accepted", accepted
        _wait_for_state(vault, accepted["queued_write"]["ref"], "applied")
    finally:
        write_intake.stop(vault)
    assert [path.read_bytes()[:6] for path in vault.rglob("*.bin")] == [b"file-b"]


def _stage_eight_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, str]]:
    """Stand in for the download of eight distinct caller files; returns their handles."""

    def stage(file, _budget, **_kwargs):  # noqa: ANN001, ANN202
        content = f"figures of {file['file_id']}".encode()
        staged = tmp_path / f"staged-{file['file_id']}-{time.monotonic_ns()}.bin"
        staged.write_bytes(content)
        return client_artifacts.StagedArtifact(
            file_id=file["file_id"], path=staged, size=len(content), sha256=hashlib.sha256(content).hexdigest(),
            content_type="application/octet-stream", filename=f"{file['file_id']}.bin",
        )

    monkeypatch.setattr(client_artifacts, "stage_artifact", stage)
    return [{"download_url": f"https://files.example/{n}", "file_id": f"file-{n}"} for n in range(8)]


def _hold_from_the_fourth_file(writer: writer_lease.LeaseManager, hold: _Hold, monkeypatch) -> None:
    """Start `hold` just before the fourth file's commit asks for the boundary, so three files store first."""
    real_guard = writer.absorbing_mutation_guard
    commits: list[str] = []

    @contextmanager
    def guard(vault_root, *, operation, request_id=None):  # noqa: ANN001, ANN202
        if operation == "capture_source_artifacts_commit":
            commits.append(operation)
            if len(commits) == 4:
                hold.__enter__()
        with real_guard(vault_root, operation=operation, request_id=request_id) as mutation:
            yield mutation

    monkeypatch.setattr(writer, "absorbing_mutation_guard", guard)


def _accept_capture(vault: Path, caller: RequestPrincipal, retry: str, capture: dict) -> dict:
    deadline = time.monotonic() + _LAND_SECONDS
    while True:
        try:
            with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
                return _send(_command("capture_source"), vault, capture, principal=caller, scope=retry,
                             injected=(schema_module.load_source_schema(vault),))
        except OpError as error:
            # While the drainer starts and enrolls its capacity accounting, the queue answers that it cannot
            # check yet, or that its store is busy with nothing accepted; a client retries those, and only those.
            unchecked = error.code == "QUEUED_WRITE_STATUS_UNAVAILABLE" or (
                error.details.get("cause") == "write_intake_capacity_unavailable") or (
                error.code == "MUTATION_BUSY" and error.details.get("coordinator_name") == "write-intake-store")
            if not unchecked or time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _kept_original_bytes(vault: Path) -> int:
    from evermatter import write_intake_capacity

    with write_intake._store(vault, mode="read") as reader:
        return write_intake_capacity.usage(reader).original_bytes


def test_an_accepted_batch_retries_its_busy_files_on_its_receipt_until_every_file_is_stored(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A batch that stored three files while the boundary refused five used to settle as applied with five
    files lost; their outcome lived only in a replay record that expired. Now the receipt keeps each file's
    outcome, the kept copies stay charged, and the service stores the five once the boundary frees."""
    writer, holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.5")
    monkeypatch.setattr(writer_lease, "_IMPLICIT_RETRY_TTL_SECONDS", 1.0)
    files = _stage_eight_files(monkeypatch, tmp_path)
    hold = _Hold(holder, vault)
    _hold_from_the_fourth_file(writer, hold, monkeypatch)

    write_intake.start(vault)
    try:
        receipt = _accept_capture(vault, caller, retry, {
            "title": "Quarterly figures", "source_type": "research-report", "files": files,
        })
        ref = receipt["queued_write"]["ref"]
        deadline = time.monotonic() + _LAND_SECONDS
        while not hold.holding.is_set() or "outcome" not in _read_past_busy(vault, ref)["queued_write"]:
            assert time.monotonic() < deadline, "the batch never recorded its first three files"
            time.sleep(0.1)
        time.sleep(1.5)  # past the replay window of the call that stored the first three files
        partly = _read_past_busy(vault, ref)
        assert partly["queued_write"]["state"] in ("queued", "applying"), partly
        assert partly["user_summary"].startswith("Partly saved: 3 of 8 files are stored.")
        outcomes = [(file["file_id"], file["outcome"], file.get("code")) for file in partly["queued_write"]["outcome"]["files"]]
        assert outcomes == [(f"file-{n}", "stored", None) for n in range(3)] + [
            (f"file-{n}", "failed", "MUTATION_BUSY") for n in range(3, 8)]
        assert all("retries it" in file["reason"] for file in partly["queued_write"]["outcome"]["files"][3:])
        assert _kept_original_bytes(vault) >= sum(len(f"figures of file-{n}") for n in range(3, 8))
        hold.release.set()
        applied = _wait_for_state(vault, ref, "applied")
    finally:
        hold.release.set()
        write_intake.stop(vault)
        if hold.thread.ident is not None:
            hold.thread.join(timeout=_HOLD_SECONDS)
    assert [file["outcome"] for file in applied["outcome"]["files"]] == ["stored"] * 8
    kept = sorted(path.read_bytes() for path in vault.rglob("*.bin"))
    assert kept == sorted(f"figures of file-{n}".encode() for n in range(8))


def test_a_partly_stored_batch_fails_with_each_files_outcome_after_the_head_wait_and_dismissal_frees_its_copies(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without this, a batch whose boundary never freed settled as applied and kept its refused files' copies
    with no receipt to free them; now it fails naming each file, and its dismissal returns the bytes."""
    writer, holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.5")
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "3")
    files = _stage_eight_files(monkeypatch, tmp_path)
    hold = _Hold(holder, vault)
    _hold_from_the_fourth_file(writer, hold, monkeypatch)

    write_intake.start(vault)
    try:
        receipt = _accept_capture(vault, caller, retry, {
            "title": "Quarterly figures", "source_type": "research-report", "files": files,
        })
        ref = receipt["queued_write"]["ref"]
        failed = _wait_for_state(vault, ref, "failed")
        summary = _read_past_busy(vault, ref)["user_summary"]
        assert _kept_original_bytes(vault) >= sum(len(f"figures of file-{n}") for n in range(3, 8))
        write_intake.dismiss(vault, ref)
        reclaimed = _kept_original_bytes(vault)
    finally:
        hold.release.set()
        write_intake.stop(vault)
        if hold.thread.ident is not None:
            hold.thread.join(timeout=_HOLD_SECONDS)
    # A failure that stored files is `SAVE_INCOMPLETE`, never a busy refusal that says it committed.
    assert (failed["error"]["code"], failed["error"]["cause"], failed["error"]["committed"]) == (
        "SAVE_INCOMPLETE", "MUTATION_BUSY", True)
    assert failed["error"]["unapplied"] == {"count": 5, "positions": [3, 4, 5, 6, 7]}
    assert [(file["file_id"], file["outcome"]) for file in failed["error"]["files"]] == [
        (f"file-{n}", "stored") for n in range(3)] + [(f"file-{n}", "failed") for n in range(3, 8)]
    assert all("Send the same save again" in file["reason"] for file in failed["error"]["files"][3:])
    assert summary.startswith("Partly saved: 3 of 8 files are stored. Send the same save again to retry the rest")
    assert reclaimed == 0
    assert sorted(path.read_bytes() for path in vault.rglob("*.bin")) == sorted(
        f"figures of file-{n}".encode() for n in range(3))


def test_a_batch_that_stores_one_file_per_attempt_shares_one_head_wait_across_its_attempts(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each partial attempt takes a new generation; a head wait keyed on it alone restarted on every attempt,
    so a batch that stored one file per attempt held the queue for a full wait per file."""
    writer, _holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    monkeypatch.setattr(write_intake, "FIRST_BACKOFF_SECONDS", 0.2)
    files = _stage_eight_files(monkeypatch, tmp_path)
    commits_this_attempt = [0]
    real_invoke, real_guard = write_intake.invoke_in_background, writer.absorbing_mutation_guard

    def one_attempt(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        commits_this_attempt[0] = 0
        return real_invoke(*args, **kwargs)

    @contextmanager
    def one_file_per_attempt(vault_root, *, operation, request_id=None):  # noqa: ANN001, ANN202
        if operation == "capture_source_artifacts_commit":
            commits_this_attempt[0] += 1
            if commits_this_attempt[0] > 1:
                raise OpError("MUTATION_BUSY", "the vault boundary is busy", "Retry shortly.",
                              details={"committed": False, "status": "retryable"})
        with real_guard(vault_root, operation=operation, request_id=request_id) as mutation:
            yield mutation

    monkeypatch.setattr(write_intake, "invoke_in_background", one_attempt)
    monkeypatch.setattr(writer, "absorbing_mutation_guard", one_file_per_attempt)
    write_intake.start(vault)
    try:
        receipt = _accept_capture(vault, caller, retry, {
            "title": "Quarterly figures", "source_type": "research-report", "files": files,
        })
        failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    finally:
        write_intake.stop(vault)
    stored = [file["file_id"] for file in failed["error"]["files"] if file["outcome"] == "stored"]
    assert 2 <= len(stored) < 8, failed["error"]["files"]
    assert sorted(path.read_bytes() for path in vault.rglob("*.bin")) == sorted(
        f"figures of {file_id}".encode() for file_id in stored)


def test_a_partly_stored_batch_whose_login_ends_before_its_retry_still_names_the_files_it_stored(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A retry that fails before it writes anything, here because the login ended, must not hide the three
    files an earlier pass stored behind a failure that says nothing was saved."""
    writer, holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.5")
    files = _stage_eight_files(monkeypatch, tmp_path)
    hold = _Hold(holder, vault)
    _hold_from_the_fourth_file(writer, hold, monkeypatch)

    write_intake.start(vault)
    try:
        receipt = _accept_capture(vault, caller, retry, {
            "title": "Quarterly figures", "source_type": "research-report", "files": files,
        })
        ref = receipt["queued_write"]["ref"]
        deadline = time.monotonic() + _LAND_SECONDS
        while "outcome" not in _read_past_busy(vault, ref)["queued_write"]:
            assert time.monotonic() < deadline, "the batch never recorded its first three files"
            time.sleep(0.1)
        monkeypatch.setattr(auth_sessions, "background_login_state", lambda _who: auth_sessions.OriginLogin.NOT_VALID)
        failed = _wait_for_state(vault, ref, "failed")
        summary = _read_past_busy(vault, ref)["user_summary"]
    finally:
        hold.release.set()
        write_intake.stop(vault)
        if hold.thread.ident is not None:
            hold.thread.join(timeout=_HOLD_SECONDS)
    assert (failed["error"]["code"], failed["error"]["cause"], failed["error"]["committed"]) == (
        "SAVE_INCOMPLETE", write_intake.LOGIN_REVOKED, True)
    assert failed["error"]["unapplied"] == {"count": 5, "positions": [3, 4, 5, 6, 7]}
    assert [(file["file_id"], file["outcome"]) for file in failed["error"]["files"]] == [
        (f"file-{n}", "stored") for n in range(3)] + [(f"file-{n}", "failed") for n in range(3, 8)]
    assert summary.startswith("Partly saved: 3 of 8 files are stored.")


@pytest.mark.parametrize("fourth_file", ["busy", "unreadable"])
def test_a_partly_stored_batch_whose_retry_crashes_past_its_commit_gate_still_names_the_files_it_stored(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch, fourth_file: str,
) -> None:
    """A retry that may have written before it crashed ends with its commit unconfirmed; that ending dropped
    each file's outcome, so the receipt no longer said which three files an earlier pass had stored.

    The retry sends every kept file that is not stored, so a fourth file that failed for its own reason is
    unconfirmed too; the crash used to leave it with its first refusal, as if the retry had not sent it. Those
    files go under `unconfirmed`, not `unapplied`, which keeps only a file that no attempt sent: here the last
    one, whose link failed at acceptance."""
    writer, _holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setattr(write_intake, "FIRST_BACKOFF_SECONDS", 0.2)
    files = _stage_eight_files(monkeypatch, tmp_path)
    stage = client_artifacts.stage_artifact

    def the_last_link_fails(file, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if file["file_id"] == "file-7":
            raise client_artifacts.SafeFetchError("SOURCE_FETCH_FAILED", "the link could not be fetched")
        return stage(file, *args, **kwargs)

    monkeypatch.setattr(client_artifacts, "stage_artifact", the_last_link_fails)
    attempts, commits_this_attempt = [0], [0]
    real_invoke, real_guard = write_intake.invoke_in_background, writer.absorbing_mutation_guard

    def count_attempts(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        attempts[0] += 1
        commits_this_attempt[0] = 0
        return real_invoke(*args, **kwargs)

    @contextmanager
    def three_files_then_a_crash(vault_root, *, operation, request_id=None):  # noqa: ANN001, ANN202
        if operation == "capture_source_artifacts_commit":
            commits_this_attempt[0] += 1
            if attempts[0] > 1:
                # The retry passes its commit gate, then dies before it can say what it wrote.
                write_intake.mark_replay_reached_commit()
                raise RuntimeError("the worker died during its commit")
            if commits_this_attempt[0] == 4 and fourth_file == "unreadable":
                raise client_artifacts.SafeFetchError("SOURCE_FILE_UNREADABLE", "the file could not be read")
            if commits_this_attempt[0] > 3:
                raise OpError("MUTATION_BUSY", "the vault boundary is busy", "Retry shortly.",
                              details={"committed": False, "status": "retryable"})
        with real_guard(vault_root, operation=operation, request_id=request_id) as mutation:
            yield mutation

    monkeypatch.setattr(write_intake, "invoke_in_background", count_attempts)
    monkeypatch.setattr(writer, "absorbing_mutation_guard", three_files_then_a_crash)
    write_intake.start(vault)
    try:
        receipt = _accept_capture(vault, caller, retry, {
            "title": "Quarterly figures", "source_type": "research-report", "files": files,
        })
        ref = receipt["queued_write"]["ref"]
        failed = _wait_for_state(vault, ref, "failed")
        summary = write_intake.read(vault, ref=ref)["user_summary"]
        # A login whose access policy withholds stored details still reads why the batch ended: a code, no content.
        monkeypatch.setattr(write_intake, "stored_receipt_details_admitted", lambda *_args: False)
        restricted = write_intake.read(vault, ref=ref, principal=caller)["queued_write"]
        with pytest.raises(OpError) as unchecked:
            write_intake.dismiss(vault, ref)
    finally:
        write_intake.stop(vault)
    assert (failed["error"]["code"], failed["error"]["cause"], failed["error"]["committed"]) == (
        "SAVE_INCOMPLETE", "MUTATION_OUTCOME_UNKNOWN", True)
    assert [(file["file_id"], file["outcome"], file.get("code")) for file in failed["error"].get("files", [])] == [
        (f"file-{n}", "stored", None) for n in range(3)] + [
        (f"file-{n}", "failed", "MUTATION_OUTCOME_UNKNOWN") for n in range(3, 7)] + [
        ("file-7", "failed", "SOURCE_FETCH_FAILED")]
    assert all("could not confirm" in file["reason"] for file in failed["error"]["files"][3:7])
    assert failed["error"]["unconfirmed"] == {"count": 4, "positions": [3, 4, 5, 6]}
    assert failed["error"]["unapplied"] == {"count": 1, "positions": [7]}
    assert summary.startswith("Partly saved: 3 of 8 files are stored. The service could not confirm the rest.")
    assert (restricted["committed"], restricted["error"]) == (
        True, {"code": "SAVE_INCOMPLETE", "cause": "MUTATION_OUTCOME_UNKNOWN"})
    # The unconfirmed files may have landed, so dismissing the receipt still asks for a check first.
    assert unchecked.value.code == "QUEUED_WRITE_EFFECT_RETAINED", unchecked.value
    assert sorted(path.read_bytes() for path in vault.rglob("*.bin")) == sorted(
        f"figures of file-{n}".encode() for n in range(3))


def test_a_partly_stored_batch_whose_retry_fails_before_its_commit_gate_names_the_rest_as_not_stored(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A retry that died before its commit gate wrote nothing, but its refusal left `committed` out, so the
    receipt called each file it sent unconfirmed and told the owner to check files that were never stored."""
    writer, _holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setattr(write_intake, "FIRST_BACKOFF_SECONDS", 0.2)
    files = _stage_eight_files(monkeypatch, tmp_path)
    attempts, commits_this_attempt = [0], [0]
    real_invoke, real_guard = write_intake.invoke_in_background, writer.absorbing_mutation_guard

    def count_attempts(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        attempts[0] += 1
        commits_this_attempt[0] = 0
        return real_invoke(*args, **kwargs)

    @contextmanager
    def three_files_then_a_fault(vault_root, *, operation, request_id=None):  # noqa: ANN001, ANN202
        if operation == "capture_source_artifacts_commit":
            commits_this_attempt[0] += 1
            if attempts[0] > 1:
                # The retry dies before its commit gate, with a fault that says nothing about a commit.
                raise RuntimeError("the worker died before its commit")
            if commits_this_attempt[0] > 3:
                raise OpError("MUTATION_BUSY", "the vault boundary is busy", "Retry shortly.",
                              details={"committed": False, "status": "retryable"})
        with real_guard(vault_root, operation=operation, request_id=request_id) as mutation:
            yield mutation

    monkeypatch.setattr(write_intake, "invoke_in_background", count_attempts)
    monkeypatch.setattr(writer, "absorbing_mutation_guard", three_files_then_a_fault)
    write_intake.start(vault)
    try:
        receipt = _accept_capture(vault, caller, retry, {
            "title": "Quarterly figures", "source_type": "research-report", "files": files,
        })
        ref = receipt["queued_write"]["ref"]
        failed = _wait_for_state(vault, ref, "failed")
        write_intake.dismiss(vault, ref)
    finally:
        write_intake.stop(vault)
    assert (failed["error"]["code"], failed["error"]["committed"]) == ("SAVE_INCOMPLETE", True)
    assert failed["error"]["cause"] != "MUTATION_OUTCOME_UNKNOWN"
    assert [(file["file_id"], file["outcome"]) for file in failed["error"]["files"]] == [
        (f"file-{n}", "stored") for n in range(3)] + [(f"file-{n}", "failed") for n in range(3, 8)]
    assert all("was not stored" in file["reason"] and file["code"] != "MUTATION_OUTCOME_UNKNOWN"
               for file in failed["error"]["files"][3:])
    assert failed["error"]["unapplied"] == {"count": 5, "positions": [3, 4, 5, 6, 7]}
    assert "unconfirmed" not in failed["error"]
    assert sorted(path.read_bytes() for path in vault.rglob("*.bin")) == sorted(
        f"figures of file-{n}".encode() for n in range(3))


def test_a_resend_of_a_partly_stored_batch_that_gave_up_retries_only_its_failed_files_on_the_same_receipt(
    vault: Path, tmp_path: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The give-up asked for a new save of the failed files while the receipt still kept and charged their
    originals; the same save sent again now retries only those files, under the same receipt."""
    writer, _holder = managers
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    monkeypatch.setattr(write_intake, "FIRST_BACKOFF_SECONDS", 0.2)
    files = _stage_eight_files(monkeypatch, tmp_path)
    busy, commits_this_attempt = [True], [0]
    real_invoke, real_guard = write_intake.invoke_in_background, writer.absorbing_mutation_guard

    def one_attempt(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        commits_this_attempt[0] = 0
        return real_invoke(*args, **kwargs)

    @contextmanager
    def one_file_per_attempt_while_busy(vault_root, *, operation, request_id=None):  # noqa: ANN001, ANN202
        if operation == "capture_source_artifacts_commit":
            commits_this_attempt[0] += 1
            if busy[0] and commits_this_attempt[0] > 1:
                raise OpError("MUTATION_BUSY", "the vault boundary is busy", "Retry shortly.",
                              details={"committed": False, "status": "retryable"})
        with real_guard(vault_root, operation=operation, request_id=request_id) as mutation:
            yield mutation

    monkeypatch.setattr(write_intake, "invoke_in_background", one_attempt)
    monkeypatch.setattr(writer, "absorbing_mutation_guard", one_file_per_attempt_while_busy)
    capture = {"title": "Quarterly figures", "source_type": "research-report", "files": files}
    write_intake.start(vault)
    try:
        ref = _accept_capture(vault, caller, retry, capture)["queued_write"]["ref"]
        failed = _wait_for_state(vault, ref, "failed")
        busy[0] = False
        resent = _accept_capture(vault, caller, retry, capture)
        applied = _wait_for_state(vault, ref, "applied")
    finally:
        write_intake.stop(vault)
    stored_first = [file for file in failed["error"]["files"] if file["outcome"] == "stored"]
    assert 1 <= len(stored_first) < 8, failed["error"]["files"]
    assert "Send the same save again" in failed["error"]["remediation"]
    assert (resent["state"], resent["queued_write"]["ref"]) == ("queued", ref)
    assert [file["outcome"] for file in applied["outcome"]["files"]] == ["stored"] * 8
    assert [file for file in applied["outcome"]["files"] if file.get("state") == "already_stored"] == []
    assert sorted(path.read_bytes() for path in vault.rglob("*.bin")) == sorted(
        f"figures of file-{n}".encode() for n in range(8))


def test_a_file_capture_past_its_call_time_commits_with_the_file_it_fetched(
    vault: Path, managers, drainer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server cannot fetch a caller's temporary file link again, so queuing the capture would
    fetch it a second time or lose it once the link expired."""
    fetched = _fetch_figures(monkeypatch, tmp_path)
    result = _send_after_deadline(
        _command("capture_source"), vault, _FIGURES_CAPTURE, injected=(schema_module.load_source_schema(vault),)
    )

    assert result.get("state") != "queued", result
    assert fetched == ["file-a"]
    assert [path.read_bytes() for path in vault.rglob("*.bin")] == [b"quarterly figures"]


def test_a_reused_source_receipt_reports_that_it_made_no_new_change(vault, managers, drainer):
    _, holder = managers
    source = _command("capture_source")
    record = {"title": "Quarterly figures", "source_type": "research-report",
              "content": "The sample covers one quarter.",
              "response_detail": "full",
              "source_identity": {"system": "fixture", "record_id": "report", "revision": "1"}}
    schema = (schema_module.load_source_schema(vault),)
    initial = _send(source, vault, record, scope="principal:source-first", injected=schema)
    assert initial["capture_outcome"] == "created"
    with _Hold(holder, vault):
        _send(_command("remember"), vault, _remember_kwargs(vault, 900))
        receipt = _send(source, vault, record, scope="principal:source-next", injected=schema)
        assert receipt["queued_write"]["status"] == "accepted"
    ref = receipt["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    result = write_intake.read(vault, ref=ref)
    assert result["queued_write"]["status"] == "committed"
    assert result["queued_write"]["outcome"]["mutated"] is False
    assert "already saved" in result["user_summary"]


def test_a_file_capture_that_meets_a_busy_vault_goes_back_to_its_caller(
    vault: Path, managers, drainer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A queued replay would fetch the caller's temporary file link again, or find it expired; only
    the caller can send the capture again."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "1")
    fetched = _fetch_figures(monkeypatch, tmp_path)
    with _Hold(holder, vault), pytest.raises(OpError) as refused:
        _send(_command("capture_source"), vault, _FIGURES_CAPTURE,
              injected=(schema_module.load_source_schema(vault),))

    assert refused.value.code == "MUTATION_BUSY"
    assert refused.value.details["committed"] is False
    assert fetched == ["file-a"]
    assert _queue_listing(vault) == []


def test_a_file_capture_waits_out_a_short_busy_boundary_as_if_the_intake_were_off(
    vault: Path, managers, drainer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never queued, the capture keeps the full capture wait, not the intake's short one."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "8")
    fetched = _fetch_figures(monkeypatch, tmp_path)
    with _Hold(holder, vault) as hold:
        threading.Timer(1.5, hold.release.set).start()
        result = _send(_command("capture_source"), vault, _FIGURES_CAPTURE,
                       injected=(schema_module.load_source_schema(vault),))

    assert result.get("state") != "queued", result
    assert fetched == ["file-a"]
    assert [path.read_bytes() for path in vault.rglob("*.bin")] == [b"quarterly figures"]


def test_a_commit_under_way_is_never_refused_when_its_call_time_runs_out(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a call's first write guard is refused: a later guard belongs to a commit already started."""
    writer, _holder = managers
    monkeypatch.setattr(write_intake, "queues_busy_refusal", lambda: True)
    budget = request_budget.RequestBudget(seconds=50)
    token = request_budget.set_current(budget)
    try:
        with writer.mutation_guard(vault, operation="first step"):
            budget.deadline = time.monotonic() - 1.0
        with writer.mutation_guard(vault, operation="second step"):
            pass
    finally:
        request_budget.reset_current(token)


def test_a_write_the_intake_does_not_accept_keeps_the_busy_refusal(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "1")
    not_a_save = replace(_command("remember"), busy_intake=False)
    delegated = replace(local_owner_principal(surface="mcp"), authorization_session_id="delegated-session")
    with _Hold(holder, vault):
        with pytest.raises(OpError) as refused:
            _send(not_a_save, vault, _remember_kwargs(vault, 6))
        assert refused.value.code == "MUTATION_BUSY"
        with pytest.raises(OpError) as refused_delegate:
            _send(_command("remember"), vault, _remember_kwargs(vault, 7), principal=delegated)
        assert refused_delegate.value.code == "MUTATION_BUSY"
    assert _queue_listing(vault) == []
    # The busy refusal keeps the owner's input. A delegated session has no scope, so it keeps none.
    assert refused.value.kept is not None
    assert getattr(refused_delegate.value, "kept", None) is None


def test_a_protocol_step_keeps_the_busy_refusal_while_a_save_of_the_same_command_queues(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A step whose reply the caller needs for its next step (an episode prepare), or a capture under a
    # short reservation, would run against moved state if it were applied later.
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "1")
    episode = _command("episode_memory")
    schema = (schema_module.load_source_schema(vault),)
    with _Hold(holder, vault):
        recap = _send(episode, vault, {"action": "record", "subject": "Queued recap",
                                       "summary": "A recap sent while the vault was busy.",
                                       "decided": ["Keep the recap"]}, injected=schema)
        assert recap["state"] == "queued"
        with pytest.raises(OpError) as prepare:
            _send(episode, vault, {"action": "prepare", "episode": "ep-0123456789abcdef0123456789abcdef",
                                   "candidate": "c1", "proposal": {"route": "no_capture", "alternatives": [], "evidence": [],
                                                                  "reason": "Covered by an existing note.", "leaves": []}},
                  injected=schema)
        assert prepare.value.code == "MUTATION_BUSY"
        with pytest.raises(OpError) as reserved:
            identity = {"system": "notes-app", "record_id": "r-1", "revision": "1"}
            _send(_command("capture_source"), vault, {
                "title": "Reserved capture", "content": "Text held under a reservation.",
                "source_kind": "article", "source_identity": identity,
                "capture_reservation": {
                    "protocol_version": 1, "ticket": "t" * 32, "source_identity": identity,
                    "request_sha256": "0" * 64, "admission_expires_at": time.time() + 600,
                    "scope": {"cell_id": None, "replica_id": "r", "ledger_id": "l", "boundary_id": "b"},
                },
            }, injected=schema)
        assert reserved.value.code == "MUTATION_BUSY"
    assert all(item["command"] == "episode_memory" for item in _queue_listing(vault))


def test_coordination_status_reports_the_intake_and_unknown_when_unreadable(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    with _Hold(holder, vault):
        _send(_command("remember"), vault, _remember_kwargs(vault, 8))
        status = write_intake.status(vault)
        assert status["queued"] + status["applying"] == 1

    def unreadable(*_args, **_kwargs):
        raise OSError("disk read failed")

    monkeypatch.setattr(write_intake, "_store", unreadable)
    assert write_intake.status(vault) == {"state": "unknown"}


def test_only_the_owner_can_read_queued_saves(vault: Path, managers, drainer) -> None:
    _writer, holder = managers
    with _Hold(holder, vault):
        ref = _send(_command("remember"), vault, _remember_kwargs(vault, 9))["queued_write"]["ref"]
    signed = replace(local_owner_principal(surface="mcp"), client_binding=ClientBinding("https://issuer.invalid", "reader"),
                     origin_session=OriginSessionBinding("reader-login", "1", "mcp"))
    other = replace(signed, audience_id="oauth:someone-else")
    # A delegated session of the owner is refused too: its saves never queue, so it reads none.
    delegated = replace(signed, authorization_session_id="delegated-session")
    exact = {"mode": "queued-write", "ref": ref}
    assert write_intake.authoritative_reference_request("review_memory", exact, signed)
    for caller in (other, delegated):
        assert not write_intake.authoritative_reference_request("review_memory", exact, caller)
        with request_scope(caller):
            for arguments in ({"mode": "queued-write"}, {"mode": "queued-write", "ref": ref}):
                with pytest.raises(OpError) as refused:
                    commands.op_review_memory(vault, **arguments)
                assert refused.value.code == "QUEUED_WRITE_OWNER_ONLY"
            assert "write_intake" not in commands.op_coordination_status(vault)
    with request_scope(local_owner_principal(surface="mcp")):
        assert commands.op_review_memory(vault, mode="queued-write", ref=ref)["queued_write"]["ref"] == ref


def test_unreadable_ownership_is_not_a_legacy_receipt(vault: Path) -> None:
    owner = local_owner_principal(surface="mcp")
    records = (write_intake.principal_record(owner), {}, "invalid", {"audience_id": "owner", "surface": "mcp"})
    keys = [f"{seq:032x}" for seq in range(len(records))]
    with write_intake._write(vault, create=True) as database:
        database.executemany(
            "INSERT INTO intake (id, command, principal, arguments, state, accepted_at, updated_at, next_attempt_at) "
            "VALUES (?, 'remember', ?, '{}', 'failed', 1, 1, 1)",
            ((key, json.dumps(record)) for key, record in zip(keys, records, strict=True)),
        )
        while not write_intake_access.ensure_index(database):
            pass
    visible, *unreadable = map(write_intake.ref_for, keys)
    listing = write_intake.read(vault, principal=owner)
    assert listing["counts"]["failed"] == 1
    assert [item["ref"] for item in listing["items"]] == [visible]
    for ref in unreadable:
        with pytest.raises(OpError) as refused:
            write_intake.read(vault, ref=ref, principal=owner)
        assert refused.value.code == "QUEUED_WRITE_NOT_FOUND"
        assert write_intake.read(vault, ref=ref)["queued_write"]["arguments"] == {}


def test_incomplete_signed_binding_cannot_borrow_a_valid_receipt_family(vault, monkeypatch):
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "current_receipt_family", lambda _who: "family-a")
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    bound = write_intake.principal_record(sender)
    incomplete = {**bound, "origin_session": {"generation": "1", "audience": "mcp"}}
    valid, broken = "a" * 32, "b" * 32
    with write_intake._write(vault, create=True) as database:
        assert write_intake_access.ensure_index(database)
        database.executemany(
            "INSERT INTO intake (id, command, principal, arguments, state, accepted_at, updated_at, next_attempt_at) "
            "VALUES (?, 'remember', ?, '{}', 'failed', 1, 1, 1)",
            ((key, json.dumps(record)) for key, record in ((valid, bound), (broken, incomplete))),
        )
    listing = write_intake.read(vault, principal=sender)
    assert listing["counts"]["failed"] == 1
    assert [item["ref"] for item in listing["items"]] == [write_intake.ref_for(valid)]
    ref = write_intake.ref_for(broken)
    with pytest.raises(OpError) as withheld:
        write_intake.read(vault, ref=ref, principal=sender)
    assert withheld.value.code == "QUEUED_WRITE_NOT_FOUND"
    assert write_intake.read(vault, ref=ref)["queued_write"]["arguments"] == {}


def test_a_senders_lookup_whose_issuer_check_times_out_retries(vault, monkeypatch):
    """Defect: an issuer check that overran its allowance answered the sender's save as missing."""
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    foreign = replace(sender, client_binding=ClientBinding("https://issuer.invalid", "client-two"))
    checks = {"made": 0, "slow_from": None}
    slow_threads = []

    def login_state(_who, **_kwargs):
        checks["made"] += 1
        if checks["slow_from"] is not None and checks["made"] >= checks["slow_from"]:
            slow_threads.append(threading.current_thread())
            time.sleep(0.3)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", login_state)
    monkeypatch.setattr(write_intake_access, "_ISSUER_SLOT_WAIT_SECONDS", 0)
    monkeypatch.setattr(write_intake_access, "_ISSUER_RELEASE_SECONDS", 0.05)
    # An exact read has `_ISSUER_ADMISSION_SECONDS` per check; shrink it so 0.3 s is an overrun.
    monkeypatch.setattr(write_intake_access, "_ISSUER_ADMISSION_SECONDS", 0.05)
    key = "a" * 32
    with write_intake._write(vault, create=True) as database:
        assert write_intake_access.ensure_index(database)
        database.execute(
            "INSERT INTO intake (id, command, principal, arguments, state, accepted_at, "
            "updated_at, next_attempt_at) VALUES (?, 'remember', ?, '{}', 'failed', 1, 1, 1)",
            (key, json.dumps(write_intake.principal_record(sender))),
        )
    ref = write_intake.ref_for(key)
    assert write_intake.read(vault, ref=ref, principal=sender)["queued_write"]["ref"] == ref
    with pytest.raises(OpError) as withheld:
        write_intake.read(vault, ref=ref, principal=foreign)
    assert withheld.value.code == "QUEUED_WRITE_NOT_FOUND"
    # The entry check passes; the check after the store read overruns its allowance.
    checks["slow_from"] = checks["made"] + 2
    with pytest.raises(OpError) as unchecked:
        write_intake.read(vault, ref=ref, principal=sender)
    assert unchecked.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
    # The overrunning check keeps its login's issuer slot until its thread ends; a later test must not inherit it.
    for thread in slow_threads:
        thread.join(2)
        assert not thread.is_alive()


def test_a_senders_exact_read_of_its_receipt_survives_a_login_check_slower_than_the_short_read_allowance(
    vault, monkeypatch,
):
    """Defect: on a loaded host a login check over `_ISSUER_RELEASE_SECONDS` refused its sender's exact read of the
    receipt as unavailable every time. The read gets `_ISSUER_ADMISSION_SECONDS` for each check."""
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    # An unreserved check may also wait for its login's slot, which the short allowance counts in its total.
    short_total = write_intake_access._ISSUER_SLOT_WAIT_SECONDS + write_intake_access._ISSUER_RELEASE_SECONDS
    check_seconds = 0.6
    assert short_total < check_seconds < write_intake_access._ISSUER_ADMISSION_SECONDS

    def slow_login_state(_who, **_kwargs):
        time.sleep(check_seconds)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", slow_login_state)
    key = "a" * 32
    with write_intake._write(vault, create=True) as database:
        assert write_intake_access.ensure_index(database)
        database.execute(
            "INSERT INTO intake (id, command, principal, arguments, state, accepted_at, "
            "updated_at, next_attempt_at) VALUES (?, 'remember', ?, '{}', 'queued', 1, 1, 1)",
            (key, json.dumps(write_intake.principal_record(sender))),
        )
    ref = write_intake.ref_for(key)

    assert write_intake.read(vault, ref=ref, principal=sender)["queued_write"]["ref"] == ref


def test_a_list_read_survives_a_login_check_slower_than_the_short_read_allowance(vault, monkeypatch):
    """Defect: on a loaded host the review of saves refused a valid login, so an agent that a reply had sent there
    for the name of a failed save could not say which one it was."""
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    check_seconds = 0.4
    assert write_intake_access._ISSUER_RELEASE_SECONDS < check_seconds < write_intake_access._ISSUER_ADMISSION_SECONDS

    def slow_login_state(_who, **_kwargs):
        time.sleep(check_seconds)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", slow_login_state)
    key = "a" * 32
    with write_intake._write(vault, create=True) as database:
        assert write_intake_access.ensure_index(database)
        database.execute(
            "INSERT INTO intake (id, command, principal, arguments, state, accepted_at, "
            "updated_at, next_attempt_at) VALUES (?, 'remember', ?, '{}', 'failed', 1, 1, 1)",
            (key, json.dumps(write_intake.principal_record(sender))),
        )

    with write_intake.receipt_delivery() as delivery:
        page = write_intake.read(vault, principal=sender)
        assert delivery.check_release(sender, has_unsettled=False)

    assert [item["ref"] for item in page["items"]] == [write_intake.ref_for(key)]


@pytest.mark.parametrize(("state", "code"), [
    (auth_sessions.OriginLogin.UNREADABLE, "QUEUED_WRITE_STATUS_UNAVAILABLE"),
    (auth_sessions.OriginLogin.NOT_VALID, None),
])
def test_a_list_that_cannot_leave_says_whether_to_send_the_read_again(vault, monkeypatch, state, code):
    """Defect: a last login check that ran out of time withheld the list as a changed authorization. The list stays
    withheld in both states; only a login that was refused is called refused."""
    from evermatter.governance.authorization_request import AuthorizationContextUnavailable

    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    current = auth_sessions.OriginLogin.VALID
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda *_args, **_kwargs: current)
    with write_intake.receipt_delivery() as delivery:
        write_intake.read(vault, principal=sender)
        current = state
        with pytest.raises(OpError if code else AuthorizationContextUnavailable) as withheld:
            delivery.check_release(sender, has_unsettled=False)

    if code:
        assert withheld.value.code == code
        assert "committed" not in withheld.value.details


def test_a_call_that_reads_only_the_counts_is_not_reported_as_a_read(vault, monkeypatch):
    """A settings change reads the counts of its caller's saves for its reply, after the change ran. A login refused
    at the last check must not have it reported as a read that changed nothing."""
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda *_a, **_k: auth_sessions.OriginLogin.VALID)
    with write_intake.receipt_delivery() as delivery:
        write_intake.caller_saves(vault, sender)
        assert delivery.read_reservation is not None and not delivery.lists_receipts
    with write_intake.receipt_delivery() as delivery:
        write_intake.read(vault, principal=sender)
        assert delivery.lists_receipts


@pytest.mark.anyio
async def test_an_exact_lookup_round_holds_every_issuer_check_at_the_save_allowance(monkeypatch):
    """The round that serves an exact receipt read cuts off at one fixed time, so it must fit each of its issuer
    checks at the allowance a save's login check gets, or a slow login check fails every round."""
    import anyio

    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    check_seconds = 0.4
    assert write_intake_access._ISSUER_RELEASE_SECONDS < check_seconds < write_intake_access._ISSUER_ADMISSION_SECONDS

    def slow_login_state(_who, **_kwargs):
        time.sleep(check_seconds)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", slow_login_state)
    # One round per lookup: the round's own length is under test, not the repeat.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0)

    def three_checks():
        # The lookup's issuer checks: before the store read, after it, and the transport's final check.
        for _ in range(3):
            if write_intake_access.release_state(sender, exact=True) is not auth_sessions.OriginLogin.VALID:
                raise write_intake_access.StatusUnavailable

    async def released():
        await anyio.to_thread.run_sync(three_checks)
        return "released"

    assert await write_intake_access.bounded_reference_response(sender, released) == "released"


@pytest.mark.parametrize("store_exists", [True, False])
def test_signed_receipt_counts_keep_their_slot_until_final_authority(vault, monkeypatch, store_exists):
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    if store_exists:
        with write_intake._write(vault, create=True) as database:
            assert write_intake_access.ensure_index(database)
    state = auth_sessions.OriginLogin.VALID
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_kwargs: state)
    with write_intake.receipt_delivery() as delivery:
        assert write_intake.status(vault, principal=sender)["queued"] == 0
        assert not write_intake_access.can_release(sender)
        assert delivery.check_release(sender, has_unsettled=False)
        state = auth_sessions.OriginLogin.UNREADABLE
        with pytest.raises(write_intake._ReceiptCountsUnavailable):
            delivery.check_release(sender, has_unsettled=False)
    state = auth_sessions.OriginLogin.VALID
    assert write_intake_access.can_release(sender)


def test_signed_status_uses_the_oldest_acceptance_time_after_a_clock_step(vault, monkeypatch):
    from types import SimpleNamespace

    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    now = time.time()
    with write_intake._write(vault, create=True) as database:
        assert write_intake_access.ensure_index(database)
        for receipt, seconds in (("a" * 32, 10), ("b" * 32, 60)):
            accepted_at = now - seconds
            database.execute(
                "INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at) "
                "VALUES (?, 'remember', '{}', ?, 'queued', ?, ?, ?)",
                (receipt, json.dumps(write_intake.principal_record(sender)), accepted_at, accepted_at, accepted_at),
            )
    monkeypatch.setattr(write_intake, "time", SimpleNamespace(**{**vars(time), "time": lambda: now}))
    status = write_intake.status(vault, principal=sender)
    assert status["queued"] == 2 and status["oldest_open_age_seconds"] == 60.0


@pytest.mark.parametrize("clock_rollback", [False, True])
def test_exact_polling_leaves_capacity_to_accept_and_release_a_new_save(
    vault, managers, drainer, monkeypatch, clock_rollback,
):
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    # Check the capacity split itself: a held slot refuses at once instead of waiting for its release.
    monkeypatch.setattr(write_intake_access, "_ISSUER_SLOT_WAIT_SECONDS", 0)
    # The held poll must outlast a whole busy save on a loaded runner; releasing it ends the poll at once.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 30)
    if clock_rollback:
        with write_intake._write(vault, create=True) as database:
            write_intake._add_retry_indexes(database)
            assert write_intake_access.ensure_index(database)
        monkeypatch.setattr(drainer, "retry_index_may_miss", lambda _checked_at: True)

    def send_during_poll():
        with write_intake.receipt_delivery() as delivery:
            result = _send(_command("remember"), vault, _remember_kwargs(vault, 964), principal=sender)
            assert delivery.receipt
            assert delivery.check_release(sender, has_unsettled=False)
        return result

    async def send():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def prepare():
            entered.set()
            await release.wait()
            return True

        polling = asyncio.create_task(write_intake_access.bounded_reference_response(sender, prepare))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            assert not await asyncio.to_thread(write_intake_access.can_release, sender, exact=True)
            ordinary = write_intake_access.reserve_receipt_reader(sender)
            assert ordinary is not None
            try:
                with monkeypatch.context() as guard:
                    request_thread = threading.get_ident()
                    snapshot = write_intake._bounded_receipt_snapshot

                    def must_not_open(root):
                        if threading.get_ident() == request_thread:
                            pytest.fail("a signed read without issuer capacity opened the intake")
                        return snapshot(root)

                    guard.setattr(write_intake, "_bounded_receipt_snapshot", must_not_open)
                    with pytest.raises(OpError) as retry:
                        write_intake.read(vault, principal=sender)
                    assert retry.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
                    assert write_intake.status(vault, principal=sender) == {"state": "unknown"}
            finally:
                ordinary.close()
            receipt = await asyncio.to_thread(send_during_poll)
            assert not polling.done()
        finally:
            release.set()
            await polling
        return receipt

    with _Hold(holder, vault):
        receipt = asyncio.run(send())
        saved = write_intake.read(vault, ref=receipt["queued_write"]["ref"])["queued_write"]
        assert saved["state"] in ("queued", "applying")


def test_two_busy_saves_from_one_login_can_both_be_admitted(vault, managers, drainer, monkeypatch):
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))

    def responsive_issuer(_who, *, require_owner=False):
        if require_owner:
            time.sleep(0.02)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", responsive_issuer)
    arguments = [_remember_kwargs(vault, number) for number in (959, 960)]
    with _Hold(holder, vault), ThreadPoolExecutor(max_workers=2) as worker:
        futures = [worker.submit(_send, _command("remember"), vault, argument, principal=sender)
                   for argument in arguments]
        refs = [future.result(timeout=3)["queued_write"]["ref"] for future in futures]
        assert refs[0] != refs[1]
        assert all(write_intake.read(vault, ref=ref)["queued_write"]["state"] in ("queued", "applying") for ref in refs)


def test_a_save_whose_login_check_cannot_finish_is_queued_and_applied_once_its_login_verifies(
    vault, managers, drainer, monkeypatch,
):
    """Defect (2026-12-06): an issuer check that overran at admission refused the save before custody.

    The connector never resends a refusal, so a save that its agent did not send again was lost.
    """
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    authority = auth_sessions.OriginLogin.UNREADABLE
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_options: authority)
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 963)

    def send_while_the_issuer_cannot_answer():
        with write_intake.receipt_delivery() as delivery:
            receipt = _send(remember, vault, arguments, principal=sender)
        ref = receipt["queued_write"]["ref"]
        assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "queued"
        # The reply names this save alone, with no queue position, and an issuer that still cannot answer releases it.
        assert receipt["queued_write"]["position"] is None
        assert delivery.check_release(sender, has_unsettled=False) is False
        with pytest.raises(OpError) as resent:
            _send(remember, vault, arguments, principal=sender)
        assert resent.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        assert resent.value.details == {"status": "retryable", "committed": None}
        return receipt

    def login_verifies():
        nonlocal authority
        authority = auth_sessions.OriginLogin.VALID

    (receipt,) = _hold_and_queue(holder, vault, send_while_the_issuer_cannot_answer,
                                 monkeypatch=monkeypatch, then=login_verifies)
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 963")) == 1


@pytest.mark.parametrize("claim_read", [True, False], ids=["free_claim", "unread_claim"])
def test_a_save_admitted_unverified_is_never_applied_when_its_login_has_ended(
    vault, managers, drainer, monkeypatch, claim_read
):
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    authority = auth_sessions.OriginLogin.UNREADABLE
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_options: authority)
    remember = _command("remember")

    def login_ends():
        nonlocal authority
        authority = auth_sessions.OriginLogin.NOT_VALID

    def send():
        with nullcontext() if claim_read else _unread_claims(monkeypatch):
            return _send(remember, vault, _remember_kwargs(vault, 964), principal=sender)

    (receipt,) = _hold_and_queue(holder, vault, send, monkeypatch=monkeypatch, then=login_ends)
    ref = receipt["queued_write"]["ref"]
    failed = _wait_for_state(vault, ref, "failed")
    # The queue saved nothing; whether an earlier send landed is known only where the claim was read.
    assert failed["error"]["committed"] is (False if claim_read else None), failed
    assert failed["error"]["code"] == write_intake.LOGIN_REVOKED
    # The owner can tell a login never verified from a verified login that ended later.
    assert failed["error"]["message"].startswith("the service could not verify the login that sent this save")
    assert failed["arguments"]["slug"] == "queued-save-964"
    assert _pages_titled(vault, "Queued save 964") == []
    # The owner's list and the owner's next reply name the failed save.
    assert [(item["ref"], item["state"]) for item in write_intake.read(vault)["items"]] == [(ref, "failed")]
    owner_reply = _send(remember, vault, _remember_kwargs(vault, 965))
    assert owner_reply["unsettled_writes"]["diagnostics"]["other_logins_failed"] == 1
    assert owner_reply["unsettled_writes"]["diagnostics"]["next_step"] == "evermatter intake list"
    # Defect (21 Dec 2026): the settings counted every login's failed saves beside a list of the caller's own,
    # so they said a save had failed where that list showed none.
    settings = " ".join(map(str, _send(_command("memory_settings"), vault, {}, scope=None)["state"]))
    assert "1 save failed and stays listed" not in settings
    # The login that sent it has ended and lists nothing; the owner's list on the vault's host shows it.
    assert ("1 save sent through another app or login connected to this memory failed; "
            "`evermatter intake list` on the vault's host shows it.") in settings
    # A reply that accepts a save before its login is verified counts none of that login's other saves.
    with _Hold(holder, vault):
        authority = auth_sessions.OriginLogin.UNREADABLE
        with write_intake.receipt_delivery():
            _send(remember, vault, _remember_kwargs(vault, 966), principal=sender)
            assert write_intake_notice.save_notice(vault, sender) is None
        authority = auth_sessions.OriginLogin.VALID
        with write_intake.receipt_delivery():
            _send(remember, vault, _remember_kwargs(vault, 967), principal=sender)
            assert write_intake_notice.save_notice(vault, sender) is not None


def test_admission_refuses_an_ended_login_and_rechecks_a_verified_receipt_at_release(
    vault, managers, drainer, monkeypatch,
):
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    authority = auth_sessions.OriginLogin.NOT_VALID
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_options: authority)
    remember = _command("remember")
    with _Hold(holder, vault):
        with pytest.raises(OpError) as ended:
            _send(remember, vault, _remember_kwargs(vault, 966), principal=sender)
        assert ended.value.code == "QUEUED_WRITE_NOT_FOUND"
        assert write_intake.read(vault)["items"] == []

        authority = auth_sessions.OriginLogin.VALID
        with write_intake.receipt_delivery() as delivery:
            receipt = _send(remember, vault, _remember_kwargs(vault, 967), principal=sender)
        authority = auth_sessions.OriginLogin.UNREADABLE
        with pytest.raises(OpError) as after:
            delivery.check_release(sender, has_unsettled=False)
        assert after.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        assert after.value.details == {"status": "retryable", "committed": None}
        assert [row["ref"] for row in write_intake.read(vault)["items"]] == [receipt["queued_write"]["ref"]]


def test_mcp_reply_carries_the_receipt_of_a_save_whose_login_check_cannot_finish(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Defect: the reply of a save stored without its login check ran the unbounded session-store check, so a slow
    or failing store withheld the receipt, or answered that the login was unavailable, of a save it had stored."""
    from evermatter import derived_drain

    _writer, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    authority = auth_sessions.OriginLogin.UNREADABLE
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_options: authority)
    stored = threading.Event()
    accept = write_intake.Admission._accept

    def accept_and_note(self, **options):
        receipt = accept(self, **options)
        stored.set()
        return receipt

    async def session_store(_who) -> bool:
        # The session store answers the entry check, then fails once the intake has stored the save.
        return not stored.is_set()

    monkeypatch.setattr(write_intake.Admission, "_accept", accept_and_note)
    monkeypatch.setattr(auth_sessions, "origin_session_active", session_store)
    monkeypatch.setattr(principal_module, "resolve_mcp_principal", lambda: sender)
    monkeypatch.setenv("EVERMATTER_FAST_DURABLE_ACK", "1")
    monkeypatch.setattr(derived_drain, "start", lambda _root: None)
    server = _mcp_server(monkeypatch, tmp_path)
    edit = {"note": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
            "action": "replace_text", "old_text": "1%, 5%, 25%, 100%", "new_text": "1%, 10%, 50%, 100%",
            "why": "A source corrected the cohort steps."}

    async def send():
        nonlocal authority
        async with Client(server) as client:
            with _Hold(holder, vault):
                result = await client.call_tool(*public_call("edit_note", edit), raise_on_error=False)
            assert not result.is_error, _reply_text(result)
            receipt = result.structured_content
            assert receipt["state"] == "queued" and receipt["queued_write"]["position"] is None, receipt
            authority = auth_sessions.OriginLogin.VALID
            # Wait inside the session: the server's shutdown stops the vault's drainer.
            _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")

    asyncio.run(send())


def test_one_login_holds_a_bounded_number_of_unverified_saves(vault, managers, drainer, monkeypatch):
    """A save stored before its login is verified counts against that login alone, and the refusal over the bound
    keeps no copy, which would spend the kept capacity that every login shares."""
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_MAX_UNVERIFIED_PER_LOGIN", "2")
    _, holder = managers
    signed = replace(local_owner_principal(surface="mcp"), client_binding=ClientBinding("https://issuer.invalid", "client-one"))
    unchecked = replace(signed, origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    other = replace(signed, origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_options: auth_sessions.OriginLogin.UNREADABLE)
    remember = _command("remember")
    with _Hold(holder, vault):
        held = [_send(remember, vault, _remember_kwargs(vault, number), principal=unchecked) for number in (970, 971)]
        over_arguments = _remember_kwargs(vault, 972)
        with pytest.raises(OpError) as over:
            _send(remember, vault, over_arguments, principal=unchecked)
        assert over.value.code == "WRITE_INTAKE_BUSY"
        assert over.value.details == {"status": "retryable", "committed": False, "cause": "write_intake_unverified_full"}
        with request_scope(unchecked):
            write_intake_kept.keep_exit(vault, remember, over_arguments, over.value)
        assert not hasattr(over.value, "kept")
        # Nobody could read whether an earlier send of the save landed, so the refusal does not deny it.
        with _unread_claims(monkeypatch), pytest.raises(OpError) as unread:
            _send(remember, vault, over_arguments, principal=unchecked)
        assert unread.value.details == {**over.value.details, "committed": None}
        assert unread.value.code == "WRITE_INTAKE_BUSY" and write_intake.refuses_login(unread.value)
        accepted = _send(remember, vault, _remember_kwargs(vault, 973), principal=other)
        assert sorted(item["ref"] for item in write_intake.read(vault)["items"]) == sorted(
            receipt["queued_write"]["ref"] for receipt in (*held, accepted))


@pytest.mark.parametrize("verified_by", ["a verified save", "the release check"])
def test_a_login_the_issuer_answers_for_leaves_the_unverified_bound(vault, managers, drainer, monkeypatch, verified_by):
    """The bound holds only while the issuer has never answered for a login. Defect: a login verified once kept its
    earlier saves counted, so one slow check later refused its next save, which nothing kept."""
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    authority = auth_sessions.OriginLogin.UNREADABLE
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_options: authority)
    remember = _command("remember")
    with _Hold(holder, vault):
        for number in range(980, 987):
            _send(remember, vault, _remember_kwargs(vault, number), principal=sender)
        with write_intake.receipt_delivery() as delivery:
            _send(remember, vault, _remember_kwargs(vault, 987), principal=sender)
        with pytest.raises(OpError) as over:
            _send(remember, vault, _remember_kwargs(vault, 988), principal=sender)
        assert over.value.details["cause"] == "write_intake_unverified_full"
        authority = auth_sessions.OriginLogin.VALID
        if verified_by == "the release check":
            assert delivery.check_release(sender, has_unsettled=False) is True
        else:
            _send(remember, vault, _remember_kwargs(vault, 989), principal=sender)
        authority = auth_sessions.OriginLogin.UNREADABLE
        accepted = _send(remember, vault, _remember_kwargs(vault, 988), principal=sender)
        assert accepted["state"] == "queued"


def test_a_fetched_source_is_refused_while_its_login_check_cannot_finish(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No link is fetched for a login that the issuer has not verified; the receipt keeps no signed link to fetch later."""
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    fetched = _fetch_figures(monkeypatch, tmp_path)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_options: auth_sessions.OriginLogin.UNREADABLE)
    with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"), \
            pytest.raises(OpError) as refused:
        _send(_command("capture_source"), vault, _FIGURES_CAPTURE, principal=caller, scope=retry,
              injected=(schema_module.load_source_schema(vault),))
    assert refused.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
    assert refused.value.details == {"status": "retryable", "committed": False}
    assert fetched == [] and write_intake.read(vault)["items"] == []


def test_personal_receipt_release_uses_the_original_verified_login(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3
    from contextlib import contextmanager

    _, holder = managers
    legacy = local_owner_principal(surface="mcp")
    sender = replace(legacy, client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    other_client = replace(sender, client_binding=ClientBinding("https://issuer.invalid", "client-two"),
                           origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    fresh_login = replace(sender, origin_session=OriginSessionBinding("login-c", "1", "mcp"))
    revoked, unreadable = set(), set()

    def login_state(who, *, require_owner=False):
        if require_owner and who.origin_session.session_id in revoked:
            return auth_sessions.OriginLogin.NOT_VALID
        if require_owner and who.origin_session.session_id in unreadable:
            return auth_sessions.OriginLogin.UNREADABLE
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", login_state)
    remember, review = _command("remember"), _command("review_memory")
    arguments = _remember_kwargs(vault, 965)
    with _Hold(holder, vault):
        ref = _send(remember, vault, arguments, principal=sender)["queued_write"]["ref"]
        scoped = _send(review, vault, {"mode": "queued-write", "ref": ref}, principal=replace(sender), scope=None)
        assert scoped["queued_write"]["arguments"]["content"] == arguments["content"]
        for caller in (legacy, other_client, fresh_login):
            failures = []
            for named in (ref, write_intake.ref_for("unrecorded")):
                with pytest.raises(OpError) as refused:
                    _send(review, vault, {"mode": "queued-write", "ref": named}, principal=caller, scope=None)
                failures.append(refused.value.as_public_dict())
            assert failures[0] == failures[1] and failures[0]["code"] == "QUEUED_WRITE_NOT_FOUND"
            listing = _send(review, vault, {"mode": "queued-write"}, principal=caller, scope=None)
            assert listing["items"] == [] and sum(listing["counts"].values()) == 0
        snapshot = write_intake._bounded_receipt_snapshot
        payload_reads = []

        def watch_reads(action, table, column, *_context):
            if action == sqlite3.SQLITE_READ and table == "intake" and column in ("arguments", "outcome", "error"):
                payload_reads.append(column)
            return sqlite3.SQLITE_OK

        @contextmanager
        def observed_snapshot(root):
            with snapshot(root) as connection:
                connection.set_authorizer(watch_reads)
                yield connection

        with monkeypatch.context() as capture:
            capture.setattr(write_intake, "_bounded_receipt_snapshot", observed_snapshot)
            with pytest.raises(OpError) as same_key:
                _send(remember, vault, arguments, principal=fresh_login)
        assert payload_reads == []
        assert same_key.value.code in ("SAVE_ALREADY_SENT", "QUEUED_WRITE_STATUS_UNAVAILABLE")
        assert same_key.value.details["committed"] is None
        assert ref not in str(same_key.value.as_public_dict())
        # An issuer that cannot answer leaves the sender's own save unconfirmed, never missing.
        unreadable.add(sender.origin_session.session_id)
        unconfirmed = []
        for named in (ref, write_intake.ref_for("unrecorded")):
            with pytest.raises(OpError) as refused:
                _send(review, vault, {"mode": "queued-write", "ref": named}, principal=sender, scope=None)
            unconfirmed.append(refused.value.as_public_dict())
        assert unconfirmed[0] == unconfirmed[1] and unconfirmed[0]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        with pytest.raises(OpError) as resent:
            _send(remember, vault, arguments, principal=sender)
        assert resent.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        assert resent.value.details == {"status": "retryable", "committed": None}
        unreadable.clear()

        @contextmanager
        def login_lapses_during_read(root):
            with snapshot(root) as connection:
                unreadable.add(sender.origin_session.session_id)
                yield connection

        # A list names no single save, so a login unconfirmed after its read stays retryable too.
        with monkeypatch.context() as lapse:
            lapse.setattr(write_intake, "_bounded_receipt_snapshot", login_lapses_during_read)
            with pytest.raises(OpError) as listed:
                _send(review, vault, {"mode": "queued-write"}, principal=sender, scope=None)
        assert listed.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        unreadable.clear()
        revoked.add(sender.origin_session.session_id)
        with pytest.raises(OpError) as stale:
            _send(review, vault, {"mode": "queued-write", "ref": ref}, principal=sender, scope=None)
        assert stale.value.code == "QUEUED_WRITE_NOT_FOUND"
        assert write_intake.read(vault, ref=ref)["queued_write"]["ref"] == ref


def test_parallel_resends_from_one_login_never_report_their_own_save_missing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))

    def slow_issuer(_who, *, require_owner=False):
        if require_owner:
            time.sleep(0.1)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", slow_issuer)
    remember = _command("remember")
    arguments = [_remember_kwargs(vault, number) for number in (957, 958, 959, 960)]

    def resend(argument):
        try:
            return _send(remember, vault, argument, principal=sender)["queued_write"]["ref"]
        except OpError as error:
            # More resends than issuer slots may wait out the login check, which the sender can retry.
            assert error.code == "QUEUED_WRITE_STATUS_UNAVAILABLE", error.code
            return None

    with _Hold(holder, vault):
        refs = [_send(remember, vault, argument, principal=sender)["queued_write"]["ref"] for argument in arguments]
        with ThreadPoolExecutor(max_workers=len(arguments)) as worker:
            answers = list(worker.map(resend, arguments, timeout=10))
        assert [answer or resend(argument) for answer, argument in zip(answers, arguments, strict=True)] == refs


def test_a_busy_hosts_slow_login_check_queues_the_save_instead_of_refusing_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))

    checks = []

    def busy_issuer(_who, *, require_owner=False):
        # Slower than a status read's whole allowance, as the login store answered on a loaded host.
        checks.append(require_owner)
        time.sleep(0.7)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", busy_issuer)
    with _Hold(holder, vault):
        answer = _send(_command("remember"), vault, _remember_kwargs(vault, 961), principal=sender)
    assert checks, "the save never checked its login"
    assert answer["queued_write"]["status"] == "accepted"
    assert answer["queued_write"]["ref"].startswith(write_intake.REF_PREFIX)


def test_legacy_alias_backfill_skips_logins_without_rotating_access_ids(vault: Path) -> None:
    from evermatter.governance.principal import LOCAL_INGRESS_ISSUER_FAMILY

    access = write_intake.write_intake_access
    origin = cloud_origin.Origin("tenant", "cell", "app", "login", "family", "https://cell.invalid")
    owner = local_owner_principal(surface="mcp")
    gateway = replace(owner, issuer_family=cloud_cell.issuer_family(origin.cell_id),
                      client_binding=origin.client_binding(), origin_session=origin.session())
    local = replace(owner, issuer_family=LOCAL_INGRESS_ISSUER_FAMILY,
                    client_binding=ClientBinding("http://127.0.0.1", "local-app"),
                    origin_session=OriginSessionBinding("access", "1", "local-mcp"))
    personal = replace(local, issuer_family="mcp-oauth:fixture",
                       client_binding=ClientBinding("https://issuer.invalid", "personal-app"))
    bindings = tuple(write_intake.principal_record(caller) for caller in (gateway, local, personal))

    def add(database, number, binding):
        database.execute(
            "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
            "VALUES (?, 'remember', ?, 'queued', 1, 1, 1)", (str(number), json.dumps(binding)),
        )

    with write_intake._write(vault, create=True) as database:
        for number, binding in enumerate(bindings):
            add(database, number, binding)
        assert not access.ensure_index(database)
        assert access.ensure_index(database)
        for number, binding in enumerate(bindings, start=len(bindings)):
            add(database, number, binding)
        aliases = database.execute("SELECT access_scope FROM intake_legacy_aliases").fetchall()
    assert [row[0] for row in aliases] == [access.recorded_scope(bindings[-1])]
    assert [access.may_need_alias(binding) for binding in bindings] == [False, False, True]


def test_a_queued_ref_has_no_position_when_failures_fill_its_first_page(vault: Path) -> None:
    access = write_intake.write_intake_access
    owner = replace(local_owner_principal(surface="mcp"), administrative_ingress=False)
    record = write_intake.principal_record(owner)
    with write_intake._write(vault, create=True) as database:
        assert access.ensure_index(database)
        database.executemany(
            "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
            "VALUES (?, 'remember', ?, 'failed', 1, 1, 1)",
            ((f"{seq:032x}", json.dumps(record)) for seq in range(write_intake._LIST_LIMIT)),
        )
        queued = database.execute(
            "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
            "VALUES ('queued', 'remember', ?, 'queued', 1, 1, 1)", (json.dumps(record),),
        ).lastrowid
        assert write_intake._position(database, queued, access.scopes(record)) is None
        database.execute("DELETE FROM intake WHERE seq = 1")
        assert write_intake._position(database, queued, access.scopes(record)) == 1


def test_applied_expiry_removes_one_batch_and_keeps_failed_saves(vault: Path) -> None:
    access = write_intake.write_intake_access
    old = time.time() - write_intake.APPLIED_RETENTION_SECONDS - 10
    with write_intake._write(vault, create=True) as database:
        assert access.ensure_index(database)
        database.executemany(
            "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at, finished_at) "
            "VALUES (?, 'remember', '{}', ?, 1, 1, 1, ?)",
            [(str(seq), "applied", old) for seq in range(write_intake._APPLIED_PRUNE_ROWS + 2)]
            + [("recent", "applied", time.time()), ("failed", "failed", old)],
        )
    write_intake._prune_applied(vault)
    with write_intake._store(vault, mode="read") as database:
        ids = {row[0] for row in database.execute("SELECT id FROM intake")}
        counts = {row[0]: row[1] for row in database.execute("SELECT state, n FROM intake_receipt_counts")}
    assert ids == {str(write_intake._APPLIED_PRUNE_ROWS), str(write_intake._APPLIED_PRUNE_ROWS + 1), "recent", "failed"}
    assert counts == {"applied": 3, "failed": 1}


def test_oauth_refresh_keeps_the_original_receipt_and_retry_identity(vault, tmp_path, managers, drainer, monkeypatch):
    from types import SimpleNamespace

    from fastmcp.server import dependencies
    from test_session_oauth import _proxy

    from evermatter import command_surface, server_auth

    _, holder = managers
    issuer = "https://memory.example"
    monkeypatch.setenv("EVERMATTER_BASE_URL", issuer)
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "42")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "github:42")
    authority = auth_sessions.SessionAuthority.local(
        directory=tmp_path / "receipt-issuer", signing_root="disposable-issuer-key",
        issuer=issuer, audience=f"{issuer}/mcp", allowed_github_user_id=42,
    )
    monkeypatch.setattr(server_auth, "build_session_authority", lambda **_kwargs: authority)
    proxy = _proxy(authority=authority)
    scopes = ("offline_access", "exomem:read", "exomem:write")

    async def tokens():
        identity = auth_sessions.SessionIdentity(42, "fixture-owner")
        access, original, refresh = await authority.issue_offline(client_id="reader", scopes=scopes, identity=identity)
        rotated_access, rotated, _ = await authority.rotate_refresh(refresh, client_id="reader", scopes=scopes)
        other_access, _, _ = await authority.issue_offline(client_id="reader", scopes=scopes, identity=identity)
        assert original.session_id != rotated.session_id and original.family_id == rotated.family_id
        return [await proxy.load_access_token(bearer) for bearer in (access, rotated_access, other_access)]

    first, refreshed, different = asyncio.run(tokens())

    def send(token, tool, arguments):
        with monkeypatch.context() as request:
            request.setattr(dependencies, "get_access_token", lambda: token)
            caller = principal_module.resolve_mcp_principal()
            retry = command_surface.mcp_retry_scope()
            assert caller.remote_owner and retry is not None
            return _send(_command(tool), vault, arguments, principal=caller, scope=retry)

    older, now = _remember_kwargs(vault, 971), _remember_kwargs(vault, 973)
    real_claim = write_intake._claim_head
    allow_apply = threading.Event()
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: real_claim(root) if allow_apply.is_set() else 0.05)

    def alias_resolved() -> bool:
        with write_intake._store(vault, mode="read") as database:
            return database.execute("SELECT 1 FROM intake_legacy_aliases "
                                    "WHERE family_scope IS NOT NULL AND done = 1").fetchone() is not None

    with _Hold(holder, vault):
        with monkeypatch.context() as previous:
            previous.setattr(auth_sessions, "current_receipt_family", lambda _who: None)
            older_ref = send(first, "remember", older)["queued_write"]["ref"]
        current_ref = send(first, "remember", now)["queued_write"]["ref"]
        with drainer._condition:
            assert drainer._condition.wait_for(alias_resolved, timeout=5)
        for args, ref in ((older, older_ref), (now, current_ref)):
            poll = {"mode": "queued-write", "ref": ref}
            assert send(refreshed, "review_memory", poll)["queued_write"]["ref"] == ref
            assert send(refreshed, "remember", args)["queued_write"]["ref"] == ref
            with pytest.raises(OpError) as refused:
                send(different, "review_memory", poll)
            assert refused.value.code == "QUEUED_WRITE_NOT_FOUND"
        listing = send(refreshed, "review_memory", {"mode": "queued-write"})
        assert listing["coverage"] == "partial"
        assert [item["ref"] for item in listing["items"]] == [current_ref]
    allow_apply.set()
    for ref in (older_ref, current_ref):
        _wait_for_state(vault, ref, "applied")

    with monkeypatch.context() as request:
        request.setattr(dependencies, "get_access_token", lambda: different)
        foreign_binding = write_intake.principal_record(principal_module.resolve_mcp_principal())
    with write_intake._write(vault) as database:
        database.execute(
            "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
            "next_attempt_at, finished_at) SELECT ?, origin, origin_ttl, command, ?, 'failed', accepted_at, "
            "updated_at, next_attempt_at, finished_at FROM intake WHERE id = ?",
            ("b" * 32, json.dumps(foreign_binding), older_ref.removeprefix(write_intake.REF_PREFIX)),
        )
        # A backward wall-clock adjustment put the later save's expiry before the first save's expiry.
        database.execute(
            "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
            "next_attempt_at, finished_at, outcome) SELECT ?, origin, origin_ttl, command, principal, state, "
            "accepted_at, updated_at, next_attempt_at, finished_at - 60, outcome FROM intake WHERE id = ?",
            ("d" * 32, current_ref.removeprefix(write_intake.REF_PREFIX)),
        )
        database.execute(
            "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
            "next_attempt_at, finished_at) SELECT ?, origin, origin_ttl, command, ?, 'failed', accepted_at, "
            "updated_at, next_attempt_at, finished_at - 80 FROM intake WHERE id = ?",
            ("e" * 32, json.dumps(foreign_binding), current_ref.removeprefix(write_intake.REF_PREFIX)),
        )
        (original_expiry,) = database.execute(
            "SELECT finished_at + origin_ttl FROM intake WHERE id = ?", (current_ref.removeprefix(write_intake.REF_PREFIX),),
        ).fetchone()
        # Many already-expired successors must not hide a live receipt from either login.
        database.executemany(
            "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
            "next_attempt_at, finished_at) SELECT ?, origin, origin_ttl, command, principal, 'failed', accepted_at, "
            "updated_at, next_attempt_at, finished_at - 86400 FROM intake WHERE id = ?",
            ((f"{succ:032x}", ref.removeprefix(write_intake.REF_PREFIX))
             for succ, ref in enumerate((older_ref, current_ref) * 24, start=1)),
        )
    write_intake.stop(vault)
    write_intake.start(vault)
    assert send(refreshed, "remember", older)["queued_write"]["ref"] == older_ref
    assert send(refreshed, "remember", now)["queued_write"]["ref"] == write_intake.ref_for("d" * 32)

    identity_held, release_identity = threading.Event(), threading.Event()

    def hold_intake_identity():
        with holder.reserved_identity_guard(
            vault, domains=(write_intake.STORE_ID,), exclusive=False, advance_generation=False,
        ):
            identity_held.set()
            assert release_identity.wait(5)

    with monkeypatch.context() as clock:
        clock.setattr(write_intake, "time", SimpleNamespace(**{**vars(time), "time": lambda: original_expiry - 30}))
        with ThreadPoolExecutor(max_workers=1) as pool:
            held = pool.submit(hold_intake_identity)
            try:
                assert identity_held.wait(5)
                with pytest.raises(OpError) as unavailable:
                    send(refreshed, "remember", now)
            finally:
                release_identity.set()
            held.result(timeout=5)
            assert unavailable.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        assert send(refreshed, "remember", now)["queued_write"]["ref"] == current_ref
    own = send(refreshed, "review_memory", {"mode": "queued-write", "ref": older_ref})
    assert own["queued_write"]["ref"] == older_ref
    assert len(_pages_titled(vault, "Queued save 971")) == 1
    assert len(_pages_titled(vault, "Queued save 973")) == 1

    with monkeypatch.context() as request:
        request.setattr(dependencies, "get_access_token", lambda: first)
        old_session = principal_module.resolve_mcp_principal().origin_session.session_id
    asyncio.run(authority.tombstone(old_session, reason="fixture logout"))
    storage_get = authority._storage.get
    checked_old_login, let_issuer_finish = threading.Event(), threading.Event()

    async def hold_old_login(key, *, collection):
        if key == old_session and collection == authority.sessions_collection:
            checked_old_login.set()
            assert await asyncio.to_thread(let_issuer_finish.wait, 5)
        return await storage_get(key, collection=collection)

    monkeypatch.setattr(authority._storage, "get", hold_old_login)
    failures = []
    try:
        for ref in (older_ref, write_intake.ref_for("c" * 32)):
            with pytest.raises(OpError) as unavailable:
                send(different, "review_memory", {"mode": "queued-write", "ref": ref})
            failures.append(unavailable.value.as_public_dict())
        assert not checked_old_login.is_set()
    finally:
        let_issuer_finish.set()
    assert failures[0] == failures[1]


def test_an_unconfirmed_login_cannot_tell_whether_intake_storage_exists(vault, managers, drainer, monkeypatch):
    _, holder = managers
    stale = replace(local_owner_principal(surface="mcp"),
                    client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                    origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.UNREADABLE)
    status, review = _command("coordination_status"), _command("review_memory")
    assert _send(status, vault, {}, principal=stale, scope=None)["write_intake"] == {"state": "unknown"}
    with pytest.raises(OpError) as missing:
        _send(review, vault, {"mode": "queued-write"}, principal=stale, scope=None)

    monkeypatch.setattr(write_intake.write_intake_access, "ensure_index", lambda _conn: None)
    with _Hold(holder, vault):
        _send(_command("remember"), vault, _remember_kwargs(vault, 975))
        assert _send(status, vault, {}, principal=stale, scope=None)["write_intake"] == {"state": "unknown"}
        with pytest.raises(OpError) as legacy_store:
            _send(review, vault, {"mode": "queued-write"}, principal=stale, scope=None)
        assert legacy_store.value.as_public_dict() == missing.value.as_public_dict()


def test_a_busy_save_does_not_build_the_legacy_scope_index(vault, managers, drainer, monkeypatch):
    _, holder = managers
    remember = _command("remember")
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    with _Hold(holder, vault), monkeypatch.context() as previous:
        previous.setattr(write_intake.write_intake_access, "ensure_index", lambda _conn: None)
        older_ref = _send(remember, vault, _remember_kwargs(vault, 976))["queued_write"]["ref"]
    write_intake.stop(vault)
    write_intake.start(vault)
    caller = threading.get_ident()
    attempts = []

    def spent(_conn):
        attempts.append(threading.get_ident())
        raise TimeoutError("legacy scope work budget ended")

    monkeypatch.setattr(write_intake.write_intake_access, "ensure_index", spent)
    with _Hold(holder, vault):
        accepted = _send(remember, vault, _remember_kwargs(vault, 977))["queued_write"]
    assert accepted["ref"] != older_ref and accepted["position"] is None
    assert caller not in attempts


def test_a_save_recovers_scope_after_the_first_acceptance_rolls_back(vault, managers, drainer, monkeypatch):
    _, holder = managers
    command, arguments = _command("remember"), _remember_kwargs(vault, 978)

    def interrupted(_conn):
        raise TimeoutError("scope setup interrupted during first acceptance")

    with _Hold(holder, vault):
        with monkeypatch.context() as first:
            first.setattr(write_intake.write_intake_access, "ensure_index", interrupted)
            with pytest.raises(OpError) as refused:
                _send(command, vault, arguments)
            assert refused.value.code == "MUTATION_BUSY"
        accepted = _send(command, vault, arguments)["queued_write"]
        # No position is asserted: the interrupted attempt left its kept row in a store with no scope index, so the
        # position waits for the drainer's backfill. What this test proves is that the receipt still settles.
    _wait_for_state(vault, accepted["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 978")) == 1


def test_a_refreshable_login_without_older_access_identifiers_gets_complete_coverage_and_position(
    vault, managers, drainer, monkeypatch,
):
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"), issuer_family="mcp-oauth:fixture",
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("current-access", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    monkeypatch.setattr(auth_sessions, "current_receipt_family", lambda _who: "family-a")
    remember, review = _command("remember"), _command("review_memory")
    with _Hold(holder, vault):
        refs = [_send(remember, vault, _remember_kwargs(vault, marker), principal=sender)["queued_write"]["ref"]
                for marker in (955, 956)]
        listing = _send(review, vault, {"mode": "queued-write"}, principal=sender, scope=None)
        assert "coverage" not in listing
        assert {item["ref"] for item in listing["items"]} == set(refs)
        latest = _send(review, vault, {"mode": "queued-write", "ref": refs[1]}, principal=sender, scope=None)
        assert latest["queued_write"]["position"] == 2


def test_stateless_reads_only_disclose_explicit_owned_pending_receipts(vault, managers, drainer, monkeypatch):
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    another = replace(sender, origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    another_account = replace(another, audience_id="oauth:another-owner")
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    arguments = _remember_kwargs(vault, 972)
    with _Hold(holder, vault):
        reply = _send(_command("remember"), vault, arguments, principal=sender)
        assert reply["queued_write"]["status"] == "accepted"
        ref = reply["queued_write"]["ref"]
        requested = {"pending_write_refs": [ref]}
        expected = [{"ref": ref, "status": "accepted"}]
        read = _send(_command("read_memory"), vault, {"path": ref}, principal=sender, scope=None)
        assert read["pending_write_refs"] == expected
        assert "body" not in read and "content_hash" not in read
        withheld = _send(_command("read_memory"), vault, {"path": ref}, principal=another, scope=None)
        guess = _send(_command("read_memory"), vault, {"path": write_intake.ref_for("0" * 32)},
                      principal=another, scope=None)
        assert withheld == guess and withheld["pending_write_refs"] == []
        external = _send(_command("read_memory"), vault, {"path": ref}, principal=another_account, scope=None)
        assert external == guess
        search = {"query": arguments["title"], "mode": "keyword", "rerank": False}
        for tool, query in (("ask_memory", search), ("activate_context", {"turn": ""})):
            without = _send(_command(tool), vault, query, principal=sender, scope=None)
            with_receipt = _send(_command(tool), vault, {**query, **requested}, principal=sender, scope=None)
            assert "pending_write_refs" not in without
            assert with_receipt["pending_write_refs"] == expected
            assert arguments["content"] not in str(with_receipt)

        def unreadable(*_args, **_kwargs):
            raise OSError("intake unavailable")

        with monkeypatch.context() as offline:
            offline.setattr(write_intake, "_store", unreadable)
            result = _send(_command("read_memory"), vault, {"path": ref}, principal=sender, scope=None)
            assert result["pending_write_refs"] is None
            # An unreadable intake is unknown: the summary must not tell the agent the save stopped waiting.
            assert "could not read" in result["user_summary"]
    applied = _wait_for_state(vault, ref, "applied")
    assert applied["status"] == "committed"
    result = _send(_command("read_memory"), vault, {"path": ref}, principal=sender, scope=None)
    assert result["pending_write_refs"] == []
    # A settled save is gone from the waiting list, so the read must name the receipt route, not a dead end.
    assert write_intake.MODE in result["user_summary"]
    assert "cannot confirm" in result["user_summary"]


def test_another_login_counts_a_kept_save_past_its_grace_with_the_failed_ones(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a kept save whose sender never came back reached no other login, because the count of other logins'
    saves held failed rows only."""
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    fresh_login = replace(sender, origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    remember = _command("remember")
    uncited = {"content": "## Claim\n\nA derived conclusion.\n", "title": "Uncited claim", "note_type": "insight",
               "status": "draft", "sources": ["Knowledge Base/Sources/Articles/uncaptured-original"]}
    with pytest.raises((ValueError, OpError)) as refused:
        _send(remember, vault, uncited, principal=sender)
    assert refused.value.kept["ref"].startswith(write_intake.REF_PREFIX)
    monkeypatch.setattr(write_intake_kept, "GRACE_SECONDS", -1)  # The sender's grace has passed.

    other = _send(remember, vault, _remember_kwargs(vault, 48), principal=fresh_login)

    assert other["unsettled_writes"]["diagnostics"]["other_logins_failed"] == 1
    assert other["unsettled_writes"]["saves"] == []


def test_another_login_sees_only_a_count_of_failed_saves(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    fresh_login = replace(sender, origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    remember = _command("remember")
    with _Hold(holder, vault), monkeypatch.context() as previous_release:
        previous_release.setattr(write_intake.write_intake_access, "ensure_index", lambda _conn: None)
        first = _send(remember, vault, _remember_kwargs(vault, 966), principal=sender)
        claim = real_claim(vault)
        write_intake._finish_failed(vault, claim, "MUTATION_OUTCOME_UNKNOWN",
                                   {"code": "MUTATION_OUTCOME_UNKNOWN", "committed": None})
        # Stopped before the real builder returns: this drainer polls the index, and one batch of its own would
        # leave the restored one a pass short.
        write_intake.stop(vault)
    monkeypatch.setattr(write_intake, "_claim_head", real_claim)
    with write_intake._store(vault, mode="read") as database:
        assert not write_intake.write_intake_access.indexed(database)

    save_thread = threading.get_ident()
    rebuilt = []
    ensure_index = write_intake.write_intake_access.ensure_index

    def rebuild(database):
        rebuilt.append(threading.get_ident())
        if len(rebuilt) == 1:
            raise RuntimeError("the private SQLite identity changed during the legacy build")
        return ensure_index(database)

    monkeypatch.setattr(write_intake, "_SCOPE_INDEX_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(write_intake.write_intake_access, "ensure_index", rebuild)
    restored = write_intake.start(vault)
    other_result = _send(remember, vault, _remember_kwargs(vault, 967), principal=fresh_login)
    # The scope index may still be rebuilding: the block is then unknown, never a list of saves.
    assert other_result["unsettled_writes"]["state"] in ("unknown", "ready")
    assert first["queued_write"]["ref"] not in str(other_result)
    with restored._condition:
        assert restored._condition.wait_for(lambda: not restored._scope_index_needed, timeout=5)
    # The failed build, one batch and the ready mark make three; a save that lands mid-build, or a batch
    # that outlasts its work deadline, adds a further pass, so the count is a floor.
    assert len(rebuilt) >= 3 and all(worker != save_thread for worker in rebuilt)
    with write_intake._store(vault, mode="read") as database:
        assert write_intake.write_intake_access.indexed(database)
    for marker in range(968, 971):
        result = _send(remember, vault, _remember_kwargs(vault, marker), principal=sender)
        assert _unsettled_refs(result) == [first["queued_write"]["ref"]]
        assert "other_logins_failed" not in result["unsettled_writes"].get("diagnostics", {})
    other = _send(remember, vault, _remember_kwargs(vault, 971), principal=fresh_login)
    assert other["unsettled_writes"]["diagnostics"] == {
        "other_logins_failed": 1, "next_step": "evermatter intake list"}
    assert other["unsettled_writes"]["saves"] == []
    assert "another login" not in other["user_summary"] and "summary" not in other["unsettled_writes"]
    assert first["queued_write"]["ref"] not in str(other)
    assert write_intake.read(vault, ref=first["queued_write"]["ref"])["queued_write"]["state"] == "failed"


def test_scope_backfill_resumes_with_a_queued_head_and_unavailable_alias_issuer(vault, managers, drainer, monkeypatch):
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     issuer_family="mcp-oauth:fixture",
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("earlier-access", "1", "mcp"))
    refreshed = replace(sender, origin_session=OriginSessionBinding("refreshed-access", "1", "mcp"))
    other = replace(sender, origin_session=OriginSessionBinding("other-access", "1", "mcp"))
    families = {refreshed: "family-a", other: "family-b"}
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    monkeypatch.setattr(auth_sessions, "current_receipt_family", families.get)

    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    remember, review = _command("remember"), _command("review_memory")
    with monkeypatch.context() as old_release:
        old_release.setattr(write_intake.write_intake_access, "ensure_index", lambda _conn: False)
        with _Hold(holder, vault):
            first, removed, queued = [
                _send(remember, vault, _remember_kwargs(vault, marker), principal=sender)["queued_write"]["ref"]
                for marker in range(991, 994)
            ]
            other_ref = _send(remember, vault, _remember_kwargs(vault, 994), principal=other)["queued_write"]["ref"]
        write_intake.stop(vault)

    monkeypatch.setattr(write_intake.write_intake_access, "_BACKFILL_ROWS", 1)
    with write_intake._write(vault) as database:
        assert write_intake.write_intake_access.ensure_index(database) is False
    for _ in (first, removed):
        write_intake._finish_failed(vault, claim_head(vault), "FIXTURE_REFUSAL", {"committed": False})
    assert write_intake.dismiss(vault, removed) == {"dismissed": removed}

    issuer_checked, issuer_available = threading.Event(), threading.Event()

    def resolve_alias(_who):
        issuer_checked.set()
        if issuer_available.wait(5):
            return auth_sessions.OriginLogin.VALID, "family-a"
        return auth_sessions.OriginLogin.UNREADABLE, None

    monkeypatch.setattr(auth_sessions, "legacy_receipt_family", resolve_alias)
    monkeypatch.setattr(write_intake, "_SCOPE_INDEX_RETRY_SECONDS", 0.05)
    resumed = write_intake.start(vault)
    assert issuer_checked.wait(5)
    with resumed._condition:
        assert resumed._condition.wait_for(lambda: not resumed._scope_index_needed, timeout=5)
    activity = _send(review, vault, {"mode": "queued-write"}, principal=sender, scope=None)
    assert activity["counts"] == {"applied": 0, "applying": 0, "failed": 1, "queued": 1, "kept": 0}
    assert {item["ref"] for item in activity["items"]} == {first, queued}

    def poll(ref, principal):
        return _send(review, vault, {"mode": "queued-write", "ref": ref}, principal=principal, scope=None)

    try:
        with ThreadPoolExecutor(max_workers=3) as callers:
            withheld = callers.submit(poll, queued, refreshed)
            missing = callers.submit(poll, write_intake.ref_for("f" * 32), refreshed)
            owned = callers.submit(poll, other_ref, other)
            with pytest.raises(OpError) as denied:
                withheld.result(timeout=2)
            with pytest.raises(OpError) as absent:
                missing.result(timeout=2)
            assert denied.value.as_public_dict() == absent.value.as_public_dict()
            assert denied.value.code == "QUEUED_WRITE_NOT_FOUND"
            assert owned.result(timeout=2)["queued_write"]["ref"] == other_ref
    finally:
        issuer_available.set()

    def mapping_is_ready():
        with write_intake._store(vault, mode="read") as database:
            return database.execute("SELECT 1 FROM intake_legacy_aliases WHERE done = 1").fetchone() is not None

    with resumed._condition:
        assert resumed._condition.wait_for(mapping_is_ready, timeout=5)
    assert poll(queued, refreshed)["queued_write"]["state"] == "queued"
    assert _pages_titled(vault, "Queued save 993") == []


def test_a_refreshed_logins_own_older_failed_save_counts_as_its_own_with_partial_coverage(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a login's failed save from before its token refresh counted as another login's failure, and the
    block did not say that its coverage was partial."""
    _, holder = managers
    earlier = replace(local_owner_principal(surface="mcp"), issuer_family="mcp-oauth:fixture",
                      client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                      origin_session=OriginSessionBinding("earlier-access", "1", "mcp"))
    refreshed = replace(earlier, origin_session=OriginSessionBinding("refreshed-access", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    monkeypatch.setattr(auth_sessions, "current_receipt_family", {refreshed: "family-a"}.get)
    monkeypatch.setattr(auth_sessions, "legacy_receipt_family",
                        lambda _who: (auth_sessions.OriginLogin.VALID, "family-a"))
    # On a loaded host the alias steps miss their short lock window; the service's 30 s pause before the
    # next try would outlast this test's wait.
    monkeypatch.setattr(write_intake, "_SCOPE_INDEX_RETRY_SECONDS", 0.2)
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    remember = _command("remember")
    with _Hold(holder, vault):
        _send(remember, vault, _remember_kwargs(vault, 981), principal=earlier)
    write_intake._finish_failed(vault, claim_head(vault), "FIXTURE_REFUSAL", {"committed": False})
    deadline = time.monotonic() + _LAND_SECONDS
    while True:
        with write_intake._store(vault, mode="read") as database:
            if database.execute("SELECT 1 FROM intake_legacy_aliases WHERE done = 1").fetchone() is not None:
                break
        assert time.monotonic() < deadline, "the issuer never matched the older access identifier to the login"
        time.sleep(0.1)

    block = _send(remember, vault, _remember_kwargs(vault, 982), principal=refreshed)["unsettled_writes"]
    assert (block["failed"], block["coverage"]) == (1, "partial")
    assert "other_logins_failed" not in block["diagnostics"]
    # The older save is counted but not named, so the block names where the owner can see it.
    assert block["diagnostics"]["next_step"] == "evermatter intake list"
    # A loaded host can queue this reply's own save too, so the sentence is checked for what it must not say.
    assert "from another login" not in block["summary"]


_OLDER_LOGIN = replace(local_owner_principal(surface="mcp"), issuer_family="mcp-oauth:fixture",
                       client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                       origin_session=OriginSessionBinding("earlier-access", "1", "mcp"))
_REFRESHED_LOGIN = replace(_OLDER_LOGIN, origin_session=OriginSessionBinding("refreshed-access", "1", "mcp"))
_OTHER_LOGIN = replace(local_owner_principal(surface="mcp"),
                       client_binding=ClientBinding("https://issuer.invalid", "client-two"),
                       origin_session=OriginSessionBinding("login-b", "1", "mcp"))
_DELEGATED = replace(local_owner_principal(surface="mcp"), authorization_session_id="delegated-session")


def _failed_save_sentences(sentences: list[str]) -> dict[str, list[tuple[int, str]]]:
    """The settings sentences that count failed saves, by whose saves each one counts, with its count."""
    kinds = {"other": "another app or login", "unmatched": "not matched to a login", "own": " failed"}
    found: dict[str, list[tuple[int, str]]] = {kind: [] for kind in kinds}
    for sentence in sentences:
        if not sentence.split(" ", 1)[0].isdigit():
            continue
        for kind, phrase in kinds.items():
            if phrase in sentence:
                found[kind].append((int(sentence.split(" ", 1)[0]), sentence))
                break
    return found


@pytest.mark.parametrize("cloud", [False, True], ids=["local", "cloud"])
@pytest.mark.parametrize(("path", "expected"), [
    # (the caller's own failed count, what its list counts, other logins' failed, unmatched, partial)
    ("own", (1, 1, 0, 0, False)),
    ("refreshed-own-older", (1, 1, 0, 0, True)),
    ("other-login", (0, 0, 1, 0, False)),
    ("unmatched", (0, 1, 0, 1, True)),
    ("no-principal-record", None),
], ids=["own", "refreshed-own-older", "other-login", "unmatched", "no-principal-record"])
def test_memory_settings_count_each_failed_save_as_the_block_does_and_name_a_list_that_shows_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, path: str, expected, cloud: bool,
) -> None:
    """Defect (21 Dec 2026): the settings split failed saves into the caller's and other logins' by their own
    formula. A refreshed login's older failure read as another login's, the partial mark was lost, and the
    sentence said that only the other login could list a save that the owner's local list showed."""
    _, holder = managers
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    monkeypatch.setattr(auth_sessions, "current_receipt_family", {_REFRESHED_LOGIN: "family-a"}.get)
    resolved = (auth_sessions.OriginLogin.UNREADABLE, None) if path == "unmatched" else (
        auth_sessions.OriginLogin.VALID, "family-a")
    monkeypatch.setattr(auth_sessions, "legacy_receipt_family", lambda _who: resolved)
    monkeypatch.setattr(write_intake, "_SCOPE_INDEX_RETRY_SECONDS", 0.2 if path != "unmatched" else 30)
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    owner = local_owner_principal(surface="mcp")
    sender, caller = {
        "own": (owner, owner),
        "refreshed-own-older": (_OLDER_LOGIN, _REFRESHED_LOGIN),
        "other-login": (_OTHER_LOGIN, owner),
        "unmatched": (_OLDER_LOGIN, _REFRESHED_LOGIN),
        "no-principal-record": (owner, _DELEGATED),
    }[path]
    with _Hold(holder, vault):
        _send(_command("remember"), vault, _remember_kwargs(vault, 1001), principal=sender)
    write_intake._finish_failed(vault, claim_head(vault), "FIXTURE_REFUSAL", {"committed": False})
    if path == "refreshed-own-older":
        deadline = time.monotonic() + _LAND_SECONDS
        while True:
            with write_intake._store(vault, mode="read") as database:
                if database.execute("SELECT 1 FROM intake_legacy_aliases WHERE done = 1").fetchone():
                    break
            assert time.monotonic() < deadline, "the issuer never matched the older access identifier to the login"
            time.sleep(0.1)
    # The owner's `evermatter intake list` on the vault's host shows every login's saves.
    host_list = write_intake.read(vault)
    if cloud:
        monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda: True)

    with write_intake.receipt_delivery() as delivery:
        reply = _send(_command("memory_settings"), vault, {}, principal=caller, scope=None)
    settings = reply["state"]
    counted = _failed_save_sentences(settings)
    if path.startswith("refreshed"):
        assert delivery.counts, "a login with an origin session waits for the final login check"
    if delivery.counts:
        # Where that check cannot run, the transport withholds the counts: none may stay in the settings' words.
        withheld = write_intake.withhold_receipt_counts(reply, delivery)
        assert _failed_save_sentences(withheld["state"]) == {"other": [], "unmatched": [], "own": []}
        assert not any("waiting to be applied;" in sentence for sentence in withheld["state"])
        assert any("could not be counted" in sentence for sentence in withheld["state"])
        assert "could not be checked" in withheld["user_summary"]
    with request_scope(caller):
        block = write_intake.with_unsettled_writes(vault, {"user_summary": "ok"}).get("unsettled_writes")
    if expected is None:
        # A caller with no receipt record lists no saves, so the settings give it no count of them.
        with pytest.raises(OpError) as refused:
            _send(_command("review_memory"), vault, {"mode": "queued-write"}, principal=caller, scope=None)
        assert refused.value.code == "QUEUED_WRITE_OWNER_ONLY"
        assert block is None
        assert counted == {"other": [], "unmatched": [], "own": []}
        assert any("vault owner only" in sentence for sentence in settings), settings
        return

    listing = _send(_command("review_memory"), vault, {"mode": "queued-write"}, principal=caller, scope=None)
    own, listed, others, unmatched, partial = expected
    diagnostics = block.get("diagnostics", {})
    # The block and the list are the fixed points: each path reaches the state it names.
    assert (block["failed"], diagnostics.get("other_logins_failed", 0),
            diagnostics.get("unmatched_failed", 0)) == (own, others, unmatched)
    assert (listing["counts"]["failed"], listing.get("coverage") == "partial") == (listed, partial)
    assert (block.get("coverage") == "partial") == partial
    assert host_list["counts"]["failed"] == own + others + unmatched
    # The settings attribute exactly the saves the block attributes, to the same owner.
    assert [n for n, _ in counted["own"]] == ([own] if own else [])
    assert [n for n, _ in counted["other"]] == ([others] if others else [])
    assert [n for n, _ in counted["unmatched"]] == ([unmatched] if unmatched else [])
    for _n, sentence in counted["own"]:
        assert ("partial" in sentence) == partial, sentence
    for kind in counted:
        for n, sentence in counted[kind]:
            # A save that no list shows is not said to stay listed.
            assert not ("does not list" in sentence and "listed until dismissed" in sentence), sentence
            if "evermatter intake list" in sentence:
                # Only a local service has that list, and it shows every save the sentence counts.
                assert not cloud, sentence
                assert host_list["counts"]["failed"] >= n
            elif " shows " in sentence:
                # The named route's own list shows exactly the saves the sentence counts.
                assert listing["counts"]["failed"] == n, sentence
            else:
                # No list shows them to this caller: the sentence says so and promises no other login's list.
                assert cloud, sentence
            assert "only that app or login" not in sentence, sentence


def test_a_replay_that_stopped_before_its_commit_gate_lands_once_under_a_fresh_identity(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    real_claim = write_intake._claim_head
    paused = threading.Event()
    paused.set()
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        ref = _send(_command("remember"), vault, _remember_kwargs(vault, 10))["queued_write"]["ref"]

        def stopped_while_waiting(*_args, **_kwargs):
            raise SystemExit("service stopped while the replay waited for the boundary")

        # The replay dies in line, before it reaches the commit gate.
        monkeypatch.setattr(writer_lease, "invoke_command", stopped_while_waiting)
        with pytest.raises(SystemExit):
            write_intake._apply(vault, real_claim(vault))
    monkeypatch.undo()
    monkeypatch.setattr(writer_lease, "get_manager", lambda: _writer)
    applied = _wait_for_state(vault, ref, "applied")
    assert applied["attempts"] == 2
    assert len(_pages_titled(vault, "Queued save 10")) == 1


def _hold_and_queue(holder, vault: Path, *sends, monkeypatch=None, then=None) -> list[dict]:
    """Queue each save while another manager holds the boundary; return the receipts.

    With `then`, the drainer claims nothing until the saves are queued and `then` has run,
    so a fault that `then` installs meets each save's first replay.
    """
    resume = threading.Event()
    if then is not None:
        real_claim = write_intake._claim_head
        monkeypatch.setattr(write_intake, "_claim_head", lambda root: real_claim(root) if resume.is_set() else 0.05)
    with _Hold(holder, vault):
        receipts = [send() for send in sends]
    if then is not None:
        then()
        resume.set()
    assert all(receipt["state"] == "queued" for receipt in receipts), receipts
    return receipts


def test_a_typed_mcp_edit_during_a_hold_is_queued_and_applied_after_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from evermatter import derived_drain, pending_recall

    _writer, holder = managers
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_FAST_DURABLE_ACK", "1")
    monkeypatch.setattr(derived_drain, "start", lambda _root: None)
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    edit = {"note": page, "action": "replace_text", "old_text": "1%, 5%, 25%, 100%",
            "new_text": "1%, 10%, 50%, 100% rolloutcheckpoint", "why": "A source corrected the cohort steps."}

    # End the hold within the client session so its teardown can stop the drainer.
    server = server_module.build_server(require_auth=False)
    hold = _Hold(holder, vault)

    async def send() -> dict:
        async with Client(server) as client:
            result = await client.call_tool(*public_call("edit_note", edit), raise_on_error=False)
            assert result.structured_content is not None
            receipt = result.structured_content
            assert receipt["state"] == "queued", receipt
            assert "plain language" in receipt["reporting_detail"]
            ref = receipt["queued_write"]["ref"]
            pending = [{"ref": ref, "status": "accepted"}]
            with_refs = {"pending_write_refs": [ref]}
            try:
                read = await client.call_tool("read_page", {"page": page, "options": with_refs})
                assert edit["old_text"] in _reply_text(read) and edit["new_text"] not in _reply_text(read)
                assert read.structured_content["pending_write_refs"] == pending
                search = await client.call_tool("search_memory", {
                    "query": "feature flag rollout", "options": {**with_refs, "mode": "keyword"},
                })
                assert search.structured_content["result"]["pending_write_refs"] == pending
                recall = await client.call_tool(*public_call("activate_context", {"turn": "", **with_refs}))
                assert recall.structured_content.get("pending_write_refs") == pending, recall.structured_content
            finally:
                hold.release.set()
            # Wait inside the session: the server's shutdown stops the vault's drainer, and a replay
            # that met the hold retries only after its back-off.
            _wait_for_state(vault, ref, "applied")
            assert pending_recall.overlay(vault).covers(page)
            committed = await client.call_tool("read_page", {"page": page, "options": with_refs})
            assert edit["new_text"] in _reply_text(committed)
            assert committed.structured_content["pending_write_refs"] == []
            indexed_later = await client.call_tool("search_memory", {
                "query": "rolloutcheckpoint", "options": {**with_refs, "mode": "keyword"},
            })
            assert edit["new_text"] in _reply_text(indexed_later)
            assert indexed_later.structured_content["result"]["pending_write_refs"] == []

            second = {**edit, "old_text": edit["new_text"], "new_text": "a proposed edit never applied"}
            with _Hold(holder, vault), monkeypatch.context() as replay:
                claim_head = write_intake._claim_head
                replay.setattr(write_intake, "_claim_head", lambda _root: 0.05)
                proposal = await client.call_tool(*public_call("edit_note", second))
                failed_ref = proposal.structured_content["queued_write"]["ref"]
                claim = claim_head(vault)
                write_intake._finish_failed(vault, claim, "STALE_ANCHOR", {
                    "code": "STALE_ANCHOR", "committed": False,
                })
            failed_read = await client.call_tool("read_page", {
                "page": page, "options": {"pending_write_refs": [failed_ref]},
            })
            assert edit["new_text"] in _reply_text(failed_read) and second["new_text"] not in _reply_text(failed_read)
            assert failed_read.structured_content["pending_write_refs"] == []
            return receipt

    with hold:
        asyncio.run(send())
    assert "1%, 10%, 50%, 100%" in (vault / page).read_text(encoding="utf-8")


def test_stalled_exact_issuer_checks_do_not_take_other_logins_or_clients_receipt_capacity(monkeypatch):
    from evermatter import write_intake_access

    caller = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    same_client = replace(caller, origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    third_login = replace(caller, origin_session=OriginSessionBinding("login-c", "1", "mcp"))
    other = replace(third_login, client_binding=ClientBinding("https://issuer.invalid", "client-two"))
    entered = {principal.origin_session.session_id: threading.Event() for principal in (caller, same_client)}
    exited = {session: threading.Event() for session in entered}
    finish = threading.Event()
    stalled_calls = []

    def check(who, *, require_owner):
        assert require_owner
        if who in (caller, same_client):
            stalled_calls.append(who)
            session = who.origin_session.session_id
            entered[session].set()
            assert finish.wait(5)
            exited[session].set()
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", check)
    monkeypatch.setattr(write_intake_access, "_ISSUER_SLOT_WAIT_SECONDS", 0.02)
    # A stalled check must end inside the test's wait: give it the short allowance.
    monkeypatch.setattr(write_intake_access, "_ISSUER_ADMISSION_SECONDS", write_intake_access._ISSUER_RELEASE_SECONDS)

    def exact_check(principal):
        return write_intake_access.can_release(principal, exact=True)

    with ThreadPoolExecutor(max_workers=2) as worker:
        held = worker.submit(exact_check, caller)
        try:
            assert entered[caller.origin_session.session_id].wait(2)
            assert all(not exact_check(caller) for _ in range(8))
            assert exact_check(third_login)
            second = worker.submit(exact_check, same_client)
            assert entered[same_client.origin_session.session_id].wait(2)
            assert held.result(timeout=1) is False
            assert second.result(timeout=1) is False
            assert not exact_check(third_login)
            assert exact_check(other)
            assert stalled_calls == [caller, same_client]
        finally:
            finish.set()
        assert all(event.wait(2) for event in exited.values())


def test_a_stalled_retry_cannot_take_its_logins_exact_receipt_slot(monkeypatch, caplog):
    from evermatter.command_surface import mcp_request_correlation

    # A previous test's timed-out issuer can still own its slot until the worker exits.
    monkeypatch.setattr(write_intake_access, "_ACTIVE_RELEASE_LOGINS", {})
    first = replace(local_owner_principal(surface="mcp"),
                    client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                    origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    second = replace(first, origin_session=OriginSessionBinding("login-b", "1", "mcp"))
    entered, finish = threading.Event(), threading.Event()
    calls = 0

    def issuer(who, *, require_owner):
        nonlocal calls
        assert require_owner
        if who == first:
            calls += 1
            if calls == 1:
                entered.set()
                assert finish.wait(5)
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", issuer)
    monkeypatch.setattr(write_intake_access, "_ISSUER_SLOT_WAIT_SECONDS", 0.02)
    with ThreadPoolExecutor(max_workers=1) as workers:
        held = workers.submit(write_intake_access.can_release, first)
        try:
            assert entered.wait(2)
            with mcp_request_correlation() as request_id, caplog.at_level("INFO", logger=write_intake_access.__name__):
                assert not write_intake_access.can_release(second)
            assert write_intake_access.can_release(first, exact=True)
        finally:
            finish.set()
        held.result(timeout=2)

    failures = [record.fields for record in caplog.records if record.msg == "receipt_issuer_unavailable"]
    assert len(failures) == 1
    assert failures[0]["request_id"] == request_id
    assert failures[0]["phase"] == "slot"


@pytest.mark.anyio
async def test_a_timed_out_receipt_reader_keeps_its_slot_until_its_worker_exits(monkeypatch):
    import anyio

    caller = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("first", "2", "mcp"))
    other = replace(caller, client_binding=ClientBinding("https://issuer.invalid", "client-two"))
    entered, release, finished = (threading.Event() for _ in range(3))
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.08)
    # One round per lookup: the held slot is under test, not the repeat.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0)

    def wait_in_worker():
        entered.set()
        try:
            assert release.wait(5)
            return "expired payload"
        finally:
            finished.set()

    async def blocked():
        return await anyio.to_thread.run_sync(wait_in_worker)

    async def healthy():
        return "current payload"

    started = time.monotonic()
    try:
        # Neither lookup could read a row, so both refuse retryably instead of as missing.
        with pytest.raises(write_intake_access.StatusUnavailable):
            await write_intake_access.bounded_reference_response(caller, blocked)
        assert entered.is_set() and not finished.is_set()
        assert time.monotonic() - started < 0.5
        with pytest.raises(write_intake_access.StatusUnavailable):
            await write_intake_access.bounded_reference_response(caller, healthy)
        assert await write_intake_access.bounded_reference_response(other, healthy) == "current payload"
    finally:
        release.set()
        assert await anyio.to_thread.run_sync(finished.wait, 2)
        await asyncio.gather(*tuple(write_intake_access._REFERENCE_TASKS), return_exceptions=True)


@pytest.mark.anyio
async def test_a_lookup_that_never_verifies_ends_before_the_request_budget_leaves_its_delivery_reserve(monkeypatch):
    """Defect: a lookup that could not verify answered missing; it now retries, but only inside the request budget."""
    caller = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("first", "2", "mcp"))
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.1)
    monkeypatch.setenv(request_budget.BUDGET_ENV_VAR, str(request_budget.DELIVERY_RESERVE_SECONDS + 0.4))
    rounds = []

    async def never_verifies():
        rounds.append(time.monotonic())
        await asyncio.sleep(5)

    began = time.monotonic()
    try:
        with pytest.raises(write_intake_access.StatusUnavailable):
            await write_intake_access.bounded_reference_response(caller, never_verifies, entered=began)
    finally:
        await asyncio.gather(*tuple(write_intake_access._REFERENCE_TASKS), return_exceptions=True)
    # The default total is 20 s, so only the budget can end the rounds here: 0.4 s holds four rounds of 0.1 s.
    assert 2 <= len(rounds) <= 4 and time.monotonic() - began < 1.5


@pytest.mark.anyio
async def test_a_lookup_that_could_not_verify_in_its_first_round_returns_the_receipt_in_the_same_call(monkeypatch):
    """Defect: a lookup whose first round ran out of time answered retry, though the next round verified."""
    caller = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("first", "2", "mcp"))
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.1)
    rounds = []

    async def stalls_in_its_first_round():
        rounds.append(time.monotonic())
        if len(rounds) == 1:
            await asyncio.sleep(5)
        return "current payload"

    began = time.monotonic()
    try:
        assert await write_intake_access.bounded_reference_response(
            caller, stalls_in_its_first_round,
        ) == "current payload"
    finally:
        await asyncio.gather(*tuple(write_intake_access._REFERENCE_TASKS), return_exceptions=True)
    # The first round's cutoff is set after `began`, and the second round cannot start before it.
    assert len(rounds) == 2 and rounds[1] - began >= 0.1


@pytest.mark.anyio
async def test_an_unexpected_lookup_error_answers_retryable_not_missing_and_names_its_class(monkeypatch, caplog):
    """Defect: any error other than a typed refusal ended the lookup as a missing reference, unlogged."""
    caller = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("first", "2", "mcp"))
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.05)
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0.2)

    class StoreReadBroke(Exception):
        pass

    async def broken():
        raise StoreReadBroke("detail that stays out of the log")

    async def missing():
        return None

    with caplog.at_level(logging.WARNING, logger=write_intake_access.__name__):
        with pytest.raises(write_intake_access.StatusUnavailable):
            await write_intake_access.bounded_reference_response(caller, broken)
        # A reference that verifiably does not exist still ends as missing, after one round.
        assert await write_intake_access.bounded_reference_response(caller, missing) is None
    warned = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warned) == 1 and "StoreReadBroke" in warned[0] and "detail that stays" not in warned[0]


@pytest.mark.anyio
async def test_a_login_store_that_cannot_be_read_answers_retryable_while_a_refused_login_stays_missing(
    tmp_path, monkeypatch,
):
    """Defect: a session store or custody that could not be read ended a signed lookup as a missing receipt."""
    caller = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("first", "2", "mcp"))
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.05)
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0.2)
    reads = {"broken": 0}

    def unreadable_custody(*_args, **_kwargs):
        reads["broken"] += 1
        raise OSError("custody file is on a disk that failed")

    def prepare_with(credential):
        async def verify():
            admission = authorization_request.verify_authorization_context(
                tmp_path, principal=caller, credential=credential, now=int(time.time()),
            )
            return admission.principal, {}

        async def boundary_view(*_args):
            raise AssertionError("an unverified login reaches no host view")

        async def lookup(*_args):
            raise AssertionError("an unverified login reaches no lookup")

        return lambda: authorization_transport.prepare_exact_receipt(
            "review_memory", verify, boundary_view, lookup, started=time.monotonic(),
        )

    monkeypatch.setattr(authorization_custody, "load_authorization_custody", unreadable_custody)
    with pytest.raises(write_intake_access.StatusUnavailable):
        await write_intake_access.bounded_reference_response(caller, prepare_with("bearer-the-store-cannot-check"))
    assert reads["broken"] > 1, "the lookup repeats while the store cannot be read"
    # A login that the session check refused is not a read failure: it stays a missing receipt, after one round.
    assert await write_intake_access.bounded_reference_response(
        caller, prepare_with(authorization_request.INVALID_CREDENTIAL),
    ) is None


@pytest.mark.anyio
async def test_a_refused_receipt_uses_the_same_capacity_until_its_response_deadline(monkeypatch):
    from evermatter.governance import projection_timing

    caller = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("first", "2", "mcp"))
    lookup_finished = asyncio.Event()
    release_shared_floor = asyncio.Event()
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.3)
    monkeypatch.setattr(write_intake_access, "_ISSUER_SLOT_WAIT_SECONDS", 0)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)

    async def missing():
        lookup_finished.set()
        assert projection_timing.defer_refusal_floor(time.perf_counter())
        return None

    async def matching():
        return "current payload"

    async def stalled_shared_floor(_deadline):
        await release_shared_floor.wait()

    monkeypatch.setattr(projection_timing, "_wait_until", stalled_shared_floor)
    try:
        async with projection_timing.surface_refusal_floor():
            loop = asyncio.get_running_loop()
            started = loop.time()
            pending = asyncio.create_task(write_intake_access.bounded_reference_response(caller, missing))
            await asyncio.wait_for(lookup_finished.wait(), timeout=1)
            assert not await asyncio.to_thread(write_intake_access.can_release, caller, exact=True)
            await asyncio.sleep(0.1)
            # The next lookup from this login waits for the refusal's deadline, not for the shared floor.
            assert await write_intake_access.bounded_reference_response(caller, matching) == "current payload"
            assert loop.time() - started >= 0.3
            assert await pending is None
            assert write_intake_access.can_release(caller, exact=True)
    finally:
        release_shared_floor.set()
        await asyncio.gather(*tuple(write_intake_access._REFERENCE_TASKS), return_exceptions=True)


def test_a_login_check_that_ends_an_accepted_save_names_the_receipt_the_save_wrote(
    vault, managers, drainer, monkeypatch,
):
    """Defect: the check at release answered `QUEUED_WRITE_STATUS_UNAVAILABLE` for a save that was already accepted,
    with no reference, so its sender could neither read the receipt nor tell which save the refusal was about."""
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    issuer = {"login": auth_sessions.OriginLogin.VALID}
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_kwargs: issuer["login"])
    with _Hold(holder, vault), write_intake.receipt_delivery() as delivery:
        receipt = _send(_command("remember"), vault, _remember_kwargs(vault, 92), principal=sender)
        ref = receipt["queued_write"]["ref"]
        issuer["login"] = auth_sessions.OriginLogin.UNREADABLE
        with pytest.raises(write_intake._StatusUnavailable) as unchecked:
            delivery.check_release(sender, has_unsettled=False)

    refusal = cli_ops.error_dict(unchecked.value)
    assert refusal["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
    assert refusal["kept"] == {"ref": ref}
    # A save that only queued has not run: the reply says it is queued, not that its outcome is unknown.
    assert refusal["kept_lead"] == "Not confirmed:" and "queued" in refusal["fate"] and ref not in refusal["fate"]
    assert refusal["kept_diagnostics"]["kept_state"] == "queued"
    # The reference is the receipt's own: it reads and settles once the issuer answers.
    issuer["login"] = auth_sessions.OriginLogin.VALID
    assert _wait_for_state(vault, ref, "applied")["state"] == "applied"
    assert len(_pages_titled(vault, "Queued save 92")) == 1


def test_a_queued_edit_whose_login_check_fails_is_told_queued_and_names_no_path_to_check(
    vault, managers, drainer, monkeypatch,
):
    """Defect: the refusal that named an accepted edit's receipt said "Check whether <the note's path> is there" and
    marked the save outcome unknown, though a save that only queued behind a busy boundary has not run."""
    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    issuer = {"login": auth_sessions.OriginLogin.VALID}
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_kwargs: issuer["login"])
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    with _Hold(holder, vault), write_intake.receipt_delivery() as delivery:
        ref = _send(_command("edit_memory"), vault, {
            "path": page, "why": "A source corrected the cohort steps.",
            "operation": {"kind": "replace_string", "old_string": "1%, 5%, 25%, 100%",
                          "new_string": "1%, 10%, 50%, 100%"},
        }, principal=sender)["queued_write"]["ref"]
        issuer["login"] = auth_sessions.OriginLogin.UNREADABLE
        with pytest.raises(write_intake._StatusUnavailable) as unchecked:
            delivery.check_release(sender, has_unsettled=False)

    refusal = cli_ops.error_dict(unchecked.value)
    assert refusal["kept"] == {"ref": ref}
    assert refusal["kept_lead"] == "Not confirmed:" and refusal["kept_diagnostics"]["kept_state"] == "queued"
    assert ref not in refusal["fate"] and "not saved yet" in refusal["fate"]
    assert "Check whether" not in refusal["fate"] and page not in refusal["fate"]
    issuer["login"] = auth_sessions.OriginLogin.VALID
    assert _wait_for_state(vault, ref, "applied")["state"] == "applied"


def test_http_receipt_delivery_rechecks_authority_before_releasing_or_naming_a_failure(
    vault, managers, drainer, monkeypatch, tmp_path,
):
    import httpx
    from cryptography.fernet import Fernet
    from fastmcp.server.middleware.middleware import Middleware
    from test_session_oauth import _proxy

    from evermatter import server_auth
    from evermatter.governance import connector_boundary
    from evermatter.session_validation_cache import SessionValidationCache

    _, holder = managers
    issuer = "https://memory.example"
    authority = auth_sessions.SessionAuthority.local(
        directory=tmp_path / "issuer", signing_root="disposable-issuer-key",
        issuer=issuer, audience=f"{issuer}/mcp", allowed_github_user_id=42,
    )
    cache = SessionValidationCache(tmp_path / "stale-validations.sqlite", encryption_key=Fernet.generate_key())
    monkeypatch.setattr(authority, "_validation_cache", cache)
    monkeypatch.setenv("EVERMATTER_BASE_URL", issuer)
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "42")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "github:42")
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setattr(server_module, "load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server_module, "build_oauth", lambda **_kwargs: _proxy(authority=authority))
    monkeypatch.setattr(server_auth, "build_session_authority", lambda **_kwargs: authority)
    revalidate = authority.revalidate_login
    validate = authority._validate_authoritatively
    unreadable = revoked = False
    withhold_next = revoke_next = False
    withhold_notice = False
    change_notice_boundary = False
    change_on_issuer_check = False
    withhold_lookup = False
    host_revision = 0
    dispatched_lookups = []
    rendered_receipts = []
    boundary_view = connector_boundary.release_view

    def host_identity(*args, **kwargs):
        revision, unrestricted = boundary_view(*args, **kwargs)
        return (*revision, host_revision), unrestricted

    async def check_login(**kwargs):
        nonlocal change_on_issuer_check, host_revision
        if unreadable:
            raise auth_sessions.SessionStoreUnavailable("the issuer cannot read the login")
        if revoked:
            return None
        result = await revalidate(**kwargs)
        if change_on_issuer_check:
            change_on_issuer_check = False
            host_revision += 1
        return result

    async def validate_without_grace(bearer):
        if unreadable:
            raise auth_sessions.SessionStoreUnavailable("the issuer cannot read the session")
        return await validate(bearer)

    async def validate_during_network_outage(bearer):
        if unreadable:
            raise auth_sessions.SessionStoreUnavailable("the issuer cannot read the session") from TimeoutError()
        return await validate(bearer)

    monkeypatch.setattr(authority, "revalidate_login", check_login)
    monkeypatch.setattr(connector_boundary, "release_view", host_identity)
    # One round per lookup: the answers for an unverifiable login are under test. One block below repeats.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0)
    # Every refusal below waits its whole round, and these checks answer at once: a short round keeps the test inside
    # its time limit. The round tests pin the real length.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.95)
    # The release's own issuer check must finish for the boundary change below to be seen; on its
    # shipped bounds a loaded runner misses it and the reply withholds the names instead. The tests
    # of a missed check pin the shipped bounds.
    monkeypatch.setattr(write_intake_access, "_ISSUER_RELEASE_SECONDS", 5.0)
    monkeypatch.setattr(write_intake_access, "_ISSUER_SLOT_WAIT_SECONDS", 5.0)
    lookup_sequence = write_intake._exact_reference_sequence
    render_receipt = write_intake._view

    def locate_receipt(*args):
        nonlocal unreadable
        sequence = lookup_sequence(*args)
        if withhold_lookup:
            unreadable = True
        return sequence

    def view_receipt(row, **kwargs):
        rendered_receipts.append(row["id"])
        return render_receipt(row, **kwargs)

    monkeypatch.setattr(write_intake, "_exact_reference_sequence", locate_receipt)
    monkeypatch.setattr(write_intake, "_view", view_receipt)
    load_unsettled = write_intake._pending_unsettled

    def read_unsettled(vault_root, scopes):
        nonlocal unreadable, change_on_issuer_check
        block = load_unsettled(vault_root, scopes)
        if block is not None and withhold_notice:
            unreadable = True
        if block is not None and change_notice_boundary:
            change_on_issuer_check = True
        return block

    monkeypatch.setattr(write_intake, "_pending_unsettled", read_unsettled)

    class ChangeAuthorityAfterDispatch(Middleware):
        async def on_call_tool(self, context, call_next):
            nonlocal unreadable, withhold_next, revoked, revoke_next
            if context.message.name == "review_memory":
                dispatched_lookups.append(context.message.arguments.get("ref"))
            result = await call_next(context)
            if withhold_next:
                withhold_next = False
                unreadable = True
            if revoke_next:
                revoke_next = False
                revoked = True
            return result

    server = server_module.build_server(require_auth=True)
    server.add_middleware(ChangeAuthorityAfterDispatch())
    app = server.http_app(stateless_http=True, json_response=True)
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    original = "1%, 5%, 25%, 100%"
    changes = [(original, "1%, 10%, 50%, 100%"), (original, "1%, 10%, 25%, 100%"),
               ("1%, 10%, 25%, 100%", "1%, 10%, 75%, 100%"),
               ("1%, 10%, 75%, 100%", "1%, 25%, 75%, 100%"), ("1%, 25%, 75%, 100%", "1%, 25%, 50%, 100%")]
    writes = [{"note": page, "action": "replace_text", "old_text": before, "new_text": after,
               "why": "A source corrected the cohort steps."} for before, after in changes]

    async def run():
        nonlocal unreadable, withhold_next, withhold_notice, change_notice_boundary, withhold_lookup
        nonlocal revoked, revoke_next
        bearer, _ = await authority.issue(
            client_id="fixture-client", scopes=["exomem:read", "exomem:write"],
            identity=auth_sessions.SessionIdentity(42, "fixture-owner"),
        )
        version = "2026-07-28"
        request_id = 0
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=issuer,
        ) as http:
            async def call(arguments, *, tool="edit_note", credential=bearer):
                nonlocal request_id
                request_id += 1
                name, wire = public_call(tool, arguments)
                response = await http.post("/mcp", headers={
                    "authorization": f"Bearer {credential}", "accept": "application/json",
                    "mcp-protocol-version": version, "mcp-method": "tools/call", "mcp-name": name,
                }, json={"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                         "params": {"name": name, "arguments": wire, "_meta": {
                             "io.modelcontextprotocol/protocolVersion": version,
                             "io.modelcontextprotocol/clientCapabilities": {},
                             "io.modelcontextprotocol/clientInfo": {"name": "fixture-client", "version": "1"},
                         }}})
                assert response.status_code == 200, response.text
                return response.json()["result"]

            async def settle_during_outage(arguments, tool="decide_review_item"):
                nonlocal unreadable, withhold_next
                await auth_sessions._validation_cache_io(cache.get, bearer)
                withhold_next = True
                with monkeypatch.context() as issuer_outage:
                    issuer_outage.setattr(authority, "_stale_grace_seconds", 60.0)
                    issuer_outage.setattr(authority, "_validate_authoritatively", validate_during_network_outage)
                    blocked = await call(arguments, tool=tool)
                    assert unreadable and await authority.validate(bearer) is not None
                unreadable = False
                return blocked

            with _Hold(holder, vault):
                withhold_next = True
                with monkeypatch.context() as issuer_outage:
                    issuer_outage.setattr(authority, "_validate_authoritatively", validate_without_grace)
                    withheld = await call(writes[0])
                refusal = withheld["structuredContent"]
                assert refusal["error"]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
                assert refusal["error"]["retry"] == {"tool": "edit_note"}
                assert refusal["error"]["message"].startswith("Not confirmed: The service could not verify this login yet.")
                unreadable = False
                retry = await call(writes[0])
                assert not retry["isError"], retry.get("structuredContent")
                ref = retry["structuredContent"]["queued_write"]["ref"]
                # The save's own refusal names its receipt, and the resend finds the same one.
                assert refusal["error"]["kept"] == {"ref": ref}
                assert [item["ref"] for item in write_intake.read(vault)["items"]] == [ref]
            entered_cache, release_cache = threading.Event(), threading.Event()
            await auth_sessions._validation_cache_io(cache.get, bearer)
            publish = cache.upsert_digest

            def held_publication(*args, **kwargs):
                entered_cache.set()
                assert release_cache.wait(5)
                return publish(*args, **kwargs)

            with monkeypatch.context() as slow_cache:
                slow_cache.setattr(cache, "upsert_digest", held_publication)
                try:
                    readable = await asyncio.wait_for(
                        call({"mode": "queued-write", "ref": ref}, tool="review_memory"), 2,
                    )
                    assert entered_cache.is_set()
                    assert readable["structuredContent"]["queued_write"]["ref"] == ref
                finally:
                    release_cache.set()
                    await auth_sessions._validation_cache_io(cache.get, bearer)

            healthy_status = await call({}, tool="coordination_status")
            assert healthy_status["structuredContent"]["write_intake"]["state"] == "ready"
            withhold_next = True
            withheld_status = await call({}, tool="coordination_status")
            assert withheld_status["structuredContent"]["write_intake"] == {"state": "unknown"}
            assert withheld_status["structuredContent"].keys() == healthy_status["structuredContent"].keys()
            unconfirmed = []
            unreadable = True
            for selected in (ref, write_intake.ref_for("f" * 32)):
                refused = await call({"mode": "queued-write", "ref": selected}, tool="review_memory")
                assert write_intake.REF_PREFIX not in str(refused)
                unconfirmed.append(refused["structuredContent"]["error"])
            assert unconfirmed[0] == unconfirmed[1] and unconfirmed[0]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
            assert dispatched_lookups == [ref]
            rendered_receipts.clear()
            withhold_lookup = True
            late_errors = []
            for selected in (ref, write_intake.ref_for("f" * 32)):
                unreadable = False
                refused = await call({"mode": "queued-write", "ref": selected}, tool="review_memory")
                assert write_intake.REF_PREFIX not in str(refused)
                late_errors.append(refused["structuredContent"]["error"])
            # The issuer failed after the lookup located its row. Both refuse alike and retryably.
            assert late_errors[0] == late_errors[1]
            assert late_errors[0]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
            assert dispatched_lookups[1:] == [ref, write_intake.ref_for("f" * 32)]
            assert rendered_receipts == []
            withhold_lookup = False
            late_delivery, final_errors = [], []
            for selected in (ref, write_intake.ref_for("f" * 32)):
                unreadable = False
                withhold_next = True
                started = time.perf_counter()
                refused = await call({"mode": "queued-write", "ref": selected}, tool="review_memory")
                final_errors.append(refused["structuredContent"]["error"])
                assert write_intake.REF_PREFIX not in str(refused)
                late_delivery.append(time.perf_counter() - started)
            # The final check could not read the issuer, so both refuse alike and retryably.
            assert final_errors[0] == final_errors[1]
            assert final_errors[0]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
            assert rendered_receipts == [ref.removeprefix(write_intake.REF_PREFIX)]
            assert min(late_delivery) >= write_intake_access._REFERENCE_RESPONSE_SECONDS
            assert abs(late_delivery[0] - late_delivery[1]) < 0.15
            revoked_errors = []
            for selected in (ref, write_intake.ref_for("f" * 32)):
                unreadable = revoked = False
                revoke_next = True
                refused = await call({"mode": "queued-write", "ref": selected},
                                     tool="review_memory")
                assert write_intake.REF_PREFIX not in str(refused)
                revoked_errors.append(refused["structuredContent"]["error"])
            # A login revoked before the final check refuses like a missing receipt.
            assert revoked_errors[0] == revoked_errors[1]
            assert revoked_errors[0]["code"] == "QUEUED_WRITE_NOT_FOUND"
            unreadable = revoked = False
            with monkeypatch.context() as slow_store:
                # A store that cannot open within its allowance leaves the lookup unchecked, not missing.
                slow_store.setattr(write_intake, "_RECEIPT_SNAPSHOT_SECONDS", 0)
                slow = await call({"mode": "queued-write", "ref": ref}, tool="review_memory")
            assert slow["structuredContent"]["error"] == unconfirmed[0]

            def recover_issuer():
                nonlocal unreadable
                unreadable = False

            with monkeypatch.context() as repeating:
                # The issuer cannot read the login in the first round and can in the second, in one call.
                repeating.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 20)
                unreadable = True
                recovery = threading.Timer(0.3, recover_issuer)
                recovery.start()
                try:
                    repeated = await asyncio.wait_for(
                        call({"mode": "queued-write", "ref": ref}, tool="review_memory"), 5,
                    )
                finally:
                    recovery.cancel()
                    unreadable = False
                assert repeated["structuredContent"]["queued_write"]["ref"] == ref

            claim = claim_head(vault)
            write_intake._finish_failed(vault, claim, "MUTATION_OUTCOME_UNKNOWN",
                                       {"code": "MUTATION_OUTCOME_UNKNOWN", "committed": None})
            drainer._refresh_open()

            withhold_notice = True
            unavailable = await call(writes[1])
            assert not unavailable["isError"], unavailable.get("content")
            # The login could not be confirmed after the read, so the block says unknown and names nothing.
            assert unavailable["structuredContent"]["unsettled_writes"]["state"] == "unknown"
            assert ref not in str(unavailable)
            unreadable = False
            withhold_notice = False
            change_notice_boundary = True
            changed = await call(writes[2])
            assert changed["structuredContent"]["error"]["code"] == "AUTHORIZATION_CHANGED_BEFORE_RESULT"
            assert ref not in str(changed)
            change_notice_boundary = False
            for write in writes[3:]:
                noticed = await call(write)
                assert [save["ref"] for save in noticed["structuredContent"]["unsettled_writes"]["saves"]] == [ref]
                assert "not confirmed" in noticed["content"][0]["text"]
            lookup, _ = public_call("review_memory", {"mode": "queued-write"})
            assert f"{lookup}(" in noticed["content"][0]["text"]
            recalled = await call({"turn": "What changed in the rollout plan?"}, tool="activate_context")
            assert not recalled["isError"], recalled.get("content")
            assert [save["ref"] for save in recalled["structuredContent"]["unsettled_writes"]["saves"]] == [ref]

            listed = await settle_during_outage({"mode": "queued-write"}, tool="review_memory")
            # The list is withheld, and its refusal speaks of a read: nothing to check for a change.
            assert listed["structuredContent"]["error"]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
            assert ref not in str(listed) and "Not confirmed" not in str(listed)

            settle = {"review_item": ref, "decision": "settle", "outcome": "landed",
                      "why": "An independent check found the save in the note."}
            # A resendable receipt can return stored details when it refuses supersession.
            with write_intake._write(vault) as intake:
                intake.execute("UPDATE intake SET read_first = 0, read_first_at = NULL WHERE id = ?",
                               (ref.removeprefix(write_intake.REF_PREFIX),))
            supersede = {**settle, "outcome": "superseded"}
            declined = await call(supersede, tool="decide_review_item")
            assert declined["structuredContent"]["diagnostics"]["code"] == "KEPT_SAVE_NOT_READ_FIRST"
            blocked = await settle_during_outage(supersede)
            assert blocked["structuredContent"]["error"]["code"] == "AUTHORIZATION_CHANGED_BEFORE_RESULT"
            assert ref not in str(blocked) and "read_first" not in str(blocked)
            missing = await settle_during_outage({**supersede, "review_item": write_intake.ref_for("f" * 32)})
            assert missing["structuredContent"]["error"] == blocked["structuredContent"]["error"]

            settled = await call(settle, tool="decide_review_item")
            assert settled["structuredContent"]["settled"] == {"ref": ref, "outcome": "landed"}
            released = await call(settle, tool="decide_review_item")
            assert released["structuredContent"]["user_summary"].startswith("Already settled")

            later_bearer, _ = await authority.issue(
                client_id="fixture-client", scopes=["exomem:read", "exomem:write"],
                identity=auth_sessions.SessionIdentity(42, "fixture-owner"),
            )
            hidden = await call(settle, tool="decide_review_item", credential=later_bearer)
            assert hidden["structuredContent"]["error"]["code"] == "QUEUED_WRITE_NOT_FOUND"

            blocked = await settle_during_outage(settle)
            assert blocked["structuredContent"]["error"]["code"] == "AUTHORIZATION_CHANGED_BEFORE_RESULT"
            assert ref not in str(blocked) and "Already settled" not in str(blocked)

    asyncio.run(run())


def test_a_typed_edit_operation_is_stored_as_json_and_replayed(vault: Path, managers, drainer) -> None:
    _writer, holder = managers
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    operation = ReplaceStringOperation(kind="replace_string", old_string="1%, 5%, 25%, 100%",
                                       new_string="1%, 10%, 50%, 100%")
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(
        _command("edit_memory"), vault, {"path": page, "why": "A source corrected it.", "operation": operation}))
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert "1%, 10%, 50%, 100%" in (vault / page).read_text(encoding="utf-8")


@pytest.mark.parametrize("key", [{}, {"idempotency_key": "one-key"}], ids=["no key", "own key"])
@pytest.mark.parametrize("claim", ["read", "unread"])
def test_a_typed_edit_sent_again_is_answered_from_its_claim(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, claim: str, key: dict
) -> None:
    """Defect: the claim of an edit covers its normalised arguments, and the look at that claim took them as they came.
    A saved edit that was sent again to a busy line met no claim and was queued as a second save, or was told that
    its key belongs to another call."""
    writer, _holder = managers
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"

    def send(steps: str) -> dict:
        operation = ReplaceStringOperation(kind="replace_string", old_string="1%, 5%, 25%, 100%", new_string=steps)
        return _send(_command("edit_memory"), vault,
                     {"path": page, "why": "A source corrected it.", "operation": operation, **key})

    once = "1%, 5%, 25%, 100%, and then it stays"  # made twice, the page would say so twice
    assert "queued_write" not in send(once)
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.5")
    ahead = writer._capture_queue.enter_line()
    try:
        with _unread_claims(monkeypatch) if claim == "unread" else nullcontext():
            answer = _answered(lambda: send(once))
        if key and claim == "read":
            assert _answered(lambda: send("another text"))["code"] == "IDEMPOTENCY_KEY_REUSED"
    finally:
        writer._capture_queue.leave(ahead)
    if claim == "read":
        assert answer["committed"] is True and "an identical save already landed" in answer["user_summary"], answer
    else:
        assert answer["state"] == "queued" and answer["committed"] is None, answer
        _wait_for_state(vault, answer["queued_write"]["ref"], "applied")
    _wait_for_drainer_recount(vault)
    assert (vault / page).read_text(encoding="utf-8").count("and then it stays") == 1


def test_the_same_explicit_identity_with_a_different_payload_lands_two_pages(
    vault: Path, managers, drainer
) -> None:
    _writer, holder = managers
    remember = _command("remember")
    first, second = _remember_kwargs(vault, 11), _remember_kwargs(vault, 12)
    receipts = _hold_and_queue(
        holder, vault,
        lambda: _send(remember, vault, {**first, "idempotency_key": "one-key"}, scope=None),
        lambda: _send(remember, vault, {**second, "idempotency_key": "one-key"}, scope=None),
    )
    assert receipts[0]["queued_write"]["ref"] != receipts[1]["queued_write"]["ref"]
    for receipt in receipts:
        _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 11")) == 1
    assert len(_pages_titled(vault, "Queued save 12")) == 1


def test_a_commit_marker_that_cannot_be_written_commits_nothing_and_the_save_lands_once(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    real_mark = write_intake._mark_commit_reached
    pages_when_refused: list[int] = []

    def fail_once(replay):
        if not pages_when_refused:
            pages_when_refused.append(len(_pages_titled(vault, "Queued save 13")))
            raise OSError("disk full while marking the commit")
        return real_mark(replay)

    monkeypatch.setattr(write_intake, "_mark_commit_reached", fail_once)
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 13)))
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert pages_when_refused == [0]
    assert len(_pages_titled(vault, "Queued save 13")) == 1


@pytest.mark.parametrize("legacy_mark", [False, True])
def test_an_unknown_outcome_keeps_its_receipt_after_restart_and_the_queue_moves_on(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, legacy_mark: bool,
) -> None:
    _writer, holder = managers
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 14)
    real_invoke = writer_lease.invoke_command

    def unknown_for_the_first(command, *injected, **kwargs):
        if kwargs.get("slug") == "queued-save-14":
            # What the idempotency store answers for an identity a stopped owner left pending.
            raise OpError("MUTATION_OUTCOME_UNKNOWN", "the earlier attempt's outcome is unknown",
                          details={"status": "unknown", "committed": None})
        return real_invoke(command, *injected, **kwargs)

    receipts = _hold_and_queue(
        holder, vault,
        lambda: _send(remember, vault, arguments),
        lambda: _send(remember, vault, _remember_kwargs(vault, 15), scope="principal:session-b"),
        monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(writer_lease, "invoke_command", unknown_for_the_first),
    )
    failed = _wait_for_state(vault, receipts[0]["queued_write"]["ref"], "failed")
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
    pending = _send(_command("read_memory"), vault, {"path": receipts[0]["queued_write"]["ref"]}, scope=None)
    assert pending["pending_write_refs"] == []
    assert failed["arguments"]["slug"] == "queued-save-14"
    read = write_intake.read(vault, ref=receipts[0]["queued_write"]["ref"])
    assert "may have landed" in read["user_summary"]
    with pytest.raises(OpError) as unsafe_dismissal:
        write_intake.dismiss(vault, failed["ref"])
    assert unsafe_dismissal.value.code == "QUEUED_WRITE_EFFECT_RETAINED"
    _wait_for_state(vault, receipts[1]["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 15")) == 1

    monkeypatch.setattr(writer_lease, "invoke_command", real_invoke)
    write_intake.stop(vault)
    key = failed["ref"].removeprefix(write_intake.REF_PREFIX)
    with write_intake._write(vault) as database:
        database.execute("UPDATE intake SET finished_at = accepted_at - origin_ttl - 1 WHERE id = ?", (key,))
        if legacy_mark:
            database.execute(
                "UPDATE intake SET commit_reached=1, error_code='CLOUD_CELL_READ_ONLY', error=? WHERE id=?",
                (json.dumps({"code": "CLOUD_CELL_READ_ONLY", "committed": False}), key),
            )
        database.execute(f"DROP INDEX {write_intake_access.RETRY_DEADLINE_INDEX}")
        database.execute(f"DROP INDEX {write_intake_access.RETRY_ORIGIN_INDEX}")
    # The prior queue already settled. Do not race the unsettled-save read
    # against idle bookkeeping or the deliberate store outage below.
    monkeypatch.setattr(write_intake.Drainer, "_loop", lambda self: self._stop.wait())
    write_intake.start(vault)
    with write_intake._store(vault, mode="read") as database:
        assert not write_intake._has_retry_index(database)
    # Its outcome is recorded, so the row claims nothing: the identical call runs once and closes it (OpenSpec
    # settle-unknown-save-outcomes, task 1.1).
    resend = _send(remember, vault, arguments)
    assert "queued_write" not in resend, resend
    assert len(_pages_titled(vault, "Queued save 14")) == 1
    with write_intake._store(vault, mode="read") as database:
        assert write_intake._has_retry_index(database)
    assert failed["ref"] not in _unsettled_refs(_send(remember, vault, _remember_kwargs(vault, 16)))


@pytest.mark.parametrize(("different_login", "clock_rollback"), [
    (False, None), (True, None), (False, "cache"), (False, "read"),
])
def test_a_dismissed_legacy_duplicate_leaves_the_older_receipt_addressable(
    vault, managers, drainer, monkeypatch, different_login, clock_rollback,
):
    """Legacy repeats could produce several terminal rows for one origin."""
    from types import SimpleNamespace

    _writer, holder = managers
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    later = replace(sender, origin_session=OriginSessionBinding("login-b", "1", "mcp")) if different_login else sender
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 17)
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(remember, vault, arguments, principal=sender))
    first_ref = receipt["queued_write"]["ref"]
    first_id = first_ref.removeprefix(write_intake.REF_PREFIX)
    later_id = "a" * 32
    now = time.time()
    write_intake.stop(vault)
    with write_intake._write(vault) as database:
        database.execute("UPDATE intake SET state = 'applied', finished_at = ? WHERE id = ?", (now, first_id))
        database.execute(
            "INSERT INTO intake (id, origin, origin_ttl, command, arguments, principal, surface, state, "
            "accepted_at, updated_at, next_attempt_at, finished_at) "
            "SELECT ?, origin, origin_ttl, command, arguments, ?, surface, 'failed', ?, ?, ?, ? "
            "FROM intake WHERE id = ?",
            (later_id, json.dumps(write_intake.principal_record(later)), now, now, now, now, first_id),
        )
        if clock_rollback:
            database.execute("UPDATE intake SET finished_at = ?, origin_ttl = 30 WHERE id = ?", (now - 60, later_id))
        else:
            database.execute(f"DROP INDEX {write_intake_access.RETRY_DEADLINE_INDEX}")
            database.execute(f"DROP INDEX {write_intake_access.RETRY_ORIGIN_INDEX}")

    write_intake.start(vault)
    if clock_rollback:
        with write_intake._store(vault, mode="read") as database:
            origin, expiry = database.execute(
                "SELECT origin, finished_at + origin_ttl FROM intake WHERE id = ?", (first_id,),
            ).fetchone()
        future = SimpleNamespace(**{**vars(time), "time": lambda: expiry + 1})
        if clock_rollback == "cache":
            with monkeypatch.context() as forward:
                forward.setattr(write_intake, "time", future)
                assert write_intake.drainer_for(vault).retained_origin(origin) is None
        else:
            read_answer = write_intake.Admission._stored_answer

            def briefly_expired(admission, checked_at, observed_open):
                monkeypatch.setattr(write_intake.Admission, "_stored_answer", read_answer)
                with monkeypatch.context() as forward:
                    forward.setattr(write_intake, "time", future)
                    return read_answer(admission, checked_at, observed_open)

            monkeypatch.setattr(write_intake.Admission, "_stored_answer", briefly_expired)
        monkeypatch.setattr(write_intake, "time", SimpleNamespace(**{**vars(time), "time": lambda: now - 45}))
    later_ref = write_intake.ref_for(later_id)
    assert _send_past_busy(remember, vault, arguments, principal=later)["queued_write"]["ref"] == later_ref
    expected = first_ref if different_login else later_ref
    assert _send_past_busy(remember, vault, arguments, principal=sender)["queued_write"]["ref"] == expected
    write_intake.dismiss(vault, later_ref)
    assert _send_past_busy(remember, vault, arguments, principal=sender)["queued_write"]["ref"] == first_ref
    write_intake.stop(vault)
    write_intake.start(vault)
    assert _send_past_busy(remember, vault, arguments, principal=sender)["queued_write"]["ref"] == first_ref
    assert not _pages_titled(vault, "Queued save 17")


@pytest.mark.parametrize("cut", ["cache-refresh", "cached-proof", "durable-proof"])
def test_a_retry_keeps_the_save_that_settles_during_a_clock_rollback(
    vault, managers, drainer, monkeypatch, cut,
):
    from types import SimpleNamespace

    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    command = _command("remember")
    arguments = _remember_kwargs(vault, 36)
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(command, vault, arguments, principal=sender))
    ref = receipt["queued_write"]["ref"]
    claim = claim_head(vault)
    if cut == "durable-proof":
        with drainer._condition:
            drainer._open_origins.clear()
        monkeypatch.setattr(drainer, "retry_index_may_miss", lambda _checked_at: True)
    actual = write_intake.Admission._check_receipt_access
    prepare = drainer.prepare_retained_origins
    transitioned = False

    def settle():
        nonlocal transitioned
        if not transitioned:
            transitioned = True
            rollback = time.time() - 1800
            monkeypatch.setattr(write_intake, "time", SimpleNamespace(**{**vars(time), "time": lambda: rollback}))
            write_intake._apply(vault, claim)

    def settle_during_authority(admission, *, before_read=False):
        if before_read:
            settle()
        return actual(admission, before_read=before_read)

    def settle_during_refresh(*args, **kwargs):
        settle()
        return prepare(*args, **kwargs)

    if cut == "cache-refresh":
        monkeypatch.setattr(drainer, "prepare_retained_origins", settle_during_refresh)
    else:
        monkeypatch.setattr(write_intake.Admission, "_check_receipt_access", settle_during_authority)
    resend = _send(command, vault, arguments, principal=sender)
    assert transitioned
    assert resend["queued_write"] == {"ref": ref, "state": "applied", "status": "committed"}
    assert len(_pages_titled(vault, "Queued save 36")) == 1


def test_dismissing_the_only_failed_receipt_allows_a_corrected_resend(vault, managers, drainer, monkeypatch):
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    command = _command("remember")
    arguments = _remember_kwargs(vault, 37)
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(command, vault, arguments))
    ref = receipt["queued_write"]["ref"]
    claim = claim_head(vault)
    write_intake._finish_failed(vault, claim, "STALE_ANCHOR", {"code": "STALE_ANCHOR", "committed": False})
    assert _wait_for_state(vault, ref, "failed")["error"]["code"] == "STALE_ANCHOR"
    write_intake.dismiss(vault, ref)
    monkeypatch.setattr(write_intake, "_claim_head", claim_head)
    saved = _send(command, vault, arguments)
    if replacement := saved.get("queued_write"):
        assert replacement["ref"] != ref
        _wait_for_state(vault, replacement["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 37")) == 1


def test_an_owner_checked_unknown_effect_is_dismissed_and_the_same_save_runs_once_as_new(
    vault, managers, drainer, monkeypatch,
):
    _, holder = managers
    remember = _command("remember")
    arguments = _remember_kwargs(vault, 38)
    real_invoke = writer_lease.invoke_command

    def unknown_outcome(command, *injected, **kwargs):
        if kwargs.get("slug") == "queued-save-38":
            raise OpError("MUTATION_OUTCOME_UNKNOWN", "the earlier attempt's outcome is unknown",
                          details={"status": "unknown", "committed": None})
        return real_invoke(command, *injected, **kwargs)

    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(remember, vault, arguments), monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(writer_lease, "invoke_command", unknown_outcome),
    )
    ref = receipt["queued_write"]["ref"]
    assert _wait_for_state(vault, ref, "failed")["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
    monkeypatch.setattr(writer_lease, "invoke_command", real_invoke)
    assert write_intake.dismiss(vault, ref, effect_checked=True) == {"dismissed": ref}
    assert write_intake.read(vault)["items"] == []
    saved = _send(remember, vault, arguments)
    if replacement := saved.get("queued_write"):
        assert replacement["ref"] != ref
        _wait_for_state(vault, replacement["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 38")) == 1


@pytest.mark.parametrize("settles_before_reply", [False, True])
def test_two_resends_after_dismissal_take_one_new_admission(vault, managers, drainer, monkeypatch, settles_before_reply):
    from types import SimpleNamespace

    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    command = _command("remember")
    arguments = _remember_kwargs(vault, 38)
    def send():
        return _send(command, vault, arguments)

    (receipt,) = _hold_and_queue(holder, vault, send)
    dismissed = receipt["queued_write"]["ref"]
    claim = claim_head(vault)
    write_intake._finish_failed(vault, claim, "STALE_ANCHOR", {"code": "STALE_ANCHOR", "committed": False})
    write_intake.dismiss(vault, dismissed)
    answer = write_intake.Admission._stored_answer
    run = write_intake.Admission._run_in_flight
    note_accepted = drainer.note_accepted
    both_absent = threading.Barrier(2, timeout=5)
    each_caller = threading.local()
    admissions = []

    def read_deleted(*args, **kwargs):
        result = answer(*args, **kwargs)
        if not getattr(each_caller, "observed_deletion", False):
            assert result is None
            each_caller.observed_deletion = True
            both_absent.wait()
        return result

    def count_admission(*args, **kwargs):
        admissions.append(True)
        return run(*args, **kwargs)

    monkeypatch.setattr(write_intake.Admission, "_stored_answer", read_deleted)
    monkeypatch.setattr(write_intake.Admission, "_run_in_flight", count_admission)
    with _Hold(holder, vault) as boundary, ThreadPoolExecutor(max_workers=2) as workers:
        if settles_before_reply:
            waiting = threading.Event()
            real_wait = drainer._condition.wait

            def observe_same_origin_wait(timeout=None):
                if getattr(each_caller, "observed_deletion", False):
                    waiting.set()
                return real_wait(timeout)

            def settle_before_acceptance_is_announced(origin, intake_id, **kwargs):
                assert waiting.wait(2)
                boundary.release.set()
                boundary.thread.join(timeout=5)
                assert not boundary.thread.is_alive()
                replacement = claim_head(vault)
                rollback = time.time() - 1800
                with monkeypatch.context() as clock:
                    clock.setattr(write_intake, "time", SimpleNamespace(**{**vars(time), "time": lambda: rollback}))
                    write_intake._apply(vault, replacement)
                note_accepted(origin, intake_id, **kwargs)

            monkeypatch.setattr(drainer._condition, "wait", observe_same_origin_wait)
            monkeypatch.setattr(drainer, "note_accepted", settle_before_acceptance_is_announced)
        pending = [workers.submit(send) for _ in range(2)]
        refs = [result.result(timeout=8)["queued_write"]["ref"] for result in pending]
    assert refs[0] == refs[1] and refs[0] != dismissed
    assert admissions == [True]
    monkeypatch.setattr(write_intake, "_claim_head", claim_head)
    _wait_for_state(vault, refs[0], "applied")
    if settles_before_reply:
        with write_intake._store(vault, mode="read") as database:
            origin = database.execute("SELECT origin FROM intake WHERE id = ?", (refs[0][len(write_intake.REF_PREFIX):],),
                                      ).fetchone()["origin"]
        with drainer._condition:
            assert origin not in drainer._open_origins
    assert len(_pages_titled(vault, "Queued save 38")) == 1


def test_a_retry_takes_the_replacement_that_settles_before_readmission(vault, managers, drainer, monkeypatch):
    from types import SimpleNamespace

    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    command = _command("remember")
    arguments = _remember_kwargs(vault, 39)
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(command, vault, arguments))
    dismissed = receipt["queued_write"]["ref"]
    claim = claim_head(vault)
    write_intake._finish_failed(vault, claim, "STALE_ANCHOR", {"code": "STALE_ANCHOR", "committed": False})
    write_intake.dismiss(vault, dismissed)
    answer = write_intake.Admission._stored_answer
    execute = write_intake.Admission._run_in_flight
    callers = threading.local()
    observed_dismissal = threading.Event()
    resume = threading.Event()

    def retry_first():
        callers.is_first = True
        return _send(command, vault, arguments)

    def pause_after_dismissal(*args, **kwargs):
        result = answer(*args, **kwargs)
        if getattr(callers, "is_first", False) and not observed_dismissal.is_set():
            assert result is None
            observed_dismissal.set()
            assert resume.wait(10)
        return result

    def record_execution(*args, **kwargs):
        assert not getattr(callers, "is_first", False), "the retained replacement must answer the first retry"
        return execute(*args, **kwargs)

    monkeypatch.setattr(write_intake.Admission, "_stored_answer", pause_after_dismissal)
    monkeypatch.setattr(write_intake.Admission, "_run_in_flight", record_execution)
    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(retry_first)
        try:
            assert observed_dismissal.wait(5)
            (replacement,) = _hold_and_queue(holder, vault, lambda: _send(command, vault, arguments))
            expected = replacement["queued_write"]["ref"]
            assert expected != dismissed
            replacement_claim = claim_head(vault)
            preceding_time = time.time()
            rollback = preceding_time - replacement_claim.origin_ttl - 1
            with monkeypatch.context() as clock:
                clock.setattr(write_intake, "time", SimpleNamespace(**{**vars(time), "time": lambda: rollback}))
                write_intake._apply(vault, replacement_claim)
                resume.set()
                assert first.result(timeout=5)["queued_write"] == {
                    "ref": expected, "state": "applied", "status": "committed",
                }
        finally:
            resume.set()
    assert len(_pages_titled(vault, "Queued save 39")) == 1


def test_a_retained_retry_uses_current_content_policy(vault, managers, drainer, monkeypatch):
    from test_governance_egress import write_rule, write_scope

    _, holder = managers
    sender = replace(local_owner_principal(surface="mcp"),
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("fixture-login", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    remember, arguments = _command("remember"), _remember_kwargs(vault, 975)
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(remember, vault, arguments, principal=sender))
    ref = receipt["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    outcome = _send(remember, vault, arguments, principal=sender)
    path = outcome["path"]
    assert path in json.dumps(write_intake.read(vault, ref=ref, principal=sender))
    failed_ref = write_intake.ref_for("a" * 32)
    with write_intake._write(vault) as database:
        database.execute(
            "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at, error, error_code) "
            "VALUES (?, 'remember', ?, 'failed', 1, 1, 1, ?, 'MUTATION_OUTCOME_UNKNOWN')",
            ("a" * 32, json.dumps(write_intake.principal_record(sender)),
             json.dumps({"code": "MUTATION_OUTCOME_UNKNOWN", "message": path})),
        )
    current = write_intake.read(vault, ref=failed_ref, principal=sender)["queued_write"]
    assert current["committed"] is None and path not in json.dumps(current)
    write_scope(vault, paths=path)
    write_rule(vault, ceiling=0, audience=sender.audience_id)

    withheld = _send(remember, vault, arguments, principal=sender)
    assert withheld["queued_write"]["ref"] == ref
    assert withheld["committed"] is True
    assert path not in json.dumps(withheld)
    assert "outcome" not in write_intake.read(vault, ref=ref, principal=sender)["queued_write"]
    failure = write_intake.read(vault, ref=failed_ref, principal=sender)
    assert "may have landed" in failure["user_summary"]
    assert failure["queued_write"]["error"] == {"code": "MUTATION_OUTCOME_UNKNOWN"}
    assert failure["queued_write"]["committed"] is None
    assert path not in json.dumps(write_intake.read(vault, principal=sender))
    local = write_intake.read(vault, ref=failed_ref)
    assert path not in json.dumps(local["queued_write"]["error"])
    assert local["queued_write"]["diagnostics"]["recorded_refusal"]["message"] == path
    assert len(_pages_titled(vault, "Queued save 975")) == 1


def test_retry_waits_for_a_newer_unresolved_login_before_returning_the_latest_receipt(
    vault, managers, drainer, monkeypatch,
):
    sender = replace(local_owner_principal(surface="mcp"), issuer_family="mcp-oauth:fixture",
                     client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("current-access", "1", "mcp"))
    legacy = replace(sender, origin_session=OriginSessionBinding("old-access", "1", "mcp"))
    foreign = replace(sender, origin_session=OriginSessionBinding("other-access", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "current_receipt_family", {sender: "family-a", foreign: "family-b"}.get)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    monkeypatch.setattr(write_intake.Drainer, "_prepare_scope_alias", lambda _self: 60.0)
    _, holder = managers
    remember, arguments = _command("remember"), _remember_kwargs(vault, 18)
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(remember, vault, arguments, principal=sender))
    first = receipt["queued_write"]["ref"].removeprefix(write_intake.REF_PREFIX)
    pending = write_intake.principal_record(legacy)
    now = time.time()
    with write_intake._write(vault) as database:
        database.execute("UPDATE intake SET state = 'applied', finished_at = ? WHERE id = ?", (now, first))
        database.executemany(
            "INSERT INTO intake (id, origin, origin_ttl, command, principal, state, accepted_at, updated_at, "
            "next_attempt_at, finished_at) SELECT ?, origin, origin_ttl, command, ?, 'failed', accepted_at, "
            "updated_at, next_attempt_at, finished_at FROM intake WHERE id = ?",
            [("a" * 32, json.dumps(pending), first),
             ("b" * 32, json.dumps(write_intake.principal_record(foreign)), first)],
        )
    write_intake.stop(vault)
    write_intake.start(vault)
    with pytest.raises(OpError) as unavailable:
        _send(remember, vault, arguments, principal=sender)
    assert unavailable.value.code == "QUEUED_WRITE_STATUS_UNAVAILABLE"
    assert unavailable.value.details["committed"] is None

    access = write_intake.write_intake_access
    with write_intake._write(vault) as database:
        access.settle_legacy_alias(database, pending, "family-a", retry_at=None)
        access.advance_legacy_alias(database, access.recorded_scope(pending))
    retry = _send(remember, vault, arguments, principal=sender)
    assert retry["queued_write"] == {
        "ref": write_intake.ref_for("a" * 32), "state": "failed", "status": "failed",
    }
    assert not _pages_titled(vault, "Queued save 18")


def test_a_replay_that_faults_before_the_dispatcher_fails_and_the_save_behind_it_lands(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    schema = schema_module.load_source_schema(vault)
    episode = {"action": "record", "episode": "ep-" + "b2" * 16, "subject": "Harbor Lamp purchase",
               "summary": "Chose the brass lamp; delivery date still open.", "decided": ["Buy the brass lamp"]}
    real_load = schema_module.load_source_schema
    faults: list[Path] = []

    def schema_fault_once(root):
        # The first load after the saves are queued is the episode replay's own.
        if not faults:
            faults.append(root)
            raise RuntimeError("schema file vanished")
        return real_load(root)

    receipts = _hold_and_queue(
        holder, vault,
        lambda: _send(_command("episode_memory"), vault, episode, injected=(schema,)),
        lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 16), scope="principal:session-b"),
        monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(schema_module, "load_source_schema", schema_fault_once),
    )
    failed = _wait_for_state(vault, receipts[0]["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "INTERNAL"
    assert failed["arguments"]["episode"] == episode["episode"]
    _wait_for_state(vault, receipts[1]["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 16")) == 1


def test_a_save_that_meets_no_contention_commits_when_the_intake_store_is_unreadable(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_args, **_kwargs):
        raise OSError("disk read failed")

    monkeypatch.setattr(write_intake, "_store", unreadable)
    result = _send(_command("remember"), vault, _remember_kwargs(vault, 17))
    assert result.get("state") != "queued"
    assert result["user_summary"].startswith("Saved")
    assert len(_pages_titled(vault, "Queued save 17")) == 1


def test_an_idle_drainer_leaves_the_vault_identity_generation_alone(vault: Path, managers, drainer) -> None:
    writer, holder = managers
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 18)))
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    # The save's own background work (a graph rebuild) changes identities; let it finish first.
    _drain_background_threads()
    before = writer_lease._read_reserved_identity_generation(writer.config.state_dir, vault)
    # A restarted drainer reads its existing store and then waits; nothing it does may change an identity.
    write_intake.stop(vault)
    restarted = write_intake.start(vault)
    restarted.notify()
    time.sleep(0.5)
    assert restarted.backlog() == 0
    assert writer_lease._read_reserved_identity_generation(writer.config.state_dir, vault) == before


def test_a_queued_save_whose_login_has_ended_fails_with_its_arguments(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    signed_in = replace(
        local_owner_principal(surface="mcp"),
        client_binding=ClientBinding("https://issuer.invalid", "client-one"),
        origin_session=OriginSessionBinding(session_id="login-1", generation="1", audience="mcp"),
    )
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    (receipt,) = _hold_and_queue(
        holder, vault,
        lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 19), principal=signed_in),
        monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(
            auth_sessions, "origin_login_state_sync", lambda _who, **_kwargs: auth_sessions.OriginLogin.NOT_VALID
        ),
    )
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == write_intake.LOGIN_REVOKED
    assert failed["arguments"]["slug"] == "queued-save-19"
    assert _pages_titled(vault, "Queued save 19") == []


def test_a_cloud_owners_queued_save_is_applied_without_a_live_request(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Cloud cell's gateway proves the login per request; the drainer has no request, so only
    # the cell binding is rechecked before the replay.
    _writer, holder = managers
    monkeypatch.setattr(principal_module, "cloud_owner_binding_matches", lambda _cell: True)
    origin = cloud_origin.Origin("tenant", "cell-123", "app", "login-2", "family", "https://cell.invalid")
    cloud_owner = replace(
        principal_module.cloud_owner_principal(origin.cell_id, surface="mcp"),
        client_binding=origin.client_binding(),
        origin_session=origin.session(),
    )
    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 24), principal=cloud_owner)
    )
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 24")) == 1


def test_a_resend_of_a_known_save_is_answered_from_the_index_when_its_row_cannot_be_read(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, holder = managers
    remember = _command("remember")
    kwargs = _remember_kwargs(vault, 25)
    administrator = principal_module.owner_principal(surface="mcp")
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(remember, vault, kwargs, principal=administrator))
    ref = receipt["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    # The drainer commits the row first and notes the terminal in its index just after.
    intake_id = ref.removeprefix(write_intake.REF_PREFIX)
    with write_intake._store(vault, mode="read") as database:
        (origin,) = database.execute("SELECT origin FROM intake WHERE id = ?", (intake_id,)).fetchone()
    deadline = time.monotonic() + _LAND_SECONDS
    while drainer.retained_origin(origin) != (intake_id, "applied"):
        assert time.monotonic() < deadline, drainer.retained_origin(origin)
        time.sleep(0.05)

    def unreadable(_self, _now, _observed_open):
        raise OSError("intake store unreadable")

    monkeypatch.setattr(write_intake.Admission, "_stored_answer", unreadable)
    resend = _send(remember, vault, kwargs, principal=administrator)
    assert resend["queued_write"] == {"ref": ref, "state": "applied", "status": "committed"}
    assert len(_pages_titled(vault, "Queued save 25")) == 1


def test_a_save_without_an_idempotency_identity_keeps_the_busy_refusal(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An unkeyed resend cannot be told from a new save, so queueing it would land it once per send.
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "1")
    _writer, holder = managers
    with _Hold(holder, vault), pytest.raises(OpError) as refused:
        _send(_command("remember"), vault, _remember_kwargs(vault, 26), scope=None)
    assert refused.value.code == "MUTATION_BUSY"
    assert _queue_listing(vault) == []


def test_a_resend_sent_while_the_original_waits_for_the_boundary_lands_once(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The resend arrives while the original still waits for the boundary; the boundary frees
    # just after the original is queued. Run beside it, the resend would commit the save itself
    # and the queued copy would land it again.
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "2")
    _writer, holder = managers
    remember = _command("remember")
    kwargs = _remember_kwargs(vault, 28)
    replies: dict[str, dict] = {}
    hold = _Hold(holder, vault)
    with hold:
        original = threading.Thread(target=lambda: replies.update(original=_send(remember, vault, kwargs)))
        original.start()
        time.sleep(1.0)
        resend = threading.Thread(target=lambda: replies.update(resend=_send(remember, vault, kwargs)))
        resend.start()
        original.join(_HOLD_SECONDS)
        hold.release.set()
        resend.join(_HOLD_SECONDS)
    ref = replies["original"]["queued_write"]["ref"]
    assert replies["resend"]["queued_write"]["ref"] == ref, replies["resend"]
    _wait_for_state(vault, ref, "applied")
    assert len(_pages_titled(vault, "Queued save 28")) == 1


def test_a_stale_finish_never_overwrites_an_applied_save(vault: Path, managers, drainer) -> None:
    _writer, holder = managers
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 27)))
    ref = receipt["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    stale = write_intake._Claim(
        id=ref.removeprefix(write_intake.REF_PREFIX), command="remember", arguments={}, principal={},
        surface=None, attempts=1, generation=0, origin=None, origin_ttl=None,
    )
    write_intake._finish_failed(vault, stale, "STALE_ANCHOR", {"code": "STALE_ANCHOR"})
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applied"


def test_a_save_between_its_insert_and_its_count_holds_later_saves_behind_it(drainer) -> None:
    # The row is durable before the in-memory count rises; a later save that saw an empty queue in
    # that gap would commit ahead of a save already queued.
    assert not drainer.has_backlog()
    drainer.begin_insert()
    assert drainer.has_backlog()
    drainer.end_insert()
    assert not drainer.has_backlog()


def test_an_acceptance_that_meets_a_busy_store_is_retried_and_queues_the_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A busy intake store during acceptance must not refuse the save: the acceptance retries.
    real_insert = write_intake.Admission._insert
    calls: list[int] = []

    def busy_once(self, reason, *, create, **options):
        calls.append(1)
        if len(calls) == 1:
            raise OpError("MUTATION_BUSY", "intake store busy", "retry", details={"committed": False})
        return real_insert(self, reason, create=create, **options)

    monkeypatch.setattr(write_intake.Admission, "_insert", busy_once)
    _writer, holder = managers
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 29)))
    assert len(calls) >= 2
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert len(_pages_titled(vault, "Queued save 29")) == 1


def test_a_resend_waits_for_its_original_only_within_its_own_request_budget(drainer) -> None:
    # A resend whose client has stopped waiting must not hold a request thread for the full wait.
    from evermatter import request_budget

    assert drainer.enter("origin-2") is None  # the original is in flight
    token = request_budget.set_current(request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + 0.5))
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            drainer.enter("origin-2")
    finally:
        request_budget.reset_current(token)
        drainer.end_accept("origin-2")
    assert time.monotonic() - started < 5


def test_the_commit_marker_is_written_from_the_store_thread(
    vault: Path, managers, drainer
) -> None:
    # Store-routed saves reach the commit gate on the collection store's thread, not the drainer's.
    _writer, holder = managers
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 30)))
    intake_id = receipt["queued_write"]["ref"].removeprefix(write_intake.REF_PREFIX)
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    write_intake.stop(vault)  # nothing may reclaim the hand-edited row below
    with write_intake._write(vault) as conn:  # stand the row back up as a claimed replay
        conn.execute("UPDATE intake SET state = 'applying', commit_reached = 0 WHERE id = ?", (intake_id,))
    claim = write_intake._Claim(
        id=intake_id, command="remember", arguments={}, principal={}, surface=None,
        attempts=1, generation=0, origin=None, origin_ttl=None,
    )
    with write_intake._store(vault, mode="write") as conn:
        replay = write_intake._Replay(vault, claim, conn=conn)
        token = write_intake._REPLAY.set(replay)
        try:
            errors: list[BaseException] = []

            def gate() -> None:
                try:
                    write_intake.mark_replay_reached_commit()
                except BaseException as error:  # noqa: BLE001 - the test inspects it
                    errors.append(error)

            other = threading.Thread(target=contextvars.copy_context().run, args=(gate,))
            other.start()
            other.join(10)
            assert errors == []
            with write_intake._store(vault, mode="read") as reader:
                marked = reader.execute("SELECT commit_reached FROM intake WHERE id = ?", (intake_id,)).fetchone()[0]
            assert marked == 1
            # A worker that outlives its replay can pass the gate with a durable marker.
            replay.closed = True
            write_intake.mark_replay_reached_commit()
            with write_intake._write(vault) as database:
                database.execute("UPDATE intake SET commit_reached = 0 WHERE id = ?", (intake_id,))
            replay.commit_reached = False
            with pytest.raises(OpError) as refused:
                write_intake.mark_replay_reached_commit()
            assert refused.value.code == "MUTATION_BUSY"
            assert refused.value.details["committed"] is False
        finally:
            write_intake._REPLAY.reset(token)


def test_a_requeue_whose_work_may_still_commit_keeps_its_identity_marked(vault: Path, managers, drainer) -> None:
    # Store work can outlive its replay and commit later; a reclaim must then reuse the identity,
    # which answers with the stored outcome, instead of replaying the save under a fresh one.
    _writer, holder = managers
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 31)))
    intake_id = receipt["queued_write"]["ref"].removeprefix(write_intake.REF_PREFIX)
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    write_intake.stop(vault)  # nothing may reclaim the hand-edited row below
    with write_intake._write(vault) as conn:
        conn.execute("UPDATE intake SET state = 'applying', commit_reached = 0 WHERE id = ?", (intake_id,))
    claim = write_intake._Claim(
        id=intake_id, command="remember", arguments={}, principal={}, surface=None,
        attempts=1, generation=0, origin=None, origin_ttl=None,
    )
    write_intake._requeue(vault, claim, "MUTATION_ACKNOWLEDGEMENT_PENDING")
    with write_intake._store(vault, mode="read") as reader:
        state, marked = reader.execute("SELECT state, commit_reached FROM intake WHERE id = ?", (intake_id,)).fetchone()
    assert (state, marked) == ("queued", 1)


def test_an_uncertain_replay_marks_its_identity_and_waits_for_proof_before_another_execution(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The store may still commit the replay's work after the replay ends; the mark must already be
    # durable then, not only once the requeue lands.
    _writer, holder = managers
    real_invoke, real_requeue = writer_lease.invoke_command, write_intake._requeue
    marked_at_requeue: list[int] = []

    def acknowledgement_pending_once(*args, **kwargs):
        if not marked_at_requeue:
            raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "still running", "retry",
                          details={"committed": None})
        return real_invoke(*args, **kwargs)

    def observing_requeue(root, claim, code, **kwargs):
        with write_intake._store(root, mode="read") as reader:
            marked_at_requeue.append(
                reader.execute("SELECT commit_reached FROM intake WHERE id = ?", (claim.id,)).fetchone()[0]
            )
        return real_requeue(root, claim, code, **kwargs)

    def install() -> None:
        monkeypatch.setattr(writer_lease, "invoke_command", acknowledgement_pending_once)
        monkeypatch.setattr(write_intake, "_requeue", observing_requeue)

    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 32)),
        monkeypatch=monkeypatch, then=install,
    )
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert marked_at_requeue[0] == 1
    assert failed["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
    assert failed["error"]["committed"] is None
    assert failed["arguments"]["title"] == "Queued save 32"
    assert not _pages_titled(vault, "Queued save 32")


@pytest.mark.parametrize(("marker_first", "leaf_error", "give_up", "after_expiry"), [
    pytest.param(True, "LIFECYCLE_TRANSITION_STALE", False, False, id="marker then refusal"),
    pytest.param(False, "LIFECYCLE_TRANSITION_STALE", False, False, id="refusal then marker"),
    pytest.param(True, "BATCH_ROLLBACK_INCOMPLETE", False, False, id="incomplete rollback"),
    pytest.param(True, "COLLECTION_STORE_BUSY", False, False, id="retryable after marker"),
    pytest.param(True, "COLLECTION_STORE_BUSY", True, False, id="still busy at the head deadline"),
    pytest.param(True, "WRITER_FENCED", False, False, id="lease lost during the first attempt"),
    pytest.param(True, "WRITER_COORDINATOR_UNAVAILABLE", False, False, id="lease service silent during the first attempt"),
    pytest.param(True, "WRITER_FENCED", True, False, id="lease lost again at the head deadline"),
    pytest.param(True, "LIFECYCLE_TRANSITION_STALE", False, True, id="open receipt past expiry"),
])
def test_a_late_intake_replay_preserves_the_first_attempts_effect_proof(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
    marker_first: bool, leaf_error: str, give_up: bool, after_expiry: bool,
) -> None:
    """Defect: the store thread kept running a save whose first attempt overran its wait, then refused it
    with nothing committed. That refusal was never stored, so the retry ended as `MUTATION_OUTCOME_UNKNOWN`,
    whether the refusal came after the intake marked the identity uncertain or before."""
    writer, holder = managers
    observation = {
        "path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
        "operation": "add", "category": "operating_constraint", "content": "A refused save reports its refusal",
    }
    page = vault / observation["path"]
    before = page.read_bytes()
    partial_path = "Knowledge Base/Notes/partial-rollback.md"
    partial_effect = leaf_error == "BATCH_ROLLBACK_INCOMPLETE"
    retryable = leaf_error == "COLLECTION_STORE_BUSY" or leaf_error in writer_lease.TRANSIENT_WRITER_CODES
    real_invoke = write_intake.invoke_in_background
    leaf_running, release, attempts = threading.Event(), threading.Event(), []
    first_refusal_stored = threading.Event()
    if give_up:
        monkeypatch.setattr(write_intake._HeadWait, "held_for",
                            lambda *_args: write_intake.head_wait_seconds() if len(attempts) >= 2 else 0)

    def overrun_the_first_attempt(principal, descriptor, command, *args, **kwargs):
        if command.name != "observe_memory":
            return real_invoke(principal, descriptor, command, *args, **kwargs)
        attempts.append(kwargs["idempotency_key"])
        if len(attempts) > 1 and not give_up:
            if after_expiry:
                assert first_refusal_stored.wait(_LAND_SECONDS)
                later = writer.idempotency.clock() + writer_lease._EXPLICIT_RETRY_TTL_SECONDS + 1
                monkeypatch.setattr(writer.idempotency, "clock", lambda: later)
            return real_invoke(principal, descriptor, command, *args, **kwargs)

        @wraps(command.leaf)
        def leaf_that_refuses_once_released(*_leaf_args, **_leaf_kwargs):
            leaf_running.set()
            assert release.wait(_LAND_SECONDS)
            if partial_effect:
                from evermatter.vault import BatchTargetSummary, BatchWriteError

                writer_lease.validate_active_write_fence()
                (vault / partial_path).write_text("part of the batch remained", encoding="utf-8")
                raise BatchWriteError(leaf_error, BatchTargetSummary(1, (partial_path,), 0), False)
            if leaf_error in writer_lease.TRANSIENT_WRITER_CODES:
                raise OpError(leaf_error, "the lease could not be confirmed")  # As the lease manager raises it.
            if retryable:
                raise OpError(leaf_error, "the store handoff is in progress",
                              details={"status": "retryable", "committed": False})
            # What the commit raises inside its lock, before it writes anything.
            raise ValueError("LIFECYCLE_TRANSITION_STALE: the page's review record matches neither of its sides")

        def continue_as_the_store_thread() -> None:
            with pytest.raises((ValueError, OpError), match=leaf_error):
                real_invoke(principal, descriptor, replace(command, leaf=leaf_that_refuses_once_released),
                            *args, **kwargs)
            first_refusal_stored.set()

        if len(attempts) > 1:
            return real_invoke(principal, descriptor, replace(command, leaf=leaf_that_refuses_once_released),
                               *args, **kwargs)
        # The leaf goes on, on another thread, after the request thread's wait for it has ended.
        store_thread = threading.Thread(target=contextvars.copy_context().run, args=(continue_as_the_store_thread,))
        store_thread.start()
        assert leaf_running.wait(_LAND_SECONDS)
        if not marker_first:
            # The leaf refuses and the store records it before the request thread reports the overrun,
            # which is when the intake marks the identity uncertain.
            release.set()
            store_thread.join(_LAND_SECONDS)
            assert not store_thread.is_alive()
        raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "still running", "retry",
                      details={"status": "uncertain", "committed": None})

    monkeypatch.setattr(write_intake, "invoke_in_background", overrun_the_first_attempt)
    with _Hold(holder, vault):
        ref = _send(_command("observe_memory"), vault, observation)["queued_write"]["ref"]
    deadline = time.monotonic() + _LAND_SECONDS
    while marker_first and (not leaf_running.is_set() or not _commit_marked_for(vault, ref)):
        assert time.monotonic() < deadline, "the first attempt never overran its wait"
        time.sleep(0.05)
    release.set()

    settled = _wait_for_state(vault, ref, "applied" if retryable and not give_up else "failed")

    if give_up:
        assert (settled["error"]["code"], settled["error"]["committed"]) == (leaf_error, False)
        assert not _commit_marked_for(vault, ref)
        assert page.read_bytes() == before
    elif retryable:
        assert page.read_text(encoding="utf-8").count(observation["content"]) == 1
    elif partial_effect:
        assert (settled["error"]["code"], settled["error"]["committed"]) == ("MUTATION_OUTCOME_UNKNOWN", None)
        assert (vault / partial_path).read_text(encoding="utf-8") == "part of the batch remained"
        with pytest.raises(OpError, match="QUEUED_WRITE_EFFECT_RETAINED"):
            write_intake.dismiss(vault, ref)
    else:
        assert (settled["error"]["code"], settled["error"]["committed"]) == (leaf_error, False)
    assert len(attempts) == 2
    if not retryable:
        assert page.read_bytes() == before


def _commit_marked_for(vault: Path, ref: str) -> bool:
    with write_intake._store(vault, mode="read") as reader:
        row = reader.execute(
            "SELECT commit_reached FROM intake WHERE id = ?", (ref.removeprefix(write_intake.REF_PREFIX),)
        ).fetchone()
    return bool(row and row[0])


def test_a_reclaimed_refusal_recovers_if_the_next_attempt_stops_before_commit(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    monkeypatch.setattr(write_intake, "FIRST_BACKOFF_SECONDS", 0)
    remember = _command("remember")
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(remember, vault, _remember_kwargs(vault, 37)))
    ref = receipt["queued_write"]["ref"]
    invoke = write_intake.invoke_in_background

    @wraps(remember.leaf)
    def refuse(*_args, **_kwargs):
        raise OpError("COLLECTION_STORE_BUSY", "the store handoff is in progress",
                      details={"status": "retryable", "committed": False})

    def acknowledge_after_refusal(who, descriptor, command, *args, **kwargs):
        with pytest.raises(OpError, match="COLLECTION_STORE_BUSY"):
            invoke(who, descriptor, replace(command, leaf=refuse), *args, **kwargs)
        raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "the store missed its acknowledgement",
                      details={"status": "uncertain", "committed": None})

    first = claim_head(vault)
    with monkeypatch.context() as late:
        late.setattr(write_intake, "invoke_in_background", acknowledge_after_refusal)
        write_intake._apply(vault, first)
    assert _commit_marked_for(vault, ref)

    @wraps(remember.leaf)
    def stop_before_commit(*_args, **_kwargs):
        raise SystemExit("the store stopped before the reclaimed attempt entered its commit")

    def stop_at_leaf(who, descriptor, command, *args, **kwargs):
        return invoke(who, descriptor, replace(command, leaf=stop_before_commit), *args, **kwargs)

    retry = claim_head(vault)
    assert retry.commit_reached and retry.generation == first.generation
    with monkeypatch.context() as crash:
        crash.setattr(write_intake, "invoke_in_background", stop_at_leaf)
        with pytest.raises(SystemExit):
            write_intake._apply(vault, retry)

    assert not _commit_marked_for(vault, ref)
    resumed = claim_head(vault)
    assert resumed.generation == first.generation + 1
    write_intake._apply(vault, resumed)
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applied"
    assert len(_pages_titled(vault, "Queued save 37")) == 1


def test_a_retained_refusal_survives_a_stop_before_the_queue_records_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the service stopped after it stored a queued save's refusal but before the queue recorded it.
    Recovery replayed the save under a fresh identity, so a save that had been refused still landed."""
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    remember = _command("remember")
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(remember, vault, _remember_kwargs(vault, 38)))
    ref = receipt["queued_write"]["ref"]
    invoke = write_intake.invoke_in_background

    @wraps(remember.leaf)
    def refuse(*_args, **_kwargs):
        # What the commit raises inside its lock, before it writes anything.
        raise ValueError("LIFECYCLE_TRANSITION_STALE: the page's review record matches neither of its sides")

    def stop_after_the_refusal(who, descriptor, command, *args, **kwargs):
        with pytest.raises(ValueError, match="LIFECYCLE_TRANSITION_STALE"):
            invoke(who, descriptor, replace(command, leaf=refuse), *args, **kwargs)
        raise SystemExit("the service stopped before the queue recorded the refusal")

    with monkeypatch.context() as crash:
        crash.setattr(write_intake, "invoke_in_background", stop_after_the_refusal)
        with pytest.raises(SystemExit):
            write_intake._apply(vault, claim_head(vault))
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applying"

    write_intake._apply(vault, claim_head(vault))

    settled = write_intake.read(vault, ref=ref)["queued_write"]
    assert (settled["state"], settled["error"]["code"]) == ("failed", "LIFECYCLE_TRANSITION_STALE")
    assert _pages_titled(vault, "Queued save 38") == []


def _generation_and_arguments(vault: Path, ref: str) -> tuple:
    with write_intake._store(vault, mode="read") as reader:
        return tuple(reader.execute(
            "SELECT generation, arguments FROM intake WHERE id = ?",
            (ref.removeprefix(write_intake.REF_PREFIX),),
        ).fetchone())


@pytest.mark.parametrize("with_timeouts", [False, True], ids=["errors", "errors-and-timeouts"])
def test_a_save_whose_refusal_lookup_keeps_failing_ends_and_the_queue_moves_on(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, with_timeouts: bool,
) -> None:
    """Defect: a save that stopped short of its commit is checked for a retained refusal before it
    runs again. When that lookup kept failing with an error, the drainer looked again for good, so
    no save behind it was ever applied."""
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    remember = _command("remember")
    stopped, behind = (receipt["queued_write"]["ref"] for receipt in _hold_and_queue(
        holder, vault,
        lambda: _send(remember, vault, _remember_kwargs(vault, 40)),
        lambda: _send(remember, vault, _remember_kwargs(vault, 41)),
    ))
    # A claim that is never applied leaves the save applying short of its commit, as a stop does.
    claim_head(vault)
    kept = _generation_and_arguments(vault, stopped)

    lookups = 0

    def unreadable(*_args):
        nonlocal lookups
        lookups += 1
        if with_timeouts and lookups % 2 == 0:
            raise TimeoutError("the retained refusal could not be checked in time")
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(writer_lease.IdempotencyStore, "holds_refusal", unreadable)

    failures = write_intake._REFUSAL_LOOKUP_ERROR_LIMIT
    waits = 2 * (failures - 1) if with_timeouts else failures - 1
    for _ in range(waits):
        assert isinstance(claim_head(vault), float)
    next_save = claim_head(vault)
    assert next_save and not isinstance(next_save, float)
    write_intake._apply(vault, next_save)

    assert write_intake.read(vault, ref=behind)["queued_write"]["state"] == "applied"
    ended = write_intake.read(vault, ref=stopped)["queued_write"]
    assert (ended["state"], ended["error"]["code"]) == ("failed", "RETAINED_REFUSAL_LOOKUP_FAILED")
    assert _generation_and_arguments(vault, stopped) == kept
    assert _pages_titled(vault, "Queued save 40") == []


def test_a_save_whose_refusal_lookup_runs_out_of_time_waits_and_then_lands(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lookup that runs out of time meets a busy store, not a broken one. Counting it as a failed
    lookup would end a save that the next look replays."""
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    remember = _command("remember")
    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(remember, vault, _remember_kwargs(vault, 42)),
    )
    ref = receipt["queued_write"]["ref"]
    claim_head(vault)

    def busy(*_args):
        raise TimeoutError("the retained refusal could not be checked in time")

    with monkeypatch.context() as slow:
        slow.setattr(writer_lease.IdempotencyStore, "holds_refusal", busy)
        waits = [claim_head(vault) for _ in range(write_intake._REFUSAL_LOOKUP_ERROR_LIMIT + 1)]
    assert all(isinstance(wait, float) for wait in waits)
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applying"

    write_intake._apply(vault, claim_head(vault))
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applied"
    assert len(_pages_titled(vault, "Queued save 42")) == 1


def test_a_reclaimed_refusal_does_not_wait_on_the_queue_while_it_holds_the_idempotency_store(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: reclaiming a retained refusal held the idempotency store's write lock while it waited for the
    queue's write lock, so every other save's idempotency claim waited behind an unrelated queue write."""
    _, holder = managers
    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    monkeypatch.setattr(write_intake, "FIRST_BACKOFF_SECONDS", 0)
    remember = _command("remember")
    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(remember, vault, _remember_kwargs(vault, 39)))
    ref = receipt["queued_write"]["ref"]
    invoke = write_intake.invoke_in_background

    @wraps(remember.leaf)
    def refuse(*_args, **_kwargs):
        raise OpError("COLLECTION_STORE_BUSY", "the store handoff is in progress",
                      details={"status": "retryable", "committed": False})

    def acknowledge_after_refusal(who, descriptor, command, *args, **kwargs):
        with pytest.raises(OpError, match="COLLECTION_STORE_BUSY"):
            invoke(who, descriptor, replace(command, leaf=refuse), *args, **kwargs)
        raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "the store missed its acknowledgement",
                      details={"status": "uncertain", "committed": None})

    with monkeypatch.context() as late:
        late.setattr(write_intake, "invoke_in_background", acknowledge_after_refusal)
        write_intake._apply(vault, claim_head(vault))
    assert _commit_marked_for(vault, ref)

    ready, held, reclaiming = threading.Event(), threading.Event(), threading.Event()
    prepare_refusal_retry = write_intake.prepare_refusal_retry

    def reclaim_while_the_queue_is_held(who, descriptor, command, *args, **kwargs):
        ready.set()
        assert held.wait(_LAND_SECONDS)
        return invoke(who, descriptor, command, *args, **kwargs)

    def reclaim_inside_the_idempotency_claim():
        reclaiming.set()
        prepare_refusal_retry()

    def unrelated_claim_can_write():
        # What every other save's idempotency claim opens, with its own lock wait.
        try:
            with writer_lease.get_manager().idempotency._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.rollback()
        except sqlite3.OperationalError:
            return False
        return True

    # Without its own bound, the reclaim would hold the idempotency claim through this long wait on the queue.
    monkeypatch.setattr(write_intake, "_STORE_TIMEOUT_SECONDS", 120.0)
    retry = claim_head(vault)
    with monkeypatch.context() as held_queue:
        held_queue.setattr(write_intake, "invoke_in_background", reclaim_while_the_queue_is_held)
        held_queue.setattr(write_intake, "prepare_refusal_retry", reclaim_inside_the_idempotency_claim)
        replay = threading.Thread(target=contextvars.copy_context().run, args=(write_intake._apply, vault, retry))
        replay.start()
        try:
            assert ready.wait(_LAND_SECONDS)
            with write_intake._store(vault, mode="write") as blocker:
                blocker.execute("BEGIN IMMEDIATE")
                held.set()
                assert reclaiming.wait(_LAND_SECONDS)
                other_claims_proceed = unrelated_claim_can_write()
                blocker.rollback()
        finally:
            held.set()
            replay.join(_LAND_SECONDS)
    assert other_claims_proceed

    if write_intake.read(vault, ref=ref)["queued_write"]["state"] != "applied":
        # The reclaim may spend its request's wait while the queue is held; the drainer then tries again.
        write_intake._apply(vault, claim_head(vault))
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "applied"
    assert len(_pages_titled(vault, "Queued save 39")) == 1



@pytest.mark.parametrize(("typed", "says"), [
    ("Gradual percentage rollouts beat big-bang feature release",
     ["Gradual percentage rollout beats big-bang feature releases", _FLAG_PAGE, "Send the call again with one of them"]),
    ("Zebra migration ledger", ["no close title was found", capabilities.active_tools_text("ask_memory"),
                                capabilities.active_tools_text("remember")]),
], ids=["a-near-title", "no-near-title"])
def test_an_observation_of_an_unknown_note_behind_the_queue_is_refused_naming_what_to_change(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, typed: str, says: list[str],
) -> None:
    """Defect: an observation whose note title had a typo queued behind another observation and failed NOT_FOUND only
    at its replay. No queued observation can create the note, so the call gets the commit's code, plus the closest
    titles to send instead (or how to find or create the note)."""
    _writer, holder = managers
    call = {**_ADD_TO_THE_FLAG_PAGE, "path": typed}
    _warm_the_corpus(vault)
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("observe_memory"), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command("observe_memory"), vault, call, scope="principal:session-b")
        assert _code_and_message(refused.value)[0] == _code_and_message(committed.value)[0] == "NOT_FOUND"
        for text in says:
            assert text in str(refused.value)
        assert getattr(refused.value, "kept", None) is not None
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_the_closest_titles_come_nearest_first_and_a_large_vault_keeps_its_resemblances_within_the_budget() -> None:
    """Defect: titles that contain the value came in alphabetical order, so the nearest title could be left out; the
    scan over every title took seconds on a large vault, past the call's budget; and a title-count cap then dropped
    every misspelling's suggestion on a vault above the cap."""
    held = ["a rollout plan for the flag review board", "rollout plan", "rollout plans", "rollout plam", "unrelated page"]
    assert page_names._titles_nearest("rollout plan", held) == ([  # noqa: SLF001
        "rollout plan", "rollout plans", "a rollout plan for the flag review board", "rollout plam",
    ], True)
    large = [f"filler title {number}" for number in range(6_000)]
    assert page_names._titles_nearest("filler titel 1", large)[0][0] == "filler title 1"  # noqa: SLF001
    # A spent budget still names the titles that contain the value, no resemblance, and says the scan stopped.
    assert page_names._titles_nearest("filler titel 1", large, budget_s=0) == ([], False)  # noqa: SLF001
    assert page_names._titles_nearest("filler title 1", large, budget_s=0)[0][0] == "filler title 1"  # noqa: SLF001


def test_a_public_tool_names_the_closest_titles_without_their_paths(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the refusal listed storage paths, which the public tool shape names no page by."""
    _writer, holder = managers
    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public",
    )
    call = {**_ADD_TO_THE_FLAG_PAGE, "path": "Gradual percentage rollouts beat big-bang feature release"}
    _warm_the_corpus(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with capabilities.active_surface(public), pytest.raises((ValueError, OpError)) as refused:
            _send(_command("observe_memory"), vault, call, scope="principal:session-b")
        assert "Gradual percentage rollout beats big-bang feature releases" in str(refused.value)
        assert _FLAG_PAGE not in str(refused.value)
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


_PROFILE_PAGE = "Knowledge Base/Notes/Profiles/games.md"


def _write_the_profile_page(vault: Path) -> None:
    (vault / _PROFILE_PAGE).parent.mkdir(parents=True, exist_ok=True)
    (vault / _PROFILE_PAGE).write_text(
        "---\ntitle: games\ntype: profile\nstatus: draft\ntopics: [games]\n---\n\n# games\n\n"
        "- [rule] Tactical cooperative play only. ^coop\n\n## Relations\n",
        encoding="utf-8",
    )


def test_an_observation_of_a_profile_page_needs_its_preview_before_it_queues(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a line added to a profile page queued behind another save and failed PROFILE_PREVIEW_REQUIRED only at
    its replay. Without the preview's transition token the call gets the commit's refusal; with it the save queues."""
    _writer, holder = managers
    _write_the_profile_page(vault)
    line = {"path": _PROFILE_PAGE, "operation": "add", "category": "rule", "content": "Prefer short sessions."}
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("observe_memory"), vault, line)
    token = commands.op_observe_memory(vault, **{**line, "operation": "validate"})["semantic"]["transition_token"]
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command("observe_memory"), vault, line, scope="principal:session-b")
        assert _code_and_message(refused.value) == _code_and_message(committed.value)
        assert _code_and_message(refused.value)[0] == "PROFILE_PREVIEW_REQUIRED"
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
        reviewed = _send(_command("observe_memory"), vault, {**line, "transition_token": token},
                         scope="principal:session-b")
        assert reviewed["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, reviewed["queued_write"]["ref"], "applied")
    assert "Prefer short sessions." in (vault / _PROFILE_PAGE).read_text(encoding="utf-8")


def test_a_replacement_of_an_unknown_note_behind_the_queue_is_refused_naming_the_closest_titles(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: superseding a note whose title had a typo queued behind an observation and failed OLD_NOT_FOUND only at
    its replay. No queued observation can create the note, so the call gets the commit's code and the closest titles."""
    _writer, holder = managers
    call = {**_SUCCESSOR, "old_path": "Gradual percentage rollouts beat big-bang feature release"}
    _warm_the_corpus(vault)
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("replace_memory"), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command("replace_memory"), vault, call, scope="principal:session-b")
        assert _code_and_message(refused.value)[0] == _code_and_message(committed.value)[0] == "OLD_NOT_FOUND"
        for text in ["Gradual percentage rollout beats big-bang feature releases", _FLAG_PAGE, "Send the call again"]:
            assert text in str(refused.value)
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_a_replacement_of_a_profile_page_is_refused_before_it_queues(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: superseding a profile page queued behind another save and failed PROFILE_SUPERSESSION_REFUSED only at its
    replay. The refusal needs the predecessor's type, so it reads the page the call names; any other predecessor queues."""
    _writer, holder = managers
    _write_the_profile_page(vault)
    call = {**_SUCCESSOR, "old_path": _PROFILE_PAGE}
    valid = {**_SUCCESSOR, "content": "# Rollout\n\n## Observations\n\n- [operating constraint] Keep retries bounded\n"}
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("replace_memory"), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises((ValueError, OpError)) as refused:
            _send(_command("replace_memory"), vault, call, scope="principal:session-b")
        assert _code_and_message(refused.value) == _code_and_message(committed.value)
        assert _code_and_message(refused.value)[0] == "PROFILE_SUPERSESSION_REFUSED"
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
        ordinary = _send(_command("replace_memory"), vault, valid, scope="principal:session-b")
        assert ordinary["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, ordinary["queued_write"]["ref"], "applied")


#: A check date needs a line of a named kind, so the unknown word cannot be left out.
_UNKNOWN_KIND = {**_ADD_TO_THE_FLAG_PAGE, "kind": "no_such_kind", "check_by": "2026-09-01"}


def test_an_observation_of_a_kind_the_registry_does_not_admit_is_refused_before_it_queues(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: an observation of a kind that the registry does not hold queued behind another save and failed
    UNSUPPORTED_SEMANTIC_KIND only at its replay, though no queued save could register the kind. The call now gets the
    commit's refusal, with nothing queued for it."""
    _writer, holder = managers
    _warm_the_corpus(vault)
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("observe_memory"), vault, _UNKNOWN_KIND)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, "observe_memory", _UNKNOWN_KIND, first=first)
        assert _code_and_message(refused) == _code_and_message(committed.value)
        assert _code_and_message(refused)[0] == "UNSUPPORTED_SEMANTIC_KIND"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


def test_an_observation_of_an_unknown_kind_queues_behind_a_save_that_may_change_the_registry(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued edit of a page's front matter may edit a registry's overlay, which can add the kind, so the
    observation queues and its replay judges the kind against the registry the edit left."""
    _writer, holder = managers
    park = {"path": _FLAG_PAGE, "why": "park the page", "operation": {
        "kind": "patch_frontmatter", "field": "status", "value": "draft"}}
    _warm_the_corpus(vault)
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(_command("edit_memory"), vault, park)["queued_write"]["ref"]
        observation = _send(_command("observe_memory"), vault, _UNKNOWN_KIND, scope="principal:session-b")
    try:
        assert observation["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    failed = _wait_for_state(vault, observation["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "UNSUPPORTED_SEMANTIC_KIND"


def _queue_an_edit_and_an_observation(vault: Path, holder, monkeypatch, edit: dict, observation: dict) -> list[dict]:
    """Queue `edit` and behind it `observation`, assert that both queued, let them replay and return the final rows."""
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        sent = [_send(_command("edit_memory"), vault, edit),
                _send(_command("observe_memory"), vault, observation, scope="principal:session-b")]
    try:
        assert [receipt["state"] for receipt in sent] == ["queued", "queued"]
    finally:
        paused.set()
    return [_wait_for_state(vault, receipt["queued_write"]["ref"], "applied") for receipt in sent]


def test_an_observation_of_a_page_without_front_matter_queues_behind_the_edit_that_adds_it_and_applies(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued edit may give the page its front matter before the observation replays, so refusing it would be wrong."""
    _writer, holder = managers
    bare = "# Bare page\n\nPlain text.\n"
    (vault / _BARE_PAGE).write_text(bare, encoding="utf-8")
    filled = (vault / _FLAG_PAGE).read_text(encoding="utf-8")
    observation = {**_ADD_TO_THE_FLAG_PAGE, "path": _BARE_PAGE}
    _queue_an_edit_and_an_observation(vault, holder, monkeypatch, {
        "path": _BARE_PAGE, "why": "give the page its front matter", "operation": {
            "kind": "replace_body", "new_body": filled,
            "expected_hash": hashlib.sha256(bare.encode()).hexdigest()}}, observation)
    landed = (vault / _BARE_PAGE).read_text(encoding="utf-8")
    assert landed.startswith("---\n") and observation["content"] in landed


def test_an_observation_of_a_kind_that_a_queued_retype_admits_queues_and_applies(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The registry admits the kind for one page type only, and a queued edit gives the page that type."""
    _writer, holder = managers
    (vault / "Knowledge Base/_Schema/semantic-language-registry.yaml").write_text(
        "schema_version: 1\ncategories: {}\nkinds:\n  protocol:\n    description: A fixed procedure\n"
        "    scope:\n      page_types: [insight]\n", encoding="utf-8")
    page = vault / _FLAG_PAGE
    page.write_text(page.read_text(encoding="utf-8").replace("type: insight", "type: pattern", 1), encoding="utf-8")
    observation = {**_ADD_TO_THE_FLAG_PAGE, "kind": "protocol"}
    with pytest.raises((ValueError, OpError), match="UNSUPPORTED_SEMANTIC_KIND"):
        _send(_command("observe_memory"), vault, observation)
    _queue_an_edit_and_an_observation(vault, holder, monkeypatch, {
        "path": _FLAG_PAGE, "why": "retype the page", "operation": {
            "kind": "patch_frontmatter", "field": "type", "value": "insight"}}, observation)
    assert observation["content"] in page.read_text(encoding="utf-8")


def test_a_typed_edit_of_a_page_without_front_matter_is_refused_before_it_queues(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: an edit that leaves a page of a type folder without a type queued and failed at its replay."""
    from evermatter import command_surface

    _writer, holder = managers
    (vault / _BARE_PAGE).write_text("# Bare page\n\nPlain text.\n", encoding="utf-8")
    call = {"path": _BARE_PAGE, "why": "tidy the text", "operation": {
        "kind": "replace_string", "old_string": "Plain", "new_string": "Simple"}}
    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public",
    )
    _warm_the_corpus(vault)
    with capabilities.active_surface(public), command_surface.rendering_scope("edit_note"):
        with pytest.raises((ValueError, OpError)) as committed:
            _send(_command("edit_memory"), vault, call)
        first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
        try:
            refused = _refused_before_queueing(vault, "edit_memory", call, first=first)
        finally:
            paused.set()
    assert _code_and_message(refused) == _code_and_message(committed.value)
    assert "SEMANTIC_CONTRACT_BLOCKED" in str(refused) and "COMPILED_TYPE_MISMATCH" in str(refused)
    assert getattr(refused, "kept", None) is not None
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize("name", ["games", "Knowledge Base/Notes/Profiles/games"], ids=["title", "path-without-extension"])
def test_an_observation_naming_a_profile_page_by_its_title_is_refused_before_it_queues(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """Defect: only a profile page named by the path of its file got the PROFILE_PREVIEW_REQUIRED refusal at once; named
    by its title, or by a path without the `.md` suffix, the observation queued behind another save and failed at its
    replay. The call now gets the commit's refusal, with nothing queued for it."""
    _writer, holder = managers
    _write_the_profile_page(vault)
    line = {"path": name, "operation": "add", "category": "rule", "content": "Prefer short sessions."}
    _warm_the_corpus(vault)
    with pytest.raises((ValueError, OpError)) as committed:
        _send(_command("observe_memory"), vault, line)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, "observe_memory", line, first=first)
        assert _code_and_message(refused) == _code_and_message(committed.value)
        assert _code_and_message(refused)[0] == "PROFILE_PREVIEW_REQUIRED"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize("name", [_PROFILE_PAGE, "games"], ids=["path", "title"])
def test_an_observation_of_a_profile_page_that_a_queued_edit_retypes_is_queued_and_applies(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """A queued edit that sets the profile page's type makes it an ordinary page before the observation replays, so the
    observation queues, whatever page the edit's own front matter change names, and lands without a preview."""
    _writer, holder = managers
    _write_the_profile_page(vault)
    retype = {"path": _PROFILE_PAGE, "why": "retype the page", "operation": {
        "kind": "patch_frontmatter", "field": "type", "value": "insight"}}
    token = commands.op_edit_memory(vault, **{**retype, "validate_only": True})["semantic"]["transition_token"]
    line = {"path": name, "operation": "add", "category": "rule", "content": "Prefer short sessions."}
    _warm_the_corpus(vault)
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        edit = _send(_command("edit_memory"), vault, {
            **retype, "operation": {**retype["operation"], "transition_token": token}})
        observation = _send(_command("observe_memory"), vault, line, scope="principal:session-b")
    try:
        assert edit["state"] == observation["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, edit["queued_write"]["ref"], "applied")
    _wait_for_state(vault, observation["queued_write"]["ref"], "applied")
    assert "Prefer short sessions." in (vault / _PROFILE_PAGE).read_text(encoding="utf-8")


@pytest.mark.parametrize("line", [
    {**_UNKNOWN_KIND, "path": "Gradual percentage rollout beats big-bang feature releases"},
    {"path": "games", "operation": "add", "category": "rule", "content": "Prefer short sessions."},
], ids=["unknown-kind", "profile-page"])
def test_an_observation_by_title_queues_behind_a_replacement_that_may_move_the_title(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, line: dict,
) -> None:
    """Both refusals read the page that the title names now. A queued replacement adds a page, which can take the
    title with another type or project, so the observation is left to its replay."""
    _writer, holder = managers
    _write_the_profile_page(vault)
    _warm_the_corpus(vault)
    successor = {**_SUCCESSOR, "content": "# Rollout\n\n## Observations\n\n- [operating constraint] Keep retries bounded\n"}
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    with _Hold(holder, vault):
        first = _send(_command("replace_memory"), vault, successor)["queued_write"]["ref"]
        observation = _send(_command("observe_memory"), vault, line, scope="principal:session-b")
    try:
        assert observation["state"] == "queued"
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")


_UNKNOWN_LEDGER = "Nonexistent ledger"
_NEW_LEDGER = "Ledger of new entries"


def _a_ledger_manifest_titled(title: str) -> tuple[str, str]:
    """The ledger manifest under another title and id, and the path it is created at."""
    text = LEDGER_MANIFEST_TEXT.replace("title: Publications ledger", f"title: {title}").replace(
        "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31", str(uuid.uuid4()))
    return text, f"Knowledge Base/Records/{title}/_collection.md"


def _queue_saves_and_hold_the_replay(vault: Path, holder, monkeypatch: pytest.MonkeyPatch, *calls: tuple[str, dict]):
    """Queue each of `calls` (command name, arguments) under a held boundary, and keep the drainer from applying them."""
    paused = threading.Event()
    real_claim = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: 0.05 if not paused.is_set() else real_claim(root))
    refs = []
    with _Hold(holder, vault):
        for name, arguments in calls:
            receipt = _send(_command(name), vault, arguments)
            assert receipt["state"] == "queued", receipt
            refs.append(receipt["queued_write"]["ref"])
    return refs, paused


def _append_to(collection: str) -> dict:
    return {"action": "append", "collection": collection, "item": ledger_item(), "why": "record an entry"}


@pytest.mark.parametrize("command", ["record_memory", "plan_memory"])
def test_a_save_to_a_collection_title_the_catalogue_does_not_hold_is_refused_before_it_queues(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str,
) -> None:
    """Defect: any queued save kept a record or plan save to a mistyped collection title queued, because the save might
    create that collection, so the typo failed INVALID_COLLECTION_PATH only at its replay, after the sender had been
    told that the save was accepted. A queued note creates no collection, so the commit's refusal comes at once."""
    _writer, holder = managers
    setup_ledger_collection(vault)
    call = (_append_to(_UNKNOWN_LEDGER) if command == "record_memory" else
            {"action": "add", "collection": _UNKNOWN_LEDGER, "why": "plan the work", "item": {"title": "Ship it"}})
    with pytest.raises(OpError) as committed:
        _send(_command(command), vault, call)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, command, call, first=first)
    finally:
        paused.set()
    assert isinstance(refused, OpError)
    assert (refused.code, refused.message) == (committed.value.code, committed.value.message)
    assert refused.code == "INVALID_COLLECTION_PATH"
    assert refused.remediation == committed.value.remediation
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize("spelled", [_UNKNOWN_LEDGER.upper(), f"  {_UNKNOWN_LEDGER}  "], ids=["case", "padding"])
def test_a_save_to_a_missing_collection_title_is_refused_in_any_spelling_of_the_title(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, spelled: str,
) -> None:
    """The commit compares titles by their key, so a title that differs only in case or padding is as missing as the
    title itself; a wrong spelling of the check must not let it queue."""
    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, "record_memory", _append_to(spelled), first=first)
    finally:
        paused.set()
    assert refused.code == "INVALID_COLLECTION_PATH"
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize("spelled", ["Publications ledger", "PUBLICATIONS LEDGER", LEDGER_COLLECTION_PATH],
                         ids=["title", "title-in-capitals", "path"])
def test_a_save_to_a_collection_the_catalogue_holds_queues_as_before(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, spelled: str,
) -> None:
    """A collection that exists, named by its title in any case or by its path, is no business of the title check, so
    its saves queue behind an open save and are applied."""
    _writer, holder = managers
    setup_ledger_collection(vault)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        receipt = _send(_command("record_memory"), vault, _append_to(spelled), scope="principal:session-b")
        assert receipt["state"] == "queued", receipt
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


def _another_collection_created(name: str) -> tuple[str, dict]:
    """A queueable save that creates the ledger collection `name`, as `(command, arguments)`."""
    text, path = _a_ledger_manifest_titled(name)
    return "record_memory", {"action": "create", "manifest_path": path, "manifest_text": text,
                             "why": f"create the {name}"}


def test_a_save_to_a_collection_title_that_a_queued_save_creates_queues_and_applies(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A collection that a queued save creates under that title exists before this save replays, so the save queues and is
    applied behind it, whether the creation is open when the save is sent or accepted since."""
    _writer, holder = managers
    (created,), paused = _queue_saves_and_hold_the_replay(
        vault, holder, monkeypatch, _another_collection_created(_NEW_LEDGER))
    try:
        receipt = _send(_command("record_memory"), vault, _append_to(_NEW_LEDGER), scope="principal:session-b")
        assert receipt["state"] == "queued", receipt
    finally:
        paused.set()
    _wait_for_state(vault, created, "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


def test_a_save_to_a_missing_collection_title_is_refused_behind_a_queued_creation_of_another_title(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A save that creates a collection under a different title cannot give this one its title, so it does not keep the
    mistyped title queued."""
    _writer, holder = managers
    (created,), paused = _queue_saves_and_hold_the_replay(
        vault, holder, monkeypatch, _another_collection_created("Ledger of other entries"))
    try:
        refused = _refused_before_queueing(vault, "record_memory", _append_to(_UNKNOWN_LEDGER), first=created)
    finally:
        paused.set()
    assert refused.code == "INVALID_COLLECTION_PATH"
    _wait_for_state(vault, created, "applied")


def test_a_save_to_a_missing_collection_title_queues_behind_a_queued_save_that_may_retitle_a_collection(
    vault: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued edit that sets the front matter of a page may retitle a collection manifest, and its value is no
    title that the check can read, so the save waits for it instead of being refused on a title that may then exist."""
    _writer, holder = managers
    manifest = setup_ledger_collection(vault)
    retitle = {"path": LEDGER_COLLECTION_PATH, "why": "retitle the ledger",
               "operation": {"kind": "patch_frontmatter", "field": "title", "value": _UNKNOWN_LEDGER}}
    (edit,), paused = _queue_saves_and_hold_the_replay(vault, holder, monkeypatch, ("edit_memory", retitle))
    try:
        receipt = _send(_command("record_memory"), vault, _append_to(_UNKNOWN_LEDGER), scope="principal:session-b")
        assert receipt["state"] == "queued", receipt
    finally:
        paused.set()
    _wait_for_state(vault, edit, "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")
    assert f"title: {_UNKNOWN_LEDGER}" in manifest.read_text(encoding="utf-8")


@contextmanager
def _save_in_flight(command: str, arguments: dict):
    """Another request's save that has entered and not yet answered, listed as the busy intake lists it."""
    entered, answered = threading.Event(), threading.Event()

    def request() -> None:
        with save_answer.listed(save_answer.entry_for(_command(command), arguments)):
            entered.set()
            answered.wait(10)

    thread = threading.Thread(target=request, daemon=True)
    thread.start()
    assert entered.wait(5)
    try:
        yield
    finally:
        answered.set()
        thread.join(10)


_RETITLING_EDIT = ("edit_memory", {"path": LEDGER_COLLECTION_PATH, "why": "retitle the ledger", "operation": {
    "kind": "patch_frontmatter", "field": "title", "value": _NEW_LEDGER}})


@pytest.mark.parametrize(("in_flight", "refused"), [
    pytest.param(_another_collection_created(_NEW_LEDGER), False, id="creation-of-the-same-title"),
    pytest.param(_RETITLING_EDIT, False, id="edit-that-may-retitle"),
    pytest.param(_another_collection_created("Ledger of other entries"), True, id="creation-of-another-title"),
])
def test_a_save_to_a_missing_collection_title_follows_the_collection_a_save_in_flight_creates(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, in_flight: tuple[str, dict], refused: bool,
) -> None:
    """A save that has entered and not answered may commit before this one replays, so the missing title is refused
    only where that save cannot give the title."""
    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    command, creation = in_flight
    receipt = None
    try:
        with _save_in_flight(command, creation):
            if refused:
                error = _refused_before_queueing(vault, "record_memory", _append_to(_NEW_LEDGER), first=first)
                assert error.code == "INVALID_COLLECTION_PATH"
            else:
                receipt = _send(_command("record_memory"), vault, _append_to(_NEW_LEDGER), scope="principal:session-b")
                assert receipt["state"] == "queued", receipt
    finally:
        paused.set()
    _wait_for_state(vault, first, "applied")
    if receipt is not None:
        # The save in flight here is only listed, never committed, so the replay finds no collection and says so.
        failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
        assert failed["error"]["code"] == "INVALID_COLLECTION_PATH"


def _add_to_plan(collection: str) -> dict:
    return {"action": "add", "collection": collection, "why": "plan the work", "item": {"title": "Ship it"}}


_MISSING_FOLDER = "Knowledge Base/Records/Not yet made"


@pytest.mark.parametrize("command", ["record_memory", "plan_memory"])
@pytest.mark.parametrize("existing", [False, True], ids=["missing-folder", "folder-of-a-collection"])
def test_a_save_to_a_folder_path_is_refused_before_it_queues_as_the_direct_call_refuses_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, existing: bool,
) -> None:
    """Defect: a save whose collection path ended in no manifest name queued behind any open save and failed
    INVALID_COLLECTION_PATH at its replay, after the sender had been told that it was accepted. No save can make
    such a path a manifest path, so the commit's refusal, remediation included, comes at once."""
    _writer, holder = managers
    if existing:
        setup_ledger_collection(vault)
        _planning_collection(vault)
    folder = (str(Path(LEDGER_COLLECTION_PATH).parent) if command == "record_memory"
              else str(Path(_PLANNING_COLLECTION_PATH).parent)) if existing else _MISSING_FOLDER
    call = _append_to(folder) if command == "record_memory" else _add_to_plan(folder)
    with pytest.raises(OpError) as committed:
        _send(_command(command), vault, call)
    assert committed.value.code == "INVALID_COLLECTION_PATH"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, command, call, first=first)
    finally:
        paused.set()
    assert (refused.code, refused.message, refused.remediation) == (
        committed.value.code, committed.value.message, committed.value.remediation)
    _wait_for_state(vault, first, "applied")


@pytest.mark.parametrize("command", ["record_memory", "plan_memory"])
def test_a_save_to_a_folder_path_queues_behind_a_queued_creation_of_a_collection(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str,
) -> None:
    """A queued creation may put a manifest in the folder, which changes the remediation that its replay gives, so the
    save waits for it instead of being refused on what the vault held at the call."""
    _writer, holder = managers
    if command == "record_memory":
        creation = _another_collection_created(_NEW_LEDGER)
        folder, call = _MISSING_FOLDER, _append_to(_MISSING_FOLDER)
    else:
        creation = ("plan_memory", {"action": "create", "manifest_path": _PLANNING_COLLECTION_PATH,
                                    "manifest_text": planning_manifest(), "why": "plan the work"})
        folder = str(Path(_PLANNING_COLLECTION_PATH).parent)
        call = _add_to_plan(folder)
    (created,), paused = _queue_saves_and_hold_the_replay(vault, holder, monkeypatch, creation)
    try:
        receipt = _send(_command(command), vault, call, scope="principal:session-b")
        assert receipt["state"] == "queued", receipt
    finally:
        paused.set()
    _wait_for_state(vault, created, "applied")
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    assert failed["error"]["code"] == "INVALID_COLLECTION_PATH"


@pytest.mark.parametrize("command", ["record_memory", "plan_memory"])
def test_a_save_to_a_manifest_path_that_no_file_holds_is_refused_before_it_queues_as_the_direct_call_refuses_it(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str,
) -> None:
    """Defect: a save whose collection path named a manifest that does not exist queued behind any open save and
    failed COLLECTION_NOT_FOUND at its replay, after the sender had been told that it was accepted."""
    _writer, holder = managers
    path = _a_ledger_manifest_titled(_NEW_LEDGER)[1]
    call = _append_to(path) if command == "record_memory" else _add_to_plan(path)
    with pytest.raises(OpError) as committed:
        _send(_command(command), vault, call)
    assert committed.value.code == "COLLECTION_NOT_FOUND"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        refused = _refused_before_queueing(vault, command, call, first=first)
    finally:
        paused.set()
    assert (refused.code, refused.message, refused.remediation) == (
        committed.value.code, committed.value.message, committed.value.remediation)
    _wait_for_state(vault, first, "applied")


def test_a_save_to_a_manifest_path_that_a_queued_save_creates_queues_and_applies(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The queued creation puts the manifest there before this save replays, so refusing it at once would be wrong."""
    _writer, holder = managers
    creation = _another_collection_created(_NEW_LEDGER)
    (created,), paused = _queue_saves_and_hold_the_replay(vault, holder, monkeypatch, creation)
    try:
        receipt = _send(_command("record_memory"), vault, _append_to(creation[1]["manifest_path"]),
                        scope="principal:session-b")
        assert receipt["state"] == "queued", receipt
    finally:
        paused.set()
    _wait_for_state(vault, created, "applied")
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


@pytest.mark.parametrize(("changes", "code"), [
    ({"priority": "normal"}, "INVALID_PLAN"),
    ({"horizon": "later"}, "INVALID_PLAN"),
    ({"status": "invented"}, "INVALID_PLAN"),
    ({"kind": "initiative"}, "INVALID_PLAN_RELATION"),
    ({"parent": "a1b2c3d.wxyz"}, "INVALID_PLAN"),
])
def test_busy_file_plan_add_refuses_stable_planning_values(
    vault, managers, drainer, monkeypatch, changes, code,
):
    _, holder = managers
    plan = _command("plan_memory")
    collection = _planning_collection(vault)
    call = {
        "action": "add", "collection": collection, "why": "plan the release",
        "item": {"title": "Ship the release", "kind": "outcome", "status": "active",
                 "commitment": "committed", "horizon": "week", **changes},
    }
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        plan_memory(vault, **call)
    assert direct.value.code == code
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as busy:
            _send(plan, vault, call, scope="principal:session-b")
        assert (busy.value.code, busy.value.message, busy.value.remediation) == (
            direct.value.code, direct.value.message, direct.value.remediation)
        assert getattr(busy.value, "kept", None) is not None
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()


def test_busy_record_create_refuses_an_excluded_manifest_field(vault, managers, drainer, monkeypatch):
    _, holder = managers
    call = {
        "action": "create", "manifest_path": LEDGER_COLLECTION_PATH, "why": "start a sample ledger",
        "manifest_text": LEDGER_MANIFEST_TEXT.replace("  fields:\n", "  fields:\n    confidence:\n      type: number\n", 1),
    }
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        commands.op_record_memory(vault, **call)
    assert direct.value.code == "EXCLUDED_FIELD"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        with pytest.raises(OpError) as busy:
            _send(_command("record_memory"), vault, call, scope="principal:session-b")
        assert (busy.value.code, busy.value.message, busy.value.remediation) == (
            direct.value.code, direct.value.message, direct.value.remediation)
        assert [item["ref"] for item in _queue_listing(vault)] == [first]
    finally:
        paused.set()


@pytest.mark.parametrize("status", ["draft", "unlisted"], ids=["undeclared-fields", "undeclared-fields-and-bad-enum"])
def test_busy_file_record_append_with_an_undeclared_field_is_refused_at_the_call_as_a_direct_one_is(
    vault, managers, drainer, monkeypatch, status,
):
    """A deterministic schema refusal is never accepted and then failed. The busy call carries the direct call's code,
    message and remediation, and for undeclared fields alone its `retry_with new_fields`. Only the held candidate is
    the direct call's alone, because writing one takes the write boundary, which the check before queueing never takes."""
    _, holder = managers
    collection = _ledger_declaring_a_status(vault)
    call = _status_call(collection, "append", status)
    call["item"].update(actual="What happened", expected="What should happen")
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError) as direct:
        commands.op_record_memory(vault, **call)
    assert direct.value.code == "SCHEMA_UNKNOWN_FIELD"
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        busy = _refused_before_queueing(vault, "record_memory", call, first=first)
        assert (busy.code, busy.message, busy.remediation) == (
            direct.value.code, direct.value.message, direct.value.remediation)
        if status == "draft":
            assert busy.details["retry_with"] == {"new_fields": ["actual", "expected"]}
            assert direct.value.details["retry_with"] == {
                **busy.details["retry_with"], "held": direct.value.details["held"]["held_id"]}
        assert {k: v for k, v in busy.details.items() if k != "retry_with"} == {
            k: v for k, v in direct.value.details.items() if k not in {"retry_with", "held", "fate"}}
    finally:
        paused.set()


def test_a_busy_undeclared_field_refusal_stands_when_its_next_step_runs_out_of_the_read_budget(
    vault, managers, drainer, monkeypatch,
):
    """Defect: the optional `retry_with` step spent the read's own allowance, so the read's final check
    dropped the whole refusal and the save queued and failed at replay with SCHEMA_UNKNOWN_FIELD."""
    _, holder = managers
    collection = _ledger_declaring_a_status(vault)
    call = _status_call(collection, "append", "draft")
    call["item"].update(actual="What happened", expected="What should happen")

    def spend_the_allowance(*_args, **_kwargs):
        check = request_budget.current_checkpoint()
        check.budget.deadline = time.monotonic() - 1  # the allowance in force ends now
        check()  # raises ReadBudgetExhausted

    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        monkeypatch.setattr(record_memory_module, "_unknown_field_route", spend_the_allowance)
        busy = _refused_before_queueing(vault, "record_memory", call, first=first)
        assert busy.code == "SCHEMA_UNKNOWN_FIELD"
        assert "retry_with" not in busy.details
    finally:
        paused.set()


@pytest.mark.parametrize("spelling", ["path", "title", "ref", "path ref", "cold title"])
def test_busy_evidence_supersession_names_save_evidence(
    vault, corpus_cache_on, managers, drainer, monkeypatch, spelling,
):
    _, holder = managers
    path = "Knowledge Base/Evidence/sample-recording.md"
    memory_id = "1b7a99a7-6e8d-4c48-9e40-e94caf408fe3"
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_text(
        f"---\ntitle: Sample recording\ntype: evidence\nexomem_id: {memory_id}\n---\n\nOriginal recording.\n",
        encoding="utf-8",
    )
    if spelling == "ref":
        from evermatter import freshness, memory_refs

        assert freshness.rebaseline(vault)["vault"]
        semantic_contract.build_corpus_context(vault)
        assert memory_refs.owner_without_walk(vault, f"evermatter://memory/{memory_id}") == path
    _warm_the_corpus(vault)
    old_path = {
        "path": path, "title": "Sample recording", "cold title": "Sample recording",
        "ref": f"evermatter://memory/{memory_id}",
        "path ref": "evermatter://vault/Knowledge%20Base/Evidence/sample-recording.md",
    }[spelling]
    call = {**_SUCCESSOR, "old_path": old_path}
    with pytest.raises((ValueError, OpError)) as direct:
        _send(_command("replace_memory"), vault, call)
    with pytest.raises((ValueError, OpError)) as preview:
        _send(_command("replace_memory"), vault, {**call, "validate_only": True})
    assert _code_and_message(preview.value) == _code_and_message(direct.value)
    first, paused = _queue_one_save_and_hold_the_replay(vault, holder, monkeypatch)
    try:
        if spelling == "cold title":
            find_module.evict_resolver_caches(vault)

            def unexpected_lookup(*_args, **_kwargs):
                pytest.fail("A busy supersession attempted a cold resolver snapshot")

            with monkeypatch.context() as cold:
                cold.setattr(find_module, "writer_resolver_snapshot", unexpected_lookup)
                queued = _send(_command("replace_memory"), vault, call, scope="principal:session-b")
            assert queued["state"] == "queued"
            return
        refusal = _refused_before_queueing(vault, "replace_memory", call, first=first)
        code, message = _code_and_message(refusal)
        assert (code, message) == _code_and_message(direct.value)
        assert code == "INVALID_REPLACE" and "save_evidence" in message
        assert "missing:" not in message and "old_path" not in message
    finally:
        paused.set()


def test_public_read_and_edit_share_the_bare_filename_of_an_existing_page(vault, monkeypatch, tmp_path):
    server = _mcp_server(monkeypatch, tmp_path)
    stem = Path(_FLAG_PAGE).stem
    edit = {"note": stem, "action": "replace_text", "old_text": "1%, 5%, 25%, 100%",
            "new_text": "1%, 10%, 50%, 100%", "why": "Correct the cohort steps."}

    async def run():
        async with Client(server) as client:
            before = await client.call_tool("read_page", {"page": stem}, raise_on_error=False)
            assert edit["old_text"] in _reply_text(before), _reply_text(before)
            written = await client.call_tool("edit_note", edit, raise_on_error=False)
            assert not written.is_error and "error" not in written.structured_content, _reply_text(written)
            after = await client.call_tool("read_page", {"page": stem}, raise_on_error=False)
            assert edit["new_text"] in _reply_text(after), _reply_text(after)

    asyncio.run(run())
    assert edit["new_text"] in (vault / _FLAG_PAGE).read_text(encoding="utf-8")
