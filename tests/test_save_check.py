"""The check of each save right after its commit: a wrong save turns its command off, and nothing else does.

The store's own writer stands in for the core, as in `test_save_audit`. The rules themselves are tested there and in
`test_save_audit_asked`; these tests hold what the check does with what the rules say.
"""

from __future__ import annotations

import errno
import json
import multiprocessing
import os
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
from test_save_audit_scopes import governed, passed  # noqa: F401
from test_save_audit_scopes import page as titled
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import (
    media_brakes,
    mode,
    runtime_resources,
    save_audit,
    save_audit_child,
    save_audit_scopes,
    save_check,
    save_door,
    save_route,
    save_settle,
    structured_collections,
)
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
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


@pytest.mark.parametrize(("statement", "found"), [
    pytest.param("UPDATE page_scope_set SET scope_set_id = (SELECT scope_set_id FROM scope_set WHERE scope_ids = '[]') WHERE path = ?",
                 "scope_set.scope_ids:value", id="open to all"),
    pytest.param("DELETE FROM page_scope_set WHERE path = ?", "page_scope_set:missing", id="a lost row"),
    pytest.param(None, None, id="a right one"),
])
def test_a_wrong_scope_set_turns_its_command_off_once_it_is_made(governed, writer, statement, found):  # noqa: F811
    """Catches a core that shows a private page to other readers for a day, because only the daily audit asks who may read it,
    and a check that blames a save whose scope set has yet to be made."""
    save_route.switch(["create_note"], "on")
    commit(writer, "a save of Python", SIGMA, titled("Sigma log", "The rain table."))
    token = core_save(governed, writer, "create_note", GAMMA, titled("Gamma log", "The tide table.", "sensitivity: [health]\n"))
    told = checked(governed)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (1, [], "on")
    derivation.drain(governed, writer)
    passed(governed, writer)
    if statement is not None:
        spoil(writer, (statement, (GAMMA,)))
    told = checked(governed)
    assert [(each["token"], each["page"], each["classes"]) for each in told["differences"]] == ([(token, GAMMA, [found])] if found else [])
    assert (told["scope_sets_waiting"], save_route.state("create_note")) == (0, "off" if found else "on")
    assert told["commands"]["create_note"]["rows"]["checked"] == 1


def test_a_scope_set_that_is_never_made_is_counted_by_name(stored, writer, monkeypatch):  # noqa: F811
    """Catches a check that starts a process for the same page without an end, and one that calls that page equal."""
    edited(stored, writer)
    monkeypatch.setattr(save_check, "SCOPES_MS", 0)
    told = checked(stored)
    assert (told["scope_sets_waiting"], told["differences"], states()["edit_note"]) == (0, [], "on")
    assert told["commands"]["edit_note"]["rows"]["unchecked"] == {save_audit_scopes.WAITS: 1}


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
    assert held(stored) == before
    # A command that its owner switches on again stays on: the same save is not judged twice, and its finding is closed.
    save_route.switch([command], "on")
    told = checked(stored)
    assert (told["differences"], told["withdrawn"], states()[command]) == ([], {}, "on")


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
        "edit_note": (1, 1), "supersede_note": (1, 1), "add_record": (1, 1)}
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


@pytest.mark.parametrize(("reason", "ends", "stuck"), [
    ("failed", lambda patch: patch.setattr(save_check, "_linked", lambda _vault, scratch: scratch / "nowhere"), 0),
    ("time", lambda patch: patch.setattr(save_audit, "CHECK_SECONDS", 0.0), 1),
    ("memory", lambda patch: patch.setattr(
        save_audit, "_judge", lambda _order, _scratch, report, _stop: report.take({"stopped": "memory"})), 0),
], ids=lambda case: case if isinstance(case, str) else "")
def test_a_check_that_does_not_end_leaves_its_saves_waiting(stored, writer, monkeypatch, reason, ends, stuck):  # noqa: F811
    """Catches a check that gives a save up which it could not judge, one that takes a command away because the check itself
    failed, and one that starts a process for the same save again and again."""
    tokens = [edited(stored, writer, number, lines=(FIRST, HEMP))[0] for number in range(2)]
    with monkeypatch.context() as patch:
        ends(patch)
        pauses = [save_check.check_now(stored, stop=threading.Event()) for _ in range(5)]
        told = save_check.status(stored)
    assert pauses == [save_check.RETRY_SECONDS * times for times in (1, 2, 4, 8, 8)]
    assert (told["state"], told["waiting"], told["commands"], told["differences"], told["withdrawn"]) == (
        save_audit.INCOMPLETE, 2, {}, [], {})
    assert len(told["ended_at_these_saves"]) == 2 * stuck
    assert "5 times in a row" in told["waits_because"] and told["waits_because"] in told["summary"]
    assert "No difference was found" not in told["summary"] and {*states().values()} == {"on"}
    folder = connection.store_path(stored).with_name(save_audit.STORE_DIRNAME)
    assert not [*folder.glob(f"{save_check.SCRATCH}*")]
    # Once a check comes to its end again, both saves are judged.
    told = checked(stored)
    assert ({each["token"] for each in told["differences"]}, told["waiting"], states()["edit_note"]) == ({*tokens}, 0, "off")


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
    assert (told["waiting"], told["python_saves_until_checked"], _saves_here(stored)) == (0, False, None)


def test_a_record_that_cannot_be_read_takes_every_save_of_the_release_again(stored, writer, monkeypatch):  # noqa: F811
    """Catches a damaged record that makes the saves before it look checked, and one that ends the checks for good."""
    old, _path = edited(stored, writer)
    save_audit._release_path(stored).unlink()  # another release made it
    monkeypatch.setattr(save_check, "REACH_MS", 0)
    time.sleep(0.01)
    token, _path = edited(stored, writer, 1, lines=(FIRST, HEMP))
    folder = connection.store_path(stored).with_name(save_audit.STORE_DIRNAME)
    (folder / f"{save_check.RECORD_STEM}.json").write_text("{", "utf-8")
    assert "cannot be read" in save_check.status(stored)["summary"]
    monkeypatch.setattr(save_check, "BEHIND_SAVES", 0)
    assert _saves_here(stored) == "checks_behind"
    told = checked(stored)
    assert ({each["token"] for each in told["differences"]}, told["waiting"], states()["edit_note"]) == ({token}, 0, "off")
    assert told["never_judged"] == {save_audit.ANOTHER_RELEASE: {"saves": 1, "last": [old]}}
    assert told["record_begun_again"] and old in told["summary"] and "began again" in told["summary"]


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
    # Nothing but the record on disk says what is owed, as after a restart.
    assert save_check.check_now(stored, stop=threading.Event()) is None
    told = save_check.status(stored)
    assert (states()["edit_note"], told["not_withdrawn_yet"], [*told["withdrawn"]]) == ("off", [], ["edit_note"])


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
def test_the_process_of_a_check_opens_no_database_for_writing(database, is_refused):
    """Catches a rule that writes, one day, to the live store which it judges."""
    if is_refused:
        with pytest.raises(PermissionError):
            save_audit_child._refuse_writers("sqlite3.connect", (database,))
    else:
        save_audit_child._refuse_writers("sqlite3.connect", (database,))
    save_audit_child._refuse_writers("open", (database, "w", 0))
