"""What a cut recall says of saves that failed days ago, at the text that the server sends.

One short sentence stands for both save notices there, and a full cap adds its own line (OpenSpec
make-room-in-cut-recalls, "A cut recall tells of saves in one sentence"). The rig is that of
`test_dismissal_guidance_places`: the server's own middleware, with released packets of invented content.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
import test_dismissal_guidance_places as places
import test_recall_reply_fits as fits
from test_dismissal_guidance_places import (  # noqa: F401 - fixtures among them
    _call,
    _failed,
    _new_failures,
    _old_failures,
    _recall,
    _refreshed,
    _roomy,
    _saved,
    drainer,
    long_forms,
    managers,
    server,
)
from test_write_intake_notice import (  # noqa: F401
    _end_every_grace,
    _keep_as,
    _login,
    _window_started,
    signed_logins,
)

from evermatter import (
    auth_sessions,
    cloud_cell,
    save_findings,
    write_intake,
    write_intake_access,
    write_intake_notice,
    write_intake_recall,
    write_intake_settle,
    writer_lease,
)
from evermatter.governance.principal import local_owner_principal

ROUTE = "inspect_memory(operation='review.queued_write')"
DAYS = 86400


#: A message that reaches nothing in the packets, so it may ask about the saves. Beside an answer, failures that are
#: past their window are not told (`test_recall_choice`).
ASKS = "Mida mul teha on?"


def _sentence(count: int) -> str:
    return (f"{count} {'save' if count == 1 else 'saves'} failed in 7 days, maybe in another chat. "
            f"Tell only beside a save or if asked: {ROUTE}")


def _tells_the_person_nothing(reply: dict[str, Any]) -> None:
    """What a reply says of saves follows the memory that it names in brackets, at the end of the summary."""
    assert reply["user_summary"].endswith((fits.SUFFIX, "(Evermatter Cloud)")), reply["user_summary"]


def _on_cloud(monkeypatch) -> None:
    """A caller whose reply has no `save_notice`."""
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda *_args: True)
    monkeypatch.setattr(write_intake_notice, "caller_counts", lambda *_args: None)


def _set(vault: Path, ref: str, columns: str, *values: Any) -> None:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute(f"UPDATE intake SET {columns} WHERE id = ?", (*values, ref.rsplit("/", 1)[1]))


def _queued(vault: Path, who, title: str) -> str:
    """A save of `who` that waits in the queue for longer than it should."""
    ref = _failed(vault, who, title, 60)
    _set(vault, ref, "state = 'queued', error = NULL, error_code = NULL, finished_at = NULL, next_attempt_at = ?",
         time.time() + 9999)
    return ref


@pytest.mark.parametrize("count", (1, 3))
@pytest.mark.parametrize("signed", (True, False), ids=("signed", "unsigned"))
def test_old_failures_alone_take_one_sentence_in_a_cut_recall(
    server, vault: Path, managers, drainer, signed_logins, signed: bool, count: int,  # noqa: F811
) -> None:
    """Defect: old failures, which are no news, took a sixth of a full reply, and a wish that the person saved for every
    chat gave way to them."""
    who = _login("login-a") if signed else local_owner_principal(surface="mcp")
    _old_failures(vault, who, count)

    reply = _recall(server, vault, who, fits._packet(), turn=ASKS)  # noqa: SLF001

    assert "omitted" in reply
    assert reply["save_notice"] == _sentence(count)
    assert reply["unsettled_writes"] == {"failed": count}
    _tells_the_person_nothing(reply)


@pytest.mark.parametrize("own", (0, 1))
def test_the_sentence_counts_the_failures_of_an_earlier_sign_in_and_the_block_its_own(
    server, vault: Path, managers, drainer, signed_logins, own: int,  # noqa: F811
) -> None:
    who = _login("login-b")
    _old_failures(vault, _login("login-a"), 3)
    if own:
        _old_failures(vault, who, own)

    reply = _recall(server, vault, who, fits._packet(), turn=ASKS)  # noqa: SLF001

    assert reply["save_notice"] == _sentence(3 + own)
    assert reply["unsettled_writes"] == {**({"failed": own} if own else {}), "diagnostics": {"other_logins_failed": 3}}
    _tells_the_person_nothing(reply)


def test_a_save_older_than_seven_days_stays_out_of_the_sentence_under_partial_coverage(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """The notice leaves out what is older than seven days, and the block of this login cannot."""
    who = _refreshed(vault, managers[1], monkeypatch, failed=False)
    _old_failures(vault, who, 2)
    for number in range(3):
        _failed(vault, who, f"Ancient notes {number}", 9 * DAYS)

    reply = _recall(server, vault, who, fits._packet(), turn=ASKS)  # noqa: SLF001

    assert reply["save_notice"] == _sentence(2)
    assert reply["unsettled_writes"] == {"failed": 5, "coverage": "partial", "older_saves": write_intake.OLDER_SAVES}
    _tells_the_person_nothing(reply)


@pytest.mark.parametrize("recent", (2, 0), ids=("some within seven days", "all older"))
def test_partial_coverage_without_a_notice_keeps_the_whole_block(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, recent: int,  # noqa: F811
) -> None:
    """The block's number holds saves whose age was not read, so no sentence may say that they failed in seven days."""
    who = _refreshed(vault, managers[1], monkeypatch, failed=False)
    _old_failures(vault, who, recent)
    for number in range(3):
        _failed(vault, who, f"Ancient notes {number}", 9 * DAYS)
    _on_cloud(monkeypatch)

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert "omitted" in reply and "save_notice" not in reply and "in 7 days" not in str(reply)
    block = reply["unsettled_writes"]
    assert (block["state"], block["failed"], block["coverage"]) == ("ready", 3 + recent, "partial")
    assert block["summary"] == (f"{3 + recent} earlier saves failed; {ROUTE} lists them. "
                                f"{write_intake_notice.PAST_IS_NOT_NEWS}")
    assert "earlier" not in reply["user_summary"]


def test_a_cut_recall_without_a_notice_has_the_sentence_in_its_block(
    server, vault: Path, managers, drainer, monkeypatch,  # noqa: F811
) -> None:
    who = local_owner_principal(surface="mcp")
    _on_cloud(monkeypatch)
    _old_failures(vault, who, 2)
    old = _keep_as(vault, who, "Older kept notes")
    _end_every_grace(vault)
    _window_started(vault, old, write_intake_notice.naming_window_seconds() + 3600)

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert "omitted" in reply and "save_notice" not in reply
    assert reply["unsettled_writes"] == {"summary": _sentence(3), "failed": 2, "kept": 1}
    _tells_the_person_nothing(reply)


def test_a_withheld_block_leaves_the_sentence_and_the_reply_within_its_size(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """`_recall` checks each size: the block that the last login check puts in is longer than the one that it takes out."""
    who = _login("login-a")
    _old_failures(vault, who, 3)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.UNREADABLE)

    for size in (6000, 5000, 4000, 3000):
        reply = _recall(server, vault, who, fits._packet(), max_chars=size)  # noqa: SLF001

        assert "omitted" in reply, size
        assert reply["save_notice"] == _sentence(3), size
        assert reply["unsettled_writes"]["state"] == "unknown", size
        assert "could not check your earlier saves" in reply["unsettled_writes"]["summary"], size
        assert "failed" not in reply["user_summary"], size


@pytest.mark.parametrize("fresh", (False, True), ids=("old", "new"))
def test_a_withheld_block_takes_the_queued_number_out_of_a_sentence_that_names_no_save(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, fresh: bool,  # noqa: F811
) -> None:
    """Defect: a sentence that names no save left as released, so the queued number passed a login check that could not be
    read, and the reply was longer than its size."""
    who = _login("login-a")
    _old_failures(vault, who, 0 if fresh else 2)  # also sets up the counts that a first save does
    if fresh:
        _new_failures(vault, who, 2, "Fresh notes")
    _queued(vault, who, "Queued notes")
    monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda *_args, **_kwargs: False)
    assert "1 still queued" in _recall(server, vault, who, fits._packet())["save_notice"]  # noqa: SLF001
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.UNREADABLE)

    for size in (6000, 5000, 4000, 3000):
        reply = _recall(server, vault, who, fits._packet(), max_chars=size)  # noqa: SLF001

        assert reply["save_notice"].startswith("2 saves failed"), size
        assert "still queued" not in reply["save_notice"], size
        assert reply["unsettled_writes"]["state"] == "unknown", size


def test_two_cut_replies_of_which_one_could_not_read_the_notice_are_left_undecided() -> None:
    """Catches a difference reported between two processes, of which one only could not read its counts."""
    said = write_intake_notice.short_line(0, 3, past=False)
    unread = {"save_notice": write_intake_notice.UNKNOWN_LINE, "unsettled_writes": {"summary": said, "failed": 3}}

    assert write_intake_recall.agree(unread, {"save_notice": said, "unsettled_writes": {"failed": 3}}) is None


@pytest.mark.parametrize("checked", (True, False), ids=("signed", "unsigned"))
@pytest.mark.parametrize("level", (*write_intake_recall.LEVELS, write_intake_recall.SHORT, write_intake_recall.GONE))
def test_a_line_on_a_wrong_save_is_in_every_form(level: int, checked: bool) -> None:
    """Catches a reply that leaves the counts of failed saves out and the line on a wrong save with them, a count in the
    form without one, and a size that leaves out the line."""
    wrong = save_findings.Said(("The save of Notes/Oil.md stored other text.",), ("A save stored other text.",))
    notices = write_intake_recall.RecallNotices(
        {"failed": 2, "summary": "2 saves failed.", "state": "ready"}, write_intake_notice.Counts(failed=2), checked, wrong)

    reply = notices.send({"leads": []}, level)

    said = reply["save_notice"].splitlines()
    assert said[0] == wrong.lines[0]
    gone = level == write_intake_recall.GONE
    assert (len(said) == 1) is gone and ("unsettled_writes" not in reply) is gone
    assert notices.room(level) >= len(reply["save_notice"])


# -- every other state keeps its words -------------------------------------------------------------------------------


def _fresh(vault: Path, who, monkeypatch) -> None:
    _new_failures(vault, who, 1, "Fresh notes")


def _fresh_elsewhere(vault: Path, who, monkeypatch) -> None:
    """A new failure that only the notice counts as new: the block gives the caller's own saves."""
    _new_failures(vault, _login("login-b"), 1, "Fresh notes")


def _fresh_elsewhere_restricted(vault: Path, who, monkeypatch) -> None:
    """The same for a login that gets no names, so its notice shows the new failure in its count alone."""
    _fresh_elsewhere(vault, who, monkeypatch)
    monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda *_args, **_kwargs: False)


def _unconfirmed(vault: Path, who, monkeypatch) -> None:
    ref = _keep_as(vault, who, "Maybe lost notes", unknown=True)
    _window_started(vault, ref, write_intake_notice.naming_window_seconds() + 3600)


def _landed(vault: Path, who, monkeypatch) -> None:
    _set(vault, _failed(vault, who, "Landed notes", 60), "commit_reached = 1, error_code = ?",
         write_intake_access.CONFIRMED_CLEANUP)


def _waiting(vault: Path, who, monkeypatch) -> None:
    _queued(vault, who, "Queued notes")


def _full(vault: Path, who, monkeypatch) -> None:
    _keep_as(vault, who, "Kept notes")  # inside its grace, so nothing but the cap speaks of it
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")


def _block_unread(vault: Path, who, monkeypatch) -> None:
    monkeypatch.setattr(write_intake, "_pending_unsettled",
                        lambda *_args: dict(write_intake._UNKNOWN_UNSETTLED))  # noqa: SLF001


def _notice_unread(vault: Path, who, monkeypatch) -> None:
    monkeypatch.setattr(places, "_notice_for", lambda *_args: None)  # it waits for a count that can be read
    monkeypatch.setattr(write_intake_notice, "caller_counts", lambda *_args: write_intake_notice.Counts(unknown=True))


def _both_unread(vault: Path, who, monkeypatch) -> None:
    _block_unread(vault, who, monkeypatch)
    _notice_unread(vault, who, monkeypatch)


#: The one line of the notice and what the block's state is, beside three old failures and then alone. None stands for a
#: reply without the field.
_UNREAD_LINE = write_intake_notice.UNKNOWN_LINE
_ASKED = f"Tell only if this chat sent it, or if asked: {ROUTE}"
_LOOK = f"Tell the person, and check before calling one saved or sending it again: {ROUTE}"
_MIXED = ("Tell of the unconfirmed, and check before calling one saved or sending it again; "
          f"of the others only if this chat sent them, or if asked: {ROUTE}")
_FOUR = (f"4 saves failed. {_ASKED}", "ready")
_ONE = (f"1 save failed. {_ASKED}", "ready")
STATES = {
    "a failure inside its window": (_fresh, _FOUR, _ONE),
    "a new failure of another sign-in": (_fresh_elsewhere, _FOUR, _ONE),
    "the same for a restricted login": (_fresh_elsewhere_restricted, _FOUR, _ONE),
    "an unconfirmed save past the window": (
        _unconfirmed, (f"1 save not confirmed, 3 failed. {_MIXED}", "ready"),
        (f"1 save not confirmed. {_LOOK}", "ready")),
    "a landed save whose follow-up failed": (
        _landed, (f"3 saves failed, 1 done but its follow-up failed. {_ASKED}", "ready"),
        (f"1 save done but its follow-up failed. {_ASKED}", "ready")),
    "a queued save that waits": (
        _waiting, (f"3 saves failed, 1 still queued. {_ASKED}", "ready"), (None, "ready")),
    "the block unread": (_block_unread, (_sentence(3), "unknown"), (None, "unknown")),
    "the notice unread": (_notice_unread, (_UNREAD_LINE, "ready"), (_UNREAD_LINE, None)),
    "both unread": (_both_unread, (_UNREAD_LINE, "unknown"), (_UNREAD_LINE, "unknown")),
}


@pytest.mark.parametrize("beside", (True, False), ids=("beside old failures", "alone"))
@pytest.mark.parametrize("state", STATES)
def test_every_state_of_saves_takes_one_line_in_a_cut_recall(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, state: str, beside: bool,  # noqa: F811
) -> None:
    """Catches long notices that take the room of what the recall found, and a sentence that drops a state."""
    who = _login("login-a")
    arrange, with_old, alone = STATES[state]
    # Without an old failure too: the first save that the intake accepts makes the table of the titles.
    _old_failures(vault, who, 3 if beside else 0)
    arrange(vault, who, monkeypatch)

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    line, block = with_old if beside else alone
    assert "omitted" in reply
    assert reply.get("save_notice") == line
    # The block of numbers beside the sentence has no state of its own; only an unread block still says that.
    assert (reply.get("unsettled_writes", {}).get("state") == "unknown") == (block == "unknown")


@pytest.mark.parametrize("beside", (True, False), ids=("beside old failures", "alone"))
def test_a_full_cap_takes_the_sentence_and_its_own_line(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, beside: bool,  # noqa: F811
) -> None:
    """Catches long notices that stay for a full cap, and a sentence that hides that new saves are refused."""
    who = _login("login-a")
    _old_failures(vault, who, 3 if beside else 0)
    _full(vault, who, monkeypatch)

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    full = write_intake_notice.FULL_LINE
    assert "omitted" in reply
    assert reply["save_notice"] == (f"{_sentence(3)}\n{full}" if beside else full)


@pytest.mark.parametrize(("failed", "unknown", "said"), (
    (0, 7, "7 saves not confirmed. "), (5, 1, "1 save not confirmed, 5 failed. "),
), ids=("more than the block lists", "behind newer failures"))
def test_an_unconfirmed_save_that_the_block_does_not_list_is_not_called_failed(
    server, vault: Path, managers, drainer, monkeypatch, failed: int, unknown: int, said: str,  # noqa: F811
) -> None:
    """Catches a count taken from the five listed saves: without a notice the block's sentence is the only one."""
    who = local_owner_principal(surface="mcp")
    _on_cloud(monkeypatch)
    for n in range(unknown):
        _keep_as(vault, who, f"Maybe lost {n}", unknown=True)
    if failed:
        _new_failures(vault, who, failed, "Fresh notes")

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert "omitted" in reply and "save_notice" not in reply
    assert reply["unsettled_writes"]["summary"].startswith(said)


@pytest.mark.parametrize("beside", (True, False), ids=("beside old failures", "alone"))
def test_a_failure_that_no_login_owns_yet_keeps_its_number(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch, beside: bool,  # noqa: F811
) -> None:
    who = _refreshed(vault, managers[1], monkeypatch, failed=True, matched=False)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        ((receipt,),) = conn.execute("SELECT id FROM intake WHERE state = 'failed'").fetchall()
    _window_started(vault, write_intake.ref_for(receipt), write_intake_notice.naming_window_seconds() + 3600)
    if beside:
        _old_failures(vault, who, 3)

    reply = _recall(server, vault, who, fits._packet())  # noqa: SLF001

    assert reply["unsettled_writes"]["diagnostics"]["unmatched_failed"] == 1


# -- the settle step, and what a cut recall leaves as it was ---------------------------------------------------------


@pytest.mark.usefixtures("long_forms")
def test_a_recall_gives_the_settle_step_of_three_unconfirmed_saves_once(
    server, vault: Path, managers, drainer, signed_logins,  # noqa: F811
) -> None:
    """Defect: the same three sentences stood once for each save, so they took the room of what the turn reached."""
    who = _login("login-a")
    refs = {f"Kiln notes {number}": _keep_as(vault, who, f"Kiln notes {number}", unknown=True) for number in range(3)}

    packet, size = _roomy()

    reply = _recall(server, vault, who, packet, **size)

    lines = reply["save_notice"].splitlines()
    warning = "A later save to the same place may already include this input. Compare the two before you send it again."
    at = lines.index(f"For each of these 3 saves, one by one: {warning} {write_intake_settle.unknown_step(None, read_first=True)}")
    named = lines[at + 1:at + 4]
    assert str(reply).count("settle it as landed") == 1 and reply["save_notice"].count(warning) == 1
    for title, ref in refs.items():
        (line,) = (line for line in named if f'"{title}"' in line)
        assert "It may have landed." in line and ref in line


@pytest.mark.usefixtures("long_forms")
def test_a_block_gives_the_step_of_its_unconfirmed_saves_once_beside_other_saves(
    server, vault: Path, managers, drainer, monkeypatch,  # noqa: F811
) -> None:
    """Catches a shared step that an agent takes for a save that failed, is kept or waits: it would check a target that
    holds nothing and send that save again."""
    who = local_owner_principal(surface="mcp")
    _on_cloud(monkeypatch)
    unsure = [_keep_as(vault, who, f"Maybe lost notes {number}", unknown=True) for number in range(2)]
    _keep_as(vault, who, "Kept notes")
    _end_every_grace(vault)
    _new_failures(vault, who, 1, "Fresh notes")
    _queued(vault, who, "Queued notes")
    packet, size = _roomy()

    block = _recall(server, vault, who, packet, **size)["unsettled_writes"]

    assert block["state"] == "ready", block
    assert len(block["saves"]) == 5
    open_saves = [save for save in block["saves"] if save.get("committed", False) is None]
    assert {save["ref"] for save in open_saves} == set(unsure) and all(save["title"] for save in block["saves"])
    assert not any("next_step" in save for save in block["saves"])
    assert block["next_step"] == ("For each save here with `committed: null`, one by one: "
                                  + write_intake_settle.unknown_step(None, read_first=True))

    # The target of one of them cannot have changed after it, so its step is another one.
    _set(vault, unsure[0], "read_first = 0")
    block = _recall(server, vault, who, packet, **size)["unsettled_writes"]

    assert "next_step" not in block
    steps = {save["ref"]: save["next_step"] for save in block["saves"] if "next_step" in save}
    assert steps == {ref: write_intake_settle.unknown_step(f"Maybe lost notes {number}", read_first=bool(number))
                     for number, ref in enumerate(unsure)}


def test_a_cut_recall_changes_nothing_that_a_later_reply_says(
    server, vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """The short sentence is a form of one reply: no count, name or offer is spent by it."""
    who = _login("login-a")
    _old_failures(vault, who, 3)
    packet, size = _roomy()

    def later() -> list[Any]:
        said = [_saved(server, vault, who, monkeypatch), _recall(server, vault, who, packet, **size)]
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(writer_lease, "invoke_command", lambda *args, **kwargs: write_intake.with_unsettled_writes(
                vault, fits._packet()))  # noqa: SLF001
            said.append(_call(server, vault, who, "recall_context", turn=fits.TURN, response_detail="full"))
        review = _call(server, vault, who, "inspect_memory", operation="review.queued_write")
        assert all(f"Older notes {number}" in str(review) for number in range(3)), review
        assert [reply["unsettled_writes"]["state"] for reply in said] == ["ready"] * 3, said
        return [{key: reply.get(key) for key in ("save_notice", "unsettled_writes", "user_summary")} for reply in said]

    before = later()
    assert _recall(server, vault, who, fits._packet())["save_notice"] == _sentence(3)  # noqa: SLF001

    assert later() == before
    for reply in before:
        assert reply["save_notice"].startswith("3 saves failed; ")
        assert reply["unsettled_writes"]["summary"]
    assert write_intake_settle.DISMISSAL_GATHER in before[0]["save_notice"]
