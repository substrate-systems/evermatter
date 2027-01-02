"""The check of each save right after its commit: a wrong save turns its command off, and nothing else does.

The store's own writer stands in for the core, as in `test_save_audit`. The rules themselves are tested there and in
`test_save_audit_asked`; these tests hold what the check does with what the rules say.
"""

from __future__ import annotations

import errno
import hashlib
import json
import multiprocessing
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from hard_kill import KILLED, kill_self
from test_collection_store_writer import CID, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import (  # noqa: F401
    GAMMA,
    KEY,
    MOORINGS,
    MOORINGS_ID,
    SIGMA,
    audited,
    body,
    commit,
    core_save,
    held,
    room,
    row_save,
    spoil,
)
from test_save_audit_asked import (
    FIRST,
    HEMP,
    KEPT,
    LINES,
    RIGHT,
    SECOND,
    STAMPED,
    SWAP,
    as_its_own,
    page,
    rewrite,
    short_named,
    superseding,
)
from test_save_audit_scopes import FRAME, governed, passed  # noqa: F401
from test_save_audit_scopes import page as titled
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import (
    compiled_history,
    media_brakes,
    memory_refs,
    mode,
    registry_history,
    runtime_resources,
    save_audit,
    save_audit_asked,
    save_audit_child,
    save_audit_saves,
    save_check,
    save_door,
    save_findings,
    save_protocol,
    save_route,
    save_settle,
    structured_collections,
)
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import membership, scope_sets
from evermatter.governance.principal import library_scope
from evermatter.vault_store import derivation

pytestmark = pytest.mark.timeout(600)

#: The commands that these tests switch on. The last one makes no save here, so a check has no reason to turn it off.
ON = ("edit_note", "supersede_note", "add_record", "save_episode")


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    """A machine with memory for a check, whose owner has sent some commands to the core."""
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_: True)
    monkeypatch.setattr(runtime_resources, "memory_short", lambda _floor: False)
    monkeypatch.setenv(save_audit.SETTING, "on")
    save_route.switch(ON, "on")


def edited(root, writer, number: int = 0, *, lines=RIGHT["edit_note"], args=SWAP, **more) -> tuple[str, str]:  # noqa: F811
    """A save of ``edit_note`` by the core on a page of its own: its token and its page. The arguments spoil a right one."""
    path, identity = f"Knowledge Base/Notes/Bell {number}.md", str(uuid.UUID(int=number + 1, version=4))
    commit(writer, "create_note", path, page(LINES, KEPT.format(identity=identity)))
    return core_save(root, writer, "edit_note", path, page(lines, STAMPED["edit_note"].format(identity=identity)),
                     args=args, **more), path


def replacement(root, writer, *, lost: str = "") -> tuple[str, str]:  # noqa: F811
    """A save of ``supersede_note`` whose older note lost the text ``lost``: its token, and the page of the older note."""
    path, title = "Knowledge Base/Notes/Old 7.md", "Old log 7"
    commit(writer, "create_note", path, as_its_own(title, page(LINES, KEPT.format(identity=short_named(7)))))
    new, left, marked, args = superseding(7, path, title)
    return core_save(root, writer, "supersede_note", new, left, args=args, leaf={"old_path": path, "new_path": new},
                     beside={path: marked.replace(lost.encode(), b"")}), path


def row(root, writer) -> tuple[str, str]:  # noqa: F811
    """A save of ``add_record`` in a collection that Python began: its token and the reference of its row."""
    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    writer.append_record(MOORINGS_ID, item={"title": "The buoy tender"}, item_key=str(uuid.uuid4()), why="a row that Python saved")
    return (row_save(root, writer, "add_record", KEY, "The pilot boat"), structured_collections.record_ref(MOORINGS_ID, KEY))


def checked(root: Path) -> dict:
    """The status after every turn that the thread takes until no save waits."""
    while save_check.check_now(root, stop=threading.Event()) == 0.0:
        pass
    found = save_check.status(root)
    print(json.dumps(found, indent=1))
    return found


def states() -> dict[str, str]:
    return {command: save_route.state(command) for command in ON}


# --- what withdraws a command -----------------------------------------------------------------


def _another_text(root, writer):  # noqa: F811
    return "edit_note", *edited(root, writer, lines=(FIRST, HEMP))


def _other_bytes(root, writer):  # noqa: F811
    token, path = edited(root, writer)
    spoil(writer, ("UPDATE store_pages SET body = CAST(replace(CAST(body AS TEXT), 'third', 'fourth') AS BLOB) WHERE path = ?", (path,)))
    return "edit_note", token, path


def _page_without_a_name(root, writer):  # noqa: F811
    commit(writer, "create_note", GAMMA, body("Gamma log", "The gong rang."))
    token, _path = edited(root, writer, beside={GAMMA: body("Gamma log", "The gong never rang.")}, unsaid=(GAMMA,))
    return "edit_note", token, GAMMA


def _older_note(root, writer):  # noqa: F811
    return "supersede_note", *replacement(root, writer, lost=f"{SECOND}\n\n")


#: What a core leaves whose outcome nobody can read, by the reason that the status gives.
UNSETTLED = pytest.mark.parametrize(("key", "value", "reason"), [
    (save_settle.RESULT, "{", "result_unreadable"), (save_settle.OUTCOME, "sav", "outcome_not_saved")], ids=["the result", "the outcome"])


@UNSETTLED
@pytest.mark.parametrize("journal", [True, False], ids=["a journal", "no journal"])
def test_a_save_whose_outcome_cannot_be_read_turns_its_command_off(stored, writer, key, value, reason, journal):  # noqa: F811
    """Catches a core that spoils its own outcomes, so that no rule judges any of its saves, and that goes on saving because
    the status only counts them. Without a journal the save can be of any command."""
    token, _path = edited(stored, writer, journal=journal)
    spoil(writer, ("UPDATE store_meta SET value = ? WHERE key = ?", (value, key + token)))
    told = checked(stored)
    assert [(each["token"], each["page"], each["classes"]) for each in told["differences"]] == [(token, None, [reason])]
    assert states() == {each: "off" if each == "edit_note" or not journal else "on" for each in ON}
    assert (told["state"], told["waiting"], told["saves_unread"]) == (save_audit.DIFFERENT, 0, {})
    assert token in told["summary"] and reason in told["summary"]


def _kept_as(before: str, **changed) -> dict:
    """The entry of the history that keeps the text ``before``, with what is ``changed`` in it."""
    return {"before_hash": hashlib.sha256(before.encode()).hexdigest(), "prior": {"source": before}, **changed}


@pytest.mark.parametrize("spoiled", [
    pytest.param({}, id="a right entry"),
    pytest.param({"prior": {"source": "Another text."}}, id="another text"),
    pytest.param({"before_hash": "0" * 64}, id="another hash"),
    pytest.param({"prior": None}, id="no text"),
    pytest.param({"path": "Knowledge Base/Notes/Bell 9.md"}, id="another page"),
])
def test_a_history_without_the_earlier_text_turns_its_command_off(stored, writer, spoiled):  # noqa: F811
    """Catches a core that saves what was asked and keeps a wrong earlier text, so that whoever puts that text back later loses
    the right one and nobody was told."""
    path, identity = "Knowledge Base/Notes/Bell 0.md", str(uuid.UUID(int=1, version=4))
    entry = {**_kept_as(page(LINES, KEPT.format(identity=identity)).decode(), path=path), **spoiled}
    kept_at = f"{compiled_history.history_dir(memory_refs.memory_ref(identity))}/20260203T000000000000Z-0a1b2c3d.json"
    token, _path = edited(stored, writer, beside={kept_at: json.dumps(entry).encode()})
    told = checked(stored)
    found = [(each["token"], each["page"], each["classes"]) for each in told["differences"]]
    assert found == ([(token, path, [save_audit_saves.EARLIER_UNKEPT])] if spoiled else [])
    assert states()["edit_note"] == ("off" if spoiled else "on")


@pytest.mark.parametrize("is_right", [True, False], ids=["the right version", "another version"])
def test_a_registry_without_its_earlier_version_turns_its_command_off(stored, writer, monkeypatch, is_right):  # noqa: F811
    """Catches a core that changes the words of a vault and keeps another version than the one that it replaced, and a right save
    of these words that holds the whole core, because its check waits for entries of who may read them that nothing makes."""
    command = "schema_memory"
    monkeypatch.setattr(save_route, "_OPEN", (*save_route._OPEN, command))  # no release sends this command to the core yet
    save_route.switch([command], "on")
    overlay, before = "Knowledge Base/_Schema/relations.yaml", "schema_version: 1\nrelations: {}\n"
    commit(writer, "schema.save", overlay, before.encode())
    version = f"{registry_history._HEADER_PREFIX}{{}}\n{before if is_right else registry_history.NO_OVERRIDE}"
    assert save_route.state(command) == "on"
    token = core_save(stored, writer, command, overlay, b"schema_version: 1\nrelations: {}\nretired: []\n",
                      beside={"Knowledge Base/_Schema/history/relations/20260203T000000000000Z-0a1b2c3d.yaml": version.encode()})
    told = checked(stored)
    found = [(each["token"], each["page"], each["classes"]) for each in told["differences"]]
    assert found == ([] if is_right else [(token, overlay, [save_audit_saves.EARLIER_UNKEPT])])
    assert (save_route.state(command), {*states().values()}) == ("on" if is_right else "off", {"on"})
    assert (told["scope_sets_waiting"], told["commands"][command]["rows"]["checked"]) == (0, 2)
    monkeypatch.setattr(save_check, "BEHIND_MS", -1)
    assert not save_check.holds(stored)


@pytest.mark.parametrize(("statement", "found"), [
    pytest.param("UPDATE page_scope_set SET scope_set_id = (SELECT scope_set_id FROM scope_set WHERE scope_ids = '[]') WHERE path = ?",
                 "scope_set.scope_ids:value", id="open to all"),
    pytest.param("DELETE FROM page_scope_set WHERE path = ?", "page_scope_set:missing", id="a lost row"),
    pytest.param("UPDATE page_scope_set SET epoch = 'another' WHERE path = ?", "page_scope_set.epoch:value", id="of another policy"),
    pytest.param(None, None, id="a right one"),
])
def test_a_wrong_scope_set_turns_its_command_off_once_it_is_made(governed, writer, statement, found):  # noqa: F811
    """Catches a core that shows a private page to other readers for a day, because only the daily audit asks who may read it,
    a check that blames a save whose scope set has yet to be made, and a page that a later save leaves with the wrong one."""
    save_route.switch(["create_note"], "on")
    commit(writer, "a save of Python", SIGMA, titled("Sigma log", "The rain table."))
    token = core_save(governed, writer, "create_note", GAMMA, titled("Gamma log", "The tide table.", "sensitivity: [health]\n"))
    told = checked(governed)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (1, [], "on")
    derivation.drain(governed, writer)
    passed(governed, writer)
    of_page = "SELECT p.epoch, p.state, s.scope_ids FROM page_scope_set p JOIN scope_set s USING (scope_set_id) WHERE p.path = ?"
    right = rows(governed, of_page, GAMMA)
    if statement is not None:
        spoil(writer, (statement, (GAMMA,)))
    told = checked(governed)
    assert [(each["token"], each["page"], each["classes"]) for each in told["differences"]] == ([(token, GAMMA, [found])] if found else [])
    assert (told["scope_sets_waiting"], save_route.state("create_note")) == (0, "off" if found else "on")
    assert told["commands"]["create_note"]["rows"]["checked"] == 1
    # The pass of the scopes takes no page whose set counts as current. The rebuild after the withdrawal makes the set anew
    # (`test_save_rebuild`), and so does a save that changes the page.
    passed(governed, writer)
    assert (rows(governed, of_page, GAMMA) == right) is (found is None)
    commit(writer, "a save of Python", GAMMA, titled("Gamma log", "The new tide table.", "sensitivity: [health]\n"))
    derivation.drain(governed, writer)
    passed(governed, writer)
    assert rows(governed, of_page, GAMMA) == right


def test_a_page_that_waits_for_its_scope_set_holds_the_core_until_it_is_made(stored, writer, monkeypatch):  # noqa: F811
    """Catches a core that goes on while nothing makes the entries that say who may read its pages, also after an upgrade, and
    a check that starts a process for the same page every minute for as long."""
    edited(stored, writer)
    assert save_check.check_now(stored, stop=threading.Event()) == save_check.RETRY_SECONDS
    told = save_check.status(stored)
    assert (told["waiting"], told["scope_sets_waiting"], told["python_saves_until_checked"]) == (0, 1, False)
    assert _saves_here(stored) is None and "who may read" in told["waits_because"]
    monkeypatch.setattr(save_check, "BEHIND_MS", -1)
    assert _saves_here(stored) == "checks_behind"
    monkeypatch.setattr(save_check, "__version__", "another release")
    monkeypatch.setattr(save_check, "_now_ms", lambda: time.time_ns() // 1_000_000 + 3 * 3_600_000)
    assert save_check.check_now(stored, stop=threading.Event()) == save_check.MOST_RETRY_SECONDS
    told = save_check.status(stored)
    assert (told["state"], told["scope_sets_waiting"], told["python_saves_until_checked"]) == (save_audit.INCOMPLETE, 1, True)
    assert "Python makes the saves of every command" in told["summary"] and told["never_judged"] == {}
    derivation.drain(stored, writer)
    passed(stored, writer)
    told = checked(stored)
    assert (told["scope_sets_waiting"], told["python_saves_until_checked"], _saves_here(stored)) == (0, False, None)
    assert told["commands"]["edit_note"]["rows"]["checked"] == 1 and states()["edit_note"] == "on"


def _here(order, _scratch, report, _stop) -> None:
    """The process of a check, in this one."""
    with library_scope():
        for line in save_audit_child.check(save_audit.Order(**json.loads(json.dumps(vars(order))))):
            report.take(json.loads(json.dumps(line)))


@pytest.mark.parametrize("is_raised", [False, True], ids=["a frame without its video", "a derivation that raises"])
def test_a_page_whose_scope_set_python_cannot_make_either_is_judged(governed, writer, monkeypatch, is_raised):  # noqa: F811
    """Catches a page that waits for good for an entry that Python cannot make either, and that holds the whole core for it. The
    core that leaves the page open instead is in `test_save_check_scopes`."""
    save_route.switch(["create_note"], "on")
    path, more = (GAMMA, "") if is_raised else (FRAME, "parent_media: Knowledge Base/Evidence/Video/harbour.mp4\n")
    if is_raised:  # before the save, because the commit of the store's own writer derives the page at once
        monkeypatch.setattr(save_audit, "_judge", _here)
        monkeypatch.setattr(membership, "evaluate_subject", lambda *_args: 1 // 0)
    core_save(governed, writer, "create_note", path, titled("Gamma log", "The tide table.", more))
    derivation.drain(governed, writer)
    passed(governed, writer)
    assert rows(governed, "SELECT state FROM page_scope_set WHERE path = ?", path) == [(scope_sets.UNRESOLVED,)]
    told = checked(governed)
    assert (told["scope_sets_waiting"], told["differences"], told["given_up"], save_route.state("create_note")) == (0, [], [], "on")
    assert told["commands"]["create_note"]["rows"]["checked"] == 1


def test_a_page_whose_scope_set_is_never_made_is_let_go_after_a_week(stored, writer, monkeypatch):  # noqa: F811
    """Catches a page that holds the whole core for good because its entry of who may read it is never made, a status that does
    not say which page that is or that promises the entry, a page that is let go without a word, and a command that is withdrawn
    for it."""
    token, path = edited(stored, writer)
    now_ms = save_audit_saves.made_ms(token) + save_check.UNMADE_MS
    with monkeypatch.context() as patch:
        patch.setattr(save_check, "_now_ms", lambda: now_ms - 1)
        told = checked(stored)
        assert (told["scope_sets_wait_for"], told["given_up"], save_check.holds(stored)) == ([["edit_note", token, path]], [], True)
        assert token in told["summary"] and json.dumps(path) in told["summary"]
        assert "No command makes the entry" in told["summary"] and "has yet to make" not in told["summary"]
    monkeypatch.setattr(save_check, "_now_ms", lambda: now_ms)
    told = checked(stored)
    assert (told["scope_sets_waiting"], told["python_saves_until_checked"], save_check.holds(stored)) == (0, False, False)
    assert [(each["token"], each["page"], each["classes"]) for each in told["given_up"]] == [(token, path, [save_check.SCOPE_UNMADE])]
    assert told["never_judged"] == {save_check.SCOPE_UNMADE: {"saves": 1, "last": [token]}}
    assert (told["state"], told["differences"], told["withdrawn"], {*states().values()}) == (save_audit.INCOMPLETE, [], {}, {"on"})
    assert f"({save_check.SCOPE_UNMADE}, {json.dumps(path)})" in told["summary"]
    assert "A reader whose access is limited does not find a page without the entry" in told["summary"]


#: The newest entry of the store's chain is the row that the core saved. The one before it is a row that Python saved.
NEWEST, BEFORE = "(SELECT max(txn_id) FROM txns)", "(SELECT max(txn_id) - 1 FROM txns)"


def _history(root, writer):  # noqa: F811
    token, reference = row(root, writer)
    rewrite(root, writer, "audit_effects", f"hash_after = ? WHERE txn_id = {NEWEST}", "0" * 64)
    return "add_record", token, reference


def _predecessor(root, writer):  # noqa: F811
    token, reference = row(root, writer)
    rewrite(root, writer, "txns", f"prev_event_hash = ? WHERE txn_id = {NEWEST}", "0" * 64)
    return "add_record", token, reference


@pytest.mark.parametrize("wrong", [_another_text, _other_bytes, _page_without_a_name, _older_note, _history, _predecessor],
                         ids=lambda wrong: wrong.__name__.strip("_"))
def test_a_wrong_save_turns_its_command_off_and_is_named(stored, writer, wrong: Callable):  # noqa: F811
    """Catches a core that goes on saving after a wrong save, an owner who is not told which save and page to put back, and a
    status that shows what a page says."""
    command, token, place = wrong(stored, writer)
    before = held(stored)
    told = checked(stored)
    assert states() == {each: "off" if each == command else "on" for each in ON}
    assert (told["state"], told["waiting"], [*told["withdrawn"]], told["not_withdrawn_yet"]) == (save_audit.DIFFERENT, 0, [command], [])
    assert told["differences"] and {(each["command"], each["token"]) for each in told["differences"]} == {(command, token)}
    assert place in {name for each in told["differences"] for name in (each["page"], *each.get("beside", ()))}
    assert token in told["summary"] and place in told["summary"] and "revert" in told["summary"]
    assert "rang" not in json.dumps(told)
    # The check changes nothing of the vault. It adds the text of the wrong save, which stays until the finding is closed.
    kept = str(save_audit.journals_of(stored) / save_findings.HELD_DIRNAME / f"{token}{save_findings.KEPT}")
    assert {name: digest for name, digest in held(stored).items() if name != kept} == before and Path(kept).is_file()
    # A command that its owner switches on again stays on, because no save is judged twice. The finding stays until it is closed.
    save_route.switch([command], "on")
    again = checked(stored)
    assert (again["differences"], again["withdrawn"], states()[command]) == (told["differences"], {}, "on")


def test_every_wrong_save_is_kept_and_counted_once(stored, writer, monkeypatch):  # noqa: F811
    """Catches a wrong save that is dropped without a word because others had many wrong pages, and one that is counted for
    each of its pages."""
    edited(stored, writer)
    tokens = [f"{number:032x}" for number in range(save_check.SHOWN_FOUND + 2)]
    lines = [{"text": "edit_note", "operation": "edit_note set_tags", "token": token, "page": f"Page {number}.md",
              "classes": ["store_pages.body:value"]}
             for token in tokens for number in range(save_audit.KEPT_EXAMPLES)]
    monkeypatch.setattr(save_audit, "_judge", lambda _order, _scratch, report, _stop: [
        report.take(line) for line in ({"waits": []}, *lines, {"end": True})])
    told = checked(stored)
    assert (told["wrong_saves"], len(told["differences"])) == (len(tokens), len(lines))
    assert told["judged_by_request"]["edit_note set_tags"]["different"] == len(tokens)
    assert "2 earlier such saves" in told["summary"] and tokens[1] not in told["summary"]
    assert [told["summary"].count(token) for token in tokens[2:]] == [1] * save_check.SHOWN_FOUND


def test_right_saves_leave_the_switches_and_count_as_judged(stored, writer):  # noqa: F811
    """Catches a check that takes a healthy command from its owner, and one that calls a save equal that it never judged."""
    edited(stored, writer)
    replacement(stored, writer)
    row(stored, writer)
    derivation.drain(stored, writer)
    passed(stored, writer)
    before = held(stored)
    told = checked(stored)
    assert [told["commands"][command]["rows"]["checked"] for command in ON[:3]] == [1, 2, 1] and told["scope_sets_waiting"] == 0
    assert {command: (share["saves"], share["judged"]) for command, share in told["judged_by_request"].items()} == {
        "edit_note replace_text": (1, 1), "supersede_note": (1, 1), "add_record": (1, 1)}
    assert (told["state"], told["waiting"], told["differences"], told["withdrawn"], told["saves_unread"]) == (save_audit.EQUAL, 0, [], {}, {})
    assert {*states().values()} == {"on"}
    assert held(stored) == before


def test_a_wrong_save_without_a_request_turns_every_command_off(stored, writer):  # noqa: F811
    """Catches a core whose wrong save withdraws nothing because the file that names its command is gone."""
    token, path = edited(stored, writer, journal=False)
    spoil(writer, ("UPDATE store_pages SET body = CAST(replace(CAST(body AS TEXT), 'third', 'fourth') AS BLOB) WHERE path = ?", (path,)))
    told = checked(stored)
    assert {(each["token"], each["page"]) for each in told["differences"]} == {(token, path)}
    assert {*states().values()} == {"off"}


@pytest.mark.parametrize(("table", "statement", "is_judged"), [
    ("audit_effects", f"hash_after = ? WHERE txn_id = {BEFORE}", True), ("txns", f"store_head_hash = ? WHERE txn_id = {BEFORE}", False),
], ids=["an older entry", "the head that the save follows"])
def test_damage_from_before_a_save_blames_no_command(stored, writer, table, statement, is_judged):  # noqa: F811
    """Catches a check that takes the command of a right save away because somebody had damaged an older entry of its history,
    and one that calls a save equal whose entry follows from nothing that holds."""
    token, _reference = row(stored, writer)
    rewrite(stored, writer, table, statement, "0" * 64)
    told = checked(stored)
    assert (told["differences"], told["withdrawn"], told["waiting"], {*states().values()}) == ([], {}, 0, {"on"})
    assert told["commands"]["add_record"]["rows"]["unchecked"] == ({} if is_judged else {save_audit_child.DAMAGED_BEFORE: 1})
    assert bool(told["history_damaged_at"]) is not is_judged and ("already damaged" in told["summary"]) is not is_judged
    # The daily audit reads the whole history, so it names the damage in both cases, and blames no command for it either.
    now = int(time.time() * 1000)
    made = save_audit.run(stored, now - 3_600_000, now + 1000, (0, None), stop=threading.Event())
    assert (made["state"], len(made["damaged_at"])) == (save_audit.DIFFERENT, 1), token
    assert made["commands"]["add_record"]["rows"]["different"] == 0


# --- what does not ----------------------------------------------------------------------------


def _saves_here(root: Path) -> str | None:
    """Why this process makes the next save of ``edit_note``, or None when the core gets it."""
    try:
        save_route._pass_unproven(root, "edit_note", {"note": GAMMA, **SWAP})
    except save_route._Passed as passed:
        return str(passed)
    return None


@pytest.mark.parametrize("ends", [
    pytest.param(lambda patch: patch.setattr(save_check, "_linked", lambda _vault, scratch: scratch / "nowhere"), id="failed"),
    pytest.param(lambda patch: patch.setattr(
        save_audit, "_judge", lambda _order, _scratch, report, _stop: report.take({"stopped": "memory"})), id="memory"),
])
def test_a_check_that_does_not_come_to_a_save_leaves_its_saves_waiting(stored, writer, monkeypatch, ends):  # noqa: F811
    """Catches a check that gives a save up which it never came to, one that takes a command away because the check itself
    failed, and one that starts a process for the same save again and again."""
    tokens = [edited(stored, writer, number, lines=(FIRST, HEMP))[0] for number in range(2)]
    with monkeypatch.context() as patch:
        ends(patch)
        pauses = [save_check.check_now(stored, stop=threading.Event()) for _ in range(5)]
        told = save_check.status(stored)
    assert pauses == [save_check.RETRY_SECONDS * times for times in (1, 2, 4, 8, 8)]
    assert (told["state"], told["waiting"], told["commands"], told["differences"], told["withdrawn"]) == (
        save_audit.INCOMPLETE, 2, {}, [], {})
    assert told["ended_at_these_saves"] == []
    assert "5 times in a row" in told["waits_because"] and told["waits_because"] in told["summary"]
    assert "No difference was found" not in told["summary"] and {*states().values()} == {"on"}
    folder = connection.store_path(stored).with_name(save_audit.STORE_DIRNAME)
    assert not [*folder.glob(f"{save_check.SCRATCH}*")]
    # Once a check comes to its end again, both saves are judged.
    told = checked(stored)
    assert ({each["token"] for each in told["differences"]}, told["waiting"], states()["edit_note"]) == ({*tokens}, 0, "off")


def test_a_check_without_time_names_the_save_that_it_came_to(stored, writer, monkeypatch):  # noqa: F811
    """Catches a process that ends before it has said which saves it took, so that no save is ever tried alone, and a save that
    is tried without a rest."""
    tokens = [edited(stored, writer, number, lines=(FIRST, HEMP))[0] for number in range(2)]
    now_ms = save_check._now_ms()
    with monkeypatch.context() as patch:
        patch.setattr(save_check, "_now_ms", lambda: now_ms)
        patch.setattr(save_audit, "CHECK_SECONDS", 0.0)
        assert [save_check.check_now(stored, stop=threading.Event()) for _ in range(3)] == [0.0, 0.0, save_check.RETRY_SECONDS]
        patch.setattr(save_audit, "judge", lambda *_a, **_k: pytest.fail("a process started before the rest was over"))
        assert save_check.check_now(stored, stop=threading.Event()) == save_check.RETRY_SECONDS
        told = save_check.status(stored)
    assert ({*told["ended_at_these_saves"]}, told["differences"], {*states().values()}) == ({*tokens}, [], {"on"})
    monkeypatch.setattr(save_check, "_now_ms", lambda: now_ms + 1000 * int(save_check.RETRY_SECONDS))
    told = checked(stored)
    assert ({each["token"] for each in told["differences"]}, told["ended_at_these_saves"], told["waiting"]) == ({*tokens}, [], 0)


@pytest.mark.parametrize(("ends", "stopped"), [
    pytest.param("os.kill(os.getpid(), signal.SIGKILL)", "killed", id="killed"),
    pytest.param("os.kill(os.getpid(), signal.SIGTERM)", "killed", id="ended from outside"),
    pytest.param("print('{\"at', end='', flush=True); os.kill(os.getpid(), signal.SIGKILL)", "killed", id="killed in a line"),
    pytest.param("os.abort()", "failed", id="a crash"),
    pytest.param("raise ValueError", "failed", id="an exception"),
    pytest.param("pass", "failed", id="no last line"),
])
def test_the_end_of_a_process_tells_its_own_error_from_a_kill(stored, monkeypatch, ends, stopped):  # noqa: F811
    """Catches a check that takes a kill by the machine for an error at the save that it was about, and so blames the save."""
    start = subprocess.Popen
    monkeypatch.setattr(save_audit.subprocess, "Popen", lambda _command, **how: start(
        [sys.executable, "-c", f"import os, signal; print('{{\"waits\": []}}', flush=True); {ends}"], **how))
    order = save_audit.Order(os.fspath(stored), "", "", 0, 1, base_seq=0, base_head=None, pages=0, own_pages=0, seconds=60.0,
                             is_check=True)
    report = save_audit.Report(0, 1)
    save_audit.judge(stored, report, lambda _scratch: order, prefix=save_check.SCRATCH, stop=threading.Event())
    assert (report.stopped, report.ended, report.saves_wait) == (stopped, False, {})


def _ends_at_the_journal(patch, *tokens: str) -> None:
    read = save_audit_saves._with_journal
    patch.setattr(save_audit_saves, "_with_journal", lambda order, save, unread: (
        read(order, save, unread) if save.token not in tokens else _out_of_memory()))


def _ends_at_the_page(patch, *tokens: str) -> None:
    judge = save_audit_child._scope_set
    patch.setattr(save_audit_child, "_scope_set", lambda conn, order, save, page: (
        judge(conn, order, save, page) if save is None or save.token not in tokens else _out_of_memory()))


def _out_of_memory():
    raise MemoryError


@pytest.mark.parametrize("stopped", ["failed", "memory", "time", "killed"])
@pytest.mark.parametrize("ends_at", [_ends_at_the_journal, _ends_at_the_page])
def test_a_save_that_ends_every_check_is_given_up_and_no_other(stored, writer, monkeypatch, ends_at, stopped):  # noqa: F811
    """Catches one save that keeps the whole core from saving for good, another save that is blamed because a check of both
    ended, a save that is given up after a few bad minutes, one that is given up without a word, and a command that is turned
    off although no error of the check itself ended it."""
    before, _path = edited(stored, writer)
    token, _path = replacement(stored, writer)
    after, _path = edited(stored, writer, 1)
    derivation.drain(stored, writer)
    passed(stored, writer)
    now_ms, tried = [save_check._now_ms()], []

    def here(order, _scratch, report, _stop) -> None:
        """The process of a check, in this one."""
        tried.append(({*order.first_saves, *(page[1] for page in order.first_pages)}, now_ms[0]))
        try:
            _here(order, _scratch, report, _stop)
        except MemoryError:
            report.take({"stopped": stopped})

    monkeypatch.setattr(save_audit, "_judge", here)
    monkeypatch.setattr(save_check, "_now_ms", lambda: now_ms[0])
    ends_at(monkeypatch, token)
    was_held = False
    for _turn in range(60):
        if (pause := save_check.check_now(stored, stop=threading.Event())) is None:
            break
        now_ms[0] += int(pause * 1000)
        assert states() == dict.fromkeys(ON, "on")
        was_held = was_held or save_check.holds(stored)
    alone = [at for tokens, at in tried if tokens == {token}]
    assert len(alone) >= save_check.TRIES and 0 <= alone[-1] - alone[0] - save_check.TRIED_MS <= save_check.MOST_RETRY_SECONDS * 1000
    told = save_check.status(stored)
    assert (told["waiting"], told["scope_sets_waiting"], told["ended_at_these_saves"], pause) == (0, 0, [], None)
    is_own = stopped == "failed"
    reason, other = (save_check.CHECK_FAILED if is_own else save_check.CHECK_RAN_OUT), "given_up" if is_own else "differences"
    assert [(each["token"], each["classes"]) for each in told["differences" if is_own else "given_up"]] == [(token, [reason])]
    assert told[other] == [] and told["never_judged"] == {reason: {"saves": 1, "last": [token]}} and token in told["summary"]
    assert states() == dict.fromkeys(ON, "on") | ({"supersede_note": "off"} if is_own else {})
    # The two saves beside it were judged, and the core goes on.
    assert before < token < after and told["commands"]["edit_note"]["asked"]["checked"] == 2
    assert was_held and not save_check.holds(stored)


def test_a_save_that_a_save_set_aside_replaced_is_left_to_the_daily_audit(stored, writer, monkeypatch):  # noqa: F811
    """Catches a status that reads as if a later check still came to such a save, and a daily audit that leaves the save out
    because a check has counted it."""
    token, path = edited(stored, writer)
    (text,), = rows(stored, "SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", path)
    later = core_save(stored, writer, "edit_note", path, text.replace("Hemp", "Jute").encode(),
                      args={"action": "replace_text", "old_text": "Hemp", "new_text": "Jute"})
    now_ms = save_check._now_ms()
    record = save_check._record(stored, now_ms)
    save_check._write(stored, record | {"stuck": {later: {"times": 1, "failed": 1, "since_ms": now_ms, "last_ms": now_ms}}})
    told = checked(stored)
    asked = told["commands"]["edit_note"]["asked"]
    assert (asked["checked"], asked["unchecked"], told["ended_at_these_saves"]) == (0, {"changed_since": 1}, [later])
    assert "this check does not come back to them. The daily audit still looks at each of them" in told["summary"]
    # The later save has its check, and the earlier one is as it was.
    monkeypatch.setattr(save_check, "_now_ms", lambda: now_ms + 3_600_000)
    told = checked(stored)
    asked = told["commands"]["edit_note"]["asked"]
    assert (asked["checked"], asked["unchecked"], told["ended_at_these_saves"], told["differences"]) == (1, {"changed_since": 1}, [], [])
    asked = audited(stored)["commands"]["edit_note"]["asked"]
    assert token < later and (asked["checked"], asked["different"], asked["unchecked"]) == (2, 0, {})


#: Where a rule of the check can raise: over the text of a save, its row, its request and the scope set of its page.
PLACES = ("text", "row", "request", "scope set")
#: What an error of a rule can quote.
QUOTED = "The gong rang at the pier."


def _raises(patch, place: str, error: type[BaseException], token: str) -> None:
    """Let the rule at ``place`` raise at each look at the save ``token``."""
    owner, name = {"text": (save_audit_child, "_text"), "row": (save_audit_child.Rows, "save"),
                   "request": (save_audit_asked.Asked, "_request"), "scope set": (save_audit_child, "_scope_set")}[place]
    judge = getattr(owner, name)

    def judged(*given):
        if any(getattr(each, "token", None) == token for each in given):
            raise error(QUOTED)
        return judge(*given)

    patch.setattr(owner, name, judged)


def _in_this_process(patch) -> tuple[list[int], list[tuple[set[str], int]]]:
    """Run the process of each check in this one, by a clock that a test moves: the clock, and what each check was about."""
    now_ms, tried = [save_check._now_ms()], []

    def here(order, scratch, report, stop) -> None:
        tried.append(({*order.first_saves, *(page[1] for page in order.first_pages)}, now_ms[0]))
        _here(order, scratch, report, stop)

    patch.setattr(save_audit, "_judge", here)
    patch.setattr(save_check, "_now_ms", lambda: now_ms[0])
    patch.setattr(save_audit_child, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda _seconds: None))
    return now_ms, tried


@pytest.mark.parametrize("error", [ValueError, KeyError])
@pytest.mark.parametrize("place", PLACES)
def test_a_save_at_which_a_rule_raises_is_tried_again_and_then_counts_as_wrong(  # noqa: F811
    stored, writer, monkeypatch, caplog, place, error,  # noqa: F811
):
    """Catches an error of a rule that passes as a save which nobody need judge, one that costs the saves beside it their
    judgement, a command that is off at the first error, and a log that says what a page says."""
    edited(stored, writer)
    command = "add_record" if place == "row" else "supersede_note"
    token, _place = (row if place == "row" else replacement)(stored, writer)
    edited(stored, writer, 1)
    derivation.drain(stored, writer)
    passed(stored, writer)
    now_ms, tried = _in_this_process(monkeypatch)
    _raises(monkeypatch, place, error, token)
    pause = save_check.check_now(stored, stop=threading.Event())
    told = save_check.status(stored)
    # The two saves beside it were judged in the same round.
    assert (told["commands"]["edit_note"]["asked"]["checked"], told["commands"]["edit_note"]["rows"]["checked"]) == (2, 2)
    assert (told["state"], told["ended_at_these_saves"], told["waiting"] + told["scope_sets_waiting"] > 0) == (
        save_audit.INCOMPLETE, [token], True)
    for _turn in range(60):
        assert states() == dict.fromkeys(ON, "on")
        now_ms[0] += int(pause * 1000)
        if (pause := save_check.check_now(stored, stop=threading.Event())) is None:
            break
    alone = [at for tokens, at in tried if tokens == {token}]
    assert len(alone) >= save_check.TRIES and 0 <= alone[-1] - alone[0] - save_check.TRIED_MS <= save_check.MOST_RETRY_SECONDS * 1000
    told = save_check.status(stored)
    assert (pause, told["waiting"], told["scope_sets_waiting"], told["ended_at_these_saves"]) == (None, 0, 0, [])
    assert [(each["token"], each["classes"]) for each in told["differences"]] == [(token, [save_check.CHECK_FAILED])]
    assert "could not be judged, because an error of the check itself" in told["summary"]
    assert "left other than Python would" not in told["summary"], "nothing shows that this save is wrong"
    assert states() == dict.fromkeys(ON, "on") | {command: "off"} and told["state"] == save_audit.DIFFERENT
    assert f"{command} (judge_failed" in told["summary"]
    assert f"{error.__name__} at test_save_check.py" in caplog.text and QUOTED not in caplog.text + json.dumps(told)


@pytest.mark.parametrize(("wrong", "place"), [(_other_bytes, "request"), (_page_without_a_name, "a rule of the same request")])
def test_what_was_found_wrong_counts_at_once_although_another_rule_raises(stored, writer, monkeypatch, wrong, place):  # noqa: F811
    """Catches a wrong save whose command goes on saving because another rule raised at it, and a difference that counts again
    at each try."""
    command, token, _place = wrong(stored, writer)
    now_ms, _tried = _in_this_process(monkeypatch)
    if place == "request":
        _raises(monkeypatch, place, KeyError, token)
    else:
        monkeypatch.setattr(save_audit_asked, "_without_a_rule", lambda *_given: {}[QUOTED])
    pause = save_check.check_now(stored, stop=threading.Event())
    first = save_check.status(stored)
    found = [(each["token"], each["page"], each["classes"]) for each in first["differences"]]
    assert found and (first["ended_at_these_saves"], states()[command]) == ([token], "off")
    counts = {check: figures["different"] for check, figures in first["commands"][command].items()}
    for _turn in range(60):
        now_ms[0] += int(pause * 1000)
        if (pause := save_check.check_now(stored, stop=threading.Event())) is None:
            break
        told = save_check.status(stored)
        assert (told["differences"], told["ended_at_these_saves"]) == (first["differences"], [token])
        assert {check: figures["different"] for check, figures in told["commands"][command].items()} == counts
    told = save_check.status(stored)
    assert [(each["token"], each["page"], each["classes"]) for each in told["differences"]] == [
        *found, (token, None, [save_check.CHECK_FAILED])]


def test_a_rule_that_raises_at_the_request_of_an_earlier_release_blames_no_save(stored, writer, monkeypatch):  # noqa: F811
    """Catches a command that goes off after an upgrade because the new rules cannot read what the last release asked."""
    token, _path = edited(stored, writer)
    _in_this_process(monkeypatch)
    _raises(monkeypatch, "request", KeyError, token)
    monkeypatch.setattr(save_audit, "release_ms", lambda _vault, now_ms: now_ms)
    told = checked(stored)
    assert (told["waiting"], told["ended_at_these_saves"], told["differences"], {*states().values()}) == (0, [], [], {"on"})
    assert told["commands"]["edit_note"]["asked"]["unchecked"] == {save_audit.ANOTHER_RELEASE: 1}


@pytest.mark.parametrize("place", [*PLACES, "after a difference"])
def test_a_rule_that_runs_out_of_memory_is_no_error_of_the_rule(stored, writer, monkeypatch, place):  # noqa: F811
    """Catches a check on a full machine that blames the save which it was about."""
    if place == "after a difference":
        _command, token, _place = _page_without_a_name(stored, writer)
        monkeypatch.setattr(save_audit_asked, "_without_a_rule", lambda *_given: _out_of_memory())
    else:
        token, _place = (row if place == "row" else edited)(stored, writer)
        _raises(monkeypatch, place, MemoryError, token)
    order = save_audit.Order(
        os.fspath(stored), os.fspath(connection.store_path(stored)), os.fspath(save_audit.journals_of(stored)), 0, 1 << 48,
        base_seq=0, base_head=None, pages=0, own_pages=0, seconds=60.0, first_saves=(token,), is_check=True)
    with library_scope(), pytest.raises(MemoryError):
        list(save_audit_child.check(order))


@pytest.mark.parametrize("is_seen", [False, True], ids=["until a check ends", "until its owner closes it"])
def test_three_saves_in_a_row_whose_checks_run_out_leave_the_saves_to_python(stored, writer, monkeypatch, is_seen):  # noqa: F811
    """Catches a machine on which no check can end, a core that goes on there and gives up one save after the other, and a
    hold that nobody can end and that does not say how it ends."""
    tokens = [edited(stored, writer, number)[0] for number in range(3)]
    now_ms = [save_check._now_ms()]

    def here(order, scratch, report, stop) -> None:
        try:
            _here(order, scratch, report, stop)
        except MemoryError:
            report.take({"stopped": "time"})

    monkeypatch.setattr(save_audit, "_judge", here)
    monkeypatch.setattr(save_check, "_now_ms", lambda: now_ms[0])
    with monkeypatch.context() as patch:
        _ends_at_the_journal(patch, *tokens)
        for _turn in range(80):
            now_ms[0] += int(save_check.check_now(stored, stop=threading.Event()) * 1000)
        told = save_check.status(stored)
        given_up = [each["token"] for each in told["given_up"]]
        assert (len({*given_up}), told["waiting"], {*tokens} - {*given_up}) == (2, 1, {*told["ended_at_these_saves"]})
        assert told["python_saves_until_checked"] and save_check.holds(stored) and "3 saves in a row" in told["summary"]
        assert (told["withdrawn"], told["differences"], {*states().values()}) == ({}, [], {"on"})
    third, = {*tokens} - {*given_up}
    assert told["python_saves_until_seen"] == [third] and f"`evermatter save-core seen {third}`" in told["summary"]
    assert third in save_findings.held(stored)
    if is_seen:
        save_findings.close(stored, [third])
        assert not save_check.holds(stored)  # at once, although the thread rests for some minutes
        for told in (save_check.status(stored), checked(stored)):
            assert (told["waiting"], told["ended_at_these_saves"], told["python_saves_until_seen"]) == (0, [], [])
            assert told["never_judged"][save_check.CHECK_RAN_OUT]["saves"] == 3 and not told["python_saves_until_checked"]
        assert told["commands"] == {} and save_check._read(stored)["ran_out"] == [] and not save_check.holds(stored)
        return
    # The next check that comes to its end, a week of tries later too, gives the saves back to the core.
    record = save_check._read(stored)
    record["stuck"][next(iter(record["stuck"]))]["times"] = 5_000
    save_check._write(stored, record)
    now_ms[0] += 1000 * int(save_check.MOST_RETRY_SECONDS)
    told = checked(stored)
    assert (told["waiting"], told["ended_at_these_saves"], "saves in a row" in told["summary"]) == (0, [], False)
    assert told["commands"]["edit_note"]["asked"]["checked"] == 1 and save_check._read(stored)["ran_out"] == []
    assert told["python_saves_until_seen"] == told["journals_without_a_finding"] == [] and third not in save_findings.held(stored)


@pytest.mark.parametrize("bound", ["BEHIND_MS", "BEHIND_SAVES"])
def test_the_core_makes_no_save_while_its_checks_are_behind(stored, writer, monkeypatch, bound):  # noqa: F811
    """Catches a core that goes on saving for hours while no check looks at its saves, a switch that is moved for that, and a
    core that stays off after the checks have caught up."""
    for number in range(2):
        edited(stored, writer, number)
    assert _saves_here(stored) is None
    with monkeypatch.context() as patch:
        patch.setattr(save_check, bound, 1 if bound == "BEHIND_SAVES" else -1)
        assert _saves_here(stored) == "checks_behind"  # without any thread, and before there is a record
        patch.setattr(runtime_resources, "memory_short", lambda _floor: True)
        assert save_check.check_now(stored, stop=threading.Event()) == save_check.ROOM_SECONDS
    told = save_check.status(stored)
    assert (told["waiting"], told["python_saves_until_checked"], {*states().values()}) == (2, True, {"on"})
    assert "MiB of free memory" in told["summary"] and "Python makes the saves of every command" in told["summary"]
    # Within the bounds again, but the checks have not caught up.
    assert _saves_here(stored) == "checks_behind"
    told = checked(stored)
    assert (told["waiting"], told["scope_sets_waiting"], _saves_here(stored)) == (0, 2, "checks_behind")
    derivation.drain(stored, writer)
    passed(stored, writer)
    told = checked(stored)
    assert (told["scope_sets_waiting"], told["python_saves_until_checked"], _saves_here(stored)) == (0, False, None)


def test_an_upgrade_keeps_what_waits_and_what_nothing_judged(stored, writer, monkeypatch):  # noqa: F811
    """Catches a new release under which the pages that wait for their check, and the saves that none judged, are forgotten."""
    for number in range(3):
        edited(stored, writer, number)
    save_check.check_now(stored, stop=threading.Event())
    kept = {"left": {"outcome_gone": {"saves": 2, "last": ["one", "two"]}}, "unread": {"journal_missing": 4}, "damaged_at": [7]}
    save_check._write(stored, save_check._read(stored) | kept)
    before = save_check.status(stored)
    monkeypatch.setattr(save_check, "__version__", "another release")
    save_check.check_now(stored, stop=threading.Event())
    told = save_check.status(stored)
    assert (before["scope_sets_waiting"], told["scope_sets_waiting"], told["release"]) == (3, 3, "another release")
    assert (told["never_judged"], told["saves_unread"], told["history_damaged_at"]) == (kept["left"], kept["unread"], kept["damaged_at"])
    assert before["commands"] and not told["commands"]


def test_the_judged_saves_of_several_releases_add_up(stored, writer, monkeypatch):  # noqa: F811
    """Catches a count of an operation that begins at nothing with each release, a sum that does not say which releases are in
    it, a release that came back and is counted twice, and a record that grows with every release."""
    swap, made = "edit_note replace_text", {"saves": 2, "judged": 2, "partly": 0, "different": 0}
    for number in range(2):
        edited(stored, writer, number)
    derivation.drain(stored, writer)
    passed(stored, writer)
    first = checked(stored)
    assert first["judged_by_request"] == {swap: made} and list(first["judged_by_release"]) == [save_check.__version__]
    for release in ("a later one", save_check.__version__, "a later one"):
        monkeypatch.setattr(save_check, "__version__", release)
        # Each release counts two more, as its checks would.
        save_check._write(stored, record := save_check._record(stored, save_check._now_ms()))
        assert record["requests"] == {}
        save_check._write(stored, record | {"requests": {swap: {"checked": 2}}})
    told = save_check.status(stored)
    assert told["judged_by_request"] == {swap: {**made, "saves": 8, "judged": 8}}
    assert {release: shares[swap]["judged"] for release, shares in told["judged_by_release"].items()} == {
        first["release"]: 4, "a later one": 4}
    assert f"over the releases {first['release']}, a later one: {swap} 8 equal, 0 different, 0 unjudged." in told["summary"]
    assert "2 saves of the save core were checked" in told["summary"]  # since this release began
    for number in range(save_check.KEPT_RELEASES + 2):
        monkeypatch.setattr(save_check, "__version__", f"release {number}")
        save_check._write(stored, save_check._record(stored, save_check._now_ms()) | {"requests": {swap: {"checked": 1}}})
    kept = [*save_check._read(stored)["earlier"]]
    assert len(kept) == save_check.KEPT_RELEASES and kept[-1] == f"release {save_check.KEPT_RELEASES}"


def _found_and_owed(root, writer) -> tuple[str, dict]:  # noqa: F811
    """A record with a wrong save, and with a command that is still to be withdrawn."""
    token, _path = edited(root, writer, lines=(FIRST, HEMP))
    assert checked(root)["differences"]
    record = save_check._read(root) | {"owed": ["supersede_note"], "left": {"outcome_gone": {"saves": 1, "last": ["one"]}}}
    save_check._write(root, record)
    return token, record


def test_a_damaged_item_costs_the_record_that_item_alone(stored, writer):  # noqa: F811
    """Catches one damaged entry that ends the status, that holds the core for good, or that makes the checks forget which save
    was wrong and which command they have yet to withdraw."""
    token, record = _found_and_owed(stored, writer)
    bad = {"found": [1, {"token": "x"}], "pages": [["edit_note", "x", "a.md"], ["edit_note", token]], "owed": [7], "judged": ["x"],
           "stuck": {"x": {"times": 1}, token: []}, "waiting": [None], "withdrawn": {"x": 1}, "left": {"x": {"saves": "1"}},
           "commands": {"x": {"text": {"checked": "1"}}}}
    save_check._record_path(stored).write_text(json.dumps(record | {
        name: {**each, **record[name]} if isinstance(each, dict) else [*each, *record[name]] for name, each in bad.items()}), "utf-8")
    read = save_check._read(stored)
    assert {name: read[name] for name in bad if name != "commands"} == {name: record[name] for name in bad if name != "commands"}
    assert {**read["commands"], "x": {"text": {}}} == {**record["commands"], "x": {"text": {}}} and read["dropped"] == 12
    told = save_check.status(stored)
    assert "12 damaged entries" in told["summary"] and token in {each["token"] for each in told["differences"]}
    told = checked(stored)
    assert (told["record_items_dropped"], states()["supersede_note"], told["not_withdrawn_yet"]) == (12, "off", [])
    assert token in {each["token"] for each in told["differences"]} and not told["record_begun_again"]


def test_a_record_of_an_earlier_release_keeps_what_was_found_and_what_is_owed(stored, writer, monkeypatch):  # noqa: F811
    """Catches an upgrade that adds a field to the record, and with that forgets a wrong save and leaves its command on."""
    token, record = _found_and_owed(stored, writer)
    path = save_check._record_path(stored)
    for name in record.keys() - {"schema", "found", "owed"}:
        path.write_text(json.dumps({key: each for key, each in record.items() if key != name}), "utf-8")
        read = save_check._read(stored)
        assert (read["found"], read["owed"], read["dropped"]) == (record["found"], ["supersede_note"], 0), name
        assert not read[name] and read.keys() == record.keys(), name
    since = {"ran_out", "dropped"}
    path.write_text(json.dumps({key: each for key, each in record.items() if key not in since}), "utf-8")
    monkeypatch.setattr(save_check, "__version__", "another release")
    told = checked(stored)
    assert token in {each["token"] for each in told["differences"]} and states()["supersede_note"] == "off"
    assert not told["record_begun_again"]
    # One that has nothing but its schema has judged no save.
    path.write_text('{"schema": 1}', "utf-8")
    assert save_check._unchecked(stored, save_check._read(stored), save_check._now_ms()) == [token]


@pytest.mark.parametrize("damaged", ["{", "[]", '{"schema": 0}'], ids=["no JSON", "no record", "another schema"])
def test_a_record_that_cannot_be_read_takes_every_save_of_the_release_again(stored, writer, monkeypatch, damaged):  # noqa: F811
    """Catches a damaged record that makes the saves before it look checked, and one that ends the checks for good."""
    old, _path = edited(stored, writer)
    save_audit._release_path(stored).unlink()  # another release made it
    monkeypatch.setattr(save_check, "REACH_MS", 0)
    time.sleep(0.01)
    token, _path = edited(stored, writer, 1, lines=(FIRST, HEMP))
    folder = connection.store_path(stored).with_name(save_audit.STORE_DIRNAME)
    (folder / f"{save_check.RECORD_STEM}.json").write_text(damaged, "utf-8")
    assert "cannot be read" in save_check.status(stored)["summary"]
    monkeypatch.setattr(save_check, "BEHIND_SAVES", 0)
    assert _saves_here(stored) == "checks_behind"
    told = checked(stored)
    assert ({each["token"] for each in told["differences"]}, told["waiting"], states()["edit_note"]) == ({token}, 0, "off")
    assert told["never_judged"] == {save_audit.ANOTHER_RELEASE: {"saves": 1, "last": [old]}}
    assert told["record_begun_again"] and old in told["summary"] and "began again" in told["summary"]


def test_a_save_that_commits_long_after_it_was_asked_for_is_checked(stored, writer, monkeypatch):  # noqa: F811
    """Catches a save that waited for its commit while other saves were checked, so that no check ever looks at it: its token
    is as old as the core allows."""
    rust = (Path(__file__).parents[1] / "native/read-engine/src/save/token.rs").read_text("utf-8")
    assert f"pub const FRESH_MS: u64 = {save_settle.FRESH_MS:_};" in rust
    assert not checked(stored)["differences"]
    asked = int(time.time() * 1000) - save_settle.FRESH_MS
    monkeypatch.setattr(save_audit, "release_ms", lambda _vault, _until: 0)
    monkeypatch.setattr(save_protocol, "new_token", lambda: f"{asked:012x}{uuid.uuid4().hex[12:]}")
    token, _path = edited(stored, writer, lines=(FIRST, HEMP))
    told = checked(stored)
    assert ({each["token"] for each in told["differences"]}, told["waiting"], states()["edit_note"]) == ({token}, 0, "off")


def test_a_save_whose_outcome_is_gone_before_its_check_is_counted_by_name(stored, writer, monkeypatch):  # noqa: F811
    """Catches a save that waited until the store dropped its outcome and then counts as checked."""
    token, _path = edited(stored, writer)
    with monkeypatch.context() as patch:
        patch.setattr(runtime_resources, "memory_short", lambda _floor: True)
        save_check.check_now(stored, stop=threading.Event())
    spoil(writer, ("DELETE FROM store_meta WHERE key = ?", (save_settle.RESULT + token,)))
    told = checked(stored)
    assert (told["waiting"], told["never_judged"]) == (0, {"outcome_gone": {"saves": 1, "last": [token]}})
    assert told["state"] != save_audit.EQUAL and token in told["summary"]


def test_a_turn_that_raises_keeps_its_cause_and_the_thread(stored, writer, monkeypatch):  # noqa: F811
    """Catches a full disk that ends the thread of the checks, and a status that then blames the memory."""
    edited(stored, writer)
    turns, again = [], threading.Event()

    def turn(_vault: Path, *, stop: threading.Event) -> None:
        turns.append(stop)
        if len(turns) == 1:
            raise OSError(errno.ENOSPC, "no space")
        again.set()

    monkeypatch.setattr(save_check, "check_now", turn)
    monkeypatch.setattr(save_check, "GATHER_SECONDS", 0.0)
    monkeypatch.setattr(save_check, "RETRY_SECONDS", 0.0)
    save_check.start(stored)
    try:
        assert again.wait(60)
        told = save_check.status(stored)
    finally:
        save_check.stop(30)
    assert told["waiting"] == 1 and "disk that holds the store is full" in told["waits_because"]


def test_a_high_share_without_a_judgement_is_shown_and_withdraws_nothing(stored, writer, monkeypatch):  # noqa: F811
    """Catches a status that calls a command clean of which the checks could judge almost nothing."""
    monkeypatch.setattr(save_audit, "TELLING_SAVES", 2)
    for number in range(2):
        edited(stored, writer, number, args={"action": "append"})
    told = checked(stored)
    assert told["commands"]["edit_note"]["asked"]["unchecked"] == {"no_rule_for_append": 2}
    assert (told["mostly_unjudged"], told["withdrawn"], states()["edit_note"]) == (["edit_note"], {}, "on")
    assert "Fewer than half of the saves of edit_note" in told["summary"]


def test_a_page_whose_rows_wait_blames_no_save(stored, writer):  # noqa: F811
    """Catches a right save that is called wrong because another page still had, in rows that wait to be made, the title that
    the request names. The daily audit makes these rows first; the check comes before them."""
    late, title = "Knowledge Base/Notes/Late.md", "Bell log 0"
    commit(writer, "create_note", late, as_its_own(title, page(LINES, KEPT.format(identity=short_named(9)))))
    path, identity = "Knowledge Base/Notes/Bell 0.md", short_named(0)
    commit(writer, "create_note", path, as_its_own(title, page(LINES, KEPT.format(identity=identity))))
    derivation.drain(stored, writer)
    commit(writer, "edit_note", late, as_its_own("Another title", page(LINES, KEPT.format(identity=short_named(9)))))
    core_save(stored, writer, "edit_note", path, as_its_own(title, page(RIGHT["edit_note"], STAMPED["edit_note"].format(identity=identity))),
              args={**SWAP, "note": title})
    told = checked(stored)
    assert (told["differences"], told["waiting"], states()["edit_note"]) == ([], 0, "on")


@pytest.mark.parametrize("is_repaired", [True, False], ids=["the store went on", "the save is wrong"])
def test_only_the_second_look_at_a_save_counts(stored, writer, monkeypatch, is_repaired):  # noqa: F811
    """Catches a right save that another commit made look wrong for a moment, and a wrong one that the second look forgives."""
    token, path = edited(stored, writer)
    change = "UPDATE store_pages SET body = CAST(replace(CAST(body AS TEXT), ?, ?) AS BLOB) WHERE path = ?"
    spoil(writer, (change, ("third", "fourth", path)))
    looks = []

    def between(seconds: float) -> None:
        looks.append(seconds)
        if is_repaired:
            spoil(writer, (change, ("fourth", "third", path)))

    monkeypatch.setattr(save_audit_child, "time", SimpleNamespace(monotonic=time.monotonic, sleep=between))
    order = save_audit.Order(
        os.fspath(stored), os.fspath(connection.store_path(stored)), os.fspath(save_audit.journals_of(stored)), 0, 1 << 48,
        base_seq=0, base_head=None, pages=0, own_pages=0, seconds=60.0, first_saves=(token,), is_check=True)
    with library_scope():
        lines = [*save_audit_child.check(order)]
    assert looks == [save_audit_child.LOOK_AGAIN_SECONDS]
    assert bool([line for line in lines if line.get("classes")]) is not is_repaired
    assert [line["read"] for line in lines if "read" in line] == [token] and lines[-1] == {"end": True}


def test_each_suspect_is_looked_at_again_before_the_next_save(stored, writer, monkeypatch):  # noqa: F811
    """Catches a burst in which the second look at the first save comes after so many others that a later save has changed what
    the look needs."""
    tokens = [edited(stored, writer, number, lines=(FIRST, HEMP) if number < 2 else RIGHT["edit_note"])[0] for number in range(3)]
    told: list[object] = []
    monkeypatch.setattr(save_audit_child, "time", SimpleNamespace(monotonic=time.monotonic, sleep=told.append))
    order = save_audit.Order(
        os.fspath(stored), os.fspath(connection.store_path(stored)), os.fspath(save_audit.journals_of(stored)), 0, 1 << 48,
        base_seq=0, base_head=None, pages=0, own_pages=0, seconds=60.0, first_saves=tuple(tokens), is_check=True)
    with library_scope():
        for line in save_audit_child.check(order):
            told += [line["read"]] if "read" in line else []
    look = save_audit_child.LOOK_AGAIN_SECONDS
    assert told == [look, tokens[0], look, tokens[1], tokens[2]]


# --- when it runs -----------------------------------------------------------------------------


def test_a_machine_without_memory_starts_no_check_and_the_saves_wait(stored, writer, monkeypatch):  # noqa: F811
    """Catches a check that takes the last memory from the service, and a save that is forgotten because no check ran."""
    edited(stored, writer, lines=(FIRST, HEMP))
    judge, asked = save_audit.judge, []
    monkeypatch.setattr(save_audit, "judge", lambda *_a, **_k: pytest.fail("a process started without memory for it"))
    monkeypatch.setattr(runtime_resources, "memory_short", lambda floor: asked.append(floor) or True)
    assert save_check.check_now(stored, stop=threading.Event()) == save_check.ROOM_SECONDS
    assert asked == [save_audit.MEMORY_BYTES]
    monkeypatch.setattr(runtime_resources, "memory_short", lambda _floor: None)  # a host that does not say how much it has
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: True)
    assert save_check.check_now(stored, stop=threading.Event()) == save_check.ROOM_SECONDS
    # Memory that gets short during a check ends the check, and the save waits on.
    monkeypatch.setattr(save_audit, "judge", judge)
    stalls = iter((False, True))
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: next(stalls, True))
    assert save_check.check_now(stored, stop=threading.Event()) == save_check.RETRY_SECONDS
    told = save_check.status(stored)
    assert (told["state"], told["waiting"], told["commands"], states()["edit_note"]) == (save_audit.INCOMPLETE, 1, {}, "on")
    assert "1 saves wait for their check" in told["summary"]

    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: False)
    assert (checked(stored)["waiting"], states()["edit_note"]) == (0, "off")


def test_a_switch_that_cannot_be_written_is_tried_until_it_is_off(stored, writer):  # noqa: F811
    """Catches a wrong core that stays on because the config file was locked or damaged at the one moment of the check."""
    edited(stored, writer, lines=(FIRST, HEMP))
    derivation.drain(stored, writer)
    passed(stored, writer)  # else the page waits for its scope set, and the check comes again for that
    sound = mode.config_path().read_text("utf-8")
    mode.config_path().write_text("{", "utf-8")
    assert save_check.check_now(stored, stop=threading.Event()) == save_check.RETRY_SECONDS
    told = save_check.status(stored)
    assert (told["not_withdrawn_yet"], told["withdrawn"]) == (["edit_note"], {})
    assert "edit_note could not be turned off yet" in told["summary"]
    mode.config_path().write_text(sound, "utf-8")
    assert states()["edit_note"] == "on"
    assert save_check.holds(stored)  # Python makes the next save, although the switch still says otherwise
    # Nothing but the record on disk says what is owed, as after a restart.
    assert save_check.check_now(stored, stop=threading.Event()) is None
    told = save_check.status(stored)
    assert (states()["edit_note"], told["not_withdrawn_yet"], [*told["withdrawn"]]) == ("off", [], ["edit_note"])
    assert not save_check.holds(stored)


def test_a_commit_wakes_the_check_and_does_not_wait_for_it(stored, monkeypatch):  # noqa: F811
    """Catches a check that a save waits for, and a save that no thread hears of until the service starts again."""
    turns, idles, began, may_end = [], threading.Event(), threading.Event(), threading.Event()

    def turn(vault_root: Path, *, stop: threading.Event) -> None:
        turns.append(vault_root)
        idles.set()
        if len(turns) > 1:
            began.set()
            may_end.wait(60)

    monkeypatch.setattr(save_check, "check_now", turn)
    monkeypatch.setattr(save_check, "GATHER_SECONDS", 0.0)
    monkeypatch.setattr(save_door, "_follow", lambda *_: {"path": GAMMA})
    thread = save_check.start(stored)
    try:
        assert save_check.start(stored) is thread and idles.wait(60)  # the first turn, for the saves before this start
        # The reply comes while the check that the save asked for still runs, or before it began.
        assert save_door.follow_saved(stored, None) == {"path": GAMMA}
        assert not may_end.is_set() and began.wait(60)
        assert {*turns} == {stored.resolve()}
    finally:
        may_end.set()
        save_check.stop(30)
    assert not thread.is_alive()
    monkeypatch.setenv(save_audit.SETTING, "off")
    assert save_check.start(stored) is None and save_check.status(stored)["state"] == save_audit.OFF


def _save_and_die(environment: dict[str, str], root: Path) -> None:
    """A service that commits a wrong save of the core and ends when its check is about to start the process."""
    os.environ.clear()
    os.environ.update(environment)
    connection.wal_reset_fixed = lambda *_: True
    media_brakes.short_of_memory = runtime_resources.memory_short = lambda *_: False
    save_audit._judge = lambda *_: kill_self()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        edited(root, CollectionWriter(root, handle), lines=(FIRST, HEMP))
        save_check.start(root).join(120)


def test_a_service_that_ends_between_a_commit_and_its_check_checks_the_save_later(stored, monkeypatch):  # noqa: F811
    """Catches a wrong save that nobody looks at because the service was killed in the seconds between the commit and the
    check, so that the core goes on after the restart."""
    child = multiprocessing.get_context("spawn").Process(target=_save_and_die, args=(dict(os.environ), stored))
    child.start()
    child.join(180)
    assert child.exitcode == KILLED, "the service must end when the check starts"
    folder = connection.store_path(stored).with_name(save_audit.STORE_DIRNAME)
    assert [*folder.glob(f"{save_check.SCRATCH}*")], "the killed check leaves its folder"

    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True):  # the service that starts again
        (key,), = rows(stored, "SELECT key FROM store_meta WHERE key LIKE ?", f"{save_settle.RESULT}%")
        told = save_check.status(stored)
        assert (told["waiting"], told["differences"], states()["edit_note"]) == (1, [], "on")
        assert "1 saves wait for their check" in told["summary"]
        save_check.start(stored)
        try:
            ends = time.monotonic() + 180
            while states()["edit_note"] == "on" and time.monotonic() < ends:
                time.sleep(0.1)
        finally:
            save_check.stop(30)
        told = save_check.status(stored)
    assert (states()["edit_note"], told["waiting"]) == ("off", 0)
    assert {each["token"] for each in told["differences"]} == {key.removeprefix(save_settle.RESULT)}
    assert not [*folder.glob(f"{save_check.SCRATCH}*")] and connection.store_path(stored).is_file()


@pytest.mark.parametrize(("database", "is_refused"), [
    ("file:/invented/store.db?mode=ro", False), ("file:/invented/store.db?immutable=1", False), (":memory:", False), ("", False),
    ("file:/invented/store.db?mode=rw", True), ("file:/invented/store.db", True), ("/invented/store.db", True),
])
def test_a_check_opens_no_database_for_writing(database, is_refused):
    """Catches a rule that writes, one day, to the live store which it judges."""
    if is_refused:
        with pytest.raises(PermissionError):
            save_audit_child._refuse_writers("sqlite3.connect", (database,))
    else:
        save_audit_child._refuse_writers("sqlite3.connect", (database,))
    save_audit_child._refuse_writers("open", (database, "w", 0))


@pytest.mark.parametrize("is_check", [True, False], ids=["a check", "the daily audit"])
def test_the_process_of_a_check_starts_with_that_rule(stored, tmp_path, is_check):  # noqa: F811
    """Catches a process that never sets the rule up, so that nothing keeps a check from writing to the live store."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    order = save_audit.Order(
        os.fspath(stored), os.fspath(save_check._linked(stored, scratch)), "", 0, 1 << 48,
        base_seq=0, base_head=None, pages=0, own_pages=0, seconds=60.0, is_check=is_check)
    program = ("import sqlite3; from evermatter import save_audit_child as child; "
               "child.check = child.audit = lambda order: [{'opened': bool(sqlite3.connect(order.store))}]; child.main()")
    ended = subprocess.run(  # noqa: S603 - fixed interpreter and program
        [sys.executable, "-P", "-c", program], input=json.dumps(vars(order)) + "\n", text=True, capture_output=True, timeout=300,
        env={**os.environ, "EVERMATTER_STATE_ROOT": os.fspath(scratch)}, check=False)
    assert ("PermissionError at save_audit_child.py:" in ended.stderr, "opened" in ended.stdout) == (is_check, not is_check), ended.stderr
