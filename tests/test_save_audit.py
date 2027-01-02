"""The daily audit of the save core's saves: which fault it finds, whose it says it is, and that it touches nothing.

The store's own writer stands in for the core: it commits the pages, and the case writes the outcome and the journal
that the core leaves with them. The audit runs whole, with its copy of the store and its process.
`native/test_served_saves.py` audits the saves of the core itself.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_default_migration import _recording_backup, vault_root  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import (
    context_refs,
    epistemic_graph,
    media_brakes,
    private_state,
    save_audit,
    save_audit_child,
    save_audit_saves,
    save_protocol,
    save_settle,
    save_state_lifecycle,
    structured_collections,
)
from evermatter.collection_store import connection, schema, typed_storage
from evermatter.collection_store.writer import CollectionWriter
from evermatter.init import init_vault
from evermatter.kbdir import Layout
from evermatter.vault_store import (
    availability,
    binaries,
    canonicity,
    default_migration,
    derivation,
    projector,
    read,
    rederive,
    relationships,
    sensitivity_lineage,
    unit_anchors,
    write,
)

pytestmark = pytest.mark.timeout(600)

GAMMA, DELTA, OMEGA, SIGMA = (f"Knowledge Base/Notes/{name} log.md" for name in ("Gamma", "Delta", "Omega", "Sigma"))

#: A file of the review state, which no page row is derived from.
TIDES = "Knowledge Base/_Schema/invented-tides.json"


def body(title: str, text: str) -> bytes:
    return f"---\ntitle: {title}\ntype: note\n---\n# {title}\n\n{text}\n".encode()


def commit(writer, command: str, *pages: str | bytes, related: relationships.Change | None = None) -> None:  # noqa: F811
    """Commit ``pages``, each its path and then its bytes, and the relations ``related``, as one save."""
    puts = tuple(write.PagePut(path, new) for path, new in zip(pages[::2], pages[1::2], strict=True))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, command, puts=puts, relationship_change=related))


def core_save(
    root: Path, writer, command: str, path: str, new: bytes, *, journal: bool = True,  # noqa: F811
    args: dict[str, object] | None = None, leaf: dict[str, object] | None = None, beside: dict[str, bytes] | None = None,
    unsaid: tuple[str, ...] = (), said: dict[str, object] | None = None,
    related: relationships.Change | None = None,
) -> str:
    """Commit ``new``, and the pages ``beside`` it, and leave what the core leaves with ``command``: its outcome, its reply,
    whose result has ``leaf`` too, and its journal. The service notes its release before the save. A request names the page
    that it changes by its path, unless ``args`` has another ``note``. The reply does not name the pages ``unsaid``, and has ``said`` as one more intent. The commit makes the relations ``related``."""
    save_audit.note_release(root)
    if command in ("add_observation", "edit_note", "supersede_note"):
        args = {"note": (leaf or {}).get("old_path", path), **(args or {})}
    token = save_protocol.new_token()
    pages = {path: new, **(beside or {})}
    earlier = {each: rows(root, "SELECT path, revision, sha256, CAST(body AS TEXT) FROM store_pages WHERE path = ?", each)
               for each in pages}
    commit(writer, command, *(value for page in pages.items() for value in page), related=related)
    for each in pages:
        exported(writer, each)
    (revision,), = rows(root, "SELECT max(revision) FROM store_audit WHERE path = ?", path)
    named = {"path": path} if "new_path" not in (leaf or {}) else {"paths": [leaf["old_path"], path]}
    reply = {"terminal": {**named, "leaf_result": {"after_hash": hashlib.sha256(new).hexdigest(), **(leaf or {})},
                          "mutated": True},
             "intents": [{"wrote": [each for each in pages if each not in unsaid], "created": [each for each in pages if not earlier[each]]},
                         *([said] if said else [])], "revision": revision}
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
            save_settle.OUTCOME + token, save_settle.SAVED, save_settle.RESULT + token, json.dumps(reply)))
    if journal:
        folder = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)
        folder.mkdir(mode=0o700, exist_ok=True)
        # A page that the save creates has no line of its own.
        images = [dict(zip(("path", "revision", "sha256", "body"), row, strict=True)) for row in sum(earlier.values(), [])]
        lines = [{"token": token, "command": command, "args": args or {}}, *images]
        (folder / f"{token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return token


#: The migrated vault has a collection under the identity that `manifest_text` gives.
MOORINGS, MOORINGS_ID = "Knowledge Base/Records/Moorings/_collection.md", "33333333-3333-4333-8333-333333333333"
#: The keys that Python makes of the values of the two rows that these tests save there. The audit blames any other one.
KEY, OTHER = (structured_collections.derived_item_key(structured_collections.parse_manifest_bytes(
    Path("vault"), MOORINGS, manifest_text().replace(CID, MOORINGS_ID).encode()), {"title": title})
    for title in ("The pilot boat", "The ferry"))


def row_save(root: Path, writer, command: str, key: str, title: str, **values: object) -> str:  # noqa: F811
    """Append a row and leave what the core leaves with ``command``. The core writes no page for it."""
    item = {"title": title, **values}
    return leave(root, writer, command, writer.append_record(MOORINGS_ID, item=item, item_key=key, why="an invented row"),
                 {"collection": MOORINGS, "item": item})


def leave(root: Path, writer, command: str, leaf: dict[str, object], args: dict[str, object] | None = None) -> str:  # noqa: F811
    """Leave what the core leaves with a save of ``command`` whose result is ``leaf``. A row moves no revision, so its
    result states the last one: that of the last saved page, whose rows the core derives in the commit of the page."""
    (revision,), = rows(root, "SELECT coalesce(max(revision), 1) FROM store_audit")
    return keep(root, writer, command, {
        "terminal": {"paths": leaf["affected_paths"], "leaf_result": leaf},
        "intents": [{"wrote": [], "created": []}, {"row_saved": MOORINGS}], "revision": revision}, args)


def keep(root: Path, writer, command: str, reply: dict[str, object], args: dict[str, object] | None = None) -> str:  # noqa: F811
    """Leave ``reply`` as the core's result of a save of ``command`` that replaced no page."""
    save_audit.note_release(root)
    token = save_protocol.new_token()
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
            save_settle.OUTCOME + token, save_settle.SAVED, save_settle.RESULT + token, json.dumps(reply)))
    folder = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)
    folder.mkdir(mode=0o700, exist_ok=True)
    request = {"token": token, "command": command, "args": args or {}}
    (folder / f"{token}.jsonl").write_text(json.dumps(request) + "\n", encoding="utf-8")
    return token


#: Where the page of the alpha log goes in the bin.
BINNED = "Knowledge Base/_trash/2026-03-10/101112-Notes__Alpha.md"


def moved_save(root: Path, writer, old: str, new: str) -> str:  # noqa: F811
    """Move the page from ``old`` to ``new``, one of which is in the bin, and leave what the core leaves with it: its
    outcome and its reply. The file beside the page in the bin comes with a delete and goes with a recovery."""
    save_audit.note_release(root)
    goes = "/_trash/" in new
    beside = f"{new if goes else old}.meta.json"
    side = json.dumps({"original_path": old if goes else new}).encode()
    before = rows(root, "SELECT path, revision, sha256, CAST(body AS TEXT) FROM store_pages WHERE path = ?", old)
    placements = (binaries.Placement(beside, side),) if goes else ()
    with read.snapshot(root) as view:
        planned = binaries.plan(view, (), placements)
    with binaries.relocated(root, planned, writer) as placed:
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "manage_memory_file", moves=(write.PageMove(old, new),), binary_moves=placed.binary_moves,
            binary_deletes=() if goes else (write.BinaryDelete(beside),)))
    derivation.drain(root, writer)
    exported(writer, new)
    (revision,), = rows(root, "SELECT max(revision) FROM store_audit WHERE path = ?", new)
    reply = {"terminal": {"path": old if goes else new, "leaf_result": {}}, "revision": revision, "intents": [
        {"wrote": [] if goes else [new], "created": [], "moved": [[old, new]]},
        {"binned": old, "beside": beside} if goes else {"unbinned": new, "beside": beside}]}
    token = save_protocol.new_token()
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
            save_settle.OUTCOME + token, save_settle.SAVED, save_settle.RESULT + token, json.dumps(reply)))
    folder = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)
    folder.mkdir(mode=0o700, exist_ok=True)
    images = [dict(zip(("path", "revision", "sha256", "body"), row, strict=True)) for row in before]
    lines = [{"token": token, "command": "manage_memory_file", "args": {}}, *images]
    (folder / f"{token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return token


def spoil(writer, *statements: tuple[str, tuple[str, ...]]) -> None:  # noqa: F811
    with writer.handle.transaction() as tx:
        for statement, arguments in statements:
            # A statement that finds no row would leave a sound store for the audit to judge.
            assert tx.execute(statement, arguments).rowcount != 0, statement


def exported(writer, path: str, *, later_ns: int = 0) -> None:  # noqa: F811
    """What the projector records once the file of ``path`` holds the page: the stored page then has the file's time."""
    with writer.handle.transaction(collection_free=True) as tx:
        (sha256, size, at, revision), = tx.execute(
            "SELECT sha256, size, mtime_ns, revision FROM store_pages WHERE path = ?", (path,)).fetchall()
        projector.record_file(tx, path, sha256, size, at + later_ns, revision)
        tx.execute("DELETE FROM store_projection_queue WHERE path = ?", (path,))


def held(root: Path) -> dict[str, str]:
    """Every file of the vault and of its state, but for the audit's own folder and the memory that readers share (`-shm`)."""
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for folder in (root, connection.store_path(root).parent) for path in sorted(folder.rglob("*"))
        if path.is_file() and save_audit.STORE_DIRNAME not in path.parts and not path.name.endswith("-shm")
    }


def figures(checked: int, *, unchecked: dict[str, int] | None = None, times: int = 0, **classes: int) -> dict:
    return {"checked": checked, "different": int(bool(classes)), "classes": classes, "unchecked": unchecked or {},
            "unjudged": {"pages.mtime_ns": times} if times else {}}


def follows(made: dict) -> dict[str, dict]:
    """By command, whether the store follows from the bytes. `test_save_audit_asked` judges the requests."""
    return {command: {check: checks[check] for check in ("text", "rows")} for command, checks in made["commands"].items()}


@pytest.fixture(autouse=True)
def room(monkeypatch):
    """Enough memory, whatever the machine of the tests has: an audit under pressure ends before it judges anything."""
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: False)


def audited(root: Path) -> dict:
    """The audit of everything up to now, as the service runs it."""
    now = int(time.time() * 1000)
    return save_audit.run(root, now - 3_600_000, now + 1000, (0, None), stop=threading.Event())


def test_an_audit_names_the_command_of_each_fault_and_changes_nothing(stored, writer):  # noqa: F811
    """Catches a core that derives wrong rows, one that stores other bytes than it committed, and an audit that counts
    a page it could not judge as an equal one. Catches one, too, that finds each page different whose file was written
    after its rows, and one that ends at a file without a page row."""
    core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper logs the tide in [[Beta]]."))
    # The bytes of the save before this one stand in this one's journal, so the audit can still prove them.
    core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper logs the wind in [[Beta]]."))
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table by [[Alpha]]."))
    core_save(stored, writer, "save_source", TIDES, b'{"tide": "high"}\n')
    core_save(stored, writer, "edit_note", DELTA, body("Delta log", "The keeper logs rain."))
    core_save(stored, writer, "save_episode", BETA, body("Beta", "The tide table."), journal=False)
    core_save(stored, writer, "save_source", OMEGA, body("Omega log", "The keeper logs snow."))
    commit(writer, "a later save of Python", OMEGA, body("Omega log", "The keeper logs hail."))
    commit(writer, "a save of Python", SIGMA, body("Sigma log", "The harbour master reads [[Gamma log]]."))
    derivation.drain(stored, writer)
    exported(writer, GAMMA, later_ns=5_000_000)
    sound = audited(stored)
    print(json.dumps(sound, indent=1))
    later = {"changed_since": 1}
    assert follows(sound) == {
        "add_observation": {"text": figures(2), "rows": figures(1, unchecked=later)},
        "create_note": {"text": figures(1), "rows": figures(1, times=1)}, "edit_note": {"text": figures(1), "rows": figures(1)},
        "save_source": {"text": figures(1, unchecked=later), "rows": figures(1, unchecked=later)},
    }
    assert sound["python"]["rows"]["checked"] and not sound["python"]["rows"]["different"]
    assert sound["chain"]["chain"] == "proved"
    # One save left no journal, so nothing says what it replaced: the day is not called equal.
    assert (sound["state"], sound["saves_unread"]) == (save_audit.INCOMPLETE, {"journal_missing": 1})
    spoil(writer,
          ("UPDATE pages SET title = 'Other' WHERE path = ?", (GAMMA,)),
          ("DELETE FROM inbound_links WHERE source_path = ?", (ALPHA,)),
          ("UPDATE store_meta SET value = ? WHERE key = ?", ("0" * 64, schema.META_STORE_HEAD_HASH)),
          ("UPDATE store_pages SET body = CAST(replace(CAST(body AS TEXT), 'rain', 'fog') AS BLOB) WHERE path = ?", (DELTA,)))
    before = held(stored)
    made = audited(stored)
    print(json.dumps(made, indent=1))
    assert (made["state"], made["chain"]["chain"]) == (save_audit.DIFFERENT, "broken")
    found = {command: {check: set(checks[check]["classes"]) for check in checks} for command, checks in follows(made).items()}
    assert found["create_note"] == {"text": set(), "rows": {"pages.title:value"}}
    assert found["add_observation"] == {"text": set(), "rows": {"inbound_links:missing"}}
    assert found["edit_note"]["text"] == {"unproved"}
    assert made["python"]["rows"] == sound["python"]["rows"]
    assert held(stored) == before
    assert not list(connection.store_path(stored).with_name(save_audit.STORE_DIRNAME).glob("scratch-*"))


def test_a_classified_page_is_judged_on_its_day_and_later_without_its_journal(stored, writer, monkeypatch):  # noqa: F811
    """Catches an alarm over a right classification of a source, which has no history entry, and a captured source whose
    bytes the core spoiled and nobody reports."""
    def lined(title: str, classes: str) -> bytes:
        return body(title, "The keeper logs the tide in [[Beta]].").replace(b"---\n#", f"sensitivity: [{classes}]\n---\n#".encode())

    letter = "Knowledge Base/Sources/Letter from the keeper.md"
    for path, title in ((letter, "Letter from the keeper"), (GAMMA, "Gamma log")):
        commit(writer, "a capture", path, lined(title, ""))
        core_save(stored, writer, "manage_memory_file", path, lined(title, "identity"))
    # Each page that rests on the source got its class in the same save.
    core_save(stored, writer, "manage_memory_file", letter, lined("Letter from the keeper", "identity, location"))
    derivation.drain(stored, writer)
    monkeypatch.setattr(save_audit, "time", SimpleNamespace(monotonic=time.monotonic, time=lambda: time.time() + 60.05))
    day = save_audit.audit_now(stored, stop=threading.Event())
    later = {"changed_since": 1}
    assert follows(day) == {"manage_memory_file": {"text": figures(3), "rows": figures(2, unchecked=later)}}, day
    assert (day["state"], day["saves_unread"]) == (save_audit.REQUESTS_UNJUDGED, {})  # these journals have no request
    shutil.rmtree(connection.store_path(stored).with_name(save_audit.JOURNAL_DIRNAME))
    time.sleep(1.1)  # the next audit begins where this one ended
    night = save_audit.audit_now(stored, stop=threading.Event())
    assert (night["state"], night["commands"]) == (save_audit.NO_SAVES, {}), night
    assert (night["kept"]["checked"], night["kept"]["different"]) == (3, 0), night
    spoil(writer, ("UPDATE store_pages SET body = CAST(replace(CAST(body AS TEXT), 'tide', 'wind') AS BLOB) WHERE path = ?", (letter,)))
    time.sleep(1.1)
    assert save_audit.audit_now(stored, stop=threading.Event())["kept"]["classes"] == {"store_pages.body:value": 1}


@pytest.mark.parametrize("is_moved", [False, True], ids=["in its place", "moved since"])
@pytest.mark.parametrize("is_settled", [True, False], ids=["settled", "still owed"])
def test_a_page_that_links_a_file_is_judged_with_the_classes_that_follow_a_save(  # noqa: F811
    stored, writer, is_settled, is_moved,  # noqa: F811
):
    """Catches a daily alarm over every page that links a file, whoever wrote it. The owner would then switch a healthy
    command back, and no longer see a real difference."""
    chart, data = "Knowledge Base/Notes/invented-chart.csv", b"tide,hour\n4,9\n"
    (stored / chart).write_bytes(data)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "an invented file", binaries=(
        write.BinaryRecord(chart, hashlib.sha256(data).hexdigest(), len(data)),)))
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", f"See [[{chart}]]."))
    if is_moved:
        move = write.BinaryMove(chart, chart.replace("invented", "moved"), hashlib.sha256(data).hexdigest(), len(data))
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "an invented tidying", binary_moves=(move,)))
    if is_settled:
        while sensitivity_lineage.settle(stored, writer) == rederive.ADVANCED:
            pass
    assert bool(sensitivity_lineage._binary_debt(writer.connection, -1)) is not is_settled
    assert follows(audited(stored)) == {"create_note": {"rows": figures(1), "text": figures(1)}}


@pytest.mark.parametrize("is_stated", [True, False], ids=["a result with its revision", "a result without one"])
def test_a_page_made_where_another_one_was_is_judged_as_its_own(stored, writer, is_stated):  # noqa: F811
    """Catches a daily alarm over each page that the core creates at a path whose page was deleted or moved away before."""
    for path in (GAMMA, DELTA):
        commit(writer, "a save of Python", path, body("An older log", "The keeper left."))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "an invented tidying", deletes=(write.PageDelete(GAMMA),), moves=(write.PageMove(DELTA, OMEGA),)))
    tokens = [core_save(stored, writer, "create_note", path, body("A new log", f"The {tide} tide."))
              for path, tide in ((GAMMA, "low"), (DELTA, "high"))]
    if not is_stated:
        spoil(writer, *(("UPDATE store_meta SET value = json_remove(value, '$.revision') WHERE key = ?",
                         (save_settle.RESULT + token,)) for token in tokens))
    assert follows(audited(stored)) == {"create_note": {"rows": figures(2), "text": figures(2)}}


def test_a_line_of_the_journal_ends_only_where_the_core_ended_it(tmp_path):
    """Catches a save of a text copied from a web page that the audit leaves out as unreadable, and is incomplete each day."""
    body = "The tide\u2028is low\u2029and the\x85boats\x1c rest.\n"
    lines = [{"token": "t", "command": "edit_note", "args": {"text": body}}, {"path": GAMMA, "body": body}]
    (tmp_path / "t.jsonl").write_text("".join(f"{json.dumps(line, ensure_ascii=False)}\n" for line in lines), "utf-8")
    assert save_audit_saves._lines(SimpleNamespace(journals=str(tmp_path)), "t") == lines


def test_each_column_that_a_save_stores_of_a_page_is_judged_or_named(stored, writer):  # noqa: F811
    """Catches an audit that calls a page equal over a column that it never read, such as the header fields by which every
    list and filter finds the page. The owner then keeps a core that hides or shows the wrong pages."""
    core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper logs the tide."))
    derivation.drain(stored, writer)
    sound = audited(stored)
    assert (sound["state"], sound["commands"]["add_observation"]["rows"]) == (save_audit.REQUESTS_UNJUDGED, figures(1))
    unseen, judged = set(), 0
    for table in ("store_pages", "store_canonicity", "store_manifest", "store_path_keys"):
        for _number, column, kind, *_ in writer.connection.execute(f"PRAGMA table_info({table})").fetchall():
            if column == "path":
                continue
            put = f"UPDATE {table} SET {column} = ? WHERE path = ?"  # noqa: S608
            (was,), = rows(stored, f"SELECT {column} FROM {table} WHERE path = ?", ALPHA)  # noqa: S608
            other = (was or 0) + 1 if kind == "INTEGER" else (was or b"") + b"x" if kind == "BLOB" else f"{was or ''}x"
            try:
                spoil(writer, (put, (other, ALPHA)))
            except sqlite3.IntegrityError:
                continue  # the store itself does not take it
            judged += 1
            if audited(stored)["state"] != save_audit.DIFFERENT:
                unseen.add(f"{table}.{column}")
            spoil(writer, (put, (was, ALPHA)))
    assert judged > 12
    assert unseen <= set(sound["not_compared"]), unseen - set(sound["not_compared"])
    assert audited(stored)["state"] == save_audit.REQUESTS_UNJUDGED


def test_what_two_right_saves_may_differ_in_is_named_as_not_compared():
    """Catches a new entry of the values that may differ that the audit's record does not name: the owner reads "equal" for it."""
    of_the_store = {"store_meta", "meta", "graph_meta"}
    declared = {f"{each.table}.{each.column}" for each in save_audit_child.AGAIN if each.table not in of_the_store}
    assert declared <= set(save_audit.NOT_COMPARED)


@pytest.mark.parametrize(("table", "found"), [
    ("store_manifest", "store_manifest:missing"), ("store_canonicity", "store_canonicity.origin:value")])
def test_a_row_beside_a_page_that_a_save_left_out_is_found(stored, writer, table, found):  # noqa: F811
    """Catches a core that saves a page and not whether its file has it, or not where it came from. A store that opens
    fills the second in as of an unknown origin, the copy of the audit too, so that the row is there when it looks."""
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    derivation.drain(stored, writer)
    spoil(writer, (f"DELETE FROM {table} WHERE path = ?", (GAMMA,)))  # noqa: S608
    made = audited(stored)
    assert (made["state"], made["commands"]["create_note"]["rows"]["classes"]) == (save_audit.DIFFERENT, {found: 1})


@pytest.mark.parametrize(("sound", "named"), [
    ("the file is not written yet", {"store_manifest"}),
    ("the file shows the page's relations", {"store_manifest.sha256", "store_manifest.size"}),
    ("the page is a copy of another", {"store_canonicity.derivation"}),
])
def test_what_the_store_cannot_prove_of_a_right_page_is_named_and_is_no_alarm(stored, writer, sound, named):  # noqa: F811
    """Catches a daily alarm over a healthy page, after which the owner switches the core off, and an audit that keeps quiet
    about what it could not judge."""
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    commit(writer, "a save of Python", DELTA, body("Delta log", "The same tide table."))
    if "written" in sound:
        spoil(writer, ("DELETE FROM store_manifest WHERE path = ?", (GAMMA,)),
              ("INSERT INTO store_projection_queue(path, revision, operation, queued_at) "
               "SELECT path, revision, 'write', '2026-01-01T00:00:00Z' FROM store_pages WHERE path = ?", (GAMMA,)))
    elif "relations" in sound:
        spoil(writer, ("UPDATE store_manifest SET canonical_sha256 = sha256, sha256 = ?, size = size + 9 WHERE path = ?",
                       ("e" * 64, GAMMA)))
    else:
        # The commit that finds a copy brings the true original with it: a change that names no page is refused.
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "an invented tidying",
            puts=(write.PagePut(DELTA, body("Delta log", "The first tide table.")),),
            supersessions=(canonicity.Supersession(GAMMA, DELTA, "invented-copy"),)))
    derivation.drain(stored, writer)
    made = audited(stored)
    assert (made["state"], made["commands"]["create_note"]["rows"]) == (
        save_audit.REQUESTS_UNJUDGED, figures(1) | {"unjudged": dict.fromkeys(sorted(named), 1)})


def test_a_save_that_the_trail_lays_to_somebody_else_is_found(stored, writer, monkeypatch):  # noqa: F811
    """Catches a core whose saves stand in the history of the vault as edits that a person made outside of it."""
    monkeypatch.setitem(globals(), "commit", lambda writer, command, path, new, **_related: write.commit(
        writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, command, puts=(write.PagePut(path, new),))))
    core_save(stored, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    derivation.drain(stored, writer)
    made = audited(stored)
    assert (made["state"], made["commands"]["create_note"]["text"]["classes"]) == (
        save_audit.DIFFERENT, {"store_audit.origin:value": 1})


def core_move(root: Path, writer, old: str, new: str, *also: str, said: tuple[str, ...] | None = None) -> str:  # noqa: F811
    """Move a page as the core does, with new text for the pages ``also``, and leave its result, which names ``said``."""
    token = save_protocol.new_token()
    before = [dict(zip(("path", "revision", "sha256", "body"), row, strict=True)) for path in (old, *also) for row in rows(
        root, "SELECT path, revision, sha256, CAST(body AS TEXT) FROM store_pages WHERE path = ?", path)]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "governed write: manage_memory_file", moves=(write.PageMove(old, new),),
        puts=tuple(write.PagePut(path, body(Path(path).stem, f"See [[{new[:-3]}]].")) for path in also)))
    for path in (*also, new):
        exported(writer, path)
    (revision,), = rows(root, "SELECT max(revision) FROM store_audit WHERE path = ?", new)
    reply = {"terminal": {"paths": [old, new], "leaf_result": {"old_path": old, "new_path": new}, "mutated": True},
             "intents": [{"wrote": [*(also if said is None else said), new], "created": []}, {"moved": [[old, new]]}],
             "revision": revision}
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
            save_settle.OUTCOME + token, save_settle.SAVED, save_settle.RESULT + token, json.dumps(reply)))
    folder = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)
    folder.mkdir(mode=0o700, exist_ok=True)
    lines = [{"token": token, "command": "manage_memory_file", "args": {}}, *before]
    (folder / f"{token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return token


def _found(made: dict) -> dict[str, dict[str, int]]:
    """The classes of the faults, for the day of the save and for every later day."""
    return {name: seen["classes"] for name, seen in (*made["commands"]["manage_memory_file"].items(), ("kept", made["kept"]))}


@pytest.mark.parametrize("is_later", [False, True], ids=["on the day", "once the journal is gone"])
def test_a_right_move_is_judged_and_is_no_alarm(stored, writer, is_later):  # noqa: F811
    """Catches an audit that calls each move of the core unproved, so that nobody reads its alarms any more."""
    for path in (GAMMA, DELTA):
        commit(writer, "create_note", path, body(Path(path).stem, "The tide table."))
    token = core_move(stored, writer, GAMMA, SIGMA, DELTA)
    derivation.drain(stored, writer)
    if is_later:
        connection.store_path(stored).with_name(save_audit.JOURNAL_DIRNAME).joinpath(f"{token}.jsonl").unlink()
        now = int(time.time() * 1000) + 60_000
        made = save_audit.run(stored, now, now + 1000, (0, None), stop=threading.Event())
        assert (made["state"], made["kept"]["checked"], made["kept"]["different"]) == (save_audit.NO_SAVES, 3, 0)
        return
    made = audited(stored)
    text = made["commands"]["manage_memory_file"]["text"]
    # The journal has no request, so the audit judges the pages alone.
    assert (made["state"], text["checked"], text["classes"]) == (save_audit.REQUESTS_UNJUDGED, 3, {}), made


def test_a_move_that_wrote_a_page_which_it_does_not_name_is_found(stored, writer):  # noqa: F811
    for path in (GAMMA, DELTA):
        commit(writer, "create_note", path, body(Path(path).stem, "The tide table."))
    core_move(stored, writer, GAMMA, SIGMA, DELTA, said=())
    derivation.drain(stored, writer)
    made = audited(stored)
    assert made["state"] == save_audit.DIFFERENT
    assert _found(made)["text"] == {"unnamed": 1}


def test_a_move_that_names_a_page_which_it_did_not_write_is_found(stored, writer):  # noqa: F811
    for path in (GAMMA, DELTA):
        commit(writer, "create_note", path, body(Path(path).stem, "The tide table."))
    core_move(stored, writer, GAMMA, SIGMA, said=(DELTA,))
    derivation.drain(stored, writer)
    made = audited(stored)
    assert made["state"] == save_audit.DIFFERENT
    assert _found(made)["text"] == {"unproved": 1} and _found(made)["kept"] == {"store_audit:missing": 1}


def test_a_page_that_a_move_left_at_both_paths_is_found(stored, writer):  # noqa: F811
    commit(writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    core_move(stored, writer, GAMMA, SIGMA)
    derivation.drain(stored, writer)
    columns = [name for name, in rows(stored, "SELECT name FROM pragma_table_info('store_pages')") if name != "path"]
    spoil(writer, (f"INSERT INTO store_pages(path, {', '.join(columns)}) SELECT ?, {', '.join(columns)} "  # noqa: S608
                   "FROM store_pages WHERE path = ?", (GAMMA, SIGMA)))
    made = audited(stored)
    assert made["state"] == save_audit.DIFFERENT
    assert _found(made)["text"] == {"unproved": 1} and _found(made)["kept"] == {"store_pages:extra": 1}


@pytest.mark.parametrize("later_ns", [5_000_000, -5_000_000], ids=["a new file", "the file of the same bytes"])
def test_the_time_of_a_page_is_counted_and_blamed_on_no_writer(stored, writer, later_ns):  # noqa: F811
    """Catches an audit that calls the core's pages different in a value that differs in a store which Python alone saved.
    There, no save of the core exists: the page's row keeps the time of its save, and the stored page has the file's."""
    commit(writer, "a save of Python", ALPHA, body("Alpha", "The keeper logs the tide."))
    derivation.drain(stored, writer)
    exported(writer, ALPHA, later_ns=later_ns)
    made = audited(stored)
    assert (made["state"], made["commands"]) == (save_audit.NO_SAVES, {})
    assert (made["python"]["rows"]["different"], made["python"]["rows"]["unjudged"]) == (0, {"pages.mtime_ns": 1})


def test_a_saved_row_is_judged_by_its_receipt_and_its_reply(stored, writer):  # noqa: F811
    """Catches a core whose reply names another version, so that the caller's next edit is refused as stale, an audit that
    calls every saved row unproved, and one that blames the core for an entry that somebody else damaged."""
    def judged(records: dict[str, int], plans: dict[str, int]) -> None:
        # Neither wrote a page whose text could be judged.
        assert follows(audited(stored)) == {
            "add_record": {"text": figures(0), "rows": figures(1, **records)},
            "add_plan_item": {"text": figures(0), "rows": figures(1, **plans)}}

    writer.create_collection(MOORINGS, manifest_text().replace(CID, MOORINGS_ID), why="an invented collection", scaffold=False)
    writer.append_record(MOORINGS_ID, item={"title": "The buoy tender"}, item_key=str(uuid.uuid4()), why="a row that Python saved")
    row_save(stored, writer, "add_record", KEY, "The pilot boat")
    told = row_save(stored, writer, "add_plan_item", OTHER, "The ferry")
    judged({}, {})
    spoil(writer, ("UPDATE store_meta SET value = replace(value, 'after_item_hash\": \"', 'after_item_hash\": \"0') "
                   "WHERE key = ?", (save_settle.RESULT + told,)))
    judged({}, {"unproved": 1})
    # An older row of the same collection, which no save of the core wrote.
    guard = "audit_effects_append_only_update"
    (guarded,), = rows(stored, "SELECT sql FROM sqlite_master WHERE name = ?", guard)
    spoil(writer, (f"DROP TRIGGER {guard}", ()),
          ("UPDATE audit_effects SET hash_after = ? WHERE txn_id = (SELECT min(txn_id) FROM audit_effects JOIN txns USING (txn_id) "
           "WHERE collection_id = ?)", ("0" * 64, MOORINGS_ID)), (guarded, ()))
    judged({}, {"unproved": 1})
    assert audited(stored)["damaged_at"]


def test_a_saved_row_is_judged_by_what_lists_read_of_it(stored, writer):  # noqa: F811
    """Catches a core whose version and receipt are sound and whose current row or agenda date is another one, which
    every list and every count reads."""
    def judged() -> dict[str, dict]:
        return {command: found["rows"] for command, found in audited(stored)["commands"].items()}

    dated = manifest_text().replace(CID, MOORINGS_ID).replace("storage:", "dated: {starts: seen}\nstorage:").replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    seen: {type: date}\n")
    writer.create_collection(MOORINGS, dated, why="an invented collection", scaffold=False)
    # The core saves only to a collection whose rows have columns.
    while writer.migrate_typed_encoding(MOORINGS_ID) == "building":
        pass
    row_save(stored, writer, "add_record", KEY, "The pilot boat", seen="2026-01-02")
    row_save(stored, writer, "edit_record", OTHER, "The ferry", seen="2026-01-03")
    assert judged() == {"add_record": figures(1), "edit_record": figures(1)}
    layout = typed_storage.require_layout(writer.connection, MOORINGS_ID)
    # The collection that the vault was migrated with has rows of the same keys.
    row = f"(SELECT row_id FROM item_rows WHERE item_key = ? AND collection_id = '{MOORINGS_ID}')"  # noqa: S608
    cells = ",".join((*layout.value_columns, "r"))
    spoil(writer, (f"UPDATE {layout.current_relation} SET ({cells}) = (SELECT {cells} FROM {layout.current_relation} "  # noqa: S608
                   f"WHERE row_id = {row}) WHERE row_id = {row}", (OTHER, KEY)))
    assert judged() == {"add_record": figures(1, items=1), "edit_record": figures(1)}
    spoil(writer, (f"UPDATE item_dates SET starts = '2026-01-04' WHERE row_id = {row}", (OTHER,)))  # noqa: S608
    assert judged() == {"add_record": figures(1, items=1), "edit_record": figures(1, item_dates=1)}


def test_a_saved_row_is_judged_by_its_natural_key_and_its_access_marks(stored, writer):  # noqa: F811
    """Catches a core that leaves a row without its natural key, so that Python saves the same boat twice, or without the class
    of its values or of its collection, so that a policy on that class withholds it from nobody."""
    def judged() -> dict[str, dict]:
        return {command: found["rows"] for command, found in audited(stored)["commands"].items()}

    marked = manifest_text().replace(CID, MOORINGS_ID).replace("storage:", "sensitivity: [health]\nstorage:").replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    sensitivity: {type: array, items: {type: string}}\n")
    writer.create_collection(MOORINGS, marked, why="an invented collection", scaffold=False)
    row_save(stored, writer, "add_record", KEY, "The pilot boat", sensitivity=["financial"])
    row_save(stored, writer, "edit_record", OTHER, "The ferry")
    assert judged() == {"add_record": figures(1), "edit_record": figures(1)}
    row = f"collection_id = '{MOORINGS_ID}' AND item_key = ?"
    ((name, marks),) = rows(stored, f"SELECT natural_key, governance_json FROM item_rows WHERE {row}", KEY)  # noqa: S608
    for column, sound, wrong in (
        ("natural_key", name, (None, name.replace("pilot", "piloted"))),
        ("governance_json", marks, (marks.replace('"financial",', ""), marks.replace(',"health"', ""), marks.replace('"tags":[]', '"tags":["quay"]'))),
    ):
        for value in wrong:
            assert value != sound
            spoil(writer, (f"UPDATE item_rows SET {column} = ? WHERE {row}", (value, KEY)))  # noqa: S608
            assert judged() == {"add_record": figures(1, **{f"item_rows.{column}": 1}), "edit_record": figures(1)}
        spoil(writer, (f"UPDATE item_rows SET {column} = ? WHERE {row}", (sound, KEY)))  # noqa: S608
    # A revision that gives the collection a field leaves the marks of its rows. One with another floor makes them anew, and
    # neither save has a part in what that one leaves.
    wider = marked.replace("    count: {type: integer}\n", "    count: {type: integer}\n    berth: {type: string}\n")
    unjudged = {**figures(1), "unjudged": {"item_rows.governance_json": 1}}
    for text, left, sound, found in (
        (wider, marks.replace('"financial",', ""), figures(1), figures(1, **{"item_rows.governance_json": 1})),
        (wider.replace("[health]", "[identity]"), marks, unjudged, unjudged),
    ):
        writer.revise_collection(MOORINGS_ID, manifest_text=text, why="an invented change",
                                 **writer.inspect_collection(MOORINGS_ID)["lifecycle_guards"])
        assert judged() == {"add_record": sound, "edit_record": sound}
        spoil(writer, (f"UPDATE item_rows SET governance_json = ? WHERE {row}", (left, KEY)))  # noqa: S608
        assert judged() == {"add_record": found, "edit_record": sound}


def test_a_row_taken_back_is_judged(stored, writer):  # noqa: F811
    """Catches an audit that calls it unproved, because it has no version after the save, and a core that leaves it in the
    agenda."""
    def judged() -> dict:
        return audited(stored)["commands"]["change_records"]["rows"]

    # Python takes no row back from a collection that shows each row on a page of its own.
    dated = sqlite_text().replace(CID, MOORINGS_ID).replace("storage:", "dated: {starts: seen}\nstorage:").replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    seen: {type: date}\n")
    writer.create_collection(MOORINGS, dated, why="an invented collection", scaffold=False)
    while writer.migrate_typed_encoding(MOORINGS_ID) == "building":
        pass
    for key, title in ((KEY, "The pilot boat"), (OTHER, "The ferry")):
        writer.append_record(MOORINGS_ID, item={"title": title, "seen": "2026-01-02"}, item_key=key, why="an invented row")
    container, version = writer.current_guards(MOORINGS_ID, KEY)
    leave(stored, writer, "change_records", writer.retract_record(
        MOORINGS_ID, item_key=KEY, expected_container_hash=container, expected_item_version=version, why="it was no boat"))
    # A revision does not make the marks of such a row anew from its values, so they can be right by an earlier manifest.
    unjudged = {"unjudged": {"item_rows.governance_json": 1}}
    assert judged() == {**figures(1), **unjudged}
    row = f"(SELECT row_id FROM item_rows WHERE item_key = ? AND collection_id = '{MOORINGS_ID}')"  # noqa: S608
    # A row that keeps its natural key stands in the way of the next one of that name.
    spoil(writer, (f"UPDATE item_rows SET natural_key = 'The pilot boat' WHERE row_id = {row}", (KEY,)))  # noqa: S608
    assert judged() == {**figures(1, **{"item_rows.natural_key": 1}), **unjudged}
    spoil(writer, (f"UPDATE item_rows SET natural_key = NULL WHERE row_id = {row}", (KEY,)))  # noqa: S608
    spoil(writer, (f"UPDATE item_dates SET row_id = {row} WHERE row_id = {row}", (KEY, OTHER)))  # noqa: S608
    assert judged() == {**figures(1, item_dates=1), **unjudged}


def test_an_exported_pack_is_no_page_and_no_row_to_judge(stored, writer):  # noqa: F811
    """Catches an audit that calls an export different or equal, or that lays another commit's page to it: the zip stands
    beside the store, and its result states the revision that the store had. No rule says what its request asks for, so an
    audit of nothing else proves nothing and says so."""
    commit(writer, "edit_note", ALPHA, body("Alpha", "The keeper logs the tide."))
    exported(writer, ALPHA)
    (revision,), = rows(stored, "SELECT max(revision) FROM store_audit")
    path = "Knowledge Base/_Packs/exports/tide-tables-1.0.0.zip"
    token = keep(stored, writer, "manage_packs", {
        "terminal": {"path": path, "leaf_result": {"operation": "manage_packs", "status": "written", "path": path}},
        "intents": [{"wrote": [], "created": []}], "revision": revision})
    # The journal names the zip as every file that Python placed for the save, and the store has no row of it.
    with (connection.store_path(stored).with_name(save_audit.JOURNAL_DIRNAME) / f"{token}.jsonl").open("a", encoding="utf-8") as journal:
        journal.write(json.dumps({"original": path, "sha256": "0" * 64, "inode": 1}) + "\n")
    made = audited(stored)
    nothing = {"checked": 0, "different": 0, "classes": {}, "unchecked": {}, "unjudged": {}}
    unasked = {**nothing, "unchecked": {"no_rule": 1}}
    assert (made["state"], made["saves"], made["commands"]) == (
        save_audit.INCOMPLETE, {"manage_packs": 1}, {"manage_packs": {"text": nothing, "rows": nothing, "asked": unasked}})
    assert (made["kept"]["checked"], made["kept"]["different"], made["examples"]) == (0, 0, [])


def test_a_vault_without_a_knowledge_folder_is_judged_by_its_own_layout(vault_root, monkeypatch):  # noqa: F811
    """Catches an audit whose process takes every vault for a nested one, and so finds each page of this one different."""
    init_vault(vault_root, vault_layout=Layout.ROOT)
    _recording_backup(monkeypatch, [])
    default_migration.migrate_by_default(vault_root, why="drill")
    with connection.open_writer(connection.store_path(vault_root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault_root, handle)
        commit(writer, "a save of Python", "Insights/Sigma tide table.md", body("Sigma tide table", "The harbour master reads the tide table."))
        derivation.drain(vault_root, writer)
    judged = audited(vault_root)["python"]["rows"]
    assert judged["checked"] and not judged["different"], judged


def test_receipts_that_do_not_follow_from_the_last_proved_ones_are_named(stored, writer):  # noqa: F811
    """Catches a store that an older copy replaced: its own chain is whole, and the receipts since that copy are gone."""
    order = save_audit.Order("", "", "", 0, 0, base_seq=9, base_head="f" * 64, pages=0, own_pages=0, seconds=0.0)
    assert save_audit_child._chain(writer.connection, order)["chain"] == "rewritten"


def test_an_audit_process_that_fails_tells_the_place_and_no_text():
    """Catches a log of the service that quotes a page, because the error that ended the process did."""
    order = save_audit.Order("", "", "", 0, 0, base_seq=0, base_head=None, pages=0, own_pages=0, seconds=0.0)
    program = """if True:
        import sys
        from evermatter import save_audit_child as child
        def broken(order):
            try:
                raise ValueError("Sigma tide table")
            except ValueError:
                child.logging.getLogger("evermatter.any").warning("tide", exc_info=True)
                raise
        child.audit, child.connection.store_path, child.layout.bind = broken, lambda root: child.Path(""), lambda root: None
        sys.exit(child.main())
    """
    ended = subprocess.run([sys.executable, "-c", program], input=json.dumps(vars(order)) + "\n", text=True, capture_output=True)
    assert ended.returncode == 1 and "tide" not in ended.stderr
    warned, failed = ended.stderr.strip().splitlines()[-2:]
    assert warned.startswith("WARNING evermatter.any:") and "ValueError at " in warned
    assert failed.startswith("ValueError at ")


def test_an_audit_that_must_end_says_why_and_counts_what_it_did_not_reach(stored, monkeypatch):  # noqa: F811
    """Catches an audit that takes memory from a service under pressure, and one that calls an unfinished audit clean."""
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: True)
    made = audited(stored)
    assert (made["state"], made["stopped"], made["chain"]) == (save_audit.INCOMPLETE, "pressure", None)
    assert not list(connection.store_path(stored).with_name(save_audit.STORE_DIRNAME).glob("scratch-*"))

    report = save_audit.Report(0, 1)
    for line in ({"saves": {"edit_note": 3}, "unread": {}}, {"chain": "proved", "seq": 1, "head": "h"}, {"due": {"edit_note": 3}},
                 {"rows": "edit_note", "token": "t", "page": "p", "classes": []}, {"stopped": "memory"}):
        report.take(line)
    made = report.record()
    assert made["state"] == save_audit.INCOMPLETE
    assert made["commands"]["edit_note"]["rows"] == {
        "checked": 1, "different": 0, "classes": {}, "unchecked": {"stopped_memory": 2}, "unjudged": {}}


@pytest.mark.parametrize(("comes_back", "spoiled", "found"), [
    (False, ("UPDATE store_pages SET body = CAST('Other' AS BLOB) WHERE path = ?", BINNED), "unproved"),
    (False, ("DELETE FROM store_pages WHERE path = ?", BINNED), "unproved"),
    (False, ("DELETE FROM store_binaries WHERE path = ?", f"{BINNED}.meta.json"), "unproved"),
    (False, ("UPDATE store_meta SET value = replace(value, ?, 'Knowledge Base/Notes/Other.md') WHERE key LIKE 'core.result.%'", ALPHA),
     "store_audit.origin:value"),
    (True, ("UPDATE store_pages SET body = CAST('Other' AS BLOB) WHERE path = ?", ALPHA), "unproved"),
    (True, ("INSERT INTO store_binaries(path, sha256, size, revision) SELECT ?, sha256, size, revision FROM store_pages LIMIT 1",
            f"{BINNED}.meta.json"), "unproved"),
], ids=["binned_text", "binned_page_gone", "side_file_gone", "from_elsewhere", "back_text", "side_file_stays"])
def test_a_page_that_went_to_the_bin_or_came_back_is_judged_at_both_paths(stored, writer, comes_back, spoiled, found):  # noqa: F811
    """Catches an audit that calls a right delete unproved or unnamed, and one that does not see that a page which left
    its place is missing in the bin, or that somebody else's bytes came back."""
    moved_save(stored, writer, ALPHA, BINNED)
    if comes_back:
        moved_save(stored, writer, BINNED, ALPHA)
    sound = audited(stored)
    print(json.dumps(sound, indent=1))
    assert (sound["state"], sound["saves_unread"]) == (save_audit.REQUESTS_UNJUDGED, {})  # these journals have no request
    checks = sound["commands"]["manage_memory_file"]
    assert (checks["text"]["different"], checks["rows"]["different"]) == (0, 0)
    assert checks["text"]["checked"] >= 3 and checks["rows"]["checked"]
    spoil(writer, (spoiled[0], (spoiled[1],)))
    made = audited(stored)
    print(json.dumps(made, indent=1))
    assert made["state"] == save_audit.DIFFERENT
    assert found in made["commands"]["manage_memory_file"]["text"]["classes"]


def test_a_name_that_a_binned_page_still_has_is_judged(stored, writer):  # noqa: F811
    """Catches an audit that lets every name of a page in the bin pass, because the delete stores some as left."""
    moved_save(stored, writer, ALPHA, BINNED)
    spoil(writer, ("UPDATE sensitivity_names SET prior = 1 WHERE lookup_key = ? AND prior = 0",
                   (sensitivity_lineage.PATH_KEY + BINNED,)))
    assert audited(stored)["commands"]["manage_memory_file"]["rows"]["classes"] == {"sensitivity_names.prior:value": 1}


@pytest.mark.parametrize("is_refused", [True, False])
def test_the_side_file_of_a_save_has_its_name_only_when_the_save_stands(stored, writer, monkeypatch, is_refused):  # noqa: F811
    """Catches a file that stays in the bin though its page never went there, and one that keeps its temporary name."""
    monkeypatch.setattr(availability, "page_writer", lambda _root: writer)
    placement = binaries.Placement(f"{BINNED}.meta.json", json.dumps({"original_path": ALPHA}).encode())

    def files() -> list[str]:
        return [path.relative_to(stored).as_posix() for path in stored.rglob("_trash/**/*") if path.is_file()]

    with contextlib.suppress(LookupError), save_state_lifecycle.place_side_file(stored, placement) as waiting:
        assert files() == [waiting.temporary]
        assert (stored / waiting.temporary).read_bytes() == placement.data
        if is_refused:
            raise LookupError
        move = write.BinaryMove(waiting.temporary, placement.dst, hashlib.sha256(placement.data).hexdigest(), len(placement.data))
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "manage_memory_file", moves=(write.PageMove(ALPHA, BINNED),), binary_moves=(move,)))
    assert files() == ([] if is_refused else [placement.dst])
    assert waiting.left == []


def _kept(root: Path, at: float, *, stopped: str | None = None, classes: dict[str, int] | None = None) -> dict:
    figures = {"checked": 1, "different": int(bool(classes)), "classes": classes or {}, "unchecked": {}}
    clean = {"checked": 1, "different": 0, "classes": {}, "unchecked": {}}
    return {
        "at": at, "since_ms": 0, "until_ms": int(at * 1000), "seconds": 1.0, "stopped": stopped, "saves": {"edit_note": 1},
        "state": save_audit.DIFFERENT if classes else save_audit.EQUAL, "saves_unread": {}, "python": None,
        "commands": {"edit_note": {"text": clean, "rows": figures}},
        "chain": {"chain": "proved", "seq": 1, "head": "h"}, "examples": [{"page": "a page of the owner"}],
    }


def test_a_difference_stays_in_the_status_after_a_clean_audit_and_names_no_page(stored):  # noqa: F811
    """Catches a finding that the next night's clean audit hides before the owner has seen it, and a private page
    name in a status that support reads."""
    store = private_state.store(stored, save_audit.STORE_DIRNAME)
    audits = [_kept(stored, 1000.0, classes={"pages.title:value": 1}), _kept(stored, 2000.0)]
    private_state.write_record(store, save_audit.RECORD_STEM, {"schema": save_audit.SCHEMA, "audits": audits}, temp_suffix=".tmp")
    block = save_audit.status(stored)
    assert block["state"] == save_audit.EQUAL
    assert block["differences"] == {"edit_note": {
        "last_found": "1970-01-01T00:16:40+00:00", "classes": {"pages.title:value": 1}, "python_too": False}}
    assert "edit_note" in block["summary"] and "a page of the owner" not in json.dumps(block)


def test_what_no_rule_settled_is_named_by_command_and_reason():
    """Catches a clean audit that hides how much of the saves nobody judged."""
    audits = [_kept(Path(), at) for at in (1000.0, 2000.0)]
    figures = {"checked": 1, "different": 0, "classes": {}, "unchecked": {"no_rule_for_set_tags": 2}, "unjudged": {"linked_text": 1}}
    audits[0]["commands"]["edit_note"]["asked"] = figures
    audits[1]["commands"]["edit_note"]["asked"] = {**figures, "unchecked": {"linked_text": 4}}  # one reason in both columns
    unsettled = save_audit._unsettled(audits)
    assert unsettled == {"edit_note": {"no_rule_for_set_tags": 2, "linked_text": 6}}
    for differing in ({}, {"create_note": {"last_found": "2026-01-02T00:00:00", "classes": {}, "python_too": False}}):
        assert "edit_note (linked_text 6, no_rule_for_set_tags 2)" in save_audit._summary(
            audits[-1], differing, unsettled, [], None, None, None)


SWAP, TAGS = "edit_note replace_text", "edit_note set_tags"


@pytest.mark.parametrize(("judged", "unjudged", "state"), [
    (0, 2, save_audit.REQUESTS_UNJUDGED), (1, 2, save_audit.REQUESTS_UNJUDGED), (2, 2, save_audit.EQUAL), (0, 0, save_audit.EQUAL)])
def test_an_audit_that_judged_few_requests_of_a_command_does_not_call_it_equal(judged, unjudged, state):
    """Catches a state that reads as proof for a command of which most saves were not judged by what they asked for."""
    report = save_audit.Report(0, 1)
    for line in ({"saves": {"edit_note": 2}, "unread": {}}, {"chain": "proved", "seq": 1, "head": "h"},
                 {"rows": "edit_note", "token": "t", "page": "p", "classes": []},
                 *({"asked": "edit_note", "operation": SWAP, "token": "t", "page": "p", "classes": []} for _ in range(judged)),
                 *({"asked": "edit_note", "operation": SWAP, "token": "t", "page": "p", "unchecked": "linked_text"}
                   for _ in range(unjudged)),
                 {"kept_due": 0}, {"end": True}):
        report.take(line)
    made = report.record()
    assert (made["state"], made["judged_by_request"]) == (
        state, {SWAP: {"saves": judged + unjudged, "judged": judged, "partly": 0, "different": 0}} if judged + unjudged else {})


@pytest.mark.parametrize(("partly", "is_named"), [(0, False), (2, False), (3, True)])
def test_a_command_whose_saves_are_all_judged_in_part_only_is_named(partly, is_named):
    """Catches a count of judged saves that hides that every one of them has a part that nobody judged."""
    report = save_audit.Report(0, 1)
    for number in range(3):
        report.take({"asked": "edit_note", "operation": SWAP, "token": "t", "page": "p", "classes": [],
                     "unjudged": ["links", "header"] if number < partly else []})
    audit = {**_kept(Path(), 1000.0), **report.record(), "release": save_audit.__version__}
    assert audit["judged_by_request"] == {SWAP: {"saves": 3, "judged": 3, "partly": partly, "different": 0}}
    releases = save_audit._by_release([audit, audit])
    assert releases[save_audit.__version__] == {SWAP: {"saves": 6, "judged": 6, "partly": 2 * partly, "different": 0}}
    for differing in ({}, {"create_note": {"last_found": "2026-01-02T00:00:00", "classes": {}, "python_too": False}}):
        said = save_audit._summary(audit, differing, save_audit._unsettled([audit]), [], None, None, None, releases)
        assert (f"Every judged save of {SWAP} has a part that no rule judged." in said) == is_named


def test_the_saves_of_each_operation_are_counted_apart():
    """Catches fifty equal saves of one operation that are read as proof for another one, and a wrong save that is shown as equal
    because its request was judged."""
    report = save_audit.Report(0, 1)
    for token, operation, more in (("a", SWAP, {"classes": []}), ("b", SWAP, {"classes": []}), ("c", TAGS, {"classes": []}),
                                   ("d", TAGS, {"unchecked": "linked_text"})):
        report.take({"asked": "edit_note", "operation": operation, "token": token, "page": "p", **more})
    for check in ("text", "rows"):  # one save that two checks found wrong is one wrong save
        report.take({check: "edit_note", "operation": TAGS, "token": "c", "page": "p", "classes": ["store_pages.body:value"]})
    made = report.record()
    assert made["judged_by_request"] == {SWAP: {"saves": 2, "judged": 2, "partly": 0, "different": 0},
                                         TAGS: {"saves": 2, "judged": 1, "partly": 0, "different": 1}}
    releases = save_audit._by_release([{**_kept(Path(), 1000.0), **made, "release": "0.9.1"}])
    assert save_audit.said_of(releases) == (f"Of each operation, over the release 0.9.1: {SWAP} 2 equal, 0 different, 0 unjudged; "
                                            f"{TAGS} 0 equal, 1 different, 1 unjudged.")


def _shared(judged: int, unjudged: int, *, reason: str = "linked_text", release: str = save_audit.__version__) -> dict:
    """A kept audit that judged so many swaps of text by their requests, and could not judge the others. It judged all the saves
    of another operation of the command."""
    audit = _kept(Path(), 1000.0) | {"release": release}
    nothing = {"different": 0, "classes": {}, "unjudged": {}}
    return audit | {"requests": {SWAP: {**nothing, "checked": judged, "unchecked": {reason: unjudged}},
                                 TAGS: {**nothing, "checked": 90, "unchecked": {}}}}


@pytest.mark.parametrize(("audits", "stopped"), [
    ([_shared(4, 6)], [SWAP]),
    ([_shared(5, 5)], []),
    ([_shared(0, 9)], []),
    ([_shared(2, 3), _shared(1, 4)], [SWAP]),
    ([_shared(4, 6), _shared(9, 0)], []),
    ([_shared(4, 60, release="0.0.1")], []),
    ([_shared(4, 60, reason=save_audit.ANOTHER_RELEASE)], []),
], ids=["most of them", "half of them", "too few to tell", "over two audits", "judged since", "in an earlier release",
        "saves of an earlier release"])
def test_an_operation_that_the_audits_mostly_cannot_judge_goes_back_to_python(stored, audits, stopped):  # noqa: F811
    """Catches an operation that the core goes on with although most of its saves were judged by nobody, one that the many judged
    saves of another operation hide, and one that is taken from it for saves that say nothing about this release."""
    store = private_state.store(stored, save_audit.STORE_DIRNAME)
    assert save_audit.mostly_unjudged(stored) == frozenset()
    private_state.write_record(store, save_audit.RECORD_STEM, {"schema": save_audit.SCHEMA, "audits": audits}, temp_suffix=".tmp")
    block = save_audit.status(stored)
    assert (sorted(save_audit.mostly_unjudged(stored)), block["mostly_unjudged"]) == (stopped, stopped)
    assert (f"makes the saves of {SWAP} itself" in block["summary"]) == bool(stopped)


def test_the_saves_that_the_audits_of_several_releases_judged_add_up(stored):  # noqa: F811
    """Catches a proof that no operation ever reaches, because each release begins to count again, and a sum that hides which
    releases are in it, so that nobody can leave out those before a repair."""
    store = private_state.store(stored, save_audit.STORE_DIRNAME)
    early, late = _shared(4, 6, release="0.0.1") | {"is_whole": True}, _shared(5, 0) | {"is_whole": True}
    audits = [early, early, _shared(1, 0, release="0.0.2") | {"is_whole": False}, late]
    private_state.write_record(store, save_audit.RECORD_STEM, {"schema": save_audit.SCHEMA, "audits": audits}, temp_suffix=".tmp")
    told = save_audit.status(stored)
    assert told["judged_by_request"][SWAP] == {"saves": 26, "judged": 14, "partly": 0, "different": 0}
    assert {release: shares[SWAP]["judged"] for release, shares in told["judged_by_release"].items()} == {
        "0.0.1": 8, "0.0.2": 1, save_audit.__version__: 5}
    assert told["complete_audits"] == {"0.0.1": 2, save_audit.__version__: 1}
    assert f"over the releases 0.0.1, 0.0.2, {save_audit.__version__}: " in told["summary"]
    assert told["mostly_unjudged"] == []  # of the running release alone, which could judge each of its saves


def test_a_save_of_another_release_is_not_judged_by_the_writers_of_this_one(stored, writer, monkeypatch):  # noqa: F811
    """Catches an audit that blames the right saves of yesterday because an upgrade changed what Python writes."""
    def asked() -> dict:
        return {command: checks["asked"] for command, checks in audited(stored)["commands"].items()}

    another = figures(0, unchecked={save_audit.ANOTHER_RELEASE: 1})
    core_save(stored, writer, "edit_note", DELTA, body("Delta log", "The keeper logs rain."), args={"action": "append"})
    assert asked() == {"edit_note": figures(0, unchecked={"no_rule_for_append": 1})}
    time.sleep(0.01)
    monkeypatch.setattr(save_audit, "__version__", "0.0.2")
    assert asked() == {"edit_note": another}
    core_save(stored, writer, "add_observation", GAMMA, body("Gamma log", "The keeper logs hail."))
    assert asked() == {"edit_note": another, "add_observation": figures(0, unchecked={"request_form": 1})}


def test_a_difference_that_pythons_own_pages_share_is_not_blamed_on_the_core(stored):  # noqa: F811
    """Catches an audit that reads every page wrongly and tells the owner to switch a healthy command back."""
    store = private_state.store(stored, save_audit.STORE_DIRNAME)
    shared = {**_kept(stored, 1000.0, classes={"pages.title:value": 1}), "python": {"rows": {"classes": {"pages.title:value": 9}}}}
    more = {**shared, "commands": _kept(stored, 1000.0, classes={"pages.title:value": 1, "fts.body:value": 1})["commands"]}
    said = []
    for audit in (shared, more):
        record = {"schema": save_audit.SCHEMA, "audits": [audit]}
        private_state.write_record(store, save_audit.RECORD_STEM, record, temp_suffix=".tmp")
        block = save_audit.status(stored)
        said.append((block["state"], block["differences"]["edit_note"]["python_too"], "back to Python" in block["summary"]))
    assert said == [(save_audit.DIFFERENT, True, False), (save_audit.DIFFERENT, False, True)]


def test_the_audit_is_off_unless_the_owners_machine_turns_it_on(tmp_path, monkeypatch):
    """Catches an audit that starts by an upgrade alone, or on a hosted cell."""
    started: list[Path] = []
    monkeypatch.setattr(save_audit, "_run", started.append)
    monkeypatch.delenv(save_audit.SETTING, raising=False)
    assert save_audit.start(tmp_path) is None and save_audit.status(tmp_path)["state"] == save_audit.OFF
    monkeypatch.setenv(save_audit.SETTING, "on")
    with monkeypatch.context() as cell:
        cell.setattr(save_audit.cloud_cell, "cloud_mode_enabled", lambda: True)
        assert save_audit.start(tmp_path) is None
    save_audit.start(tmp_path).join(10)
    save_audit.stop()
    assert started == [tmp_path.resolve()]


@pytest.mark.parametrize(("audits", "hour", "expected"), [
    pytest.param([], 4, True, id="a first audit"),
    pytest.param([(-1, 4, None)], 2, False, id="before the hour of today, yesterday's stands"),
    pytest.param([(-1, 4, None)], 4, True, id="a new day"),
    pytest.param([(0, 3, None)], 23, False, id="once a day"),
    pytest.param([(0, 3, "time")], 23, False, id="one that used its time is the day's"),
    pytest.param([(0, 3, "pressure")], 3, False, id="not at once again after pressure"),
    pytest.param([(0, 3, "pressure")], 5, True, id="again after pressure"),
    pytest.param([(0, 3, "pressure"), (0, 5, "pressure"), (0, 7, "failed")], 23, False, id="not all day long"),
])
def test_an_audit_falls_due_once_a_day_and_soon_again_when_it_was_ended(audits, hour, expected):
    """Catches a day without an audit after one that memory pressure ended, and a machine that audits all day."""
    today = dt.datetime(2026, 5, 20, tzinfo=dt.UTC)
    kept = [{"at": (today + dt.timedelta(days=day, hours=at)).timestamp(), "stopped": stopped} for day, at, stopped in audits]
    assert save_audit.due(kept, today + dt.timedelta(hours=hour, minutes=30)) is expected


def _claims_on(path: str) -> dict[str, str]:
    """The claims on the page at ``path`` that a relation of the store makes: each key with the name that gives it."""
    return {key: named for named in (path, epistemic_graph.page_file_key(path)) for key in sensitivity_lineage.claim_keys(named)}


def _moved(root: Path, writer, change: str) -> None:  # noqa: F811
    """Give the source that `GAMMA` cites, or the unit of it, another place."""
    if change == "its page":
        for old, new in ((BETA, DELTA), (DELTA, SIGMA)):
            write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "an invented tidying", moves=(write.PageMove(old, new),)))
        return
    held = dict(rows(root, "SELECT path, revision FROM store_pages WHERE path IN (?, ?)", BETA, OMEGA))
    lamp = relationships.UnitIdentity("lamp-id", BETA, "lamp")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "an invented tidying",
        puts=(write.PagePut(BETA, b"# Beta\n\nThe lamp room.\n"), write.PagePut(OMEGA, b"# Omega\n\n- [rule] Light the lamp. ^lamp\n")),
        expect={path: write.Expect(revision=revision) for path, revision in held.items()},
        anchor_landings=(unit_anchors.AnchorLanding(
            context_refs.vault_ref(BETA) + "#lamp", replace(lamp, parent_path=OMEGA), require_projected=False, previous=lamp),),
    ))


@pytest.mark.parametrize("fault", [None, "the save lost its claims", "the save claimed a place that the source had left"])
@pytest.mark.parametrize("change", ["its page", "its unit"])
def test_a_remark_is_judged_by_the_place_that_its_source_had(stored, writer, change, fault):  # noqa: F811
    """Catches a daily alarm over each remark whose source was moved later. The owner would switch a healthy command back.
    It also catches an audit that takes a move as an excuse for claims that the save never made right."""
    remark, lamp = b"# Gamma\n\n- [rule] Check the tide. ^tide\n", b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "an invented remark",
        puts=(write.PagePut(GAMMA, remark), write.PagePut(BETA, lamp), write.PagePut(OMEGA, b"# Omega\n\nThe duty log.\n")),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("tide-id", GAMMA, "tide"), relationships.UnitIdentity("lamp-id", BETA, "lamp")),
            added=(relationships.Relationship("to-unit", "tide-id", "cites", "lamp-id"),
                   *([relationships.Relationship("to-page", "tide-id", "derived_from", target_page_path=BETA)]
                     if change == "its page" else [])),
        ),
    ))
    has_left = fault == "the save claimed a place that the source had left"
    if has_left:
        _moved(stored, writer, change)
    core_save(stored, writer, "add_observation", GAMMA, remark + b"\nThe keeper agreed.\n")
    stated = rows(stored, "SELECT lookup_key FROM sensitivity_claims JOIN sensitivity_items ON item_id = stater WHERE key = ?", GAMMA)
    now = BETA if not has_left else SIGMA if change == "its page" else OMEGA
    assert {key for (key,) in stated} == _claims_on(now).keys()
    if not has_left:
        _moved(stored, writer, change)
    if fault is not None:
        spoil(writer, ("DELETE FROM sensitivity_claims WHERE stater = (SELECT item_id FROM sensitivity_items WHERE key = ?)", (GAMMA,)))
    if has_left:
        spoil(writer, *(("INSERT INTO sensitivity_claims(stater, lookup_key, reverse, target) "
                         "SELECT item_id, ?, 0, ? FROM sensitivity_items WHERE key = ?", (*claim, GAMMA)) for claim in _claims_on(BETA).items()))
    judged = audited(stored)["commands"]["add_observation"]["rows"]
    assert (judged["checked"], judged["unchecked"]) == (1, {})
    assert judged["different"] == int(fault is not None), judged["classes"]
