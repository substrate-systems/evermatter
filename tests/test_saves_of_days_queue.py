"""Which group of failed saves an intake record belongs to when the owner asks what was kept on a day.

Decision 3 of OpenSpec show-what-was-kept holds the table. The marks are the intake's own: where a real save makes
them here in one step, a real save does.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import pytest
from test_write_intake import (
    _REMARK,
    _hold_and_queue,
    _remember_kwargs,
    _send,
    _wait_for_drainer_recount,
    _wait_for_state,
)
from test_write_intake import _short_intake_wait as _short_intake_wait  # noqa: F401 - the autouse fixture
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_notice import _keep_as, _login, _wait_for_recorded_call
from test_write_intake_notice import signed_logins as signed_logins  # noqa: F401 - the fixture, by name
from test_write_intake_settle import _queued_unknown_edit
from test_write_intake_supersede import _corrected, _queued_remember_that_failed, _refused_at_replay
from test_write_no_loss import _command

from evermatter import saves_of_days_reply, write_intake, write_intake_access, write_intake_settle
from evermatter.governance.principal import local_owner_principal, request_scope

NONE = {"failed": 0, "passed_over": 0, "waiting": 0, "unconfirmed": 0}


def _counts(vault: Path, who=None) -> dict[str, int]:
    who = who or local_owner_principal(surface="mcp")
    said = write_intake.accepted_saves(vault, who, 0, time.time() + 60)
    assert said.pop("state") == "ready"
    return said


def _mark(vault: Path, ref: str, **values) -> None:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        changed = conn.execute(
            f"UPDATE intake SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?",
            (*values.values(), ref.removeprefix(write_intake.REF_PREFIX)))
    assert changed.rowcount == 1


@pytest.fixture
def owner():
    return local_owner_principal(surface="mcp")


def test_a_failed_queued_note_followed_by_its_own_call_or_by_a_corrected_note(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    _writer, holder = managers
    named = write_intake.command_named
    sent, _ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay)
    assert _counts(vault) == {**NONE, "failed": 1}
    _wait_for_recorded_call(vault)
    monkeypatch.setattr(write_intake, "command_named", named)
    _send(_command("remember"), vault, sent, scope="principal:session-b")
    assert _counts(vault) == NONE

    other, _ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay, number=92)
    monkeypatch.setattr(write_intake, "command_named", named)
    _send(_command("remember"), vault, _corrected(
        vault, other, content=other["content"].replace("must not lose", "must never lose")))
    assert _counts(vault) == {**NONE, "passed_over": 1}


def test_a_failed_queued_fact_followed_by_a_different_one_is_still_failed(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """A fact's target names its page alone, so the intake leaves no mark, and no reply may claim that the fact landed."""
    _writer, holder = managers
    observe, named = _command("observe_memory"), write_intake.command_named
    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(observe, vault, _REMARK), monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(
            write_intake, "command_named", lambda _name: replace(observe, leaf=_refused_at_replay)))
    _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")
    _wait_for_drainer_recount(vault)
    monkeypatch.setattr(write_intake, "command_named", named)
    _send(observe, vault, {**_REMARK, "content": "Another fact for the same page"})

    assert _counts(vault) == {**NONE, "failed": 1}


def test_a_refused_fact_followed_by_its_own_call_and_by_another_change_on_its_page(vault: Path, owner) -> None:
    """The marks are set here, because which later save closes a refusal is the intake's rule and may change."""
    own, other, _still_open = (
        _keep_as(vault, owner, title, command="observe_memory") for title in ("One", "Two", "Three"))
    assert _counts(vault) == {**NONE, "failed": 3}

    _mark(vault, own, superseded_at=time.time(), outcome=json.dumps({"settled_by_resend": True}))
    _mark(vault, other, superseded_at=time.time())

    assert _counts(vault) == {**NONE, "failed": 1, "passed_over": 1}
    _mark(vault, own, state="applied", superseded_at=None, outcome=None)
    assert _counts(vault) == {**NONE, "failed": 1, "passed_over": 1}


def test_a_save_with_an_unknown_outcome_is_not_confirmed_until_an_agent_settles_it(
    vault: Path, managers, drainer, signed_logins, monkeypatch,
) -> None:
    """Such a save has the state `failed` as well, and `superseded_at` once it is settled by hand."""
    who = _login("login-a")
    ref = _queued_unknown_edit(vault, managers[1], monkeypatch, who)
    assert _counts(vault, who) == {**NONE, "unconfirmed": 1}

    with request_scope(who):
        settled = write_intake_settle.prepare(vault, ref, "settle", "superseded", "the person changed it since")

    assert settled["settled"]["outcome"] == "superseded"
    assert _counts(vault, who) == {**NONE, "passed_over": 1}


def test_a_landed_save_whose_follow_up_failed_is_no_failed_one(vault: Path, owner) -> None:
    ref = _keep_as(vault, owner, "Glaze", unknown=True)
    assert _counts(vault) == {**NONE, "unconfirmed": 1}
    _mark(vault, ref, error_code=write_intake_access.CONFIRMED_CLEANUP)
    assert _counts(vault) == NONE


def test_waiting_saves_and_only_those_of_the_days_and_of_this_app_count(vault: Path, managers, signed_logins) -> None:
    mine, other = _login("login-a"), _login("login-b", client="client-two")
    _keep_as(vault, other, "Of another app")
    old = _keep_as(vault, mine, "Of an earlier day")
    _mark(vault, old, accepted_at=1000.0)
    waiting = _keep_as(vault, mine, "Waiting")
    _mark(vault, waiting, state="queued")

    since = write_intake.accepted_saves(vault, mine, 2000.0, time.time() + 60)

    assert since == {"state": "ready", **NONE, "waiting": 1}
    assert _counts(vault, mine) == {**NONE, "waiting": 1, "failed": 1}


@pytest.mark.parametrize(("counts", "said"), [
    ({}, []),
    ({"failed": 1}, ["1 save of this app failed."]),
    ({"failed": 2, "waiting": 1, "unconfirmed": 1}, ["2 saves of this app failed, 1 waits and 1 is not confirmed."]),
    ({"waiting": 3}, ["3 saves of this app wait."]),
    ({"failed": 1, "passed_over": 2}, [
        "1 save of this app failed.",
        "2 more were refused, and later saves changed the same places. The review shows whether they still matter."]),
    ({"passed_over": 1}, [
        "1 save of this app was refused, and a later save changed the same place. The review shows whether it still "
        "matters."]),
])
def test_what_the_reply_says_of_each_group(counts: dict, said: list[str]) -> None:
    assert list(saves_of_days_reply._queue_sentences({"state": "ready", **NONE, **counts})) == said


def test_counts_that_cannot_be_read_are_unknown_and_never_zero() -> None:
    assert list(saves_of_days_reply._queue_sentences({"state": "unknown"})) == [
        "How many saves of this app failed is not known."]


def test_an_older_store_without_the_marks_still_counts_its_failures(vault: Path, managers, drainer, monkeypatch) -> None:
    """A store that no save of this release has opened yet lacks the columns that hold the marks."""
    from test_write_intake_supersede import _as_previous_release

    _queued_remember_that_failed(vault, managers[1], monkeypatch, _refused_at_replay)
    _as_previous_release(vault)
    assert _counts(vault) == {**NONE, "failed": 1}


def test_a_failed_note_shows_neither_its_title_nor_its_reason(vault: Path, owner) -> None:
    _keep_as(vault, owner, _remember_kwargs(vault, 93)["title"])
    with request_scope(owner):
        said = json.dumps(saves_of_days_reply.reply(vault))
    assert "Queued save 93" not in said and "declared values" not in said


def test_a_log_that_is_no_text_gives_no_number(vault: Path, owner) -> None:
    (vault / "Knowledge Base" / "log.md").write_bytes(b"\xff\xfe## [2026-12-24] note | Notes/Insights/Clay\n")
    with request_scope(owner):
        said = saves_of_days_reply.reply(vault, "2026-12-24")["outcome"]
    assert said.endswith("the number of saves is not known, because a file of the log of saves could not be read.")
