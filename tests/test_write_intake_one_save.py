"""One call never saves twice, and a save that stands is not listed as failed.

A refused save keeps a row. The same call can land through the queue, or be sent while its row is being redeemed or
while a sweep still ends its dead attempt. Each case here runs two of those beside each other at a fixed point.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_write_intake import (
    _command,
    _Hold,
    _pages_titled,
    _remember_kwargs,
    _send,
    _wait_for_state,
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_late_settle import (
    LINE,
    PAGE,
    SAVES,
    _redeem,
    _refused,
    _row,
    _settles_too_slowly,
    _times_written,
)
from test_write_intake_sweep import _save_and_die
from test_write_no_loss import _mcp, _mcp_call

from evermatter import (
    command_surface,
    write_intake,
    write_intake_redeem,
    write_intake_sweep,
    writer_lease,
)
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.edit_operations import OPERATION_MODELS

_WAIT = 30


@pytest.fixture(autouse=True)
def _refuse_when_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")


def _states(vault: Path) -> list[str]:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return [state for (state,) in conn.execute("SELECT state FROM intake ORDER BY seq")]


class _Beside:
    """Run `work` on its own thread, and keep what it returned or raised."""

    def __init__(self, work: Callable[[], Any]) -> None:
        self.reply: Any = None
        self.error: BaseException | None = None

        def run() -> None:
            try:
                self.reply = work()
            except BaseException as error:  # noqa: BLE001 - the test reads it
                self.error = error

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def end(self) -> _Beside:
        self.thread.join(_WAIT * 2)
        assert not self.thread.is_alive()
        return self


# ---- the same call landed through the queue


def _landed_through_the_queue(vault: Path, holder: writer_lease.LeaseManager, monkeypatch, save: str) -> str:
    """Refuse the save, queue the same call and let it land, while the write that settles the kept row fails."""
    ref = _refused(vault, holder, save)
    command, sent = SAVES[save]
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "1")
    with _settles_too_slowly(monkeypatch):
        with _Hold(holder, vault):
            queued = _send(_command(command), vault, sent)["queued_write"]
        _wait_for_state(vault, queued["ref"], write_intake.APPLIED)
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    assert (_row(vault)["state"], _times_written(vault)) == (kept.KEPT, 1)
    return ref


@pytest.mark.parametrize("then", ["sweep", "redeem"])
@pytest.mark.parametrize("save", SAVES)
def test_a_landing_through_the_queue_closes_the_kept_row_of_its_call(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, save: str, then: str,
) -> None:
    """Defect: a queued save runs under a key of its own, so the claim of its call never proved that it landed. The
    kept row stayed listed as failed, and a redeem wrote the save a second time."""
    writer, holder = managers
    ref = _landed_through_the_queue(vault, holder, monkeypatch, save)

    if then == "sweep":
        assert write_intake_sweep.sweep(vault, writer) == 1
    else:
        assert _redeem(vault, ref)["outcome"] == "already_applied"

    assert (_row(vault)["state"], _row(vault)["arguments"]) == (write_intake.APPLIED, None)
    assert _times_written(vault) == 1


@pytest.mark.parametrize("save", SAVES)
@pytest.mark.parametrize("why", ["refused-later", "may-have-left-out-a-text", "matched-by-its-target", "settled-late"])
def test_a_queued_row_that_proves_no_later_landing_leaves_the_kept_row_open(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, save: str, why: str,
) -> None:
    writer, holder = managers
    _landed_through_the_queue(vault, holder, monkeypatch, save)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        ((queued, finished_at),) = conn.execute("SELECT id, finished_at FROM intake WHERE kept_custody IS NOT 1").fetchall()
        if why == "refused-later":  # the person sent the same words again later, and that send was refused
            conn.execute("UPDATE intake SET updated_at = ? WHERE kept_custody = 1", (finished_at + 1,))
        elif why == "matched-by-its-target":
            conn.execute("UPDATE intake SET outcome = ? WHERE id = ?", (json.dumps({"inferred": True}), queued))
        elif why == "settled-late":  # it landed before the refusal, and a later check found that out
            conn.execute("UPDATE intake SET outcome = ?, accepted_at = 1 WHERE id = ?",
                         (json.dumps({"settled_by_claim": True}), queued))
    if why == "may-have-left-out-a-text":
        monkeypatch.setattr(kept, "files_sent", lambda *_: (1, True))

    assert write_intake_sweep.sweep(vault, writer) == 0

    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)


def test_a_redeem_beside_a_queued_row_that_only_its_target_settled_sends_nothing(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the redeem wrote the observation again, although the queued one may have landed."""
    ref = _landed_through_the_queue(vault, managers[1], monkeypatch, "observation")
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET outcome = ? WHERE kept_custody IS NOT 1", (json.dumps({"inferred": True}),))

    with pytest.raises(OpError) as refused:
        _redeem(vault, ref)

    assert refused.value.code == "KEPT_SAVE_NEEDS_OWNER"
    assert _times_written(vault) == 1


# ---- the same call is sent while its row is redeemed


@pytest.mark.parametrize("route", ["run", "queue"])
@pytest.mark.parametrize("save", SAVES)
def test_a_call_sent_while_its_kept_row_is_redeemed_answers_busy(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, save: str, route: str,
) -> None:
    """Defect: the call ran, or was queued and ran later, and then the redeem wrote the same save once more."""
    writer, holder = managers
    ref = _refused(vault, holder, save)
    if route == "run":
        writer._mutation_timeout_seconds = 20.0  # noqa: SLF001 - an ordinary wait for the vault
    taken, go = threading.Event(), threading.Event()
    merged_call = write_intake_redeem._merged_call  # noqa: SLF001

    def wait_first(*args, **kwargs):
        taken.set()
        assert go.wait(_WAIT)
        return merged_call(*args, **kwargs)

    monkeypatch.setattr(write_intake_redeem, "_merged_call", wait_first)
    # The redeem files its row under the call of its own sender, as the MCP binding names that sender.
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "principal:session-a")
    command, sent = SAVES[save]
    redeem = _Beside(lambda: _redeem(vault, ref))
    try:
        assert taken.wait(_WAIT)
        monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "1")
        if route == "queue":
            with _Hold(holder, vault):
                call = _Beside(lambda: _send(_command(command), vault, sent)).end()
        else:
            call = _Beside(lambda: _send(_command(command), vault, sent)).end()
        assert _states(vault) == [kept.REDEEMING]  # no row for this call
    finally:
        go.set()
        redeem.end()

    assert isinstance(call.error, OpError), call.reply
    assert (call.error.code, call.error.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert "kept" not in vars(call.error)
    assert redeem.error is None and redeem.reply["redeemed"]["state"] == write_intake.APPLIED
    # The repeat of the call finds the save that the redeem landed.
    if save == "edit":  # the MCP binding hands the dispatcher the typed operation
        sent = {**sent, "operation": OPERATION_MODELS[sent["operation"]["kind"]](**sent["operation"])}
    _send(_command(command), vault, command_surface.mcp_call_arguments(_command(command), 1, sent))
    assert _times_written(vault) == 1
    assert _states(vault) == [write_intake.APPLIED]


@pytest.mark.parametrize(("tool", "call"), [
    ("edit_note", {"action": "replace_section", "heading": "Where it applies", "new_text": f"\n{LINE}\n",
                   "why": "Add the noon check."}),
    ("add_observation", {"category": "fact", "text": LINE}),
], ids=["edit", "observation"])
def test_a_public_call_repeated_after_the_redeem_of_its_kept_row_finds_the_landed_save(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, tool: str, call: dict,
) -> None:
    """Defect: the redeem filed an edit under another spelling of its operation than the call carries, so the same
    call sent again ran again and wrote the edit twice."""
    _writer, holder = managers
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "session:meadow")
    mcp = _mcp(monkeypatch)
    with _Hold(holder, vault):
        ref = _mcp_call(mcp, tool, {**call, "note": PAGE})["error"]["kept"]["ref"]
    _redeem(vault, ref)
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "1")
    write_intake.start(vault)

    try:
        again = _mcp_call(mcp, tool, {**call, "note": PAGE})
    finally:
        write_intake.stop(vault)

    assert "error" not in again, again
    assert _times_written(vault) == 1


def test_a_call_that_came_before_the_redeem_ended_answers_busy(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the call looked for an earlier save, the redeem then ran whole, and the call saved once more."""
    ref = _refused(vault, managers[1])
    invoke = writer_lease.LeaseManager.invoke
    replies = []

    def after_a_redeem(self, *args, **kwargs):
        if not replies:
            replies.append(None)
            replies[0] = _Beside(lambda: _redeem(vault, ref)).end().reply
        return invoke(self, *args, **kwargs)

    monkeypatch.setattr(writer_lease.LeaseManager, "invoke", after_a_redeem)
    command, sent = SAVES["observation"]
    with pytest.raises(OpError) as busy:
        _send(_command(command), vault, sent)

    assert replies[0]["redeemed"]["state"] == write_intake.APPLIED
    assert (busy.value.code, busy.value.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert (_times_written(vault), _states(vault)) == (1, [write_intake.APPLIED])


@pytest.mark.parametrize("ended", [False, True], ids=["still-runs", "landed-already"])
def test_a_redeem_that_took_its_row_beside_the_same_call_sends_nothing(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, ended: bool,
) -> None:
    """Defect: a call that took its claim just after the redeem had read the claims ran beside it, and both wrote."""
    writer, holder = managers
    ref = _refused(vault, holder)
    writer._mutation_timeout_seconds = 20.0  # noqa: SLF001 - an ordinary wait for the vault
    name, sent = SAVES["observation"]
    command = _command(name)
    inside, go = threading.Event(), threading.Event()
    calls = []

    def leaf(*args, **kwargs):
        inside.set()
        assert ended or go.wait(_WAIT)
        return command.leaf(*args, **kwargs)

    resent = kept.resent

    def then_the_call_comes(*args, **kwargs):
        found = resent(*args, **kwargs)
        if not calls:
            with monkeypatch.context() as patch:
                if ended:  # the settlement would wait for this redeem's transaction
                    patch.setattr(kept, "settle_resend", lambda *_args, **_kwargs: None)
                calls.append(_Beside(lambda: _send(replace(command, leaf=leaf), vault, sent)))
                assert inside.wait(_WAIT)
                if ended:
                    calls[0].end()
        return found

    monkeypatch.setattr(kept, "resent", then_the_call_comes)
    try:
        threading.Timer(1.5, go.set).start()  # a redeem that waits for the vault ends too
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)
    finally:
        go.set()
        calls[0].end()

    assert calls[0].error is None
    assert (refused.value.code, refused.value.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert _redeem(vault, ref)["outcome"] == "already_applied"
    assert _times_written(vault) == 1


def test_another_call_beside_a_redeem_is_saved(vault: Path, managers, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the same call waits for the redeem."""
    writer, holder = managers
    ref = _refused(vault, holder)
    writer._mutation_timeout_seconds = 20.0  # noqa: SLF001
    merged_call = write_intake_redeem._merged_call  # noqa: SLF001
    name, sent = SAVES["observation"]
    other = []

    def beside(*args, **kwargs):
        other.append(_Beside(lambda: _send(_command(name), vault, {**sent, "content": "Another line."})).end())
        return merged_call(*args, **kwargs)

    monkeypatch.setattr(write_intake_redeem, "_merged_call", beside)
    assert _redeem(vault, ref)["redeemed"]["state"] == write_intake.APPLIED
    assert other[0].error is None
    assert _times_written(vault) == 1


# ---- the same call is sent while a sweep ends its dead attempt


@pytest.mark.parametrize("route", ["run", "receipt", "behind-the-queue"])
def test_a_retry_that_runs_out_of_wait_on_the_sweep_answers_busy_and_adds_no_row(
    vault: Path, monkeypatch: pytest.MonkeyPatch, route: str,
) -> None:
    """Defect: the retry got a receipt of its own for the save that the sweep was filing, so one save was listed
    twice."""
    sent = _remember_kwargs(vault, 71)
    _save_and_die(vault, "canonical_commit_started", sent, tool="remember")
    writer = writer_lease.get_manager()
    monkeypatch.setattr(writer.idempotency, "wait_seconds", 0.2)
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0" if route == "run" else "1")
    decide = write_intake_sweep._target_verdict  # noqa: SLF001
    retries = []

    def beside(*args, **kwargs):
        found = decide(*args, **kwargs)
        with monkeypatch.context() as patch:
            if route == "behind-the-queue":
                patch.setattr(write_intake.Admission, "_queue_waits", lambda _self: True)
            retries.append(_Beside(lambda: _send(
                _command("remember"), vault, {**sent, "idempotency_key": "the-save-that-died"}, scope=None)).end())
        return found

    monkeypatch.setattr(write_intake_sweep, "_target_verdict", beside)

    write_intake.start(vault)
    try:
        assert write_intake_sweep.sweep(vault, writer) == 1
    finally:
        write_intake.stop(vault)

    (retry,) = retries
    assert isinstance(retry.error, OpError), retry.reply
    assert (retry.error.code, retry.error.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert "kept" not in vars(retry.error)
    assert _states(vault) == [write_intake.FAILED]  # the sweep's own row, which keeps the input
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        ((arguments,),) = conn.execute("SELECT arguments FROM intake").fetchall()
    assert json.loads(arguments)
    assert _pages_titled(vault, "Queued save 71") == []
