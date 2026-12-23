"""The reading side beside a store whose number a newer program raised, and a collection that holds a removal.

``EARLIER_SOURCE`` names a checkout of the release that reads the number before. Both releases share one engine, one
vault and one state directory, as an upgrade and the way back do. The rows and texts are invented.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

import pytest
import read_door_service
import record_fixtures
from read_door_service import make_release, result_of
from test_collection_store_removals import LEFT, WORDS, forget
from test_read_door_service import (
    ON,
    SHADOW,
    answered,
    compared,
    created,
    same_from_both,
    store_mode_service,
)
from test_read_engine import built_engine  # noqa: F401

from evermatter import mutation_terminal
from evermatter.collection_store import connection, removals, schema
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope
from evermatter.service_manager import ReleaseRecords

pytestmark = pytest.mark.timeout(1500, method="signal")

LEDGER = "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31"
NAMED = {"collection": "Publications ledger"}
NEWER = schema.REMOVAL_EVENTS_SCHEMA_VERSION


@pytest.fixture
def two_releases(tmp_path, built_engine):  # noqa: F811
    """A service on a store of the earlier number, and the interpreters of the earlier and of this release."""
    with ExitStack() as kept, pytest.MonkeyPatch.context() as earlier:
        earlier.setattr(schema, "SCHEMA_VERSION", NEWER - 1)
        (tmp_path / "door").mkdir()
        service = kept.enter_context(store_mode_service(tmp_path / "door", built_engine))
        earlier.setattr(read_door_service, "SOURCE", Path(os.environ["EARLIER_SOURCE"]))
        old = make_release(tmp_path / "door" / "release-earlier", built_engine)
        earlier.undo()
        yield service, old, service.python


def step_to(service, python) -> None:
    """Stop the service; its next start serves this release. The manager otherwise keeps the one that it last served."""
    service.stop()
    service.python = python
    (service.runtime_dir / ReleaseRecords.ACTIVE).unlink()


def serving(service) -> str:
    """The interpreter that the manager recorded for its worker."""
    return ReleaseRecords(service.runtime_dir).active()["python"]


def number(service) -> int:
    with closing(sqlite3.connect(connection.store_path(service.root / "vault"))) as store:
        return int(store.execute("SELECT value FROM store_meta WHERE key='schema_version'").fetchone()[0])


def fill(service) -> None:
    """A page and a collection of three rows; one row held ``WORDS`` in a text and in a reason, and holds them no more."""
    service.owner = service.token()
    service.page = created(service, "Retry policy", "Keep retries bounded #reliability")
    service.mcp("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "scaffold": True,
        "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
        "why": "Track published entries"}}, service.owner)
    service.until(lambda: "error" not in result_of(service.post_mcp("query_records", NAMED, service.owner))["structuredContent"], 60)
    for day, text in ((1, "First entry."), (2, f"{WORDS} every week."), (3, "Third entry.")):
        item = record_fixtures.ledger_item(published_on=f"2026-09-0{day}", slug=f"note-{day}", word_count=day * 10, exact_text=text)
        service.mcp("add_record", {**NAMED, "item": item, "why": f"because {WORDS}" if day == 2 else "Log an entry"}, service.owner)
    rows = lambda: service.mcp("query_records", NAMED, service.owner)["rows"]  # noqa: E731
    service.until(lambda: {"note-2", "note-3"} <= {row["slug"] for row in rows()}, 90)
    row = next(row for row in rows() if row["slug"] == "note-2")
    service.mcp("edit_record", {**NAMED, "record": row["id"], "changes": {"exact_text": "Quiet entry."},
                                "why": "Correct the text"}, service.owner)
    service.until(lambda: "Quiet entry." in json.dumps(rows()), 90)


def reads(service) -> dict:
    """The replies under test, each with the way that it goes through a door which serves."""
    ask = lambda tool, **arguments: lambda: service.post_mcp(tool, arguments, service.owner)  # noqa: E731
    return {
        "page": ("served", ask("read_page", page=service.page["path"])),
        "columns": ("served", ask("query_records", **NAMED, columns=["slug"])),
        "whole rows": ("served", ask("query_records", **NAMED)),
        "filter": ("served", ask("query_records", **NAMED, filters=[{"column": "word_count", "op": "gte", "value": 20}])),
        "sum": ("served", ask("query_records", **NAMED, options={"aggregate": "sum:word_count"})),
        "title": ("served", ask("query_records", title="note-2")),
        "list": ("served", ask("query_records")),
        "history": ("", lambda: service.post_rest("record_memory", {
            "action": "history", **NAMED, "natural_key": {"published_on": "2026-09-02", "slug": "note-2"}})),
        "one collection": ("", lambda: service.post_rest("record_memory", {"action": "inspect", **NAMED})),
    }


def remove(service, *, control_events: int = 0, removal_events: int = 1) -> None:
    """Take ``WORDS`` out of the ledger's history under one removal, while no service runs. ``control_events`` first
    adds so many events that hold them: a list of more than ``CONTROL_RECEIPT_MAX_IDS`` stands in two events."""
    path = connection.store_path(service.root / "vault")
    with connection.open_writer(path, lease_check=lambda: True) as handle, library_scope():
        writer = CollectionWriter(service.root / "vault", handle)
        if control_events:
            with writer._mutation():
                row, manifest, _ = writer._collection(LEDGER)
                for _ in range(control_events):
                    facts = {"counts": {}, "ids": {}}
                    txn = writer._txn(row, manifest, "store_reconcile", WORDS, None, None, effects=facts, control=True)
                    writer._insert_txn(txn, {
                        "_control_receipt": mutation_terminal.CONTROL_RECEIPT_MARKER, "receipt_version": 1,
                        "operation": "store_reconcile", "collection_id": LEDGER, "transition_id": txn["transition_id"],
                        "commit_seq": txn["commit_seq"], **facts, "outcome": "committed"})
        before = removals_in(writer.connection)
        events, _ = forget(writer, LEDGER)
        assert removals_in(writer.connection) == before + removal_events
    print("== a removal in", removal_events, "events names", len(events))


def removals_in(store) -> int:
    return store.execute("SELECT count(*) FROM txns WHERE operation=? AND collection_id=?", (removals.OPERATION, LEDGER)).fetchone()[0]


def digest(service) -> str:
    """Of every row in the store; the file's own bytes also change when a last reader folds the write-ahead log in."""
    found = hashlib.sha256()
    with closing(sqlite3.connect(connection.store_path(service.root / "vault"))) as store:
        tables = store.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%' ORDER BY name")
        for (name,) in tables.fetchall():
            for row in store.execute(f'SELECT * FROM "{name}"'):
                found.update(repr((name, row)).encode())
    return found.hexdigest()


def test_the_door_reads_a_store_of_the_newer_number_and_a_collection_with_a_removal(two_releases, monkeypatch):
    """Catches a reply that the raised number, a removal event or the cut that it names changes in one process alone,
    and an earlier release that answers from the newer store with anything but a refusal."""
    service, old, new = two_releases
    service.python = old
    service.running(**ON)
    fill(service)
    assert (serving(service), number(service)) == (str(old), NEWER - 1)
    by_the_earlier = same_from_both(service, reads(service))
    assert WORDS in by_the_earlier["history"][2], by_the_earlier["history"][2][:2000]

    step_to(service, new)
    by_the_newer = same_from_both(service, reads(service))
    assert (serving(service), number(service)) == (str(new), NEWER)
    print("== changed by the step alone:", [name for name in by_the_newer if by_the_newer[name] != by_the_earlier[name]])

    service.stop()
    remove(service)
    after = same_from_both(service, reads(service))
    changed = [name for name in after if after[name] != by_the_newer[name]]
    print("== changed by the removal:", changed)
    assert WORDS not in str(after) and LEFT in after["history"][2]
    assert "history" in changed and not {"page", "columns", "whole rows", "filter", "sum", "title"} & set(changed), changed

    service.running(**SHADOW)
    calls = {name: call for name, (way, call) in reads(service).items() if way == "served"}
    for name, call in calls.items():
        found = compared(service, "read_memory" if name == "page" else "record_memory", call, "same", "differs")
        assert found["differs"]["count"] == 0, (name, found)
    print("== shadow", {command: service.shadow(command)["compared"] for command in ("read_memory", "record_memory")})

    # Ordinary saves after the removal, then one more whose list stands in two events.
    service.running(**ON)
    rows = {row["slug"]: row["id"] for row in service.mcp("query_records", NAMED, service.owner)["rows"]}
    service.mcp("edit_record", {**NAMED, "record": rows["note-1"], "changes": {"exact_text": "First entry, again."},
                                "why": "Correct the text"}, service.owner)
    service.mcp("manage_memory", {"operation": "records.retract", "arguments": {
        **NAMED, "item_id": rows["note-3"], "why": "Entered twice"}}, service.owner)
    left = lambda: service.mcp("query_records", NAMED, service.owner)["rows"]  # noqa: E731
    service.until(lambda: {row["slug"] for row in left()} == {"note-1", "note-2"} and "again" in json.dumps(left()), 90)
    saved = same_from_both(service, reads(service))
    assert "First entry, again." in saved["whole rows"][2] and "note-3" not in saved["whole rows"][2]
    service.stop()
    remove(service, control_events=mutation_terminal.CONTROL_RECEIPT_MAX_IDS + 4, removal_events=2)
    in_two = same_from_both(service, reads(service))
    print("== changed by the removal in two events:", [name for name in in_two if in_two[name] != saved[name]])
    assert WORDS not in str(in_two)

    # The way back: the earlier release on the store that this one wrote.
    step_to(service, old)
    before = digest(service)
    monkeypatch.setattr(read_door_service, "READY_SECONDS", 90)
    try:
        service.start(**ON)
        print("== the earlier release says that it is ready")
    except AssertionError as error:
        print("== the earlier release is not ready:", str(error)[-6000:])
    print("== exit code of its manager:", service.process and service.process.poll())
    for name, (_, call) in reads(service).items():
        try:
            status, _, text = answered(call)
        except Exception as error:  # noqa: BLE001 - what the caller sees is the finding
            print(f"== {name}: no reply, {type(error).__name__}: {str(error)[:200]}")
            continue
        print(f"== {name}: {status} {text[:700]}")
        assert "note-1" not in text and "retries bounded" not in text, f"{name}: an earlier release answered from a newer store"
    service.stop()
    refusal = """
import json, os
from evermatter import service_manager
from evermatter.collection_store import connection, schema
root = os.environ["EVERMATTER_VAULT_PATH"]
found = {"number": schema.SCHEMA_VERSION, "manager": service_manager.vault_state_verdict(root)}
for name in ("open_reader", "store_reader"):
    try:
        with getattr(connection, name)(connection.store_path(root)):
            found[name] = "opened"
    except connection.CollectionStoreError as error:
        found[name] = str(error)[:300]
print(json.dumps(found))
"""
    said = service.run(refusal)
    print("== the earlier release's own readers:", json.dumps(said))
    assert said["number"] == NEWER - 1 and said["manager"]["verdict"] == "refuse"
    assert digest(service) == before


def test_a_number_that_rises_under_a_running_door_gives_no_wrong_reply(two_releases):
    """Catches a wrong reply, or a door or an engine that dies, when a newer program raises the number under it."""
    service, old, _ = two_releases
    service.python = old
    service.running(**ON)
    fill(service)
    calls = {name: call for name, (_, call) in reads(service).items()}
    before = {name: service.through(lambda call=call: answered(call)) for name, call in calls.items()}
    pids = {process: service.pid(process) for process in ("worker", "door", "engine")}
    try:
        with connection.open_writer(connection.store_path(service.root / "vault"), lease_check=lambda: True):
            print("== the newer program opened the store beside the running service")
    except Exception as error:  # noqa: BLE001 - whether it may is part of the finding
        print("== the newer program was refused:", type(error).__name__, str(error)[:300])
    print("== number", number(service))
    for name, call in calls.items():
        reply, way = service.through(lambda call=call: answered(call))
        print(f"== {name}: {way!r}, before {before[name][1]!r}, the same reply: {reply == before[name][0]}")
        if reply != before[name][0]:
            print("   ", reply[0], reply[2][:260])
            assert "note-1" not in reply[2] and "retries bounded" not in reply[2], f"{name}: a wrong reply"
    assert {process: service.pid(process) for process in pids} == pids
