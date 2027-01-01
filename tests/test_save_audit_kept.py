"""What the daily audit says about a store that is older than its record, a save that it saw before, and what it cannot read.

The store's own writer stands in for the core, as in `test_save_audit`. Each fault is made on purpose, one at a time.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_collection_store_writer import CID, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import (
    ALPHA,
    BETA,
    BINNED,
    DELTA,
    GAMMA,
    KEY,
    MOORINGS,
    MOORINGS_ID,
    OMEGA,
    SIGMA,
    _kept,
    body,
    commit,
    core_save,
    held,
    moved_save,
    room,  # noqa: F401
    row_save,
    spoil,
)
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import (
    private_state,
    save_audit,
    save_audit_kept,
    save_audit_saves,
    save_protocol,
    save_settle,
)
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import derivation, write

pytestmark = pytest.mark.timeout(600)

DAY = 86_400.0


@pytest.fixture
def clock(monkeypatch):
    """The audit's own clock, a minute ahead, so that every save made so far has settled."""
    class Clock:
        ahead = 60.05

    class Time:
        monotonic = staticmethod(time.monotonic)
        time_ns = staticmethod(time.time_ns)  # of the release's note, which belongs to the saves

        @staticmethod
        def time() -> float:
            return time.time() + Clock.ahead

    monkeypatch.setattr(save_audit, "time", Time)
    return Clock


def night(root: Path) -> dict:
    made = save_audit.audit_now(root, stop=threading.Event())
    # A save of the next moment would else lie before the end of this audit's window.
    time.sleep(min(1.0, max(0.0, made["until_ms"] / 1000 - time.time())) + 0.01)
    print(json.dumps(made, indent=1))
    return made


def journals(root: Path) -> Path:
    return connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)


def set_result(writer, token: str, value: str) -> None:  # noqa: F811
    spoil(writer, ("UPDATE store_meta SET value = ? WHERE key = ?", (value, save_settle.RESULT + token)))


def copied(root: Path, target: Path) -> None:
    with closing(connection.open_reader(connection.store_path(root))) as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)


def replaced(root: Path, older: Path) -> None:
    """Put ``older`` in the place of the store, as an owner does with a restored file while the service rests."""
    path = connection.store_path(root)
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    shutil.copyfile(older, path)


def opened(root: Path):
    return connection.open_writer(connection.store_path(root), lease_check=lambda: True)


# --- 1: an older copy ---------------------------------------------------------------------------


@pytest.mark.parametrize(("journals_stay", "is_seen", "grows", "why"), [
    pytest.param(True, True, False, ["revision_fell", "trail_replaced", "journal_ahead"], id="the store file alone"),
    pytest.param(False, True, False, ["revision_fell", "trail_replaced"], id="without its journals"),
    pytest.param(False, True, True, ["trail_replaced"], id="grown past the old revision since"),
    pytest.param(True, False, False, ["journal_ahead"], id="without the audit's record"),
])
def test_a_store_that_an_older_copy_replaced_is_reported(stored, tmp_path, clock, journals_stay, is_seen, grows, why):  # noqa: F811
    """Catches a store that lost its newest pages with their trail and their results, and reads as a sound one."""
    older = tmp_path / "older.sqlite"
    with opened(stored) as handle:
        writer = CollectionWriter(stored, handle)  # noqa: F811
        core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
        copied(stored, older)
        core_save(stored, writer, "edit_note", GAMMA, body("Gamma log", "The wind table."))
        core_save(stored, writer, "edit_note", GAMMA, body("Gamma log", "The rain table."))
        derivation.drain(stored, writer)
    first = night(stored)
    assert (first["state"], first["store"]["store"]) == (save_audit.REQUESTS_UNJUDGED, save_audit.AGE_FIRST)
    replaced(stored, older)
    if not journals_stay:
        shutil.rmtree(journals(stored))
    if not is_seen:
        shutil.rmtree(connection.store_path(stored).with_name(save_audit.STORE_DIRNAME))
    if grows:
        with opened(stored) as handle:
            writer = CollectionWriter(stored, handle)  # noqa: F811
            for text in ("fog", "hail", "snow", "sleet"):
                commit(writer, "a save of Python", SIGMA, body("Sigma log", f"The keeper logs {text}."))
            derivation.drain(stored, writer)
    made = night(stored)
    assert (made["state"], made["store"]["store"], made["store"]["why"]) == (save_audit.DIFFERENT, save_audit.AGE_PUT_BACK, why)
    assert made["store"]["lost"] == (2 if journals_stay else 0)
    # The next night starts from the older store. A journal ahead of it still tells, and the status keeps the finding.
    assert night(stored)["store"]["why"] == (["journal_ahead"] if journals_stay else [])
    assert "put back from an older copy" in save_audit.status(stored)["summary"]


def test_a_journal_without_an_outcome_is_a_possible_lost_save(stored, writer, clock):  # noqa: F811
    """Catches a lost save that nothing else shows, and one that is called lost though its door settled it."""
    folder = journals(stored)
    folder.mkdir(mode=0o700)
    killed, settled = save_protocol.new_token(), save_protocol.new_token()
    for token in (killed, settled):
        (folder / f"{token}.jsonl").write_text(json.dumps({"token": token, "command": "edit_note", "args": {}}) + "\n", "utf-8")
    spoil(writer, ("INSERT INTO store_meta(key, value) VALUES (?, ?)", (save_settle.OUTCOME + settled, save_settle.CANCELLED)))
    made = night(stored)
    assert (made["state"], made["store"]["lost"]) == (save_audit.INCOMPLETE, 1)
    assert [(each["check"], each["token"]) for each in made["examples"]] == [("outcome_missing", killed)]
    assert "may be lost" in save_audit.status(stored)["summary"]


# --- 2: what an earlier night found sound -------------------------------------------------------


def _doubled(path: str) -> tuple[str, tuple[str, ...]]:
    return ("INSERT INTO store_pages SELECT 'Knowledge Base/Notes/Gamma twin.md', body, sha256, size, frontmatter_json, "
            "revision, mtime_ns FROM store_pages WHERE path = ?", (path,))


@pytest.mark.parametrize(("statement", "arguments", "found"), [
    pytest.param("UPDATE store_pages SET body = CAST(replace(CAST(body AS TEXT), 'tide', 'tile') AS BLOB) WHERE path = ?", (GAMMA,),
                 "store_pages.body:value", id="a byte in a page"),
    pytest.param("UPDATE store_pages SET sha256 = ? WHERE path = ?", ("0" * 64, GAMMA), "store_pages.sha256:value", id="a wrong hash"),
    pytest.param("DELETE FROM store_pages WHERE path = ?", (GAMMA,), "store_pages:missing", id="a lost page"),
    pytest.param("UPDATE store_pages SET revision = revision - 1 WHERE path = ?", (GAMMA,), "store_pages.revision:value",
                 id="a page of another revision"),
])
def test_a_page_that_is_spoiled_after_its_first_audit_is_reported(stored, writer, clock, statement, arguments, found):  # noqa: F811
    """Catches an audit that looks at a save once and never again."""
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    derivation.drain(stored, writer)
    assert night(stored)["state"] == save_audit.REQUESTS_UNJUDGED
    spoil(writer, (statement, arguments))
    before = held(stored)
    made = night(stored)
    assert (made["state"], made["kept"]["classes"], made["commands"]) == (save_audit.DIFFERENT, {found: 1}, {})
    assert held(stored).items() >= {path: sha for path, sha in before.items()}.items()
    said = save_audit.status(stored)
    assert "do not match their own history" in said["summary"] and "Gamma" not in json.dumps(said)
    # A later change that leaves the page sound again takes the difference away.
    commit(writer, "a repair", GAMMA, body("Gamma log", "The mended table."))
    assert not night(stored)["kept"]["different"]


def test_a_lost_entry_of_the_trail_is_reported(stored, writer, clock):  # noqa: F811
    """Catches a page whose history no longer holds the save that made it."""
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    commit(writer, "a save of Python", SIGMA, body("Sigma log", "The rain table."))
    derivation.drain(stored, writer)
    assert night(stored)["state"] == save_audit.REQUESTS_UNJUDGED
    guard = "store_audit_append_only_delete"
    (guarded,), = rows(stored, "SELECT sql FROM sqlite_master WHERE name = ?", guard)
    spoil(writer, (f"DROP TRIGGER {guard}", ()), ("DELETE FROM store_audit WHERE path = ?", (GAMMA,)), (guarded, ()))
    made = night(stored)
    assert (made["state"], made["kept"]["classes"]) == (save_audit.DIFFERENT, {"store_audit:missing": 1})


@pytest.mark.parametrize(("statement", "found"), [
    pytest.param("UPDATE item_rows SET retracted_txn = updated_txn WHERE item_key = ? AND collection_id = ?",
                 {"items": 1, "item_rows.natural_key": 1}, id="a lost row"),
    pytest.param("UPDATE item_rows SET row_version = row_version - 1 WHERE item_key = ? AND collection_id = ?", {"items": 1},
                 id="an old version"),
])
def test_a_row_that_is_lost_after_its_first_audit_is_reported(stored, writer, clock, statement, found):  # noqa: F811
    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    while writer.migrate_typed_encoding(MOORINGS_ID) == "building":
        pass
    row_save(stored, writer, "add_record", KEY, "The pilot boat")
    (version,), = rows(stored, "SELECT row_version FROM item_rows WHERE item_key = ? AND collection_id = ?", KEY, MOORINGS_ID)
    sound = night(stored)
    assert (sound["state"], sound["commands"]["add_record"]["rows"]["checked"]) == (save_audit.EQUAL, 1), version
    spoil(writer, (statement, (KEY, MOORINGS_ID)))
    made = night(stored)
    assert (made["state"], made["kept"]["classes"], made["commands"]) == (save_audit.DIFFERENT, found, {})


def test_a_later_change_of_someone_else_is_no_fault(stored, writer, clock):  # noqa: F811
    """Catches an audit that blames the core for a page that Python edited, moved or removed, or that a person did."""
    for path in (GAMMA, DELTA, OMEGA, ALPHA):
        core_save(stored, writer, "create_note", path, body("A log", f"The table of {path}."))
    derivation.drain(stored, writer)
    assert night(stored)["state"] == save_audit.REQUESTS_UNJUDGED
    write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "an outside edit", puts=(write.PagePut(GAMMA, b"# Mine\n"),)))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "a removal", deletes=(write.PageDelete(DELTA),)))
    moved = "Knowledge Base/Notes/Moved log.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "a move", moves=(write.PageMove(OMEGA, moved),)))
    made = night(stored)
    assert (made["state"], made["kept"]["checked"], made["kept"]["different"]) == (save_audit.NO_SAVES, 4, 0)
    # A page is followed to where it was moved, and a removed page that stands again is one.
    spoil(writer, ("DELETE FROM store_pages WHERE path = ?", (moved,)))
    assert night(stored)["kept"]["classes"] == {"store_pages:missing": 1}
    spoil(writer, ("UPDATE store_pages SET path = ? WHERE path = ?", (DELTA, SIGMA)) if rows(
        stored, "SELECT 1 FROM store_pages WHERE path = ?", SIGMA) else (
        "INSERT INTO store_pages SELECT ?, body, sha256, size, frontmatter_json, revision, mtime_ns FROM store_pages WHERE path = ?",
        (DELTA, GAMMA)))
    assert night(stored)["kept"]["classes"] == {"store_pages:extra": 1, "store_pages:missing": 1}


def test_a_page_that_the_core_changed_without_naming_it_is_reported(stored, writer, clock):  # noqa: F811
    """Catches a page that no reader of the save hears of: one with its entry in the trail, and a doubled one without."""
    paths = (GAMMA, DELTA)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "create_note", puts=tuple(
        write.PagePut(path, body("A log", f"The tide table of {path}.")) for path in paths)))
    (revision,), = rows(stored, "SELECT max(revision) FROM store_audit")
    token = save_protocol.new_token()
    result = {"terminal": {"path": GAMMA}, "intents": [{"wrote": [GAMMA], "created": [GAMMA]}], "revision": revision}
    spoil(writer, ("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
        save_settle.OUTCOME + token, save_settle.SAVED, save_settle.RESULT + token, json.dumps(result))))
    journals(stored).mkdir(mode=0o700)
    (journals(stored) / f"{token}.jsonl").write_text(json.dumps({"token": token, "command": "create_note", "args": {}}) + "\n", "utf-8")
    derivation.drain(stored, writer)
    made = night(stored)
    assert (made["state"], made["commands"]["create_note"]["text"]["classes"]) == (save_audit.DIFFERENT, {"unnamed": 1})
    assert not (made["python"] or {}).get("rows", {}).get("checked"), "the core's own page vouches for the core"
    set_result(writer, token, json.dumps({**result, "intents": [{"wrote": list(paths), "created": list(paths)}]}))
    assert night(stored)["state"] == save_audit.NO_SAVES
    spoil(writer, _doubled(GAMMA))
    made = night(stored)
    assert (made["state"], made["commands"]["create_note"]["text"]["classes"]) == (save_audit.DIFFERENT, {"unnamed": 1})


FILE, BESIDE = GAMMA.removesuffix(".md") + ".csv", GAMMA.removesuffix(".md") + ".csv.md"


def _filed(stored, writer, *others: str, journal: str | None = None) -> str:  # noqa: F811
    """One save of the core that places ``FILE`` with its page, and ``others`` with none."""
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "save_source",
        puts=(write.PagePut(BESIDE, body("A log", "The tide table.").replace(b"---\n", f"---\nevidence_file: {FILE}\n".encode(), 1)),),
        binaries=(write.BinaryRecord(FILE, "a" * 64, 9), *(write.BinaryRecord(other, "b" * 64, 9) for other in others))))
    (revision,), = rows(stored, "SELECT max(revision) FROM store_audit")
    token = save_protocol.new_token()
    result = {"terminal": {"path": None}, "intents": [{"wrote": [BESIDE], "created": [BESIDE]}], "revision": revision}
    spoil(writer, ("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
        save_settle.OUTCOME + token, save_settle.SAVED, save_settle.RESULT + token, json.dumps(result))))
    if journal is not None:
        journals(stored).mkdir(exist_ok=True)
        lines = ({"token": token, "command": "save_source", "args": {}}, {"original": FILE, "sha256": journal})
        (journals(stored) / f"{token}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    derivation.drain(stored, writer)
    return token


def test_a_file_is_named_by_the_page_beside_it(stored, writer, clock):  # noqa: F811
    """Catches an audit that takes each file of a save for an unnamed page, and one that lets every file pass."""
    other = DELTA.removesuffix(".md") + ".csv"
    _filed(stored, writer, other)
    assert [example["page"] for example in night(stored)["examples"] if "unnamed" in example["classes"]] == [other]


@pytest.mark.parametrize(("journal", "found"), [("a" * 64, []), (None, []), ("c" * 64, [FILE])], ids=["sound", "no journal", "other"])
def test_a_file_is_judged_by_the_hash_that_its_save_states(stored, writer, clock, journal, found):  # noqa: F811
    """Catches an audit that calls a sound file wrong where the journal is lost, and one that passes another file."""
    _filed(stored, writer, journal=journal)
    # A lost journal is an example of its own, which names no page.
    assert [example["page"] for example in night(stored)["examples"] if example["page"]] == found


@pytest.mark.parametrize(("statement", "found"), [
    ("DELETE FROM store_binaries WHERE path = ?", "store_binaries:missing"),
    (f"UPDATE store_binaries SET sha256 = '{'d' * 64}' WHERE path = ?", "store_binaries.sha256:value"),
])
def test_a_file_that_is_lost_after_its_first_audit_is_reported(stored, writer, clock, statement, found):  # noqa: F811
    """Catches a nightly look that follows a save by its pages alone and never misses the file beside one."""
    _filed(stored, writer, journal="a" * 64)
    assert night(stored)["examples"] == []
    spoil(writer, (statement, (FILE,)))
    clock.ahead += 86_400
    assert [(example["page"], example["classes"]) for example in night(stored)["examples"]] == [(FILE, [found])]


def test_a_file_that_the_trail_lost_too_is_reported(stored, writer, clock):  # noqa: F811
    """Catches a nightly look that finds a file only by the rows whose loss it is there to see, and one that blames a save
    which edited the page beside a file for a file that it did not place."""
    token = _filed(stored, writer, journal="a" * 64)
    assert night(stored)["examples"] == []
    spoil(writer, ("DELETE FROM store_binaries WHERE path = ?", (FILE,)))
    # The store lets no one take a row from its trail, so the guard goes and comes back.
    ((guard, made),) = rows(stored, "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'store_audit' "
                                    "AND sql LIKE '%BEFORE DELETE%'")
    spoil(writer, (f"DROP TRIGGER {guard}", ()), ("DELETE FROM store_audit WHERE path = ?", (FILE,)), (made, ()))
    clock.ahead += 86_400
    assert [(example["page"], example["classes"]) for example in night(stored)["examples"]] == [(FILE, ["store_audit:missing"])]
    (raw,), = rows(stored, "SELECT CAST(value AS TEXT) FROM store_meta WHERE key = ?", save_settle.RESULT + token)
    result = json.loads(raw)
    set_result(writer, token, json.dumps({**result, "intents": [{"wrote": [BESIDE], "created": []}]}))
    assert night(stored)["examples"] == []


@pytest.mark.parametrize("header", ["{", "[]", "[" * 100_000, b"\xff"], ids=["cut", "a list", "deep", "no text"])
def test_a_spoiled_header_does_not_end_the_audit(stored, writer, clock, header):  # noqa: F811
    """Catches a nightly look that one damaged row of the store stops before it judged anything, each night of a week."""
    _filed(stored, writer, journal="a" * 64)
    assert night(stored)["examples"] == []
    spoil(writer, ("UPDATE store_pages SET frontmatter_json = CAST(? AS TEXT) WHERE path = ?", (header, BESIDE)))
    spoil(writer, ("DELETE FROM store_binaries WHERE path = ?", (FILE,)))
    clock.ahead += 86_400
    made = night(stored)
    assert [(example["page"], example["classes"]) for example in made["examples"]] == [(FILE, ["store_binaries:missing"])]
    assert made["stopped"] is None


@pytest.mark.parametrize("change", [
    {"binary_moves": (write.BinaryMove(FILE, FILE.removesuffix(".csv") + " moved.csv", "a" * 64, 9),)},
    {"binary_deletes": (write.BinaryDelete(FILE, on_disk=True),)},
], ids=["moved", "removed"])
def test_a_file_that_was_moved_or_removed_since_is_no_fault(stored, writer, clock, change):  # noqa: F811
    """Catches a nightly look that takes a person's own later change of a file for a loss."""
    _filed(stored, writer, journal="a" * 64)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "tidy", **change))
    assert night(stored)["examples"] == []


# --- 3: what an audit did not reach -------------------------------------------------------------


def test_what_an_audit_did_not_reach_stands_first_in_line_the_next_night(stored, writer, clock, monkeypatch):  # noqa: F811
    """Catches a night that ends on time, reads as a whole one, and leaves its pages unseen for good."""
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    core_save(stored, writer, "edit_note", ALPHA, body("Alpha", "The keeper logs the tide."))
    derivation.drain(stored, writer)
    spoil(writer, ("UPDATE pages SET title = 'Other' WHERE path = ?", (GAMMA,)))
    with monkeypatch.context() as short:
        short.setattr(save_audit, "AUDIT_SECONDS", 0.0)
        made = night(stored)
    assert (made["state"], made["stopped"], made["carried"]) == (save_audit.INCOMPLETE, "time", {"saves": 2, "kept": 2})
    said = save_audit.status(stored)
    assert "did not reach 4" in said["summary"] and "no difference" not in said["summary"]
    assert "carry" not in said["last"]
    # The next night has room for one page, and a newer save that would take it.
    core_save(stored, writer, "create_note", DELTA, body("Delta log", "The rain table."))
    derivation.drain(stored, writer)
    with monkeypatch.context() as short:
        short.setattr(save_audit, "PAGES", 1)
        short.setattr(save_audit, "OWN_PAGES", 0)
        made = night(stored)
        assert made["carried"] == {"pages": 2}
        assert sum(checks["rows"]["unchecked"].get("over_limit", 0) for checks in made["commands"].values()) == 2
        assert {command: checks["text"]["checked"] for command, checks in made["commands"].items()} == {"create_note": 2, "edit_note": 1}
        core_save(stored, writer, "add_observation", OMEGA, body("Omega log", "The snow table."))
        derivation.drain(stored, writer)
        waits = {page for _command, _token, page in made["carry"]["pages"]}
        made = night(stored)
        assert {page for _command, _token, page in made["carry"]["pages"]} - waits == {OMEGA}, "a new page took the place"
    made = night(stored)
    assert (made["carried"], made["stopped"]) == ({}, None)
    assert save_audit.status(stored)["differences"].keys() == {"create_note"}


def test_an_audit_that_is_killed_on_time_before_it_looked_is_no_whole_one(stored, writer, clock, monkeypatch):  # noqa: F811
    """Catches a copy that took all the time, whose window no later audit takes on."""
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    derivation.drain(stored, writer)
    with monkeypatch.context() as slow:
        slow.setattr(save_audit, "COPY_SECONDS", 0.0)
        made = night(stored)
    assert (made["state"], made["stopped"], made["is_whole"]) == (save_audit.INCOMPLETE, "time", False)
    made = night(stored)
    assert (made["state"], made["commands"]["create_note"]["text"]["checked"]) == (save_audit.REQUESTS_UNJUDGED, 1)


def test_the_kept_saves_that_a_night_did_not_reach_come_first_the_next_night(stored, writer):  # noqa: F811
    """Catches a slow machine whose every night looks at the newest saves again and never at the older ones."""
    paths = (GAMMA, DELTA, OMEGA, SIGMA)
    saves = []
    for number, path in enumerate(paths):
        commit(writer, "create_note", path, body("A log", f"The table of {path}."))
        saves.append(save_audit_saves.Save(f"{number:032x}", "create_note", path, (), {}, frozenset({path}), None))

    def looked_at(most: int, kept_from: str | None) -> list[str]:
        order = save_audit.Order("", "", "", 0, 0, base_seq=0, base_head=None, pages=0, own_pages=0, seconds=0.0, kept_from=kept_from)
        left = iter([False] * most)
        lines = list(save_audit_kept.again(writer.connection, order, saves, set(), lambda save: {}, lambda: next(left, True)))
        assert lines[0] == {"kept_due": 4}
        return [line["page"] for line in lines[1:]]

    assert looked_at(2, None) == [SIGMA, OMEGA]
    assert looked_at(4, saves[2].token) == [OMEGA, DELTA, GAMMA, SIGMA]


# --- 4: no journal ------------------------------------------------------------------------------


@pytest.mark.parametrize(("spoils", "reason"), [
    (lambda path: path.unlink(), "journal_missing"),
    (lambda path: path.write_text("half a li", "utf-8"), "journal_unreadable"),
    (lambda path: path.write_text('{"command": "edit_note"}\n{"path": 3}\n', "utf-8"), "journal_unreadable"),
], ids=["gone", "torn", "of another shape"])
def test_a_save_without_a_readable_journal_is_judged_from_the_store(stored, writer, clock, spoils, reason):  # noqa: F811
    """Catches a save that is only counted, so that its spoiled page is never seen."""
    token = core_save(stored, writer, "edit_note", ALPHA, body("Alpha", "The keeper logs the tide."))
    derivation.drain(stored, writer)
    spoils(journals(stored) / f"{token}.jsonl")
    made = night(stored)
    assert (made["state"], made["saves_unread"], made["commands"]) == (save_audit.INCOMPLETE, {reason: 1}, {})
    assert [made["no_journal"][check]["checked"] for check in ("text", "rows")] == [1, 1]
    shutil.rmtree(connection.store_path(stored).with_name(save_audit.STORE_DIRNAME))
    spoil(writer, ("UPDATE store_pages SET body = CAST('x' AS BLOB) WHERE path = ?", (ALPHA,)))
    made = night(stored)
    assert (made["state"], made["no_journal"]["text"]["classes"]) == (save_audit.DIFFERENT, {"unproved": 1})
    said = save_audit.status(stored)["summary"]
    assert "journal cannot be read" in said and "back to Python" not in said


# --- 5: a clock that ran ahead ------------------------------------------------------------------


def test_an_audit_that_is_dated_in_the_future_keeps_no_later_one_off(stored, writer, clock):  # noqa: F811
    """Catches a clock that was a month ahead for one night, after which no save is audited for a month."""
    clock.ahead = 30 * DAY
    future = night(stored)
    clock.ahead = 60.05
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    derivation.drain(stored, writer)
    assert save_audit.due([future], dt.datetime.fromtimestamp(save_audit.time.time()).astimezone())
    made = night(stored)
    assert (made["state"], made["saves"], made["is_late"]) == (save_audit.REQUESTS_UNJUDGED, {"create_note": 1}, False)
    # What that audit saw of the store holds all the same.
    assert made["store"]["store"] == save_audit.AGE_FOLLOWS


def test_a_save_of_a_clock_that_ran_ahead_is_judged(stored, writer, clock, monkeypatch):  # noqa: F811
    with monkeypatch.context() as ahead:
        token = f"{int((time.time() + 30 * DAY) * 1000):012x}7abc8def012345678901"
        ahead.setattr(save_protocol, "new_token", lambda: token)
        core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    derivation.drain(stored, writer)
    assert night(stored)["saves"] == {"create_note": 1}


# --- 6: one value that cannot be read -----------------------------------------------------------


@pytest.mark.parametrize("value", ["{half a val", "[]", '{"terminal": null}', '{"terminal": {}, "intents": [{"wrote": [7]}]}'])
def test_one_unreadable_result_is_named_and_the_others_are_judged(stored, writer, clock, value):  # noqa: F811
    """Catches one damaged value that costs every other save of the night its check."""
    damaged = core_save(stored, writer, "edit_note", ALPHA, body("Alpha", "The keeper logs the tide."))
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    derivation.drain(stored, writer)
    set_result(writer, damaged, value)
    made = night(stored)
    assert (made["state"], made["stopped"], made["saves_unread"]) == (save_audit.INCOMPLETE, None, {"result_unreadable": 1})
    assert made["commands"]["create_note"]["rows"]["checked"] == 1
    assert [(each["check"], each["token"]) for each in made["examples"]] == [("result_unreadable", damaged)]


def test_a_result_that_lost_its_outcome_and_an_outcome_that_lost_its_result_are_named(stored, writer, clock):  # noqa: F811
    first = core_save(stored, writer, "edit_note", ALPHA, body("Alpha", "The keeper logs the tide."))
    second = core_save(stored, writer, "edit_note", BETA, body("Beta", "The keeper logs the wind."))
    derivation.drain(stored, writer)
    spoil(writer, ("DELETE FROM store_meta WHERE key IN (?, ?)", (save_settle.OUTCOME + first, save_settle.RESULT + second)))
    made = night(stored)
    assert (made["state"], made["saves_unread"]) == (save_audit.INCOMPLETE, {"outcome_not_saved": 1, "result_missing": 1})


@pytest.mark.parametrize("with_reply", [False, True])
def test_a_save_that_python_made_after_the_core_had_failed_misses_no_result(stored, writer, clock, with_reply):  # noqa: F811
    """Catches a finding every night about a sound save. A core whose commit fails, on a full disk for example, leaves its
    journal behind, and Python then makes the save, which turns its outcome to `saved` with no result of the core."""
    core_save(stored, writer, "edit_note", BETA, body("Beta", "The keeper logs the wind."))
    ((revision, sha256),) = rows(stored, "SELECT revision, sha256 FROM store_pages WHERE path = ?", ALPHA)
    token = save_protocol.new_token()
    lines = [{"token": token, "command": "add_observation", "args": {}},
             {"path": ALPHA, "revision": revision, "sha256": sha256, "body": ""}]
    (journals(stored) / f"{token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), "utf-8")
    spoil(writer, ("INSERT INTO store_meta(key, value) VALUES (?, ?)", (save_settle.OUTCOME + token, save_settle.CANCELLED)))
    with save_settle.serving(token):
        commit(writer, "a save of Python", ALPHA, body("Alpha", "The keeper logs the tide."))
    if with_reply:
        set_result(writer, token, json.dumps({"by": "python", "terminal": {"path": ALPHA}, "intents": []}))
    derivation.drain(stored, writer)

    made = night(stored)

    assert rows(stored, "SELECT value FROM store_meta WHERE key = ?", save_settle.OUTCOME + token) == [(save_settle.SAVED,)]
    assert (made["state"], made["saves"], made["saves_unread"]) == (save_audit.REQUESTS_UNJUDGED, {"edit_note": 1}, {})
    assert made["saves_by_python"] == 1 and "Python made 1 saves itself" in save_audit.status(stored)["summary"]


# --- 7: what Python's own pages excuse ----------------------------------------------------------


def test_one_spoiled_page_of_python_does_not_clear_the_core(stored, writer, clock):  # noqa: F811
    """Catches a core that loses the link rows of all its pages, beside one page of Python's that lost its own too."""
    core_save(stored, writer, "edit_note", ALPHA, body("Alpha", "The keeper logs the tide in [[Beta]]."))
    core_save(stored, writer, "edit_note", GAMMA, body("Gamma log", "The keeper logs the wind in [[Beta]]."))
    for path in (SIGMA, DELTA, OMEGA):
        commit(writer, "a save of Python", path, body("A log", f"The table of {path} by [[Beta]]."))
    derivation.drain(stored, writer)
    spoil(writer, *(("DELETE FROM inbound_links WHERE source_path = ?", (path,)) for path in (ALPHA, GAMMA, SIGMA)))
    made = night(stored)
    assert made["commands"]["edit_note"]["rows"]["classes"] == {"inbound_links:missing": 2}
    assert made["python"]["rows"]["classes"] == {"inbound_links:missing": 1}
    said = save_audit.status(stored)
    assert not said["differences"]["edit_note"]["python_too"] and "back to Python" in said["summary"]


def test_a_night_on_which_both_differ_does_not_clear_an_earlier_one(stored):  # noqa: F811
    """Catches a finding of the core alone that a later night with the same class in Python's pages takes back."""
    alone = _kept(stored, 1000.0, classes={"pages.title:value": 1})
    shared = {**_kept(stored, 2000.0, classes={"pages.title:value": 1}), "python": {"rows": {"classes": {"pages.title:value": 9}}}}
    store = private_state.store(stored, save_audit.STORE_DIRNAME)
    private_state.write_record(store, save_audit.RECORD_STEM, {"schema": save_audit.SCHEMA, "audits": [alone, shared]}, temp_suffix=".tmp")
    assert not save_audit.status(stored)["differences"]["edit_note"]["python_too"]


def test_the_last_whole_audit_is_kept_however_many_fail_after_it():
    """Catches a record that forgets where to go on, after two weeks of audits that ended early."""
    whole = {"at": 1.0, "is_whole": True}
    failed = [{"at": 2.0 + number, "is_whole": False} for number in range(save_audit.KEPT_AUDITS)]
    kept = save_audit._kept_audits([whole, *failed[:-1]], whole, failed[-1])
    assert len(kept) == save_audit.KEPT_AUDITS and kept[0] is whole and kept[-1] is failed[-1]


# --- a page in the bin --------------------------------------------------------------------------


@pytest.mark.parametrize(("comes_back", "statement", "path", "found"), [
    (False, "DELETE FROM store_pages WHERE path = ?", BINNED, "store_pages:missing"),
    (False, "DELETE FROM store_binaries WHERE path = ?", f"{BINNED}.meta.json", "store_binaries:missing"),
    (True, "DELETE FROM store_pages WHERE path = ?", ALPHA, "store_pages:missing"),
], ids=["binned_page", "side_file", "page_back"])
def test_a_page_in_the_bin_is_judged_on_the_days_after_its_journal_has_gone(
    stored, writer, clock, comes_back, statement, path, found,  # noqa: F811
):
    """Catches an audit that finds fault with each right delete from its second day on, and one that forgets the page."""
    moved_save(stored, writer, ALPHA, BINNED)
    if comes_back:
        moved_save(stored, writer, BINNED, ALPHA)
    assert night(stored)["state"] == save_audit.REQUESTS_UNJUDGED  # these journals have no request
    shutil.rmtree(journals(stored))
    clock.ahead += DAY
    later = night(stored)
    assert later["kept"]["checked"] >= 3 and not later["kept"]["different"]
    spoil(writer, (statement, (path,)))
    clock.ahead += DAY
    assert found in night(stored)["kept"]["classes"]
