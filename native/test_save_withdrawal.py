"""A release drill through the live save route, the owner switch and a new worker."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sqlite3
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_agenda import dated_plan
from test_collection_store_writer import CID, manifest_path
from test_managed_collections_migration import loopback_coordinator
from test_read_door_recall import recall, saved
from test_read_door_service import LEASE_CREDENTIAL, created, page_of, store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_save_rebuild import PAGE_FAULTS
from test_save_route import (
    FAULTS,
    INTAKE,
    STATUS,
    _confirmed,
    _made,
    _observe,
    _switch,
    _telling_writers,
    _times,
    _until_none_waits,
    open_every_command,
)
from write_conformance.cases import entry
from write_conformance.cases_pack_export import UNCHECKED

from evermatter import save_route, state_migration, stored_rows
from evermatter.collection_store import connection

COMMAND = "add_observation"
ON = {f"{save_route.SETTING_PREFIX}{COMMAND.upper()}": "on", "EVERMATTER_SAVE_AUDIT": "on",
      "EVERMATTER_BUSY_INTAKE_AFTER_SECONDS": "600"}
#: Every command that this release may switch on. One without a save in the second drill fails it.
KINDS = save_route._OPEN
#: How many rows and notes the second drill makes beforehand for saves that use one up: more than the core ever left to Python.
SPARE = 12
#: The tables that name a page by its path and that no page may be named in once it has left the path.
NAMED_BY_PATH = ("pages", "wikilink_keys", "store_path_keys", "store_canonicity")
SOUNDINGS, SOUNDINGS_ID = manifest_path().replace("/Work/", "/Soundings/"), CID[:-1] + "9"
#: The rows of this one are documents, as an older release kept them. The rows of the other two are cells.
MOORINGS, MOORINGS_ID = manifest_path().replace("/Work/", "/Moorings/"), CID[:-1] + "8"
pytestmark = pytest.mark.timeout(600, method="signal")

# The shared fault harness already kills the engine around its commit and drops
# its reply. Add the owner's switch at the existing commit confirmation seam.
WITHDRAWAL = """
from evermatter import save_rebuild
repair = save_rebuild.stage

def pause_after_closing(writer, *args):
    window = save_rebuild.interval(writer.connection)
    if window and window.audit_end is not None and Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("hold-repair").exists():
        return False
    return repair(writer, *args)

save_rebuild.stage = pause_after_closing

def turn_off(point, engine):
    if point == "owner-off":
        save_route.switch(("add_observation",), "off")
        Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("off-time").write_text(str(__import__("time").monotonic()))
    else:
        original_change(point, engine)

original_change, change = change, turn_off
"""

#: While the file ``spoil`` is there, the file beside a page in the bin gets other bytes than the store recorded.
SPOILED_SIDE_FILES = """
from evermatter.vault_store import binaries
rename = binaries._rename

def renamed(root, entry, *rest):
    is_done = rename(root, entry, *rest)
    if entry.dst.endswith(".meta.json") and Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("spoil").exists():
        (root / entry.dst).write_text("{}")
    return is_done

binaries._rename = renamed
"""

PROJECTIONS = """
import json, os, sqlite3
from pathlib import Path
from evermatter import artifact_role_state, due_state
from evermatter.governance.principal import library_scope
root = Path(os.environ["EVERMATTER_VAULT_PATH"])
due = due_state.load(root)
roles, stale = {}, []
path = artifact_role_state.store_path(root)

def undated(section, key, payload):
    # The row of a page names the version that it was read from by its time, and the twins save at two times.
    row = json.loads(payload)
    if section == "pages" and "generation" in row and row.pop("generation") != artifact_role_state._generation(root, key):
        stale.append(key)
    return section, key, json.dumps(row)

if path.exists():
    with library_scope(), sqlite3.connect(path) as db:
        roles["rows"] = sorted(undated(*row) for row in db.execute("SELECT section, key, payload FROM rows"))
        for table in ("edges", "aliases"):
            roles[table] = sorted(db.execute(f"SELECT * FROM {table}"))
print(json.dumps({"due": due_state._without_bookkeeping(due) if due else None, "roles": roles, "stale": stale}))
"""

#: What Python makes of the whole vault for its reminders. A service does so when a caller reads them, and none reads here.
REMINDERS = """
import json, os
from pathlib import Path
from evermatter import due_state
from evermatter.governance.principal import library_scope
with library_scope():
    due_state.reconcile(Path(os.environ["EVERMATTER_VAULT_PATH"]))
print(json.dumps(True))
"""

PLANT_PROJECTION_FAULTS = """
import json, os, sqlite3
from pathlib import Path
from evermatter import artifact_role_state, due_state
root = Path(os.environ["EVERMATTER_VAULT_PATH"])
due_path = due_state.state_path(root)
payload = json.loads(due_path.read_text())
payload.setdefault("claims", {})["invented-extra-claim"] = {"title": "Incorrect extra claim"}
due_path.write_text(json.dumps(payload))
path = artifact_role_state.store_path(root)
if not path.exists():
    artifact_role_state.persist(root, {"pages": {}, "origins": {}, "dependencies": {},
                                      "aliases": {}, "reverse": {}, "support_epoch": 0})
with sqlite3.connect(path) as db:
    db.execute("INSERT INTO rows VALUES (?, ?, ?)", ("pages", "invented-extra-role", "{}"))
print(json.dumps(True))
"""

#: The service makes the collection with this id as an older release did, and no pass of its own converts it.
DOCUMENTS = f"""
from evermatter.collection_store import typed_storage
convert = typed_storage.migrate_batch

def unless_it_keeps_documents(conn, collection_id, *args, **named):
    return "ready" if collection_id == "{MOORINGS_ID}" else convert(conn, collection_id, *args, **named)

typed_storage.migrate_batch = unless_it_keeps_documents
"""

#: The tables with the index keys of a collection's documents. The index of a collection in cells reads the cells.
KEY_TABLES = """
def key_tables(db, path):
    return [name for (name,) in db.execute(
        "SELECT 'cq_' || replace(m.collection_id, '-', '') || '_' || m.generation FROM query_projection_mappings AS m "
        "JOIN collections AS c USING (collection_id) WHERE c.encoding = 'json-v1' AND m.state = 'ready' AND c.manifest_path = ?",
        (path,))]
"""

#: What Python derives from each row of the three collections, by the row's title: its key is drawn at random.
ROWS = KEY_TABLES + """
import json, os
from contextlib import closing
from pathlib import Path
from evermatter.collection_store import connection, typed_storage
root, found = Path(os.environ["EVERMATTER_VAULT_PATH"]), {}
with closing(connection.open_reader(connection.store_path(root), governed=False)) as db:
    for collection, path in db.execute("SELECT collection_id, manifest_path FROM collections").fetchall():
        for key, values in typed_storage.collection_values(db, collection):
            row, encoding = db.execute(
                "SELECT row_id, encoding FROM items WHERE collection_id = ? AND item_key = ?", (collection, key)).fetchone()
            dates = db.execute("SELECT * FROM item_dates WHERE row_id = ?", (row,))
            names = [column[0] for column in dates.description]
            found[f"{path}: {values['title']}"] = {
                "encoding": encoding,
                "keys": [kept for table in key_tables(db, path)
                         for kept in db.execute(f"SELECT keys_json FROM {table} WHERE row_id = ?", (row,))],
                "values": {name: value for name, value in values.items() if value != key},
                "dates": [{name: value for name, value in zip(names, one) if name != "row_id"} for one in dates],
                "references": db.execute("SELECT field_path, match FROM item_references WHERE row_id = ? ORDER BY 1, 2",
                                         (row,)).fetchall(),
            }
print(json.dumps(found))
"""

#: One wrong row for each kind of save, as a fault of the core would leave it, the lost links of the pages that name what
#: the core made or moved, and the lost classes of a page.
PLANT_KIND_FAULTS = KEY_TABLES + """
import json, os
from pathlib import Path
from evermatter.collection_store import connection, typed_storage
root, rows = Path(os.environ["EVERMATTER_VAULT_PATH"]), {*json.loads(os.environ["SPOILED_ROWS"])}
with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
    with handle.transaction() as tx:
        for path in json.loads(os.environ["SPOILED_PAGES"]):
            assert tx.execute("UPDATE pages SET title = 'Wrong title' WHERE path = ?", (path,)).rowcount == 1
        for path in json.loads(os.environ["SPOILED_LINKS"]):
            assert tx.execute("DELETE FROM graph_edges WHERE source_path = ?", (path,)).rowcount > 0, path
        assert tx.execute("DELETE FROM sensitivity_support WHERE item_id = (SELECT item_id FROM sensitivity_items WHERE key = ?)",
                          (os.environ["SPOILED_CLASSES"],)).rowcount > 0
        for collection, path in tx.execute("SELECT collection_id, manifest_path FROM collections").fetchall():
            for key, values in [*typed_storage.collection_values(tx, collection)]:
                if (name := f"{path}: {values['title']}") not in rows:
                    continue
                rows.remove(name)
                (row,) = tx.execute("SELECT row_id FROM items WHERE collection_id = ? AND item_key = ?", (collection, key)).fetchone()
                for table in ("item_dates", *key_tables(tx, path)):
                    assert tx.execute(f"DELETE FROM {table} WHERE row_id = ?", (row,)).rowcount > 0, (name, table)
        assert not rows, rows
print(json.dumps(True))
"""

#: The rows of a page at a path that it has left.
PLANT_LEFT_PATHS = """
import json, os
from pathlib import Path
from evermatter.collection_store import connection
with connection.open_writer(connection.store_path(Path(os.environ["EVERMATTER_VAULT_PATH"])), lease_check=lambda: True) as handle:
    with handle.transaction() as tx:
        for left, stands in json.loads(os.environ["SPOILED_LEFT"]).items():
            for table in json.loads(os.environ["NAMED_BY_PATH"]):
                names = [name for _, name, *_ in tx.execute(f"PRAGMA table_info({table})")]
                said = ", ".join("?" if name == "path" else name for name in names)
                copied = tx.execute(f"INSERT INTO {table}({', '.join(names)}) SELECT {said} FROM {table} WHERE path = ?", (left, stands))
                assert copied.rowcount == 1, (table, left)
print(json.dumps(True))
"""

FILL_LOG = r"""
import json, os
from pathlib import Path
from evermatter import kbdir, layout, vault
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import derivation, write

root = Path(os.environ["EVERMATTER_VAULT_PATH"])
layout.bind(root)
log = kbdir.managed_join("log.md")
with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
    (before,) = handle.connection.execute("SELECT body FROM store_pages WHERE path = ?", (log,)).fetchone()
    ceiling = vault.LOG_ROTATE_BYTES_DEFAULT
    entry = b"\n## [2024-01-01] observe | Invented tide checks\n\n> The test mark was read.\n"
    text = before + entry * ((ceiling - len(before) - 768) // len(entry))
    assert 0 < ceiling - len(text) < 1024
    writer = CollectionWriter(root, handle)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "seed_drill", puts=(write.PagePut(log, text),)))
    derivation.drain(root, writer)
print(json.dumps({"log_bytes": len(text), "rotation_bytes": ceiling}))
"""

_TWIN_PARTS = ("vault", "state", "lease-service")


def _keep_opening(service, opening):
    """Make both arms start at the same path, with the same store and lease witness."""
    service.stop()
    opening.mkdir()
    for part in _TWIN_PARTS:
        shutil.copytree(service.root / part, opening / part, symlinks=True)
    with closing(sqlite3.connect(service.root / "coordinator.sqlite")) as held:
        with closing(sqlite3.connect(opening / "coordinator.sqlite")) as saved:
            held.backup(saved)


def _derived(service, page):
    """The whole contents of the fixture page's tables by their natural keys. The store thread writes the rows of a save
    after its answer, so this waits until none are owed."""
    with closing(stored_rows.reader(service.state() / connection.STORE_FILENAME)) as conn:
        service.until(lambda: conn.execute(
            "SELECT EXISTS(SELECT 1 FROM store_projection_queue) OR EXISTS(SELECT 1 FROM store_derivation_queue)"
        ).fetchone() == (0,), 60)
        raw, columns = stored_rows.read(conn, stored_rows.STORE, dict.fromkeys(PAGE_FAULTS))
    result = {}
    for address, row in raw.items():
        if page in address.key or page in row:
            named = dict(zip(columns[address.sink, address.table], row, strict=True))
            if address.table == "pages":
                named.pop("mtime_ns")  # the twins share bytes and have separate file clocks
            result[address] = named
    return result


@contextmanager
def _python_from(service, opening, candidate):
    """Serve the kept opening again with Python alone. What the stopped service had moves to ``candidate``."""
    candidate.mkdir()
    for part in _TWIN_PARTS:
        (service.root / part).rename(candidate / part)
        shutil.copytree(opening / part, service.root / part, symlinks=True)
    with loopback_coordinator(opening, LEASE_CREDENTIAL) as url:
        service.environment["EVERMATTER_WRITER_LEASE_URL"] = url
        try:
            service.start()
            service.owner, service.intake = service.token(), service.run(INTAKE)
            yield
        finally:
            service.stop()


def _projection_differences(candidate, other):
    different = []
    for section in ("categories", "claims", "bindings", "recurrence"):
        if (candidate["due"] or {}).get(section) != (other["due"] or {}).get(section):
            different.append(section)
    if candidate["roles"] != other["roles"]:
        different.append("roles")
    if {*candidate["stale"]} - {*other["stale"]}:
        different.append("stale")
    return different


def _python_twin(service, opening, candidate, pages, sent):
    rebuilt = {address: row for page in pages for address, row in _derived(service, page).items()}
    assert rebuilt
    service.stop()
    projections = service.run(PROJECTIONS)
    assert projections["due"] is not None, "completion must cover a persisted due projection"
    assert service.run(PLANT_PROJECTION_FAULTS)
    planted = _projection_differences(projections, service.run(PROJECTIONS))
    assert planted == ["claims", "roles"], planted
    print(f"DUE-COMPARISON components={len(planted)} faults_seen={len(planted)}")
    with _python_from(service, opening, candidate):
        for key, path, text in sent:
            _observe(service, path, text, key)
        _until_none_waits(service)
        assert _made(service)["core"] == 0
        expected = {address: row for page in pages for address, row in _derived(service, page).items()}
        differences = [address for address in rebuilt.keys() | expected.keys()
                       if rebuilt.get(address) != expected.get(address)]
        assert not differences, [_apart(address, rebuilt.get(address), expected.get(address)) for address in differences[:4]]
        service.stop()
        assert service.run(REMINDERS)
        reminders = service.run(PROJECTIONS)
        assert reminders["due"] is not None and reminders["roles"]
        apart = _projection_differences(projections, reminders)
        assert not apart, f"The projections differ in {apart}: " + json.dumps(
            [{part: (arm["due"] or {}).get(part) for part in apart} for arm in (projections, reminders)])[:1500]
        return len(expected), len({address.table for address in expected})


def _until_store(service, state, seconds):
    """Wait until the store says ``state`` of its rebuild. A wait that ends too late tells what the rebuild still owes."""
    try:
        service.until(lambda: service.run(STATUS)["store"]["state"] == state, seconds)
    except AssertionError as error:
        error.add_note(f"The rebuild stands at {json.dumps(service.run(STATUS)['store'])}")
        raise


def test_owner_off_during_a_save_and_restart_during_its_rebuild(tmp_path, built_engine):  # noqa: F811
    with store_mode_service(tmp_path / "cell", built_engine) as service:
        open_every_command(service)
        packages = next((service.root / "release").glob("lib/python*/site-packages"))
        faults = FAULTS.replace('"involvement", "stuck"), []', '"involvement", "stuck", "owner-off"), []')
        (packages / "save_faults.py").write_text(faults + WITHDRAWAL)
        service.start()
        service.owner, service.intake = service.token(), service.run(INTAKE)
        page = created(service, "Invented tide checks", "Keep a list of tide observations.")["path"]
        chart = created(service, "Invented tide chart", "A chart of high water.")["path"]
        plans, today = manifest_path("planning"), datetime.now(UTC).date()
        reminder = "Read the invented tide chart"
        saved(service, "manage_memory", {"operation": "plans.create", "arguments": {
            "manifest_path": plans, "why": "Track invented work.",
            "manifest_text": dated_plan().replace("strategy: markdown-items", "strategy: sqlite"),
        }})
        saved(service, "add_plan_item", {"collection": plans, "why": "Queue the invented reminder.", "item": {
            "title": reminder, "kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week",
            "window_start": str(today - timedelta(days=1)), "window_end": str(today + timedelta(days=1)),
        }})
        due_today = recall(service, "What is due today?")
        service.until(lambda: reminder in due_today().text, 45)
        opening = tmp_path / "opening"
        service.stop()
        log = service.run(FILL_LOG)
        assert 0 < log["rotation_bytes"] - log["log_bytes"] < 1024
        _keep_opening(service, opening)
        service.start(**ON)
        service.owner, service.intake = service.token(), service.run(INTAKE)

        sent = []

        def core_accepted() -> bool:
            before = _made(service)["core"]
            key = f"opening-{len(sent)}"
            statement = f"At invented station {len(sent)}, see [[Invented tide chart]]."
            _observe(service, page, statement, key)
            sent.append((key, page, statement))
            _until_none_waits(service)
            return _made(service)["core"] > before

        with _telling_writers(service):
            service.until(core_accepted, 120)
        opened = service.run(STATUS)["store"]
        assert (opened["state"], opened["commands"]) == ("open", [COMMAND])

        lost = "The engine's answer dropped after it saved."
        (service.root / "fault").write_text("lost")
        answer = _observe(service, page, lost, key="lost-answer")
        sent.append(("lost-answer", page, lost))
        if answer.get("state") == "queued":  # a busy service said that it makes the save later
            service.until(lambda: _times(service, page, lost) > 0, 45)
        assert _times(service, page, lost) == 1, answer
        service.until(core_accepted, 120)

        held = service.root / "hold-repair"
        held.touch()
        core_before_off = _made(service)["core"]
        (service.root / "fault").write_text("owner-off")
        statement = "The operator withdrew the engine during its save."
        off = service.root / "off-time"
        next_text = "Python saved while the repair was held."
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(_observe, service, page, statement, "withdrawn-save") for _ in range(2)]
            service.until(off.exists, 120)
            reply = _observe(service, chart, next_text, key="python-next")
            elapsed = time.monotonic() - float(off.read_text())
            assert reply.get("state") != "queued", reply
            for call in calls:
                try:
                    call.result()
                except httpx.HTTPError:
                    # A lost connection is retried below with the same save key.
                    pass
        assert elapsed < 5, f"Python's next save took {elapsed:.3f}s from off"
        assert _made(service)["core"] == core_before_off
        answer = _observe(service, page, statement, key="withdrawn-save")
        sent.extend((("withdrawn-save", page, statement), ("python-next", chart, next_text)))
        if answer.get("state") == "queued":
            service.until(lambda: _times(service, page, statement) > 0, 45)
        assert _times(service, page, statement) == 1
        assert _times(service, chart, next_text) == 1
        _until_store(service, "rebuilding", 30)
        owed = service.run(STATUS)["store"]
        assert owed["audit_start"] == opened["audit_start"]
        assert owed["audit_end"] > owed["audit_start"]
        assert owed["completed_at"] is None

        # Hard restart, so coverage cannot come from an orderly shutdown flush.
        worker = service.pid("worker")
        os.kill(worker, signal.SIGKILL)
        service.until(lambda: service.pid("worker") not in (0, worker)
                      and service.get("/health/ready").status_code == 200, 120)
        assert service.run(STATUS)["store"]["audit_end"] == owed["audit_end"]
        held.unlink()
        _until_store(service, "completed", 120)
        finished = service.run(STATUS)["store"]
        assert finished["audit_end"] == finished["audit_through"]
        service.until(lambda: reminder in recall(service, "What is due today?")().text, 45)
        for _key, path, text in sent:
            # A save writes the whole path of a page into a link, so the text is looked for up to its link.
            assert _times(service, path, text.partition("[[")[0]) == 1
        compared_rows, compared_tables = _python_twin(service, opening, tmp_path / "mixed", (page, chart), sent)
        print(json.dumps({"drill": "live-off-restart", "distinct_saves": len(sent),
                          "audit_rows": finished["audit_end"] - finished["audit_start"],
                          "next_python_seconds": elapsed,
                          "compared_rows": compared_rows, "compared_tables": compared_tables,
                          "reminders_survived": 1}))


def _dated(title, identity, indexes="", fields="") -> str:
    """A dated collection whose rows also name a page."""
    return (f"---\ntype: collection\nexomem_id: {identity}\ntitle: {title}\nsemantic_profile: records\n"
            "collection_version: 1\nschema_version: 1\nlifecycle: active\ndated: {starts: begins}\n"
            f"storage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n{indexes}item_schema:\n  natural_key: [title]\n"
            "  fields:\n    title: {type: string, required: true}\n    begins: {type: date}\n    chart: {type: link}\n"
            f"{fields}---\n")


def _save(service, command, arguments, key):
    """The answer to a save once it is applied. A busy service refuses it for a while."""
    replies = []

    def done() -> bool:
        replies.append(_confirmed(lambda: service.mcp(command, arguments, service.owner, key=key)))
        return "error" not in replies[-1]

    try:
        service.until(done, 120)
    except AssertionError as error:
        error.add_note(f"{command} said {replies[-1:]}")
        raise
    _until_none_waits(service)
    _until_it_rests(service)
    return replies[-1]


def _until_it_rests(service):
    """Wait until the store worked out what the last save owes. Until then the core leaves a page that goes to the bin or
    comes out of it to Python, whose save owes again, so a caller that never pauses gets no such save from the core."""
    owes = ("SELECT path FROM store_derivation_queue UNION ALL SELECT key FROM sensitivity_owed "
            "UNION ALL SELECT lookup_key FROM sensitivity_retired WHERE pending = 1 "
            "UNION ALL SELECT item FROM sensitivity_removals WHERE inputs IS NOT NULL")
    with closing(stored_rows.reader(service.state() / connection.STORE_FILENAME)) as conn:
        try:
            service.until(lambda: not conn.execute(owes).fetchall(), 60)
        except AssertionError as error:
            error.add_note(f"The store still owes {conn.execute(owes).fetchall()}")
            raise


def _unclocked(value):
    """``value`` without the times that it holds and without the digests that follow from them."""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        value = re.sub(r"\d{4}-\d\d-\d\d[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.\d+)?)?(Z|[+-][0-9]{2}:?[0-9]{2})?", "<time>", value)
        # The name of a page in the bin starts with the time of its delete.
        value = re.sub(r"_trash/\d{4}-\d\d-\d\d/\d{6}-", "_trash/<time>-", value)
        # Each program draws the id of a page that it makes.
        value = re.sub(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "<id>", value)
        # And the id of a link between two pages, which has no hyphens.
        value = re.sub(r"\b[0-9a-f]{32}\b", "<id>", value)
        # A whole digest, or its first 16 digits, as a graph node keeps them of the text of its page.
        return re.sub(r"\b[0-9a-f]{16}(?:[0-9a-f]{48})?\b", "<digest>", value)
    return value


def _stored(service, page):
    """The text of the page as the store has it, or None where no page is. A reply shows a link by the title of its page once
    the titles are at hand, and as it is stored until then."""
    with closing(stored_rows.reader(service.state() / connection.STORE_FILENAME)) as conn:
        [text] = conn.execute("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", (page,)).fetchone() or (None,)
    return text


def _body(service, page):
    """What the store has below the header of the page."""
    return _stored(service, page).partition("\n---\n")[2]


def _kinds(service, pages):
    """The texts of the pages, and what is derived from them and from the rows, in the terms in which two runs at two times
    agree."""
    found = {}
    for page in pages:
        alike = defaultdict(list)  # the rows of a page whose keys agree without their digests
        for address, row in _derived(service, page).items():
            key = (address.table, _unclocked(page), *(str(_unclocked(part)) for part in address.key))
            alike[key].append({name: _unclocked(value) for name, value in row.items()})
        for key, rows in alike.items():
            found |= {(*key, *([number] if number else [])): row for number, row in enumerate(sorted(rows, key=repr))}
        found["text", _unclocked(page)] = {"text": _unclocked(_stored(service, page))}
        with closing(stored_rows.reader(service.state() / connection.STORE_FILENAME)) as conn:
            found["classes", _unclocked(page)] = {"classes": conn.execute(
                "SELECT s.class, s.basis FROM sensitivity_support s JOIN sensitivity_items i USING (item_id) WHERE i.key = ? "
                "ORDER BY 1, 2", (page,)).fetchall()}
    return found, service.run(ROWS)


def _still_named(service, paths):
    """The tables that name one of the paths, which no page has any more."""
    with closing(stored_rows.reader(service.state() / connection.STORE_FILENAME)) as conn:
        return {(table, path) for table in NAMED_BY_PATH for path in paths
                if conn.execute(f"SELECT 1 FROM {table} WHERE path = ?", (path,)).fetchone()}


def _in_the_bin(service, title):
    """Where the page of this title lies in the bin of this twin."""
    with closing(stored_rows.reader(service.state() / connection.STORE_FILENAME)) as conn:
        [(path,)] = conn.execute("SELECT path FROM store_pages WHERE path LIKE '%\\_trash/%' ESCAPE '\\' AND path LIKE ?",
                                 (f"%{title}.md",)).fetchall()
    return path


def _packed(service, name):
    """The files in the zip of this name, which no store holds."""
    [zipped] = (service.root / "vault").rglob(name)
    with zipfile.ZipFile(zipped) as held:
        return {one: _unclocked(held.read(one)) for one in held.namelist()}


def _command(kind):
    """The command that the owner switches for this kind of save: its own name, or the one of its operation."""
    return {"link_observation": "edit_note", "decide_review_item": "connect_memory"}.get(kind) or save_route._OPERATIONS.get(kind, kind)


def _spelled(kind, arguments):
    """The tool and the arguments by which a caller asks for this kind of save."""
    if kind == "link_observation":
        return "edit_note", {"action": kind, **arguments}
    return ("manage_memory", {"operation": kind, "arguments": arguments}) if "." in kind else (kind, arguments)


def _apart(key, found, expected):
    """The columns in which a rebuilt row and Python's row differ."""
    if found is None or expected is None:
        return key, "only in Python's twin" if found is None else "only in the rebuild"
    return key, {name: (found.get(name), expected.get(name)) for name in found.keys() | expected.keys()
                 if found.get(name) != expected.get(name)}


def _id_of(service, collection, title, query="query_records"):
    """The id by which a caller names the row with this title, at the version that it has now."""
    rows = service.mcp(query, {"collection": collection, "limit": 100}, service.owner)["rows"]
    return next(row["id"] for row in rows if row["title"] == title)


def _suggested(service, title):
    """The id by which a caller accepts the relation that is suggested for the page with this title."""
    found = []

    def listed():
        queue = service.mcp("list_review_items", {"queue": "relation_suggestions", "limit": 200}, service.owner)
        found.extend(item["id"] for group in queue.get("groups", ()) for item in group["items"]
                     if item["from"].removesuffix(".md").endswith(f"/{title}"))
        return bool(found)

    service.until(listed, 60)
    return found[0]


@pytest.mark.timeout(1200, method="signal")
@pytest.mark.parametrize("moves", [False, True], ids=["all_but_the_move", "the_move_last"])
def test_one_save_of_each_kind_is_rebuilt_as_python_writes_it(tmp_path, built_engine, moves):  # noqa: F811
    """Catches a command whose rows stay as the core left them after its owner took the commands back, a page whose
    rows the core wrote because it links to a note that the core made or moved, a path that keeps the rows of a page which
    left it, and an edit of the core that the owner cannot undo. The move has a case of its own, so that its fault does not
    hide what the other kinds do."""
    with store_mode_service(tmp_path / "cell", built_engine) as service:
        # A new vault keeps its originals in a shared pool, which the core leaves to Python. This one is an older vault.
        state_migration.clear_shared_originals_intent(service.root / "vault", authority_check=lambda: True)
        open_every_command(service)
        packages = next((service.root / "release").glob("lib/python*/site-packages"))
        (packages / "save_faults.py").write_text(FAULTS + DOCUMENTS)
        service.start()
        service.owner, service.intake = service.token(), service.run(INTAKE)
        page = created(service, "Invented tide checks", "Keep a list of tide observations.")["path"]
        chart = created(service, "Invented tide chart", "A chart of high water.")["path"]
        claims = created(service, "Invented tide claims", "Keep what the survey supposes.")["path"]
        plans = manifest_path("planning")
        for operation, path, text in (
                ("plans.create", plans, dated_plan().replace("strategy: markdown-items", "strategy: sqlite")),
                ("records.create", SOUNDINGS, _dated("Soundings", SOUNDINGS_ID)),
                ("records.create", MOORINGS, _dated(
                    "Moorings", MOORINGS_ID, "indexes:\n  by_depth:\n    keys: [{field: depth, direction: desc}, {field: begins}]\n",
                    "    depth: {type: number}\n    gear: {type: object}\n"))):
            saved(service, "manage_memory", {"operation": operation, "arguments": {
                "manifest_path": path, "why": "Track invented work.", "manifest_text": text}})
        begun = _save(service, "save_episode", {
            "subject": "Tide survey", "summary": "Set out the invented tide marks.", "worked_on": ["Set the marks"],
        }, "survey-begins")
        recap = begun["source"]["path"]
        # It names the notes that the drill makes later, so a save of one of them derives this page again.
        names = " and ".join(f"[[Invented tide log {number}]]" for number in range(SPARE))
        index = created(service, "Invented tide index", f"Read {names}.")["path"]
        for number in range(SPARE):
            created(service, f"Early tide table {number}", f"Table {number} was read from the pier.")
            _save(service, "add_record", {"collection": SOUNDINGS, "why": "Record an invented sounding.", "item": {
                "title": f"Kept sounding {number}", "begins": "2030-01-01", "chart": "[[Invented tide chart]]"}}, f"kept-{number}")
            _save(service, COMMAND, {
                "note": claims, "category": "finding", "kind": "hypothesis", "anchor": f"claim-{number}",
                "text": f"Station {number} runs late.", "unlinked_reason": "An invented remark stands alone."}, f"claim-{number}")
            saved(service, "create_note", {"title": f"Tide round {number}", "type": "insight", "content": (
                f"Round {number} follows [[Invented tide chart]].\n\n## Observations\n- [finding] Round {number} is long.\n")})
        _save(service, "add_plan_item", {"collection": plans, "why": "Queue the invented outing.", "item": {
            "title": "Kept outing", "kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week",
            "window_start": "2030-01-02", "window_end": "2030-01-03"}}, "kept-outing")
        # A page for each delete, move and class, and one in the bin for each restore. A page of its own names the first two.
        managed, papers = page.partition("Notes/")[0], []
        for number in range(SPARE):
            for title in ("Old pier card", "Old pier list", "Named pier card"):
                saved(service, "create_note", {"title": f"{title} {number}", "type": "insight", "unlinked_reason": "standalone",
                                               "content": f"Pier {number}.\n\n## Observations\n- [finding] Lamp {number} burns.\n"})
            papers.append(f"{managed}Invented papers/Pier paper {number}.md")
            for operation, arguments in (("files.create", {"content": f"# Pier paper {number}\n\nA list.\n", "parents": True}),
                                         ("files.delete", {"confirm": True})):
                saved(service, "manage_memory", {"operation": operation, "arguments": {"path": papers[-1], **arguments}})
        named = " and ".join(f"[[Old pier card {number}]], [[Old pier list {number}]]" for number in range(SPARE))
        # It gives no reason to stand alone. The review of one that did holds for its exact text, so a move that changes a
        # link in it goes back to Python.
        saved(service, "create_note", {"title": "Invented pier index", "type": "insight", "content": (
            f"Read {named}.\n\n## Observations\n- [finding] The pier has an index.\n")})
        pier = page_of(service, "Invented pier index")["path"]
        folder = page_of(service, "Old pier card 0")["path"].rpartition("/")[0]
        listed = service.mcp("inspect_memory", {"operation": "files.trash", "arguments": {}}, service.owner)
        binned = [entry(listed, f"Pier paper {number}.md") for number in range(SPARE)]
        skill = f"{managed}Skills/invented-lamp/SKILL.md"
        saved(service, "manage_memory", {"operation": "files.create", "arguments": {"path": skill, "content": (
            "---\nname: invented-lamp\ndescription: Use when an invented lamp is lit.\n---\n\n# Invented lamp\n\n1. Fill it.\n")}})

        calls = (
            (COMMAND, lambda number: {
                "note": page, "category": "finding", "unlinked_reason": "An invented remark stands alone.",
                "text": f"At invented station {number}, see [[Invented tide chart]]."}),
            ("save_episode", lambda number: {
                "subject": "Tide survey", "summary": f"Read the invented tide marks, round {number}.",
                "worked_on": ["Read the marks"], "episode": begun["episode"]}),
            ("add_record", lambda number: {
                "collection": SOUNDINGS, "why": "Record an invented sounding.",
                "item": {"title": f"Sounding {number}", "begins": "2030-01-02", "chart": "[[Invented tide chart]]"}}),
            ("add_record", lambda number: {
                "collection": MOORINGS, "why": "Record an invented mooring.",
                "item": {"title": f"Mooring {number}", "begins": "2030-01-04", "chart": "[[Invented tide chart]]", "depth": 12.5,
                         "gear": {"chain": {"links": 40, "ends": [None, 1.0]}, "Buoy": "red"}}}),
            ("add_plan_item", lambda number: {
                "collection": plans, "why": "Queue the invented outing.",
                "item": {"title": f"Outing {number}", "kind": "outcome", "status": "active", "commitment": "committed",
                         "horizon": "week", "window_start": "2030-01-02", "window_end": "2030-01-03"}}),
            ("create_note", lambda number: {
                "title": f"Invented tide log {number}", "type": "insight", "unlinked_reason": "An invented log stands alone.",
                "content": f"Log {number} of [[Invented tide chart]].\n\n## Observations\n- [finding] High water at {number}.\n"}),
            ("edit_note", lambda number: {
                "note": page, "action": "replace_text", "why": "An invented change.",
                "old_text": f"Keep {number or 'a'} list of tide observations.", "new_text": f"Keep {number + 1} list of tide observations.",
                "unlinked_reason": "An invented remark stands alone."}),
            # The page of the claim keeps its text, so no entry of the audit names it.
            ("link_observation", lambda number: {
                "note": claims, "unit": f"claim-{number}", "kind": "hypothesis", "why": "An invented change.",
                "links": [{"relation": "supports", "page": chart}]}),
            ("connections.create_entity", lambda number: {
                "entity_type": "concept", "name": f"Invented tide lamp {number}", "summary": f"Lamp {number} of the survey."}),
            ("decide_review_item", lambda number: {
                "review_item": _suggested(service, f"Tide round {number}"), "decision": "accept", "relation": "refines",
                "why": "The text says so."}),
            ("supersede_note", lambda number: {
                "note": f"Early tide table {number}", "title": f"Later tide table {number}", "why": "An invented change.",
                "content": f"Table {number} was read from the quay.\n\n## Observations\n- [finding] Low water at {number}.\n",
                "unlinked_reason": "An invented table stands alone."}),
            ("edit_record", lambda number: {
                "collection": SOUNDINGS, "why": "Correct an invented sounding.", "changes": {"begins": f"2030-02-{number + 1:02}"},
                "record": _id_of(service, SOUNDINGS, f"Kept sounding {number}")}),
            ("edit_plan_item", lambda number: {
                "collection": plans, "why": "Move the invented outing.", "changes": {"window_end": f"2030-01-{number + 4:02}"},
                "plan_item": _id_of(service, plans, "Kept outing", "query_plan_items")}),
            ("save_source", lambda number: {
                "title": f"Pier letter {number}", "source_kind": "letter", "content": f"Letter {number} asks for lamp oil.\n"}),
            ("save_evidence", lambda number: {
                "scope": "Invented pier", "category": "Lamp logs", "name": f"lamp-hours-{number}.txt",
                "title": f"Pier lamp hours {number}", "text": f"The lamp burned {number} hours.\n"}),
            ("files.delete", lambda number: {
                "path": f"{folder}/Old pier list {number}.md", "confirm": True, "force_orphan": True}),
            ("files.recover", lambda number: {"trash_path": binned[number]}),
            ("files.classify", lambda number: {
                "path": f"{folder}/Named pier card {number}.md", "sensitivity": ["identity"], "reason": "An invented name."}),
            ("pack.export", lambda number: {
                "pack": "invented-lamps", "accept": [*UNCHECKED], "selection": {
                    "version": f"1.0.{number}", "title": "Invented lamps", "description": "Keeps the lamps.", "skills": [skill]}}),
            ("schema.save", lambda number: {
                "subject": "document-forms", "why": "An invented form.",
                "proposal": {"upsert": {f"pier-sheet-{number}": {"label": "An invented sheet"}}},
                "expected_hash": service.mcp("inspect_memory", {"operation": "schema.inspect", "arguments": {
                    "subject": "document-forms", "limit": 1}}, service.owner)["content_hash"]}),
            ("files.move", lambda number: {
                "old_path": f"{folder}/Old pier card {number}.md", "new_path": f"{folder}/Moved pier card {number}.md"}),
        )
        assert {_command(kind) for kind, _ in calls} == {*KINDS}
        assert {kind for kind, _ in calls if kind.startswith("files.")} == {*save_route._ACCEPTED["manage_memory_file"]}
        calls = tuple(call for call in calls if moves or call[0] != "files.move")
        opening = tmp_path / "opening"
        _keep_opening(service, opening)
        on = {**ON, **{f"{save_route.SETTING_PREFIX}{command.upper()}": "on" for command in KINDS}}
        service.running(**on)
        service.owner, service.intake = service.token(), service.run(INTAKE)

        sent, bodies = [], []
        for kind, arguments in calls:
            def by_the_core(kind=kind, arguments=arguments) -> bool:
                before, number = _made(service, _command(kind))["core"], sum(each[1] == kind for each in sent)
                if kind == "edit_note":
                    bodies.append(_body(service, page))
                _save(service, *_spelled(kind, arguments(number)), f"kind-{len(sent)}")
                sent.append((f"kind-{len(sent)}", kind, arguments, number))
                return _made(service, _command(kind))["core"] > before

            try:
                service.until(by_the_core, 120)
            except (AssertionError, IndexError) as error:  # an IndexError: no page is left
                error.add_note(f"The saves of {kind} by writer: {dict(_made(service, _command(kind)))}")
                raise
        opened = service.run(STATUS)["store"]
        assert (opened["state"], opened["commands"]) == ("open", sorted(KINDS))

        # The last save of each kind was the core's. Only what was saved since the core began is rebuilt.
        last = {kind: number for _, kind, _, number in sent}
        made = [page_of(service, f"{title} {last[command]}")["path"]
                for command, title in (("create_note", "Invented tide log"), ("supersede_note", "Later tide table"),
                                       ("save_source", "Pier letter"), ("save_evidence", "Pier lamp hours"),
                                       ("connections.create_entity", "Invented tide lamp"), ("decide_review_item", "Tide round"))]
        classed, binned_title = f"{folder}/Named pier card {last['files.classify']}.md", f"Old pier list {last['files.delete']}"
        spoiled_pages = (page, recap, claims, *made, papers[last["files.recover"]], classed)
        left = (f"{folder}/{binned_title}.md", binned[last["files.recover"]])
        if moves:
            spoiled_pages += (f"{folder}/Moved pier card {last['files.move']}.md",)
            left += (f"{folder}/Old pier card {last['files.move']}.md",)
        soundings = sum(arguments(number)["collection"] == SOUNDINGS for _, kind, arguments, number in sent if kind == "add_record")
        spoiled_rows = [f"{SOUNDINGS}: Sounding {soundings - 1}", f"{MOORINGS}: Mooring {last['add_record']}",
                        f"{SOUNDINGS}: Kept sounding {last['edit_record']}", f"{plans}: Kept outing",
                        f"{plans}: Outing {last['add_plan_item']}"]
        service.stop()
        assert not _still_named(service, left)
        service.environment |= {"SPOILED_PAGES": json.dumps(spoiled_pages), "SPOILED_LINKS": json.dumps((index, pier, claims)),
                                "SPOILED_ROWS": json.dumps(spoiled_rows), "SPOILED_CLASSES": classed,
                                "SPOILED_LEFT": json.dumps(dict.fromkeys(left, page)), "NAMED_BY_PATH": json.dumps(NAMED_BY_PATH)}
        assert service.run(PLANT_KIND_FAULTS)
        # A start also writes the page of a kept text anew, whoever saved it, and Python's run below starts only once. That
        # look begins at the original, so the original waits elsewhere. Only the rows of its page are compared.
        (service.root / "vault" / made[3].removesuffix(".md")).rename(tmp_path / "original-of-the-evidence")
        # This drill asks what the rebuild drops. The watcher and each opening of the store drop rows of a path that no page
        # has, so the watcher is off, and these rows come after the service has opened its store.
        service.start(**on, EVERMATTER_DISABLE_FILE_WATCHER="1")
        assert _derived(service, page)
        assert service.run(PLANT_LEFT_PATHS)
        pages = (*spoiled_pages, index, pier, *left, f"{managed}_Schema/document-forms.yaml")
        assert f"pier-sheet-{last['schema.save']}" in _stored(service, pages[-1])
        spoiled, rows = _kinds(service, (*pages, _in_the_bin(service, binned_title)))
        assert len(_still_named(service, left)) == len(left) * len(NAMED_BY_PATH)
        assert not spoiled["classes", classed]["classes"]
        assert [row["title"] for (table, *_), row in spoiled.items() if table == "pages"].count("Wrong title") >= len(spoiled_pages)
        assert not any(rows[name]["dates"] or rows[name]["keys"] for name in spoiled_rows)

        _switch(service, "off")
        _until_store(service, "completed", 120)
        finished = service.run(STATUS)["store"]
        assert (finished["owes"], finished["skipped"], finished["stopped"]) == ([], {}, None)
        assert not _still_named(service, left)
        rebuilt = _kinds(service, (*pages, _in_the_bin(service, binned_title)))
        assert rebuilt[0]["classes", classed]["classes"]
        packed = _packed(service, f"invented-lamps*1.0.{last['pack.export']}*.zip")
        documents = [row for title, row in rebuilt[1].items() if title.startswith(MOORINGS)]
        assert documents and all(row["encoding"] == "json-v1" and row["keys"] for row in documents), documents

        # The last replacement in the edited note was the core's too. Its owner puts the earlier text back.
        undone = service.mcp("read_page", {"page": page, "part": "history"}, service.owner)["revision_history"]["revisions"][0]
        assert _body(service, page) != bodies[-1]
        _save(service, "edit_note", {"note": page, "action": "revert", "revision": undone["version"],
                                     "why": "Take back an invented change.",
                                     "unlinked_reason": "An invented remark stands alone."}, "take-back")
        assert _body(service, page) == bodies[-1]
        service.stop()

        with _python_from(service, opening, tmp_path / "mixed"):
            for key, kind, arguments, number in sent:
                _save(service, *_spelled(kind, arguments(number)), key)
            assert not any(_made(service, command)["core"] for command in KINDS)
            assert packed == _packed(service, f"invented-lamps*1.0.{last['pack.export']}*.zip")
            for found, expected in zip(rebuilt, _kinds(service, (*pages, _in_the_bin(service, binned_title))), strict=True):
                assert expected
                different = [key for key in found.keys() | expected.keys() if found.get(key) != expected.get(key)]
                assert not different, [_apart(key, found.get(key), expected.get(key)) for key in different[:4]]
        print(json.dumps({"drill": "one-of-each-kind", "saves": len(sent), "page_rows": len(rebuilt[0]),
                          "collection_rows": len(rebuilt[1])}))


@pytest.mark.timeout(1200, method="signal")
def test_a_wrong_deletion_gives_the_files_back_to_python(tmp_path, built_engine):  # noqa: F811
    """Catches a deletion that leaves another file beside the page in the bin, and whose command stays with the core all the same.
    Nobody turns the switch here: the check after the commit does. Python then rebuilds what the core wrote and makes the next
    deletion, and both pages come back with their exact text."""
    spare, command = 12, "manage_memory_file"
    with store_mode_service(tmp_path / "cell", built_engine) as service:
        open_every_command(service)
        packages = next((service.root / "release").glob("lib/python*/site-packages"))
        (packages / "save_faults.py").write_text(FAULTS + SPOILED_SIDE_FILES)
        service.start()
        service.owner, service.intake = service.token(), service.run(INTAKE)
        managed = created(service, "Invented pier checks", "Keep a list of pier lamps.")["path"].partition("Notes/")[0]
        papers = [f"{managed}Invented papers/Lamp paper {number}.md" for number in range(spare)]
        for number, path in enumerate(papers):
            saved(service, "manage_memory", {"operation": "files.create", "arguments": {
                "path": path, "content": f"# Lamp paper {number}\n\nLamp {number} burns.\n", "parents": True}})
        texts = {path: _stored(service, path) for path in papers}
        service.running(**ON, **{f"{save_route.SETTING_PREFIX}{command.upper()}": "on"})
        service.owner, service.intake = service.token(), service.run(INTAKE)

        spoil, deleted = service.root / "spoil", []
        spoil.touch()

        def delete() -> bool:
            """Delete the next page. The answer is whether the core did."""
            before, path = _made(service, command)["core"], papers[len(deleted)]
            _save(service, *_spelled("files.delete", {"path": path, "confirm": True}), f"paper-{len(deleted)}")
            deleted.append(path)
            return _made(service, command)["core"] > before

        with _telling_writers(service, command):
            service.until(delete, 120)
        spoil.unlink()
        wrong = deleted[-1]
        _until_store(service, "completed", 240)
        finished = service.run(STATUS)["store"]
        assert (finished["owes"], finished["skipped"], finished["stopped"]) == ([], {}, None)
        assert not delete()
        for path in (wrong, deleted[-1]):
            title = path.rpartition("/")[2].removesuffix(".md")
            entry_path = _in_the_bin(service, title)
            assert (_stored(service, path), _stored(service, entry_path)) == (None, texts[path])
            _save(service, *_spelled("files.recover", {"trash_path": entry_path, "restore_path": path}), f"back-{title}")
            assert _stored(service, path) == texts[path]
        print(json.dumps({"drill": "wrong-deletion", "deleted": len(deleted)}))
