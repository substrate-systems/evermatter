"""An interactive covered save answers within one budget and never queues; a busy answer keeps the input.

While `EVERMATTER_SYNCHRONOUS_SAVE_ANSWER` is on, a covered save that cannot start inside the budget W answers
`COLLECTION_STORE_BUSY` with its input kept as a `kept` row, and no write for it can apply afterwards. A request the
collection store took is waited for until the ceiling C.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
import test_collection_store_service
import test_write_intake
from test_belongs_to import stage_files  # noqa: F401
from test_collection_store_service import (
    CID,
    LATER,
    _store_thread_held_with_intake_on,
    call,
    titles,
)
from test_write_intake import _command, _Hold, _pages_titled, _remember_kwargs, _send
from test_write_no_loss import _kept_rows, _mcp, _mcp_call, _refused_note, _store_held_for

from evermatter import (
    agent_refusal,
    auth_sessions,
    cli_ops,
    request_budget,
    serving_vault,
    vocabulary_gate,
    write_intake,
    write_intake_guard,
    writer_lease,
)
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.collection_store.writer import CollectionWriter
from evermatter.edit_operations import ReplaceStringOperation
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    local_owner_principal,
)

managers = test_write_intake.managers
drainer = test_write_intake.drainer
_short_intake_wait = test_write_intake._short_intake_wait  # noqa: SLF001
# The store service fixture is the one real store in the suite; it needs its module's helpers.
service = test_collection_store_service.service

_W_SECONDS = 0.3


@pytest.fixture(autouse=True)
def _answer_budget(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if "service" in request.fixturenames:
        # The store's own setup saves run before the budget applies: a busy takeover must not answer them busy.
        request.getfixturevalue("service")
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", str(int(_W_SECONDS * 1000)))
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "1500")


def _reply(error: OpError, leaf: dict, command: str = "remember") -> dict:
    """The block an MCP agent reads for `error`."""
    return agent_refusal.reply(
        cli_ops.public_refusal(error), error, command=command, called=leaf, parameters=(), write=True,
        full=False, envelope={},
    )["error"]


def _intake_states(vault: Path) -> list[str]:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return [row[0] for row in conn.execute("SELECT state FROM intake ORDER BY seq")]


# --------------------------------------------------------------------------- the busy answer


def test_a_covered_save_that_cannot_start_inside_the_budget_answers_busy_keeps_its_input_and_never_applies(
    vault: Path, managers, drainer, _intake_bounds_off_the_runner_clock,
) -> None:
    """Defect: a busy save came back as a queued receipt, so the agent could not tell its save from a lost one."""
    _writer, holder = managers
    kwargs = _remember_kwargs(vault, 50)
    with _Hold(holder, vault):
        started = time.monotonic()
        with pytest.raises(OpError) as busy:
            _send(_command("remember"), vault, kwargs)
        elapsed = time.monotonic() - started

    # The budget, the kept write's bound and room for a loaded machine.
    assert elapsed < _W_SECONDS + _intake_bounds_off_the_runner_clock["kept_write"] + 1.0
    reply = _reply(busy.value, kwargs)
    after = reply["retry"]["after_s"]
    assert reply["code"] == "COLLECTION_STORE_BUSY"
    assert reply["message"] == (
        f"Not saved: Evermatter is busy. Your input is kept. Try again in about {after} seconds. "
        + serving_vault.FAILED_WRITE_RULE
    )
    assert 1 <= after <= 30 and reply["retry"] == {"tool": "remember", "after_s": after}
    (row,) = _kept_rows(vault)
    assert row["arguments"]["title"] == "Queued save 50"
    assert reply["diagnostics"]["kept"]["ref"].startswith(write_intake.REF_PREFIX) and "kept" not in reply
    # Nothing was queued, so the drainer has nothing to replay once the hold is gone.
    assert _intake_states(vault) == ["kept"]
    time.sleep(1.0)
    assert _pages_titled(vault, "Queued save 50") == []


def test_a_busy_answer_reads_a_missed_claim_again_and_keeps_the_input(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a refusal asks for the claim when the budget's wait is spent, so one missed read of a loaded process left
    a first send with an unknown outcome, and its input was not kept."""
    writer, holder = managers
    read, attempts = writer.idempotency.claim_state, []

    def late(origin):
        attempts.append(origin)
        if len(attempts) < 3:
            raise TimeoutError("invented: the read took too long")
        return read(origin)

    monkeypatch.setattr(writer.idempotency, "claim_state", late)
    kwargs = _remember_kwargs(vault, 58)
    with _Hold(holder, vault), pytest.raises(OpError) as busy:
        _send(_command("remember"), vault, kwargs)

    assert len(attempts) == 3
    assert _reply(busy.value, kwargs)["message"].startswith("Not saved: Evermatter is busy. Your input is kept.")
    assert [row["arguments"]["title"] for row in _kept_rows(vault)] == ["Queued save 58"]


def test_a_cloud_cell_answers_busy_within_the_budget_with_its_input_kept_and_no_receipt(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cell must use the budget without the personal opt-in and keep the busy input."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.delenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER")
    _writer, holder = managers
    kwargs = _remember_kwargs(vault, 64)
    with _Hold(holder, vault):
        with pytest.raises(OpError) as busy:
            _send(_command("remember"), vault, kwargs)

    reply = _reply(busy.value, kwargs)
    assert reply["code"] == "COLLECTION_STORE_BUSY" and reply["message"].startswith("Not saved: Evermatter is busy.")
    assert "queued_write" not in reply and "save_notice" not in reply
    assert [row["arguments"]["title"] for row in _kept_rows(vault)] == ["Queued save 64"]
    assert _intake_states(vault) == ["kept"]


def test_an_identical_resend_after_a_busy_answer_runs_and_closes_the_kept_row(
    vault: Path, managers, drainer,
) -> None:
    """The busy answer leaves no retained refusal behind, and the resend that commits settles the row."""
    _writer, holder = managers
    kwargs = _remember_kwargs(vault, 51)
    with _Hold(holder, vault), pytest.raises(OpError):
        _send(_command("remember"), vault, kwargs)

    resent = _send(_command("remember"), vault, kwargs)

    assert "queued_write" not in resent and len(_pages_titled(vault, "Queued save 51")) == 1
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT state, arguments FROM intake").fetchall() == [("applied", None)]


def test_a_resend_that_commits_closes_its_kept_row_whatever_the_switch(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a kept row stayed open after the same call landed, so the owner was asked to settle a saved note."""
    _writer, holder = managers
    monkeypatch.delenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER")
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
    kwargs = _remember_kwargs(vault, 52)
    with _Hold(holder, vault), pytest.raises(OpError) as refused:
        _send(_command("remember"), vault, kwargs)
    assert refused.value.code == "MUTATION_BUSY" and len(_kept_rows(vault)) == 1

    _send(_command("remember"), vault, kwargs)

    assert _kept_rows(vault) == []
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT state, arguments FROM intake").fetchall() == [("applied", None)]


def test_a_save_with_other_arguments_does_not_close_a_kept_row(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The settle matches one call exactly: another note that commits proves nothing about the kept one."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
    with _Hold(holder, vault), pytest.raises(OpError):
        _send(_command("remember"), vault, _remember_kwargs(vault, 53))

    _send(_command("remember"), vault, _remember_kwargs(vault, 54))

    assert [row["arguments"]["title"] for row in _kept_rows(vault)] == ["Queued save 53"]


def test_a_busy_answer_at_a_kept_cap_says_the_input_was_not_kept_and_still_asks_for_the_same_call(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")
    with pytest.raises(ValueError):
        _send(_command("remember"), vault, _refused_note())
    kwargs = _remember_kwargs(vault, 55)

    with _Hold(holder, vault), pytest.raises(OpError) as busy:
        _send(_command("remember"), vault, kwargs)

    reply = _reply(busy.value, kwargs)
    after = reply["retry"]["after_s"]
    assert reply["message"] == (
        "Not saved: Evermatter is busy. Your input was not kept, because this connection already holds as many "
        f"kept saves as it may. Try again in about {after} seconds. {serving_vault.FAILED_WRITE_RULE}"
    )
    assert reply["diagnostics"]["not_kept"] == "scope_rows" and "kept" not in reply
    assert [row["arguments"]["title"] for row in _kept_rows(vault)] == ["Field notes"]


def test_a_save_refused_at_once_during_warm_up_keeps_its_input_for_the_rest_of_the_budget(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, _intake_bounds_off_the_runner_clock
) -> None:
    """Defect (26 Dec 2026): a store-routed save is refused at once while the service warms up. Its kept write got only
    its own short bound although the whole budget was left, so on a busy machine the input was not kept."""
    budget = 5.0
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", str(int(budget * 1000)))
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", str(int(budget * 1000)))
    monkeypatch.setattr(kept, "WRITE_BOUND_SECONDS", _intake_bounds_off_the_runner_clock["kept_write"])
    monkeypatch.setattr(writer_lease, "_wait_out_write_warmup", lambda **_: ("semantic_corpus", "store_thread", 0.0))
    with write_intake._write(vault, create=True):  # noqa: SLF001 - give the peer below an existing store to lock
        pass
    kwargs = _remember_kwargs(vault, 59)
    started = time.monotonic()
    with _store_held_for(vault, 1.0), pytest.raises(OpError) as busy:
        _send(_command("remember"), vault, kwargs)
    elapsed = time.monotonic() - started

    reply = _reply(busy.value, kwargs)
    assert reply["code"] == "COLLECTION_STORE_BUSY"
    assert "Your input is kept." in reply["message"], reply
    assert [row["arguments"]["title"] for row in _kept_rows(vault)] == ["Queued save 59"]
    assert elapsed < budget, elapsed


def test_a_page_edit_refused_at_once_during_warm_up_can_be_redeemed(vault: Path, monkeypatch) -> None:
    """Defect (26 Dec 2026): the read of the edited page's version got only half of the kept write's short bound. On a
    busy machine it was cut, so the edit was kept with no version, and its redeem was refused as unverified."""
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "5000")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "5000")
    mcp = _mcp(monkeypatch)
    created = _mcp_call(mcp, "create_note", {
        "title": "Ladder", "content": "# Ladder\n\n## Observations\n\n- [finding] It leans on the shed. #shed\n",
        "unlinked_reason": "a page of its own"})
    assert "error" not in created, created
    record = write_intake_guard.bound_recorded

    def slow_record(*args, **kwargs):
        time.sleep(0.4)
        request_budget.checkpoint()
        return record(*args, **kwargs)

    with monkeypatch.context() as warming:
        warming.setattr(kept, "WRITE_BOUND_SECONDS", 0.2)
        warming.setattr(write_intake_guard, "bound_recorded", slow_record)
        warming.setattr(writer_lease, "_wait_out_write_warmup", lambda **_: ("semantic_corpus", "store_thread", 0.0))
        busy = _mcp_call(mcp, "edit_note", {
            "note": "Ladder", "action": "replace_text", "old_text": "It leans on the shed.",
            "new_text": "Tamlin borrowed it.", "why": "it was lent", "unlinked_reason": "a page of its own"})["error"]
    assert busy["code"] == "COLLECTION_STORE_BUSY"
    assert "Your input is kept." in busy["message"], busy

    saved = _mcp_call(mcp, "manage_memory", {
        "operation": "review.redeem_save", "arguments": {"ref": busy["diagnostics"]["kept"]["ref"]}})

    assert "error" not in saved, saved["error"]
    assert saved["redeemed"]["state"] == "applied"
    assert "Tamlin borrowed it." in _mcp_call(mcp, "read_page", {"page": "Ladder"})["body"]


def test_a_busy_answer_whose_kept_write_missed_says_the_input_was_not_kept(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _writer, holder = managers
    with write_intake._write(vault, create=True):  # noqa: SLF001 - give the peer below an existing store to lock
        pass
    keep = kept.keep
    monkeypatch.setattr(kept, "keep", lambda root, attempt: keep(root, attempt, bound=0.3))
    kwargs = _remember_kwargs(vault, 56)
    locked, release = threading.Event(), threading.Event()

    def hold_store() -> None:
        with sqlite3.connect(write_intake.store_path(vault), timeout=0) as conn:
            conn.execute("BEGIN IMMEDIATE")
            locked.set()
            release.wait(10)
            conn.rollback()

    thread = threading.Thread(target=hold_store)
    thread.start()
    try:
        assert locked.wait(10)
        with _Hold(holder, vault), pytest.raises(OpError) as busy:
            _send(_command("remember"), vault, kwargs)
    finally:
        release.set()
        thread.join(10)

    reply = _reply(busy.value, kwargs)
    after = reply["retry"]["after_s"]
    assert reply["message"] == (
        f"Not saved: Evermatter is busy. Your input was not kept. Try again in about {after} seconds. "
        + serving_vault.FAILED_WRITE_RULE
    )
    assert reply["diagnostics"]["kept"] == "unavailable"


def test_a_cloud_busy_answer_cannot_reset_its_deadline_on_a_cold_intake(
    vault: Path, managers, monkeypatch, _intake_bounds_off_the_runner_clock
) -> None:
    """A peer that creates and locks the cold SQLite store must not extend the busy reply."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    # The peer's lock outlasts the kept write, so the shipped bound is what ends it.
    monkeypatch.setattr(kept, "WRITE_BOUND_SECONDS", _intake_bounds_off_the_runner_clock["kept_write"])
    open_store = write_intake._open  # noqa: SLF001 - put a peer's lock at the cold open boundary
    assert not write_intake.store_path(vault).exists()

    def open_with_peer_lock(root, path, retained, mode, *, deadline=None):
        if mode != "create":
            return open_store(root, path, retained, mode, deadline=deadline)
        retained.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(retained) as peer:
            peer.execute("PRAGMA journal_mode=WAL")
            peer.execute("BEGIN IMMEDIATE")
            try:
                return open_store(root, path, retained, mode, deadline=deadline)
            finally:
                peer.rollback()

    monkeypatch.setattr(write_intake, "_open", open_with_peer_lock)
    kwargs = _remember_kwargs(vault, 57)
    with _Hold(holder, vault), pytest.raises(OpError) as busy:
        started = time.monotonic()
        _send(_command("remember"), vault, kwargs)
    elapsed = time.monotonic() - started

    reply = _reply(busy.value, kwargs)
    assert reply["code"] == "COLLECTION_STORE_BUSY"
    assert reply["diagnostics"]["kept"] == "unavailable"
    assert "Your input was not kept." in reply["message"]
    assert elapsed < _W_SECONDS + kept.WRITE_BOUND_SECONDS + 1.0


# --------------------------------------------------------------------------- an identical claim still executing


_PAGE = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
_PENDING_SAVE = {"path": _PAGE, "operation": "add", "category": "operating_constraint",
                 "content": "A pending claim settles once"}


def _first_claim_held(
    vault: Path, managers, caller, retry: str, monkeypatch: pytest.MonkeyPatch,
    command: str = "observe_memory", save: dict = _PENDING_SAVE,
) -> tuple[threading.Thread, threading.Event, list]:
    """Start the save as another process would, so it holds its claim; returns its thread, release and replies."""
    writer, holder = managers
    entered, release, replies = threading.Event(), threading.Event(), []
    real_context, real_drainer_for = vocabulary_gate.operation_context, write_intake.drainer_for

    def send() -> None:
        replies.append(_send(_command(command), vault, save, principal=caller, scope=retry))

    other_process = threading.Thread(target=send)

    @contextmanager
    def held_leaf(*args, **kwargs):
        if threading.current_thread() is other_process:
            entered.set()
            assert release.wait(30)
        with real_context(*args, **kwargs) as context:
            yield context

    monkeypatch.setattr(vocabulary_gate, "operation_context", held_leaf)
    monkeypatch.setattr(writer_lease, "get_manager",
                        lambda: holder if threading.current_thread() is other_process else writer)
    monkeypatch.setattr(write_intake, "drainer_for",
                        lambda root: None if threading.current_thread() is other_process else real_drainer_for(root))
    other_process.start()
    assert entered.wait(10)
    return other_process, release, replies


def test_a_resend_waits_for_the_earlier_claim_until_the_ceiling_then_answers_not_confirmed_yet(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the resend waited the claim's own 5 s, past the ceiling, before it learned there was a receipt."""
    caller, retry = test_write_intake._remote_owner(tmp_path, monkeypatch)  # noqa: SLF001
    first, release, replies = _first_claim_held(vault, managers, caller, retry, monkeypatch)
    resends: list[bool] = []
    monkeypatch.setattr(write_intake, "note_resend", lambda: resends.append(True))
    try:
        started = time.monotonic()
        receipt = _send(_command("observe_memory"), vault, _PENDING_SAVE, principal=caller, scope=retry)
        elapsed = time.monotonic() - started
    finally:
        release.set()
        first.join(10)

    assert resends  # so its reply lists no earlier choices, which could be this save's own
    assert 1.4 <= elapsed < 3.0  # the ceiling C of 1.5 s from entry, with room for a loaded machine
    assert receipt["user_summary"].startswith("Not confirmed yet:")
    ref = receipt["queued_write"]["ref"]
    test_write_intake._wait_for_state(vault, ref, "applied")  # noqa: SLF001
    assert replies and "error" not in replies[0]
    assert (vault / _PAGE).read_text(encoding="utf-8").count("A pending claim settles once") == 1


def test_a_resend_that_meets_the_earlier_claims_outcome_inside_the_ceiling_answers_with_it(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller, retry = test_write_intake._remote_owner(tmp_path, monkeypatch)  # noqa: SLF001
    # Room for a loaded machine: the claim must end inside the ceiling, which is what the test pins.
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "10000")
    first, release, _replies = _first_claim_held(vault, managers, caller, retry, monkeypatch)
    threading.Timer(0.3, release.set).start()
    try:
        reply = _send(_command("observe_memory"), vault, _PENDING_SAVE, principal=caller, scope=retry)
    finally:
        release.set()
        first.join(10)

    assert "queued_write" not in reply and reply.get("committed") is not False
    assert (vault / _PAGE).read_text(encoding="utf-8").count("A pending claim settles once") == 1
    # No receipt was needed, so the intake holds no row (its store may not even exist).
    assert not write_intake.store_path(vault).exists() or _intake_states(vault) == []


_EDIT_PAGE = {"path": _PAGE, "why": "A source corrected the cohort steps.",
              "operation": ReplaceStringOperation(kind="replace_string", old_string="1%, 5%, 25%, 100%",
                                                  new_string="1%, 10%, 50%, 100%")}
_NEW_FILE_PATH = "Knowledge Base/Capture/pending-claim-file.md"
_NEW_FILE = {"operation": "create", "path": _NEW_FILE_PATH, "content": "# A pending claim file\n\nIt lands once.\n"}


@pytest.mark.parametrize(("command", "save", "landed"), [
    pytest.param("edit_memory", _EDIT_PAGE,
                 lambda vault: (vault / _PAGE).read_text(encoding="utf-8").count("1%, 10%, 50%, 100%") == 1,
                 id="edit_note"),
    pytest.param("manage_memory_file", _NEW_FILE, lambda vault: (vault / _NEW_FILE_PATH).is_file(),
                 id="manage_memory_file_create"),
])
def test_a_resend_of_an_edit_or_a_file_create_gets_the_receipt_and_the_login_refusal_names_it(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, command: str, save: dict, landed,
) -> None:
    """Defect: a page edit or a file create that met its own earlier claim answered
    `MUTATION_ACKNOWLEDGEMENT_PENDING`, then `QUEUED_WRITE_STATUS_UNAVAILABLE`, with no reference to read either by."""
    caller, retry = test_write_intake._remote_owner(tmp_path, monkeypatch)  # noqa: SLF001
    first, release, replies = _first_claim_held(vault, managers, caller, retry, monkeypatch, command, save)
    login = {"state": auth_sessions.OriginLogin.VALID}
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_kwargs: login["state"])
    try:
        with write_intake.receipt_delivery() as delivery:
            receipt = _send(_command(command), vault, save, principal=caller, scope=retry)
            ref = receipt["queued_write"]["ref"]
            login["state"] = auth_sessions.OriginLogin.UNREADABLE
            with pytest.raises(write_intake._StatusUnavailable) as unchecked:  # noqa: SLF001
                delivery.check_release(caller, has_unsettled=False)
            login["state"] = auth_sessions.OriginLogin.VALID
    finally:
        release.set()
        first.join(10)

    assert receipt["user_summary"].startswith("Not confirmed yet:")
    assert cli_ops.error_dict(unchecked.value)["kept"] == {"ref": ref}
    assert write_intake.read(vault, ref=ref)["queued_write"]["ref"] == ref
    assert replies and "error" not in replies[0] and landed(vault)


# --------------------------------------------------------------------------- no queue, caps and refusal at once


def test_a_queued_row_does_not_hold_an_interactive_save(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a save behind any queued row joined the queue, so one heavy row made every save wait for a receipt."""
    _writer, holder = managers
    with _Hold(holder, vault):
        monkeypatch.delenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER")
        queued = _send(_command("remember"), vault, _remember_kwargs(vault, 57), scope="principal:session-a")
        assert queued["queued_write"]["status"] == "accepted"
        monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
        started = time.monotonic()
        with pytest.raises(OpError) as busy:
            _send(_command("remember"), vault, _remember_kwargs(vault, 58), scope="principal:session-b")
        elapsed = time.monotonic() - started

    assert busy.value.code == "COLLECTION_STORE_BUSY" and elapsed < _W_SECONDS + 1.2
    # The first save's row is still open (queued, or applying while the drainer waits on the hold); the second is kept.
    states = _intake_states(vault)
    assert len(states) == 2 and states.count("kept") == 1


def test_early_receipts_mode_keeps_its_queued_receipt_outside_the_budget(
    vault: Path, tmp_path: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Early receipts mode accepts a save before it runs: the budget does not turn that receipt into a busy answer."""
    _writer, holder = managers
    caller, retry = test_write_intake._remote_owner(tmp_path, monkeypatch)  # noqa: SLF001
    monkeypatch.setenv("EVERMATTER_EARLY_WRITE_RECEIPTS", "1")
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
    save = {"path": page, "operation": "add", "category": "operating_constraint", "content": "Receipted before dispatch"}
    with _Hold(holder, vault):
        time.sleep(_W_SECONDS + 0.2)  # a hold older than W is the one a budgeted save answers busy at once
        deadline = time.monotonic() + 10
        while True:
            try:
                with write_intake.receipt_delivery(managed_receipts=True):
                    receipt = _send(_command("observe_memory"), vault, save, principal=caller, scope=retry)
                break
            except OpError as error:
                # The drainer's capacity accounting starts with the process; a client retries that, and only that.
                if error.code != "QUEUED_WRITE_STATUS_UNAVAILABLE" or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        assert receipt["queued_write"]["ref"].startswith(write_intake.REF_PREFIX)
        assert "kept" not in _intake_states(vault)
    test_write_intake._wait_for_state(vault, receipt["queued_write"]["ref"], "applied")  # noqa: SLF001
    assert (vault / page).read_text(encoding="utf-8").count("Receipted before dispatch") == 1


def test_a_boundary_held_longer_than_the_budget_answers_busy_without_waiting(vault: Path, monkeypatch) -> None:
    """The first take of the boundary is capped at W, and a hold already older than W is not waited for at all."""
    config = writer_lease.LeaseConfig(state_dir=vault.parent / "state")
    writer = writer_lease.LeaseManager(config, mutation_timeout_seconds=5)
    holder = writer_lease.LeaseManager(config)
    monkeypatch.setattr(writer_lease, "get_manager", lambda: writer)
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "2000")
    with _Hold(holder, vault):
        time.sleep(2.3)
        started = time.monotonic()
        with pytest.raises(OpError) as busy:
            _send(_command("remember"), vault, _remember_kwargs(vault, 59), scope=None)
        elapsed = time.monotonic() - started

    assert busy.value.code == "COLLECTION_STORE_BUSY"
    # A waited answer takes the whole 2 s budget; one that never waited stays well under it on a loaded runner.
    assert elapsed < 1.5
    assert len(_kept_rows(vault)) == 1


def _login(name: str):
    return replace(
        local_owner_principal(surface="mcp"), client_binding=ClientBinding("https://issuer.invalid", f"client-{name}"),
        origin_session=OriginSessionBinding(f"login-{name}", "1", "mcp"),
    )


def test_identical_cloud_saves_share_the_login_wait_limit_and_answer_ceiling(
    vault: Path, managers, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Copies waiting for one in-process save must leave workers free and preserve its claim."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.delenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER")
    monkeypatch.setenv("EVERMATTER_SAVE_ABSORB_PER_LOGIN", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "2500")
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    caller = _login("a")
    drainer = write_intake.prepare(vault)
    idle = threading.Event()
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    replies = {}
    operation_context = vocabulary_gate.operation_context
    condition = drainer._condition  # noqa: SLF001 - synchronise with the copy entering its wait
    wait = condition.wait

    def send(name: str) -> None:
        token = request_budget.set_current(request_budget.RequestBudget(
            seconds=request_budget.DELIVERY_RESERVE_SECONDS + 4.0,
        ))
        started = time.monotonic()
        try:
            answer = _send(_command("observe_memory"), vault, _PENDING_SAVE, principal=caller)
        except OpError as error:
            answer = error
        finally:
            request_budget.reset_current(token)
        replies[name] = answer, time.monotonic() - started

    first = threading.Thread(target=send, args=("first",))
    copy = threading.Thread(target=send, args=("copy",))

    @contextmanager
    def hold_first(*args, **kwargs):
        if threading.current_thread() is first:
            entered.set()
            assert release.wait(12)
        with operation_context(*args, **kwargs) as context:
            yield context

    def note_wait(timeout=None):
        thread = threading.current_thread()
        if thread is drainer._thread:  # noqa: SLF001 - wait for the real drainer to finish its cold startup
            idle.set()
        elif thread is copy:
            waiting.set()
        return wait(timeout)

    monkeypatch.setattr(vocabulary_gate, "operation_context", hold_first)
    monkeypatch.setattr(condition, "wait", note_wait)
    assert request.getfixturevalue("drainer") is drainer
    assert idle.wait(8)
    first.start()
    try:
        assert entered.wait(8)
        copy.start()
        assert waiting.wait(8)
        send("excess")
        copy.join(6)
    finally:
        release.set()
        first.join(10)
        if copy.ident is not None:
            copy.join(10)

    for name in ("copy", "excess"):
        error, _elapsed = replies[name]
        assert isinstance(error, OpError) and error.code == "MUTATION_BUSY"
        assert error.details["committed"] is None and getattr(error, "kept", None) is None
    # The excess copy answers at once; the waiting copy answers at the 2.5 s ceiling, before its 4 s budget.
    assert replies["excess"][1] < 2.3 <= replies["copy"][1] < 4.0
    assert "queued_write" not in replies["first"][0]
    send("resend")
    assert "queued_write" not in replies["resend"][0]
    assert (vault / _PAGE).read_text(encoding="utf-8").count(_PENDING_SAVE["content"]) == 1


def test_a_login_past_its_share_of_waiting_saves_answers_at_once_and_another_login_still_waits(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: one client that sent saves faster than the vault took them could fill every worker with waiting saves."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_SAVE_ABSORB_PER_LOGIN", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "3000")
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", lambda _who, **_kwargs: auth_sessions.OriginLogin.VALID)
    results: dict[str, object] = {}

    def send(name: str, number: int) -> None:
        try:
            results[name] = _send(_command("remember"), vault, _remember_kwargs(vault, number),
                                  scope=f"principal:{name}", principal=_login(name[0]))
        except OpError as error:
            results[name] = error

    with _Hold(holder, vault) as hold:
        first = threading.Thread(target=send, args=("a-first", 60))
        first.start()
        deadline = time.monotonic() + 5
        while writer_lease._capture_waiters == 0 and time.monotonic() < deadline:  # noqa: SLF001
            time.sleep(0.02)
        assert writer_lease._capture_waiters == 1  # noqa: SLF001 - the first save of login a is waiting

        started = time.monotonic()
        send("a-second", 61)
        second_elapsed = time.monotonic() - started
        other = threading.Thread(target=send, args=("b-first", 62))
        other.start()
        time.sleep(0.4)
        hold.release.set()
        first.join(10)
        other.join(10)

    assert isinstance(results["a-second"], OpError) and results["a-second"].code == "COLLECTION_STORE_BUSY"
    assert second_elapsed < 1.0
    assert not isinstance(results["a-first"], OpError) and not isinstance(results["b-first"], OpError)
    assert [len(_pages_titled(vault, f"Queued save {n}")) for n in (60, 61, 62)] == [1, 0, 1]
    assert [row["arguments"]["title"] for row in _kept_rows(vault)] == ["Queued save 61"]


# --------------------------------------------------------------------------- stdio and the CLI


def test_stdio_and_the_cli_cap_their_absorb_at_the_budget_and_keep_the_input(
    vault: Path, managers,
) -> None:
    _writer, holder = managers
    kwargs = _remember_kwargs(vault, 63)
    with _Hold(holder, vault):
        started = time.monotonic()
        with pytest.raises(OpError) as busy:
            with _owner():
                writer_lease.invoke_command(_command("remember"), vault, absorb_unkeyed=True, **kwargs)
        elapsed = time.monotonic() - started

    assert busy.value.code == "COLLECTION_STORE_BUSY" and elapsed < _W_SECONDS + 1.2
    assert [row["arguments"]["title"] for row in _kept_rows(vault)] == ["Queued save 63"]


def test_with_the_switch_off_stdio_and_the_cli_keep_absorbing_past_the_budget(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _writer, holder = managers
    monkeypatch.delenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER")
    hold = _Hold(holder, vault).__enter__()
    threading.Timer(_W_SECONDS * 2, hold.__exit__).start()

    with _owner():
        writer_lease.invoke_command(_command("remember"), vault, absorb_unkeyed=True, **_remember_kwargs(vault, 64))

    assert len(_pages_titled(vault, "Queued save 64")) == 1 and _kept_rows(vault) == []


def _owner():
    from evermatter.governance.principal import request_scope

    return request_scope(local_owner_principal(surface="mcp"))


# --------------------------------------------------------------------------- the collection store


_APPEND = dict(action="append", collection=CID, item={"title": "Budgeted row"}, item_key=LATER, why="budget")


def test_a_save_the_store_has_not_taken_by_the_budget_answers_busy_and_writes_nothing_later(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store drops a request it has not taken at W, so nothing is left to apply when its thread frees."""
    root = service.root
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch, store_wait=5):
            started = time.monotonic()
            with pytest.raises(OpError) as busy:
                call(root, "record_memory", idempotency_key="not-taken", **_APPEND)
            elapsed = time.monotonic() - started
        time.sleep(0.5)
    finally:
        write_intake.stop(root)

    assert busy.value.code == "COLLECTION_STORE_BUSY" and elapsed < _W_SECONDS + 1.2
    assert titles(root, CID) == ["Canonical"]
    assert [row["arguments"]["item"] for row in _kept_rows(root)] == [{"title": "Budgeted row"}]
    assert _intake_states(root) == ["kept"]


def test_a_save_the_store_took_is_answered_with_its_own_reply_when_it_ends_before_the_ceiling(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The budget bounds the wait to start, not the run: a taken request that outlasts W is not answered busy."""
    append = CollectionWriter.append_record

    def slow(writer, *args, **kwargs):
        time.sleep(_W_SECONDS * 2)
        return append(writer, *args, **kwargs)

    monkeypatch.setattr(CollectionWriter, "append_record", slow)

    reply = call(service.root, "record_memory", idempotency_key="taken-late", **_APPEND)

    assert reply["outcome"] == "committed" and titles(service.root, CID) == ["Budgeted row", "Canonical"]


def test_a_save_the_store_took_is_waited_for_until_the_ceiling_and_no_longer(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the wait for a taken request ran to the request's whole budget, holding its tool worker."""
    release = threading.Event()
    append = CollectionWriter.append_record

    def blocked(writer, *args, **kwargs):
        assert release.wait(20)
        return append(writer, *args, **kwargs)

    monkeypatch.setattr(CollectionWriter, "append_record", blocked)
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "1000")
    token = request_budget.set_current(request_budget.RequestBudget(
        seconds=request_budget.DELIVERY_RESERVE_SECONDS + 4.0))
    try:
        started = time.monotonic()
        with pytest.raises(OpError) as pending:
            call(service.root, "record_memory", idempotency_key="taken-blocked", **_APPEND)
        elapsed = time.monotonic() - started
    finally:
        request_budget.reset_current(token)
        release.set()

    assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    assert 0.9 <= elapsed < 2.5
    # A taken request is never recalled: it commits once its work ends.
    deadline = time.monotonic() + 10
    while titles(service.root, CID) != ["Budgeted row", "Canonical"] and time.monotonic() < deadline:
        time.sleep(0.1)
    assert titles(service.root, CID) == ["Budgeted row", "Canonical"] and _kept_rows(service.root) == []


@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
@pytest.mark.parametrize("files", [(), ("log.md",)], ids=["text", "file"])
@pytest.mark.usefixtures("stage_files")
def test_a_default_save_reply_keeps_each_link_result(vault, monkeypatch, tool, files):
    from test_belongs_to import FIRST, note, payload, send

    note(vault, "rhea", FIRST)
    names = [f"Unknown berth {n}" for n in range(6)] + ["Long name " * 120]
    reply = send(vault, monkeypatch, tool, **payload(tool, files), belongs_to=[FIRST, *names])

    assert reply.get("linked_to") == [FIRST], reply
    assert len(reply["not_linked"]) == len(names)
    assert all(value in sentence for value, sentence in zip(names[:-1], reply["not_linked"][:-1], strict=True))
    assert names[-1] not in reply["not_linked"][-1]
    assert all("[[" in sentence and sentence.endswith(".") for sentence in reply["not_linked"])


def test_a_replayed_save_does_not_repeat_the_link_receipt(vault):
    from test_belongs_to import FIRST, note

    note(vault, "rhea", FIRST)
    kwargs = dict(scope="quay", category="raw", filename="day.txt", content="First reading",
                  belongs_to=[FIRST, "Unknown berth"], idempotency_key="saved-with-page-links",
                  idempotency_principal_scope="local")
    with _owner():
        first = writer_lease.invoke_command(_command("preserve_evidence"), vault, **kwargs)
        again = writer_lease.invoke_command(_command("preserve_evidence"), vault, **kwargs)

    assert first["linked_to"] == [FIRST] and first["not_linked"]
    assert {"linked_to", "not_linked"}.isdisjoint(again)


@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
@pytest.mark.usefixtures("duplicate_index", "stage_files")
def test_a_repeat_in_a_batch_refuses_the_link_without_stopping_a_new_save(vault, monkeypatch, tool):
    import json

    from test_belongs_to import FIRST, file_pages, note, payload, send

    note(vault, "rhea", FIRST)
    original = send(vault, monkeypatch, tool, **payload(tool, ("chart.pdf",)))
    [earlier] = file_pages(original)
    before = (vault / earlier).read_bytes()

    reply = send(vault, monkeypatch, tool, **payload(tool, ("chart.pdf", "log.md")), belongs_to=[FIRST])

    assert reply.get("linked_to") == [FIRST], reply
    repeated = next(row for row in reply["files"] if row["file_id"] == "chart.pdf")
    assert "belongs_to" in json.dumps(repeated.get("fields_not_applied")), repeated
    assert "not supported" not in json.dumps(repeated)
    assert (vault / earlier).read_bytes() == before
