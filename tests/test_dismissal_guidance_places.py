"""What a reply says about failed saves, at the text that the server sends: a recall beside them still answers.

The recall cases run through the server's own middleware, as a signed login's calls do, and with the shipped limit on
the read of earlier saves (OpenSpec settle-saves-in-the-sending-conversation, "Save notices give way to a recall's
answer").
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import sqlite3
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import test_recall_reply_fits as fits
import test_write_intake
from test_context_catalogue import _built, _page
from test_write_intake_notice import (
    _end_every_grace,
    _failed_in_the_replay,
    _keep_as,
    _login,
    _notice_for,
    _window_started,
    signed_logins,  # noqa: F401 - a fixture
)

from evermatter import (
    auth_sessions,
    cloud_cell,
    disk_report,
    lexstore,
    recall_fit,
    working_set,
    write_intake,
    write_intake_notice,
    write_intake_recall,
    write_intake_settle,
    writer_lease,
)
from evermatter import server as server_module
from evermatter import write_intake_kept as kept
from evermatter.governance import principal
from evermatter.governance.principal import local_owner_principal

drainer = test_write_intake.drainer
managers = test_write_intake.managers
GATHER = write_intake_settle.DISMISSAL_GATHER
PAST = write_intake_notice.PAST_IS_NOT_NEWS
LONG = "Kiln glaze notes with every cone, shelf and firing schedule of the north studio, batch {}"
REVIEW = "review.queued_write"
CLEAR = "tells how to clear a save"


@pytest.fixture(autouse=True)
def _shipped_read_limit(monkeypatch, _intake_bounds_off_the_runner_clock) -> None:
    monkeypatch.setattr(write_intake, "_UNSETTLED_READ_SECONDS", _intake_bounds_off_the_runner_clock["unsettled_read"])


@pytest.fixture
def server(vault: Path, monkeypatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_RELEVANCE_CHECK", "EVERMATTER_DISABLE_FILE_WATCHER"):
        monkeypatch.setenv(name, "1")
    return server_module.build_server(require_auth=False)


def _call(server, vault: Path, who, tool: str, **arguments: Any) -> dict[str, Any]:
    """The reply that the server sends `who`, read from its text."""
    async def active(_bound) -> bool:
        return True

    _notice_for(vault, who)  # the counts are read once, so the call under test waits for no first read
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(principal, "resolve_mcp_principal", lambda: who)
        patch.setattr(auth_sessions, "origin_session_active", active)
        sent = asyncio.run(server.call_tool(tool, arguments, run_middleware=True))
    return json.loads(sent.content[0].text)


def _recall(server, vault: Path, who, packet: dict[str, Any], **arguments: Any) -> dict[str, Any]:
    """The server's recall reply for a released `packet`, beside the saves of `who`."""
    # These tests are of a recall of the default size that its caller names; an unnamed one grows.
    arguments.setdefault("max_chars", working_set.LISTS_BUDGET_CHARS)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writer_lease, "invoke_command", lambda *args, **kwargs: write_intake.with_unsettled_writes(
            vault, copy.deepcopy(packet), recall=True))
        reply = _call(server, vault, who, "recall_context", **{"turn": fits.TURN} | arguments)
    assert recall_fit.text_chars(reply) <= arguments["max_chars"], _sizes(reply)
    _assert_saves_cut_out(reply)
    return reply


def _assert_saves_cut_out(reply: dict[str, Any]) -> None:
    """The shadow compares a summary without its words about saves, so each form of a reply lets go of exactly those."""
    bare = write_intake_recall.without_saves(reply, {})
    assert bare is not None and bare[0].endswith((fits.SUFFIX, "(Evermatter Cloud)")), reply["user_summary"]


def _sizes(reply: dict[str, Any]) -> dict[str, int]:
    return {key: len(json.dumps(value)) for key, value in reply.items()}


@pytest.fixture
def long_forms(monkeypatch: pytest.MonkeyPatch) -> None:
    """The longer forms of the notices, which a recall keeps while it is whole: these tests pin what they say
    and how they give way. A cut recall otherwise takes one sentence (`test_cut_recall_save_notices`)."""
    monkeypatch.setattr(write_intake_recall.RecallNotices, "takes_short", lambda _self: False)


def _leads(**changes: Any) -> dict[str, Any]:
    return fits._packet(  # noqa: SLF001
        **{"agenda": None, "turn_slice": None, "standing_rules": None, "records": None, "positions": None, **changes})


def _rows() -> dict[str, Any]:
    return fits._packet(  # noqa: SLF001
        agenda=None, turn_slice=None, standing_rules=None, positions=None, stance=None, task_context=None)


def _failed(vault: Path, who, title: str, seconds: float) -> str:
    """A titled save of `who` that its replay refused `seconds` ago."""
    row = _failed_in_the_replay(vault, who, {"title": title})
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET error_code = 'SCHEMA_ENUM', error = ? WHERE id = ?", (json.dumps({
            "code": "SCHEMA_ENUM", "message": "status: 'done' is not one of the declared values",
            "remediation": "Use a declared status."}), row))
        conn.execute("INSERT OR REPLACE INTO intake_titles (seq, title) SELECT seq, ? FROM intake WHERE id = ?", (title, row))
    _window_started(vault, write_intake.ref_for(row), seconds)
    return write_intake.ref_for(row)


def _old_failures(vault: Path, who, count: int, title: str = "Older notes {}") -> None:
    # A kept save that is dismissed again: the first save that the intake accepts sets up its counts.
    dropped = _keep_as(vault, who, "Dropped notes")
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("DELETE FROM intake WHERE id = ?", (dropped.rsplit("/", 1)[1],))
    for number in range(count):
        _failed(vault, who, title.format(number), write_intake_notice.naming_window_seconds() + 3600)


def _new_failures(vault: Path, who, count: int, title: str = LONG) -> None:
    for number in range(count):
        _failed(vault, who, title.format(number), 60)


def _roomy() -> tuple[dict[str, Any], dict[str, int]]:
    """A released packet and the size at which its reply is whole beside the whole save notices."""
    return fits._small(agenda=None, turn_slice=None), {"max_chars": 8000}  # noqa: SLF001


def _four_kept_beside_older_failures(vault: Path, who) -> None:
    """Four refused saves inside their naming window and three failures past it, all of `who`."""
    for number in range(4):
        _keep_as(vault, who, f"Kiln glaze notes, batch {number}")
    _end_every_grace(vault)
    _old_failures(vault, who, 3)


def _refreshed(vault: Path, holder, monkeypatch, *, failed: bool, matched: bool = True):
    """A login after a token refresh, with one receipt, applied or failed, under its earlier access identifier. Unless
    `matched`, the issuer cannot say whose identifier that was, so no login owns the receipt."""
    who = replace(_login("login-a"), issuer_family="mcp-oauth:fixture")
    earlier = replace(who, origin_session=_login("earlier-access").origin_session)
    monkeypatch.setattr(auth_sessions, "current_receipt_family",
                        lambda asked: "family-a" if asked.origin_session == who.origin_session else None)
    owner = (auth_sessions.OriginLogin.VALID, "family-a") if matched else (auth_sessions.OriginLogin.UNREADABLE, None)
    monkeypatch.setattr(auth_sessions, "legacy_receipt_family", lambda _who: owner)
    monkeypatch.setattr(write_intake, "_SCOPE_INDEX_RETRY_SECONDS", 0.2 if matched else 30)
    claim_head = write_intake._claim_head  # noqa: SLF001
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    with test_write_intake._Hold(holder, vault):  # noqa: SLF001
        test_write_intake._send(test_write_intake._command("remember"), vault,  # noqa: SLF001
                                test_write_intake._remember_kwargs(vault, 981), principal=earlier)  # noqa: SLF001
    head = claim_head(vault)
    if failed:
        write_intake._finish_failed(vault, head, "FIXTURE_REFUSAL", {"committed": False})  # noqa: SLF001
    else:
        write_intake._finish_applied(vault, head, {"committed": True})  # noqa: SLF001
    if not matched:
        return who
    deadline = time.monotonic() + 30
    while True:
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            if conn.execute("SELECT 1 FROM intake_legacy_aliases WHERE done = 1").fetchone():
                return who
        assert time.monotonic() < deadline, "the older access identifier was never matched to the login"
        time.sleep(0.1)


@pytest.mark.parametrize("failed", (False, True), ids=("applied", "failed"))
def test_old_kept_saves_beside_an_older_receipt_are_counted_and_not_named(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, failed: bool,  # noqa: F811
) -> None:
    """Defect: a login with any receipt from before a token refresh had no window, so each of its kept saves was named
    in full on every reply for days."""
    # The counts are what this checks. A slow machine that misses the shipped limit says "unknown", and that is right too.
    monkeypatch.setattr(write_intake, "_UNSETTLED_READ_SECONDS", 5.0)
    who = _refreshed(vault, managers[1], monkeypatch, failed=failed)
    refs = [_keep_as(vault, who, LONG.format(number)) for number in range(4)]
    _end_every_grace(vault)
    for ref in refs[:3]:
        _window_started(vault, ref, write_intake_notice.naming_window_seconds() + 3600)
    _window_started(vault, refs[3], 9 * 86400)

    cut = _recall(server, vault, who, fits._packet())  # noqa: SLF001
    packet, size = _roomy()
    whole = _recall(server, vault, who, packet, **size)
    saved = _saved(server, vault, who, monkeypatch)

    assert cut["task_context"]["candidates"] and "omitted" in cut and "omitted" not in whole
    for reply in (cut, whole, saved):
        block = reply["unsettled_writes"]
        assert block.get("state") != "unknown", block
        assert (block["kept"], block.get("failed", 0), block["coverage"]) == (4, int(failed), "partial")
        assert "batch" not in str(reply) and "earlier" not in reply["user_summary"]
        if reply is not cut:
            assert block["saves"] == [] and PAST in block["summary"]
            assert f"{4 + failed} earlier saves failed; " in block["summary"]
    if failed:
        # The older receipt failed a moment ago, inside its window, so the cut reply's sentence counts it with the rest.
        assert cut["save_notice"].startswith("4 saves failed in 7 days. Tell only if this chat sent it, or if asked: ")
        assert not {"state", "saves", "summary"} & set(cut["unsettled_writes"])
    else:
        # One sentence stands for the words of both. The save over seven days old is in the block's number only.
        assert cut["save_notice"].startswith("3 saves failed in 7 days, ")
        assert not {"state", "saves", "summary"} & set(cut["unsettled_writes"])
    # The block counts a save over seven days old where its login has no retirement, and offers to dismiss it.
    assert GATHER in saved["unsettled_writes"]["summary"]


@pytest.mark.usefixtures("long_forms")
def test_an_older_receipt_that_is_the_only_failure_counts_as_old(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """Defect: a failure whose age no reply reads was told as news in every conversation."""
    who = _refreshed(vault, managers[1], monkeypatch, failed=True)

    reply = _recall(server, vault, who, fits._small())  # noqa: SLF001
    _new_failures(vault, who, 1, "Fresh notes")
    beside_new = _recall(server, vault, who, fits._small())  # noqa: SLF001

    summary = reply["unsettled_writes"]["summary"]
    assert "1 earlier save failed; " in summary and REVIEW in summary and PAST in summary
    assert "earlier" not in reply["user_summary"]
    assert "Fresh notes" in beside_new["user_summary"] and "Fresh notes" in beside_new["save_notice"]


def _saved(server, vault: Path, who, monkeypatch) -> dict[str, Any]:
    """The server's reply to a save of `who`."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writer_lease, "invoke_command", lambda *args, **kwargs: write_intake.with_unsettled_writes(
            vault, {"success": True, "user_summary": "Saved the note."}))
        return _call(server, vault, who, "create_note", title="Studio log", content="# Studio log")


@pytest.mark.usefixtures("long_forms")
@pytest.mark.parametrize("signed", (True, False), ids=("signed", "unsigned"))
def test_more_new_saves_than_fit_leave_the_answer_its_room(
    server, vault: Path, managers, drainer, signed_logins, signed: bool,  # noqa: F811
) -> None:
    """Defect: the notices about failed saves took so much of the default size that the reply was the refusal
    `RECALL_NEEDS_ROOM`, so a person with failed saves got no memory at all."""
    who = _login("login-a") if signed else local_owner_principal(surface="mcp")
    alone = _recall(server, vault, who, fits._packet())  # noqa: SLF001
    for number in range(5):
        _keep_as(vault, who, LONG.format(f"kept {number}"))
        _keep_as(vault, who, LONG.format(f"lost {number}"), unknown=True)
    _end_every_grace(vault)
    _new_failures(vault, who, 5)

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert "error" not in reply, reply["error"]
    assert reply["task_context"]["candidates"] and reply["standing_rules"]["items"] == alone["standing_rules"]["items"]
    first, check = reply["save_notice"].splitlines()[:2]
    assert first.startswith("10 saves failed, 5 saves not confirmed; ") and REVIEW in first and CLEAR in first
    assert check == "Check a save that is not confirmed in that review before you call it saved."
    named = {line.rsplit("(", 1)[1].rstrip(")") for line in reply["save_notice"].splitlines()
             if line.startswith(("Earlier, ", "Not confirmed: "))}
    titled = {save["ref"] for save in reply["unsettled_writes"]["saves"] if "title" in save}
    assert f"This reply does not name {15 - len(named | titled)} of them." in reply["save_notice"]
    assert not named & titled
    assert (reply["unsettled_writes"]["failed"], reply["unsettled_writes"]["kept"]) == (10, 5)
    assert GATHER not in str(reply) and write_intake_settle.DISMISSAL_OFFER not in str(reply)


@pytest.mark.usefixtures("long_forms")
def test_five_unconfirmed_saves_with_long_titles_leave_the_answer_its_room(
    server, vault: Path, managers, drainer, signed_logins,  # noqa: F811
) -> None:
    """The settle step stands once for each save and those saves have no window, so the steps yield too."""
    who = _login("login-a")
    for number in range(5):
        _keep_as(vault, who, LONG.format(number), unknown=True)
    _end_every_grace(vault)

    reply = _recall(server, vault, who, _leads())

    assert reply["task_context"]["candidates"]
    first, check = reply["save_notice"].splitlines()[:2]
    # None of them can be dismissed with others, so neither the offer nor the sentence in its place is there.
    assert first.startswith("5 saves not confirmed; ") and CLEAR not in str(reply)
    assert check == "Check a save that is not confirmed in that review before you call it saved."
    assert write_intake_settle.SETTLE_CALL not in str(reply)


def _matched(reply: dict[str, Any], title: str) -> set[str]:
    """The references that stand beside `title`, in its line of the notice or in its entry of the block."""
    entries = {save["ref"] for save in reply["unsettled_writes"]["saves"] if save.get("title") == title}
    return entries | {ref for line in reply["save_notice"].splitlines() if title in line
                      for ref in re.findall(r"evermatter://queued-write/[0-9a-f]+", line)}


@pytest.mark.usefixtures("long_forms")
def test_kept_saves_whose_refusals_yielded_keep_each_title_beside_the_reference_of_its_redeem_call(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """A title apart from its reference lets an agent correct one save with another's text."""
    monkeypatch.setattr(write_intake, "_UNSETTLED_READ_SECONDS", 5.0)  # many recalls: no read here is left to the clock
    who = _login("login-a")
    refs = {title: _keep_as(vault, who, title) for title in ("Cone notes", "Shelf notes", "Glaze notes")}
    _end_every_grace(vault)

    seen = set()
    for size in range(working_set.LISTS_BUDGET_CHARS + 2000, 2400, -100):
        reply = _recall(server, vault, who, _leads(), max_chars=size)
        if "error" in reply or "Cone notes" not in str(reply):
            break
        assert {title: _matched(reply, title) for title in refs} == {title: {ref} for title, ref in refs.items()}
        for title, ref in refs.items():
            line = next(line for line in reply["save_notice"].splitlines() if f'"{title}"' in line)
            assert f"Diagnostics: {ref} SCHEMA_ENUM" in line or line.endswith(f"({ref})")
        if "redeem_call" in reply["unsettled_writes"]:
            assert {save["ref"] for save in reply["unsettled_writes"]["saves"]} == set(refs.values())
            seen.add("not one of the declared values" in reply["save_notice"])

    assert seen == {True, False}


@pytest.mark.usefixtures("long_forms")
def test_the_block_titles_each_save_that_the_notice_does_not_name(
    server, vault: Path, managers, drainer, signed_logins,  # noqa: F811
) -> None:
    """The notice names five saves and no queued one, so the block has the title of the others."""
    who = _login("login-a")
    lost = _keep_as(vault, who, "Maybe lost notes", unknown=True)
    _end_every_grace(vault)
    queued = _failed(vault, who, "Queued notes", 60)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET state = 'queued', error = NULL, error_code = NULL, finished_at = NULL, "
                     "next_attempt_at = ? WHERE id = ?", (time.time() + 9999, queued.rsplit("/", 1)[1]))

    reply = _recall(server, vault, who, fits._small(), max_chars=8000)  # noqa: SLF001
    saves = {save["ref"]: save for save in reply["unsettled_writes"]["saves"]}
    assert saves[queued]["title"] == "Queued notes" and "Queued notes" not in reply["save_notice"]
    assert "title" not in saves[lost] and _matched(reply, "Maybe lost notes") == {lost}
    # The settle step stands once, with the title.
    assert str(reply).count("settle it as landed") == 1 and "next_step" not in saves[lost]

    _new_failures(vault, who, 5, "Fresh notes {}")
    reply = _recall(server, vault, who, fits._small(), max_chars=12000)  # noqa: SLF001
    titles = [f"Fresh notes {number}" for number in range(5)] + ["Maybe lost notes"]
    assert sum(len(_matched(reply, title)) for title in titles) == 6 - reply["save_notice"].count("does not name 1 of")


@pytest.mark.usefixtures("long_forms")
def test_the_notices_yield_step_by_step_and_never_their_status(
    server, vault: Path, managers, drainer, signed_logins,  # noqa: F811
) -> None:
    """Refusals go first, then redeem calls and settle steps, then names; the smaller the reply, the less it says."""
    who = _login("login-a")
    for number in range(2):
        _keep_as(vault, who, f"Kiln notes {number}")
    _keep_as(vault, who, "Maybe lost notes", unknown=True)
    _end_every_grace(vault)

    seen = []
    for size in range(working_set.LISTS_BUDGET_CHARS + 2000, 2400, -100):
        reply = _recall(server, vault, who, _leads(), max_chars=size)
        if "error" in reply:
            break
        text = str(reply)
        has = ("not one of the declared values" in text, kept.REDEEM_OPERATION in text
               or write_intake_settle.SETTLE_CALL in text, "Kiln notes 0" in text)
        assert has in ((True,) * 3, (False, True, True), (False, False, True), (False,) * 3), has
        seen.append(has)
        assert reply["save_notice"].startswith("2 saves failed, 1 save not confirmed; ")
        assert "Check a save that is not confirmed in that review before you call it saved." in reply["save_notice"]
        assert reply["unsettled_writes"]["kept"] == 2

    assert seen[0] == (True,) * 3 and seen[-1] == (False,) * 3
    assert {(False, True, True), (False, False, True)} <= set(seen), sorted(set(seen))


@pytest.mark.parametrize("signed", (True, False), ids=("signed", "unsigned"))
def test_old_failures_alone_are_a_count_beside_the_answer(
    server, vault: Path, managers, drainer, signed_logins, signed: bool,  # noqa: F811
) -> None:
    who = _login("login-a") if signed else local_owner_principal(surface="mcp")
    calls = (_roomy(), (_leads(), {}))
    before = [_recall(server, vault, who, packet, **size) for packet, size in calls]
    _old_failures(vault, who, 3)

    whole, cut = replies = [_recall(server, vault, who, packet, **size) for packet, size in calls]

    assert "omitted" not in whole
    assert whole["save_notice"].startswith("3 saves failed; ") and whole["save_notice"].endswith(PAST)
    assert REVIEW in whole["save_notice"] and CLEAR in whole["save_notice"]
    assert "3 earlier saves failed; " in whole["unsettled_writes"]["summary"]
    # A cut reply says the same once.
    assert "omitted" in cut and cut["save_notice"].startswith("3 saves failed in 7 days, ") and REVIEW in cut["save_notice"]
    for reply, alone in zip(replies, before, strict=True):
        assert reply["user_summary"] == alone["user_summary"]
        assert GATHER not in str(reply) and "Older notes" not in str(reply)
        assert len(reply["task_context"]["candidates"]) == len(alone["task_context"]["candidates"])


@pytest.mark.usefixtures("long_forms")
def test_one_new_failure_with_room_is_named_with_its_refusal_and_its_redeem_call(
    server, vault: Path, managers, drainer, signed_logins,  # noqa: F811
) -> None:
    who = _login("login-a")
    ref = _keep_as(vault, who, "Fresh notes")
    _end_every_grace(vault)

    reply = _recall(server, vault, who, fits._small())  # noqa: SLF001

    assert "Fresh notes" not in reply["user_summary"], "any conversation recalls, and an agent repeats that field"
    notice = reply["save_notice"]
    assert 'Earlier, "Fresh notes" was not saved. Use a declared status.' in notice
    assert "'done' is not one of the declared values" in notice
    block = reply["unsettled_writes"]
    assert block["saves"] == [{"ref": ref, "state": kept.KEPT, "redeem": kept.redeem_call(ref)}]
    assert "Fresh notes" not in str(block)


@pytest.mark.parametrize("size", ({}, {"max_chars": 8000}), ids=("default", "8000"))
def test_the_rows_that_the_turn_reached_stay_beside_the_notices(
    server, vault: Path, managers, drainer, signed_logins, size: dict[str, int],  # noqa: F811
) -> None:
    """Defect: the notices took the room of the rows that the turn reached."""
    who = _login("login-a")
    packet = _rows()
    rows = packet["records"]["entries"][0]["rows"]
    alone = _recall(server, vault, who, packet, **size)
    _four_kept_beside_older_failures(vault, who)

    beside = _recall(server, vault, who, packet, **size)

    assert "save_notice" not in alone and beside["save_notice"]
    for reply in (alone, beside):
        assert reply["records"]["entries"][0]["rows"] == rows


@pytest.mark.usefixtures("long_forms")
@pytest.mark.parametrize("titles", ("Kiln notes {}", LONG), ids=("short", "long"))
def test_a_login_check_that_cannot_finish_withholds_the_names_within_the_size(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, titles: str,  # noqa: F811
) -> None:
    who = _login("login-a")
    for number in range(4):
        _keep_as(vault, who, titles.format(number))
    _keep_as(vault, who, "Maybe lost notes", unknown=True)
    _end_every_grace(vault)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.UNREADABLE)

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert reply["task_context"]["candidates"] and reply["unsettled_writes"]["state"] == "unknown"
    assert "Kiln" not in reply["save_notice"] + reply["user_summary"] and "Maybe lost" not in str(reply)
    assert reply["save_notice"].startswith("4 saves failed, 1 save not confirmed; ")
    assert "Check a save that is not confirmed" in reply["save_notice"]


@pytest.mark.usefixtures("long_forms")
@pytest.mark.parametrize("signed", (True, False), ids=("signed", "unsigned"))
def test_a_block_that_cannot_be_read_leaves_a_new_failure_named(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, signed: bool,  # noqa: F811
) -> None:
    who = _login("login-a") if signed else local_owner_principal(surface="mcp")
    _keep_as(vault, who, "Fresh notes")
    _end_every_grace(vault)
    monkeypatch.setattr(write_intake, "_pending_unsettled",
                        lambda *_args: dict(write_intake._UNKNOWN_UNSETTLED))  # noqa: SLF001

    reply = _recall(server, vault, who, fits._small())  # noqa: SLF001

    assert reply["unsettled_writes"]["state"] == "unknown"
    assert "could not check your earlier saves" in reply["unsettled_writes"]["summary"]
    assert 'Earlier, "Fresh notes" was not saved.' in reply["save_notice"]


def test_an_unreadable_intake_shows_as_unknown_in_both_fields(
    server, vault: Path, managers, drainer, signed_logins,  # noqa: F811
) -> None:
    who = _login("login-a")
    path = write_intake.store_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not an intake store")

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert reply["task_context"]["candidates"]
    assert reply["save_notice"] == write_intake_notice.UNKNOWN_LINE
    assert reply["unsettled_writes"]["state"] == "unknown"


@pytest.mark.usefixtures("long_forms")
def test_a_cloud_recall_without_a_notice_names_its_saves_in_the_block(
    server, vault: Path, managers, drainer, monkeypatch,
) -> None:
    """A Cloud reply has no `save_notice`, so there only the block can say which save was refused, and why."""
    who = local_owner_principal(surface="mcp")
    _keep_as(vault, who, "Fresh notes")
    _keep_as(vault, who, "Maybe lost notes", unknown=True)
    _end_every_grace(vault)
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda *_args: True)
    monkeypatch.setattr(write_intake_notice, "caller_counts", lambda *_args: None)

    room = working_set.LISTS_BUDGET_CHARS + 500  # a full budget leaves the refusals out first
    roomy = _recall(server, vault, who, fits._small(), max_chars=room)  # noqa: SLF001
    for number in range(5):
        _keep_as(vault, who, LONG.format(number), unknown=True)
    _end_every_grace(vault)
    tight = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert "save_notice" not in roomy and "save_notice" not in tight
    saves = {save["title"]: save for save in roomy["unsettled_writes"]["saves"]}
    assert "'done' is not one of the declared values" in saves["Fresh notes"]["refusal"]
    assert saves["Maybe lost notes"]["committed"] is None and saves["Maybe lost notes"]["next_step"]
    assert tight["task_context"]["candidates"]
    for reply in (roomy, tight):
        summary = reply["unsettled_writes"]["summary"]
        assert "Check a save that is not confirmed with " in summary and REVIEW in summary
        # A Cloud caller cannot dismiss a save, so neither the offer nor the sentence in its place is there.
        assert GATHER not in summary and CLEAR not in summary


def test_a_save_reply_and_a_recall_in_full_detail_keep_the_whole_notices(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    who = _login("login-a")
    _four_kept_beside_older_failures(vault, who)
    whole = _notice_for(vault, who).replace("review_memory(mode='queued-write')", f"inspect_memory(operation='{REVIEW}')")
    whole = whole.replace("SCHEMA_ENUM remember ", "SCHEMA_ENUM create_note ")

    saved = _saved(server, vault, who, monkeypatch)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writer_lease, "invoke_command", lambda *args, **kwargs: write_intake.with_unsettled_writes(
            vault, fits._packet(), recall=True))  # noqa: SLF001
        full = _call(server, vault, who, "recall_context", turn=fits.TURN, response_detail="full")

    _assert_saves_cut_out(full)
    for reply in (saved, full):
        assert reply["save_notice"] == whole and GATHER in whole and "Diagnostics: " in whole
        entries = reply["save_notice"].split("Diagnostics: ")[1].split("; evermatter://")
        assert len(entries) == 4
        for save in reply["unsettled_writes"]["saves"]:
            # A title and its reference stand in one entry, so they do not match by order alone.
            assert [f'"{save["title"]}"' in entry for entry in entries if save["ref"].split("//")[1] in entry] == [True]
        block = reply["unsettled_writes"]
        assert [save["redeem"] for save in block["saves"]] == [kept.redeem_call(save["ref"]) for save in block["saves"]]
        assert all(save["title"].startswith("Kiln glaze notes") for save in block["saves"])
        assert block["summary"].count(GATHER) == 1 and "facts" not in block


@pytest.mark.usefixtures("long_forms")
def test_a_recall_states_the_redeem_call_once_for_several_kept_saves(
    server, vault: Path, managers, drainer, signed_logins,  # noqa: F811
) -> None:
    """Defect: the same redeem call stood in every listed save, which took the room of what the turn reached."""
    who = _login("login-a")
    refs = [_keep_as(vault, who, f"Kiln notes {number}") for number in range(2)]
    _end_every_grace(vault)

    block = _recall(server, vault, who, _rows(), max_chars=8000)["unsettled_writes"]

    assert block["redeem_call"] == kept.redeem_call("<ref>")
    assert block["saves"] == [
        {"ref": ref, "state": kept.KEPT, "redeem": kept.REDEEM_OPERATION} for ref in reversed(refs)]
    assert "Compare the two before you send" in block["summary"] and "redeem" not in block["summary"]


@pytest.mark.usefixtures("long_forms")
def test_a_compiled_recall_beside_kept_and_older_failed_saves_returns_what_the_turn_reached(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    for n in range(12):
        _page(vault, f"kiln-note-{n}", body=f"The kiln glaze log {n}: fired at cone 6. " * 6 + "\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    who = _login("login-a")
    _four_kept_beside_older_failures(vault, who)

    reply = _call(server, vault, who, "recall_context", turn="when was the kiln glaze fired")

    assert "error" not in reply, reply["error"]
    assert reply["task_context"]["candidates"]
    assert recall_fit.text_chars(reply) <= working_set.LISTS_BUDGET_CHARS
    assert reply["unsettled_writes"]["kept"] == 4 and reply["save_notice"].startswith("7 saves failed; ")


@pytest.mark.parametrize("signed", (True, False), ids=("signed", "unsigned"))
def test_the_summary_for_the_person_names_the_unsaved_and_leaves_the_guidance_to_the_block(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, signed: bool,  # noqa: F811
) -> None:
    """Defect: `user_summary`, which an agent repeats to the person, told the person how the agent prepares a
    dismissal, in the same words that the block beside it already held."""
    who = _login("login-a") if signed else local_owner_principal(surface="mcp")
    _four_kept_beside_older_failures(vault, who)

    reply = _saved(server, vault, who, monkeypatch)

    assert reply["unsettled_writes"]["summary"].count(GATHER) == 1
    said = reply["user_summary"]
    assert said.startswith("Saved the note.") and "Not saved earlier: Kiln glaze notes, batch 3" in said
    assert "The input is kept" in said
    assert write_intake_settle.SETTLE_CALL not in said and "dismiss" not in said and "redeem" not in said


def test_a_save_reply_whose_names_are_withheld_keeps_the_guidance_in_its_notice(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """The last login check withholds the block and the names; the notice still says once how the agent prepares a
    dismissal."""
    who = _login("login-a")
    _four_kept_beside_older_failures(vault, who)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.UNREADABLE)

    withheld = _saved(server, vault, who, monkeypatch)

    assert withheld["unsettled_writes"]["state"] == "unknown" and "batch 3" not in str(withheld)
    assert withheld["save_notice"].count(GATHER) == 1 and str(withheld).count(write_intake_settle.SETTLE_CALL) == 1
