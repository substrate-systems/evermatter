"""What the person hears of a save that its check found wrong, and what closes it.

The store's own writer stands in for the core, as in `test_save_check`, and a check judges its saves first. The names are
invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import GAMMA, commit, core_save, room  # noqa: F401
from test_save_audit_asked import FIRST, HEMP, KEPT, LINES, NOTE, RIGHT, STAMPED, page, short_named
from test_save_check import _history, checked, edited, switched_on  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import (
    compiled_history,
    memory_refs,
    save_check,
    save_findings,
    save_route,
    write_intake,
    write_intake_notice,
    write_intake_recall,
)
from evermatter import vault as vault_module

pytestmark = pytest.mark.timeout(600)

#: The caller of a reply. Who may hear what is decided by `write_intake`, which the fixture answers for.
WHO = object()


@pytest.fixture(autouse=True)
def heard(monkeypatch):
    """A caller who may see stored details, and a process that has told nobody of a wrong save yet."""
    monkeypatch.setattr(write_intake, "_unsettled_scopes", lambda _who: ("an invented caller",))
    monkeypatch.setattr(write_intake, "unverified_acceptance", lambda: False)
    monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda _root, _who, **_more: True)
    monkeypatch.setattr(save_findings, "_told", {})


def _changed(root, writer) -> tuple[str, str, str]:  # noqa: F811
    """A wrong edit of a page that stood before: its token, its page, and what the assistant does now."""
    return *edited(root, writer, lines=(FIRST, HEMP)), "action revert"


def _new(root, writer) -> tuple[str, str, str]:  # noqa: F811
    """A wrong new page, which has no earlier text."""
    save_route.switch(["create_note"], "on")
    token = core_save(root, writer, "create_note", GAMMA, page((FIRST, HEMP), KEPT.format(identity=short_named(3))), args=NOTE)
    return token, GAMMA, "correct it"


def _row(root, writer) -> tuple[str, str, str]:  # noqa: F811
    _command, token, reference = _history(root, writer)
    return token, reference, "Read the row as it is now and edit it"


WRONG = pytest.mark.parametrize("wrong", [_changed, _new, _row], ids=lambda wrong: wrong.__name__.strip("_"))


@WRONG
def test_the_next_reply_says_what_is_wrong_and_what_to_do_now(stored, writer, monkeypatch, wrong):  # noqa: F811
    """Catches a wrong save that only the status names, which nobody reads, and an instruction without the words that the
    person had asked to be saved, or one that two conversations follow at once."""
    token, place, step = wrong(stored, writer)
    assert checked(stored)["differences"]
    line, = save_findings.said(stored, WHO).lines
    assert line.startswith(save_findings.PREFIX) and "\n" not in line and "Tell the person" in line
    assert place in line and step in line
    asked = save_findings.request(stored, token)["request"]
    assert asked and f"What was asked: {json.dumps(asked, ensure_ascii=False)}" in line
    # Another reply in the next minutes tells nobody to repair the same page.
    assert save_findings.said(stored, WHO) == save_findings.said(stored, WHO, brief=True) == ((), ())
    monkeypatch.setattr(save_findings, "TOLD_AGAIN_SECONDS", 0.0)
    assert save_findings.said(stored, WHO).lines == (line,)


def test_a_caller_who_may_not_see_stored_details_hears_no_name(stored, writer, monkeypatch):  # noqa: F811
    """Catches a notice that gives a restricted login the title of a page or the words of a request."""
    token, place = edited(stored, writer, lines=(FIRST, HEMP))
    checked(stored)
    assert not any(name in "\n".join(save_findings.said(stored, WHO).without_names) for name in (place, token, "bell"))
    monkeypatch.setattr(save_findings, "_told", {})
    monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda _root, _who, **_more: False)
    said = save_findings.said(stored, WHO)
    assert said.lines == said.without_names and "Tell the person" in said.lines[0]
    monkeypatch.setattr(write_intake, "_unsettled_scopes", lambda _who: None)
    assert save_findings.said(stored, WHO) == ((), ())


def test_a_compact_recall_names_the_page_and_leaves_the_telling_to_its_reader(stored, writer):  # noqa: F811
    """Catches a recall that spends its room on a request, one that says nothing, and one that uses the telling up."""
    _token, place = edited(stored, writer, lines=(FIRST, HEMP))
    checked(stored)
    brief = save_findings.said(stored, WHO, brief=True)
    sent = write_intake_recall.RecallNotices(None, None, False, brief).send({"answer": "x"}, write_intake_recall.NO_NAMES)
    assert place in sent[write_intake_notice.NOTICE_KEY] and "third bell" not in sent[write_intake_notice.NOTICE_KEY]
    assert "What was asked" in save_findings.said(stored, WHO).lines[0]


def test_two_processes_that_tell_different_callers_of_a_wrong_save_agree(stored):  # noqa: F811
    """Catches a comparison of two readers that calls it a fault of one that only the other has told of a wrong save."""
    told, other = f"{save_findings.PREFIX}Evermatter stored a page other than asked.", "1 failed save; see review."
    assert write_intake_notice.agree(f"{told}\n{other}", other) is write_intake_notice.agree(told, None) is None
    assert write_intake_notice.agree(f"{told}\n{other}", "2 failed saves; see review.") is False
    key = write_intake_notice.NOTICE_KEY
    assert write_intake_recall.agree({key: told}, {}) is None and write_intake_recall.agree({key: told}, {key: told}) is True


def test_a_page_that_was_put_back_closes_its_finding_and_another_edit_does_not(stored, writer):  # noqa: F811
    """Catches a finding that stays for good after its repair, and one that is closed by an edit which left the wrong text."""
    _token, path = edited(stored, writer, lines=(FIRST, HEMP))
    identity = "00000000-0000-4000-8000-000000000001"
    assert checked(stored)["differences"]
    commit(writer, "edit_note", path, page((FIRST, HEMP, "A line of somebody else."), STAMPED["edit_note"].format(identity=identity)))
    assert checked(stored)["differences"]
    # Putting the earlier text back stamps a new date.
    commit(writer, "edit_note", path, page(LINES, KEPT.format(identity=identity).replace("updated: 2026-01-01", "updated: 2026-02-03")))
    told = checked(stored)
    assert (told["differences"], [*told["withdrawn"]]) == ([], ["edit_note"]) and save_findings.said(stored, WHO) == ((), ())


def test_a_page_that_was_put_back_and_saved_again_between_two_looks_is_closed(stored, writer):  # noqa: F811
    """Catches a finding that stays because the assistant repaired the page faster than the thread looks."""
    _token, path = edited(stored, writer, lines=(FIRST, HEMP))
    identity = "00000000-0000-4000-8000-000000000001"
    assert checked(stored)["differences"]
    # The history of a page keeps its text as it was before each change.
    folder = compiled_history.history_dir(memory_refs.memory_ref(identity))
    before = page(LINES, KEPT.format(identity=identity)).decode()
    commit(writer, "edit_note", path, page(RIGHT["edit_note"], STAMPED["edit_note"].format(identity=identity)),
           f"{folder}/20260203T000000000000Z-0a1b2c3d.json", json.dumps({"prior": {"source": before}}).encode())
    assert checked(stored)["differences"] == []


def test_an_edited_row_and_a_corrected_new_page_close_their_findings(stored, writer):  # noqa: F811
    """Catches a repair that the status does not see."""
    _new(stored, writer)
    assert len(checked(stored)["differences"]) == 1
    commit(writer, "edit_note", GAMMA, page(LINES, KEPT.format(identity=short_named(3))))
    assert checked(stored)["differences"] == []


@WRONG
def test_the_owner_closes_a_finding_and_reads_its_request(stored, writer, monkeypatch, capsys, wrong):  # noqa: F811
    """Catches a false alarm that the owner cannot clear, and a request that only the journal's own file shows."""
    token, _place, _step = wrong(stored, writer)
    assert checked(stored)["differences"]
    monkeypatch.setattr(vault_module, "resolve_local_vault", lambda: Path(stored))
    capsys.readouterr()
    assert save_route.main(["request", token]) == 0
    printed, = json.loads(capsys.readouterr().out)
    assert printed["token"] == token and printed["request"]
    assert save_route.main(["seen", "not a save"]) == 2
    assert save_route.main(["seen", token]) == 0
    told = save_check.status(stored)
    assert told["differences"] == [] and token not in told["summary"] and save_findings.said(stored, WHO) == ((), ())
