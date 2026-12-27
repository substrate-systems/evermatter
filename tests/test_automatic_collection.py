"""An agent-initiated Records collection creation is bounded by the server.

`change_records` `create` takes `automatic: true`. The flag is honoured only inside the bounds of
`evermatter.automatic_collection`; a refusal creates nothing and a create without the flag is unchanged.
Cases drive the dispatcher that MCP, REST and the CLI share, on a real temporary store.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import uuid
from contextlib import closing, nullcontext
from dataclasses import replace

import pytest
from conftest import initialize_vault_state_offline
from test_collection_rollups import DAILY, FIELDS
from test_collection_rollups import manifest as rollup_manifest
from test_collection_store_s1_gate import A_PATH, _until
from test_collection_store_service import (
    Service,
    _retitle,
    _store_thread_held_with_intake_on,
    cutovers_wait,
    installed,
    late_clock,
    published,
    routed,
    store_meta,
    use_adopter_state,
)
from test_collection_store_service import call as served_call
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_single_purpose_tools_mcp import _call, _session
from test_single_purpose_tools_mcp import build as build  # noqa: F401 - the fixture, by name
from test_write_intake import _hold_and_queue, _send, _wait_for_state
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_no_loss import _command

from evermatter import (
    automatic_collection,
    commands,
    envelope,
    prominence,
    restructure,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import admission, authority, connection, runtime
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.structured_collections import CollectionError
from evermatter.writer_lease import invoke_command

OWNER = owner_principal(surface="mcp")
WHY = "capture recurring work"


@pytest.fixture(autouse=True)
def silent_capture(tmp_path, monkeypatch):
    """The owner's setting at balanced prominence: proactive_capture is silent, on a config of its own."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.delenv("EVERMATTER_PROMINENCE", raising=False)
    monkeypatch.delenv("EVERMATTER_SURFACE", raising=False)
    prominence.write_prominence("balanced")
    assert envelope.active()["proactive_capture"] == "silent"
    with request_scope(OWNER):
        yield


def records_manifest(title: str, index: int = 0, *, fields: int = 2, natural_key: str = "title") -> str:
    """The writer fixture's Records manifest under its own title and id, with `fields` string fields."""
    body = "".join(f"    {name}: {{type: string}}\n" for name in ["title", *(f"f{n}" for n in range(1, fields))])
    text = manifest_text().replace(
        "    title: {type: string, required: true}\n    count: {type: integer}\n", body
    )
    return text.replace(CID, f"{CID[:-2]}{index:02x}").replace("title: Work", f"title: {title}").replace(
        "natural_key: [title]", f"natural_key: [{natural_key}]"
    )


def call(store, tool_name, /, **arguments):
    command = next(command for command in commands.COMMANDS if command.name == tool_name)
    with preview_store(store.root, store.handle):
        return invoke_command(command, store.root, **arguments)


def create(store, title, text, **flags):
    return call(
        store, "record_memory", action="create", manifest_path=manifest_path().replace("Work", title),
        manifest_text=text, why=WHY, scaffold=False, **flags,
    )


def refused(store, title, text) -> dict:
    """The error object that surfaces send for an automatic create the server refuses."""
    with pytest.raises(OpError) as error:
        create(store, title, text, automatic=True)
    return error.value.as_public_dict()


def inventory(store) -> dict[str, dict]:
    return {row["title"]: row for row in call(store, "record_memory", action="inspect")["collections"]}


def stored_collections(store) -> int:
    with store.read_snapshot():
        return store.connection.execute("SELECT COUNT(*) FROM collections").fetchone()[0]


def test_a_minimal_automatic_creation_commits_and_the_inventory_reports_it(store):
    receipt = create(store, "Ledger", records_manifest("Ledger"), automatic=True)
    # A later create without the flag runs on the writer: the preview-bound dispatcher serves only a store's first create.
    plain = store.create_collection(
        manifest_path().replace("Work", "Notebook"), records_manifest("Notebook", 1), why=WHY, scaffold=False
    )

    listed = inventory(store)
    assert receipt["automatic"] is True and "automatic" not in plain
    assert listed["Ledger"]["created_automatically"] is True
    assert listed["Notebook"]["created_automatically"] is False


def test_the_inventory_reads_the_create_records_once_however_many_store_collections_it_lists(store):
    def create_record_reads() -> int:
        statements: list[str] = []
        store.connection.set_trace_callback(statements.append)
        try:
            inventory(store)
        finally:
            store.connection.set_trace_callback(None)
        return sum("$.automatic" in statement for statement in statements)

    def make(title, index, **flags):
        store.create_collection(
            manifest_path().replace("Work", title), records_manifest(title, index), why=WHY, scaffold=False, **flags
        )

    make("Ledger", 0, automatic=True)
    one_collection = create_record_reads()
    make("Notebook", 1)
    make("Roster", 2, automatic=True)
    make("Journal", 3)

    listed = inventory(store)
    assert create_record_reads() == one_collection == 1
    assert {title: row["created_automatically"] for title, row in listed.items()} == {
        "Ledger": True, "Notebook": False, "Roster": True, "Journal": False,
    }


@pytest.mark.parametrize("level", ["advisory", "off"])
def test_an_automatic_creation_needs_silent_capture(store, level):
    envelope.set_disposition("proactive_capture", level)

    error = refused(store, "Ledger", records_manifest("Ledger"))

    assert error["code"] == "AUTOMATIC_CREATION_REFUSED"
    assert error["bound"] == "proactive_capture" and error["disposition"] == level
    # Under advisory the agent proposes and creates after the user confirms; under off it creates only on the user's request.
    way = error["message"].split("; ")[-1]
    assert way == (
        "create it without `automatic` only if the user asked for it" if level == "off"
        else "propose the collection to the user, and create it without `automatic` after they confirm"
    )
    assert stored_collections(store) == 0
    # What the owner asked for stays served: the same manifest, without the flag, still creates.
    assert create(store, "Ledger", records_manifest("Ledger"))["operation"] == "create"


def test_a_schema_over_the_field_bound_is_refused_and_creates_without_the_flag(store):
    over = records_manifest("Ledger", fields=automatic_collection.MAX_FIELDS + 1)

    error = refused(store, "Ledger", over)

    assert error["bound"] == "fields"
    assert error["fields"] == automatic_collection.MAX_FIELDS + 1
    assert stored_collections(store) == 0
    assert create(store, "Ledger", over)["operation"] == "create"


def imported(text: str, names: list[str]) -> str:
    """`text` with a saved import that fills `names` from the columns of a csv export of the same names."""
    mapping = {"format": "csv", "mapping": {"fields": {name: name for name in names}}}
    return text.replace("\n---\n", f"\nimports: {json.dumps({'export': mapping})}\n---\n", 1)


def test_twenty_fields_that_a_saved_import_fills_create_automatically(store):
    names = ["title", *(f"f{n}" for n in range(1, 20))]
    text = imported(records_manifest("Ledger", fields=20), names)

    assert create(store, "Ledger", text, automatic=True)["automatic"] is True


def test_fields_past_the_bound_are_refused_beside_an_import(store):
    """The import fills two fields, so the rest still pass the bound by one."""
    text = imported(records_manifest("Ledger", fields=automatic_collection.MAX_FIELDS + 3), ["title", "f1"])

    error = refused(store, "Ledger", text)

    assert error["bound"] == "fields" and error["fields"] == automatic_collection.MAX_FIELDS + 1


def test_a_schema_at_the_field_bound_is_accepted(store):
    at_bound = records_manifest("Ledger", fields=automatic_collection.MAX_FIELDS)

    assert create(store, "Ledger", at_bound, automatic=True)["automatic"] is True


VIEW = "views:\n  recent:\n    query:\n      columns: [title]\n"


@pytest.mark.parametrize(
    ("extra", "declared"),
    [
        pytest.param(VIEW, "views", id="saved view"),
        pytest.param("governance:\n  note: kept\n", "governance", id="governance"),
        pytest.param("templates: []\n", "templates", id="templates"),
    ],
)
def test_a_manifest_key_that_the_minimal_manifest_does_not_emit_is_refused(store, extra, declared):
    error = refused(store, "Ledger", records_manifest("Ledger").replace("\n---\n", "\n" + extra + "---\n"))

    assert error["bound"] == "authored_features" and error["declared"] == [declared]
    assert stored_collections(store) == 0


def test_an_item_schema_key_that_the_minimal_manifest_does_not_emit_is_refused(store):
    error = refused(store, "Ledger", records_manifest("Ledger").replace("  fields:\n", "  dependencies: []\n  fields:\n"))

    assert error["bound"] == "authored_features" and error["declared"] == ["item_schema.dependencies"]


def test_a_manifest_that_declares_a_rollup_is_refused(store):
    with_rollup = rollup_manifest(rollups=DAILY, fields=FIELDS, summary=False, title="Ledger")

    error = refused(store, "Ledger", with_rollup)

    assert error["bound"] == "authored_features" and error["declared"] == ["rollups"]


def nested_manifest(properties: int) -> str:
    """`Ledger` with three item fields, one of them an object that declares `properties` fields of its own."""
    nested = "".join(f"        p{n}: {{type: string}}\n" for n in range(properties))
    return records_manifest("Ledger").replace(
        "    f1: {type: string}\n", "    f1: {type: string}\n    meta:\n      type: object\n      properties:\n" + nested
    )


def test_the_properties_of_an_object_field_count_toward_the_field_bound(store):
    error = refused(store, "Ledger", nested_manifest(automatic_collection.MAX_FIELDS - 2))

    assert error["bound"] == "fields" and error["fields"] == automatic_collection.MAX_FIELDS + 1
    assert create(store, "Ledger", nested_manifest(automatic_collection.MAX_FIELDS - 3), automatic=True)["automatic"] is True


def test_a_collection_that_is_not_records_is_refused(store):
    planning = manifest_text("planning").replace("title: Work", "title: Ledger")

    with pytest.raises(OpError) as error:
        call(store, "record_memory", action="create", manifest_path=manifest_path("planning"), manifest_text=planning,
             why=WHY, scaffold=False, automatic=True)

    assert error.value.as_public_dict()["bound"] == "profile"


#: Ten automatic creations fill one day: one saved export often holds several tables.
DAY = [f"Table {n}" for n in range(10)]


def test_the_eleventh_automatic_creation_in_a_day_is_refused_and_a_plain_create_is_not(store):
    def make(title, index, **flags):
        return store.create_collection(
            manifest_path().replace("Work", title), records_manifest(title, index), why=WHY, scaffold=False, **flags
        )

    for index, title in enumerate(DAY):
        assert make(title, index, automatic=True)["automatic"] is True  # the tenth is still allowed

    with pytest.raises(CollectionError) as error:
        make("Journal", len(DAY), automatic=True)

    assert error.value.code == "AUTOMATIC_CREATION_REFUSED"
    assert error.value.details["bound"] == "daily" and error.value.details["created"] == len(DAY)
    assert make("Journal", len(DAY))["operation"] == "create"


def test_replaying_the_last_allowed_creation_returns_its_receipt_instead_of_the_daily_refusal(store):
    for index, title in enumerate(DAY[:-1]):
        store.create_collection(manifest_path().replace("Work", title), records_manifest(title, index), why=WHY,
                                scaffold=False, automatic=True)
    last = records_manifest("Roster", len(DAY) - 1)
    first = store.create_collection(manifest_path().replace("Work", "Roster"), last, why=WHY, scaffold=False,
                                    request_id="req-roster", automatic=True)

    again = store.create_collection(manifest_path().replace("Work", "Roster"), last, why=WHY, scaffold=False,
                                    request_id="req-roster", automatic=True)

    assert again["collection_id"] == first["collection_id"] and again["automatic"] is True


@pytest.fixture
def file_vault(tmp_path):
    """A vault that has enrolled no collection store: the state of every new install."""
    vault = tmp_path / "file-vault"
    (vault / "Knowledge Base").mkdir(parents=True)
    (vault / "Knowledge Base/log.md").write_text("# Existing log\n")
    initialize_vault_state_offline(vault, source="automatic collection fixture")
    return vault


def file_create(vault, title, index=0, **flags):
    return commands.op_record_memory(
        vault, "create", manifest_path=manifest_path().replace("Work", title),
        manifest_text=records_manifest(title, index), why=WHY, **flags,
    )


def test_a_file_only_vault_creates_automatically_and_the_inventory_reports_it(file_vault):
    receipt = file_create(file_vault, "Ledger", automatic=True)
    file_create(file_vault, "Notebook", 1)
    # The create's log entry carries an extra line; the audit reader that every later write runs must still accept it.
    row = commands.op_record_memory(
        file_vault, "append", collection=receipt["collection_id"], item={"title": "first"}, why=WHY
    )

    listed = {row["title"]: row for row in commands.op_record_memory(file_vault, "inspect")["collections"]}

    assert receipt["operation"] == "create" and receipt["automatic"] is True and row["operation"] == "append"
    assert (file_vault / manifest_path().replace("Work", "Ledger")).exists()
    assert listed["Ledger"]["created_automatically"] is True
    assert listed["Notebook"]["created_automatically"] is False


def test_the_eleventh_automatic_creation_in_a_day_is_refused_on_a_file_only_vault(file_vault):
    for index, title in enumerate(DAY):
        file_create(file_vault, title, index, automatic=True)

    with pytest.raises(OpError) as error:
        file_create(file_vault, "Journal", len(DAY), automatic=True)

    public = error.value.as_public_dict()
    assert public["code"] == "AUTOMATIC_CREATION_REFUSED" and public["bound"] == "daily" and public["created"] == len(DAY)
    assert not (file_vault / manifest_path().replace("Work", "Journal")).exists()
    assert file_create(file_vault, "Journal", len(DAY))["operation"] == "create"


def test_a_file_create_older_than_a_day_leaves_room(file_vault):
    log = file_vault / "Knowledge Base/log.md"
    two_days_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale = automatic_collection.CREATE_LINE_PREFIX + json.dumps(
        {"collection_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc", "at": two_days_ago}
    )
    log.write_text(log.read_text() + "\n".join([stale] * automatic_collection.MAX_PER_WINDOW) + "\n")

    assert file_create(file_vault, "Ledger", automatic=True)["automatic"] is True


def test_a_file_create_rotated_into_a_recent_archive_still_counts(file_vault):
    archive = file_vault / "Knowledge Base/_archive/logs/log-recent.md"
    archive.parent.mkdir(parents=True)
    archive.write_text("\n".join(
        automatic_collection.create_line(f"cccccccc-cccc-4ccc-8ccc-{n:012d}")
        for n in range(automatic_collection.MAX_PER_WINDOW)
    ) + "\n")

    with pytest.raises(OpError) as error:
        file_create(file_vault, "Ledger", automatic=True)

    assert error.value.as_public_dict()["bound"] == "daily"


def test_an_archive_rotated_before_the_window_is_not_read(file_vault):
    """Rotation writes an archive after every entry it holds, so an old one cannot hold a create from the last day."""
    archive = file_vault / "Knowledge Base/_archive/logs/log-old.md"
    archive.parent.mkdir(parents=True)
    archive.write_text("\n".join(
        automatic_collection.create_line(f"cccccccc-cccc-4ccc-8ccc-{n:012d}")
        for n in range(automatic_collection.MAX_PER_WINDOW)
    ) + "\n")
    two_days_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=2)).timestamp()
    os.utime(archive, (two_days_ago, two_days_ago))

    assert file_create(file_vault, "Ledger", automatic=True)["automatic"] is True


def test_an_inventory_that_cannot_read_all_history_reports_unknown_not_false(file_vault, monkeypatch):
    file_create(file_vault, "Ledger", automatic=True)
    file_create(file_vault, "Notebook", 1)
    archives = file_vault / "Knowledge Base/_archive/logs"
    archives.mkdir(parents=True)
    monkeypatch.setattr(automatic_collection, "INVENTORY_ARCHIVE_BYTES", len("# rotated\n"))
    for n in range(2):
        (archives / f"log-{n}.md").write_text("# rotated\n")

    listed = {row["title"]: row for row in commands.op_record_memory(file_vault, "inspect")["collections"]}

    assert listed["Ledger"]["created_automatically"] is True
    assert listed["Notebook"]["created_automatically"] is None


def test_an_inventory_reads_many_small_archives_whole(file_vault):
    """Rotation writes one small archive each time it runs, so an inventory that read a fixed count of archives
    reported every file collection as unknown once a few existed."""
    file_create(file_vault, "Notebook", 1)
    archives = file_vault / "Knowledge Base/_archive/logs"
    archives.mkdir(parents=True)
    for n in range(8):
        (archives / f"log-{n}.md").write_text("# rotated\n")

    listed = {row["title"]: row for row in commands.op_record_memory(file_vault, "inspect")["collections"]}

    assert listed["Notebook"]["created_automatically"] is False


def test_an_inventory_stops_reading_a_long_history_of_tiny_archives(file_vault):
    file_create(file_vault, "Notebook", 1)
    archives = file_vault / "Knowledge Base/_archive/logs"
    archives.mkdir(parents=True)
    for n in range(129):
        (archives / f"log-{n}.md").write_text("# rotated\n")

    listed = {row["title"]: row for row in commands.op_record_memory(file_vault, "inspect")["collections"]}

    assert listed["Notebook"]["created_automatically"] is None


def test_a_create_line_that_cannot_be_read_refuses_instead_of_lifting_the_bound(file_vault):
    log = file_vault / "Knowledge Base/log.md"
    log.write_text(log.read_text() + automatic_collection.CREATE_LINE_PREFIX + "{not json\n")

    with pytest.raises(OpError) as error:
        file_create(file_vault, "Ledger", automatic=True)

    assert error.value.as_public_dict()["bound"] == "daily"
    assert file_create(file_vault, "Ledger")["operation"] == "create"


def test_a_store_vault_counts_the_file_creates_it_had_before_its_store(store):
    log = store.root / "Knowledge Base/log.md"
    earlier = [automatic_collection.create_line(f"cccccccc-cccc-4ccc-8ccc-{n:012d}") for n in range(len(DAY) - 1)]
    log.write_text(log.read_text() + "\n".join(earlier) + "\n")
    store.create_collection(manifest_path().replace("Work", "Ledger"), records_manifest("Ledger"), why=WHY,
                            scaffold=False, automatic=True)

    with pytest.raises(CollectionError) as error:
        store.create_collection(manifest_path().replace("Work", "Notebook"), records_manifest("Notebook", 1), why=WHY,
                                scaffold=False, automatic=True)

    assert error.value.details["bound"] == "daily" and error.value.details["created"] == len(DAY)


# --- add_record `new_collection`: one call creates the collection and adds the row ---------------------

# One value of each JSON shape the draft types a field from.
ROW = {"title": "first", "count": 2, "seen_on": "2026-11-20", "score": 4.5, "done": False}
NEW = {"natural_key": ["title"]}


def add_record(build, **arguments):
    """One `add_record` call over MCP, which is what an agent's client sends."""
    arguments = {"collection": "Ledger", "item": ROW, "why": WHY, "new_collection": NEW, **arguments}

    async def scenario(client):
        return await _call(client, "add_record", arguments, key=arguments.pop("key", None))

    return _session(build(), scenario)


def test_one_add_record_call_creates_the_collection_and_adds_the_row_on_a_file_only_vault(build, vault):
    receipt = add_record(build)

    listed = {row["title"]: row for row in commands.op_record_memory(vault, "inspect")["collections"]}
    rows = commands.op_record_memory(vault, "query", collection="Ledger")["rows"]
    assert receipt["operation"] == "append" and receipt["automatic"] is True
    assert receipt["created_collection"]["natural_key"] == ["title"]
    assert receipt["created_collection"]["fields"] == list(ROW)
    assert listed["Ledger"]["created_automatically"] is True
    assert [(row["title"], row["count"], row["seen_on"], row["score"], row["done"]) for row in rows] == [
        ("first", 2, "2026-11-20", 4.5, False)
    ]
    (created,) = commands.op_record_memory(vault, "inspect", collection="Ledger")["shape_history"]["entries"]
    assert created["origin"] == "automatic" and created["steps"] == []


# A store vault is served: its collections are written only on the service's store thread, which is where `route`
# sends a request. These tests go through that route (`served_call`), as an MCP client's call does; `call(store, ...)`
# binds a writer to the test thread and so never reaches `route`.


def served_ledger(service, **arguments):
    """One `append` that names no collection and carries `new_collection`, on a vault served by its store thread."""
    return served_call(
        service.root, "record_memory", action="append", **{"collection": "Ledger", "item": ROW, "why": WHY,
                                                            "new_collection": NEW, **arguments},
    )


def served_inventory(service) -> dict[str, dict]:
    return {row["title"]: row for row in served_call(service.root, "record_memory", action="inspect")["collections"]}


def test_a_stated_effective_time_reaches_the_first_row_of_a_new_collection(service):
    """Dropped, the first point would read as the write time, and a later edit dated before it would land in the past."""
    receipt = served_ledger(service, effective_at="2026-03-01")

    assert receipt["timeline"]["effective_basis"] == "stated"
    assert receipt["timeline"]["effective_at"].startswith("2026-03-01")


def test_a_collection_the_user_described_records_their_design_on_a_served_store_vault(service):
    """A list whose details the user named is theirs: recorded as their design, a later automatic reshape cannot
    change what they chose, and no automatic-creation bound applies to it."""
    receipt = served_call(
        service.root, "record_memory", action="append", collection="Ledger", item=ROW, why=WHY,
        new_collection={**NEW, "origin": "user_design"},
    )

    (created,) = served_call(service.root, "record_memory", action="inspect", collection="Ledger")["shape_history"][
        "entries"]
    assert receipt["automatic"] is False and created["origin"] == "user_design"
    assert served_inventory(service)["Ledger"]["created_automatically"] is False


def test_a_records_write_reply_tells_the_agent_to_answer_in_the_users_words(service):
    """Agents that narrated a write's receipt told the person how the list is stored (its collection, fields and
    key). The person never needs that, and nothing they read every turn has room to say so."""
    from evermatter import mutation_terminal

    receipt = served_call(service.root, "record_memory", action="append", collection="Ledger", item=ROW, why=WHY,
                          new_collection=NEW)

    assert receipt["outcome"] == "committed" and receipt["say"] == mutation_terminal.PLAIN_REPLY


def test_each_inventory_names_the_reshape_of_its_own_kind_of_list(file_vault):
    """A session that never loads bootstrap learns from the inventory, read before a write, that a list can be
    reshaped and with which call. A Planning inventory that pointed at the Records reshape would send it astray."""
    from evermatter.plan_memory import plan_memory

    records = commands.op_record_memory(file_vault, "inspect")["reshape_route"]
    plans = plan_memory(file_vault, "inspect")["reshape_route"]

    assert (records["tool"], records["arguments"]) == ("record_memory", {"action": "restructure"})
    assert (plans["tool"], plans["arguments"]) == ("plan_memory", {"action": "restructure"})
    assert "merge_into" in records["say"] and "merge_into" in plans["say"]
    assert "occurrence_by" in records["say"] and "add_record" not in plans["say"]


@pytest.mark.parametrize("disposition, said", [
    ("silent", "reshape it now with automatic true"),
    ("advisory", "Propose the change first"),
    ("off", "only when the user asks"),
])
def test_the_inventory_states_the_reshape_rule_of_the_capture_setting_in_force(file_vault, monkeypatch, disposition, said):
    """Defect: it named the rule of every setting, and sessions under silent capture asked before each merge."""
    monkeypatch.setattr(restructure.envelope, "active", lambda level=None: {"proactive_capture": disposition})

    say = commands.op_record_memory(file_vault, "inspect")["reshape_route"]["say"]

    others = {"reshape it now with automatic true", "Propose the change first", "only when the user asks"} - {said}
    assert said in say and not any(other in say for other in others)


def test_a_further_occurrence_under_a_taken_key_is_refused_with_the_call_that_keeps_both(service):
    """A list keyed by item alone cannot hold the item's second occurrence. The refusal names the option that keeps
    both rows, where the code's own remedy (update the stored row) would replace the first occurrence."""
    with pytest.raises(OpError) as refused:
        served_call(service.root, "record_memory", action="append", collection=CID,
                    item={"title": "Canonical", "count": 7}, why=WHY)

    stored = served_call(service.root, "record_memory", action="query", collection=CID)["rows"]
    assert "add_record again with options {occurrence_by" in refused.value.remediation
    assert [(row["title"], row.get("count")) for row in stored] == [("Canonical", None)]


def _ledger_state(service):
    rows = served_call(service.root, "record_memory", action="query", collection="Ledger")["rows"]
    entry = served_inventory(service)["Ledger"]
    return sorted((row["title"], row["seen_on"]) for row in rows), entry["natural_key"], [
        [step["step"] for step in made["steps"]] for made in entry["shape_history"]["entries"]]


def _occurrence(service, seen_on, **arguments):
    return served_call(service.root, "record_memory", **{
        "action": "append", "collection": "Ledger", "why": WHY, "occurrence_by": ["seen_on"],
        "item": {"title": "first", "count": 2, "seen_on": seen_on, "score": 4.5, "done": False}, **arguments})


def test_one_call_keeps_a_further_occurrence_beside_the_earlier_row(service):
    """Defect: an agent had to reshape the list itself first. It told the user about the key, or moved the earlier
    row's date to the later one."""
    served_ledger(service)

    receipt = _occurrence(service, "2026-12-02")
    once = _ledger_state(service)
    _occurrence(service, "2026-12-02")
    _occurrence(service, "2026-12-09")

    assert receipt["operation"] == "append"
    assert once == ([("first", "2026-11-20"), ("first", "2026-12-02")], ["title", "seen_on"], [["rekey"], []])
    assert _ledger_state(service) == (
        [("first", "2026-11-20"), ("first", "2026-12-02"), ("first", "2026-12-09")], *once[1:])


@pytest.mark.parametrize("item, refused", [
    ({"title": "second", "count": 1, "seen_on": "2026-12-02", "score": 1.5, "done": False}, None),
    ({"title": "first", "count": 9, "seen_on": "2026-11-20", "score": 4.5, "done": False}, "RECORD_"),
], ids=["a free key", "a stored row of the same day"])
def test_the_key_stays_when_the_occurrence_does_not_need_another(service, item, refused):
    served_ledger(service)

    with pytest.raises(OpError, match=refused) if refused else nullcontext():
        _occurrence(service, "", item=item)

    assert _ledger_state(service)[1:] == (["title"], [[]])


def test_a_key_that_cannot_change_names_a_list_of_its_own_and_changes_nothing(service):
    """The stored row holds no count, so no key with the count can name it."""
    with pytest.raises(OpError) as refused:
        served_call(service.root, "record_memory", action="append", collection=CID, why=WHY,
                    item={"title": "Canonical", "count": 7}, occurrence_by=["count"])

    stored = served_call(service.root, "record_memory", action="query", collection=CID)["rows"]
    assert "a list of their own" in refused.value.remediation
    assert [(row["title"], row.get("count")) for row in stored] == [("Canonical", None)]


@pytest.mark.parametrize("hindrance, says", [
    ("advisory", "Start no second list: ask the user"),
    ("the user's list", "Start no second list: ask the user"),
    ("the daily bound", "Start no second list: ask the user"),
    ("off", "Change the list only if they ask"),
    ("too many rows", "keep this and later occurrences in a list of their own"),
])
def test_a_key_that_may_not_change_says_what_keeps_the_occurrence(service, monkeypatch, hindrance, says):
    """Defect: every refusal advised a second list, which splits a list that the user designed."""
    served_ledger(service, **({"new_collection": {**NEW, "origin": "user_design"}} if hindrance == "the user's list" else {}))
    before = _ledger_state(service)
    if hindrance in {"advisory", "off"}:
        envelope.set_disposition("proactive_capture", hindrance)
    elif hindrance == "the daily bound":
        monkeypatch.setattr(automatic_collection, "MAX_RESTRUCTURES_PER_WINDOW", 0)
    elif hindrance == "too many rows":
        monkeypatch.setattr(restructure, "MAX_COLLECTION_ROWS", 0)

    with pytest.raises(OpError) as refused:
        _occurrence(service, "2026-12-02")

    assert says in refused.value.remediation
    assert ("list of their own" in refused.value.remediation) is (hindrance == "too many rows")
    assert _ledger_state(service) == before


@pytest.mark.parametrize("other, key", [
    (["title", "seen_on"], ["title", "seen_on"]),
    (["title", "score"], ["title", "score", "seen_on"]),
], ids=["to the same key", "to another key"])
def test_a_key_that_another_writer_changed_meanwhile_is_read_again(service, monkeypatch, other, key):
    """Defect: the save was refused with advice to start a second list, or replaced the other writer's key."""
    from evermatter import record_memory

    served_ledger(service)
    run, waiting = record_memory._run_automatic, [other]

    def overtaken(vault_root, manifest, steps, why, purpose):
        if waiting:
            run(vault_root, manifest, [{"step": "rekey", "key": waiting.pop()}], "another writer", "other")
        return run(vault_root, manifest, steps, why, purpose)

    monkeypatch.setattr(record_memory, "_run_automatic", overtaken)
    _occurrence(service, "2026-12-02")

    rows, stands, _history = _ledger_state(service)
    assert (rows, stands) == ([("first", "2026-11-20"), ("first", "2026-12-02")], key)


def test_a_save_whose_new_field_is_refused_changes_no_key(service, monkeypatch):
    """Defect: the key was widened before the field bound refused the save."""
    served_ledger(service)
    before = _ledger_state(service)
    monkeypatch.setattr(automatic_collection, "MAX_FIELDS", 5)
    item = {"title": "first", "count": 2, "seen_on": "2026-12-02", "score": 4.5, "done": False, "place": "north"}

    with pytest.raises(OpError, match="AUTOMATIC_FIELDS_REFUSED"):
        _occurrence(service, "", item=item, new_fields=["place"])

    assert _ledger_state(service) == before


def test_a_new_field_that_the_list_cannot_declare_changes_no_key(service):
    """Defect: a field name that no manifest takes was refused only after the key had changed."""
    served_ledger(service)
    before = _ledger_state(service)
    name = "p" * 200
    item = {"title": "first", "count": 9, "seen_on": "2026-12-02", "score": 4.5, "done": False, name: "north"}

    with pytest.raises(OpError):
        _occurrence(service, "", item=item, new_fields=[name])

    assert _ledger_state(service) == before


def test_a_wrong_value_in_a_declared_field_named_as_new_changes_no_key(service):
    """Defect: a name in new_fields was left out of the check, also when the list declares it."""
    served_ledger(service)
    before = _ledger_state(service)
    item = {"title": "first", "count": "many", "seen_on": "2026-12-02", "score": 4.5, "done": False}

    with pytest.raises(OpError, match="SCHEMA_FIELD_TYPE"):
        _occurrence(service, "", item=item, new_fields=["count"])

    assert _ledger_state(service) == before


@pytest.mark.parametrize("arguments, says", [
    ({"item": {"title": "first", "count": 9, "seen_on": "2026-11-20", "score": 4.5, "done": False, "place": "north"},
      "new_fields": ["place"]}, "the same values in occurrence_by"),
    ({"item": {"title": "first", "count": 9, "seen_on": "2026-12-02", "score": 4.5, "done": False},
      "new_collection": NEW}, "without new_collection"),
], ids=["with a new field", "with a list that exists"])
def test_a_taken_key_never_asks_for_the_call_that_was_just_sent(service, arguments, says):
    """Defect: the refusal told the agent to add occurrence_by, which the call carried."""
    served_ledger(service)

    with pytest.raises(OpError, match="RECORD_") as refused:
        _occurrence(service, "", **arguments)

    assert says in refused.value.remediation and "with options {occurrence_by" not in refused.value.remediation


def test_an_occurrence_with_a_new_field_is_one_save_that_names_both_changes(service):
    served_ledger(service)
    item = {"title": "first", "count": 2, "seen_on": "2026-12-02", "score": 4.5, "done": False, "place": "north"}

    receipt = _occurrence(service, "", item=item, new_fields=["place"])

    assert (receipt["kept_apart_by"], list(receipt["added_fields"])) == (["seen_on"], ["place"])
    assert _ledger_state(service)[:2] == ([("first", "2026-11-20"), ("first", "2026-12-02")], ["title", "seen_on"])


def test_a_first_row_that_names_its_occurrence_starts_a_list_that_keeps_occurrences_apart(service):
    """Defect: an agent that named the date beside `new_collection` was refused, and told the user about the retry."""
    served_ledger(service, occurrence_by=["seen_on"])
    _occurrence(service, "2026-12-02")

    assert _ledger_state(service) == (
        [("first", "2026-11-20"), ("first", "2026-12-02")], ["title", "seen_on"], [[]])


def test_one_call_creates_the_collection_and_appends_the_row_on_a_served_store_vault(service):
    receipt = served_ledger(service)

    rows = served_call(service.root, "record_memory", action="query", collection="Ledger")["rows"]
    assert receipt["operation"] == "append" and receipt["automatic"] is True
    assert served_inventory(service)["Ledger"]["created_automatically"] is True
    assert [(row["title"], row["count"], row["seen_on"], row["score"], row["done"]) for row in rows] == [
        ("first", 2, "2026-11-20", 4.5, False)
    ]
    (created,) = served_call(service.root, "record_memory", action="inspect", collection="Ledger")["shape_history"]["entries"]
    assert created["origin"] == "automatic" and created["steps"] == []


def test_a_refused_creation_on_a_served_store_vault_creates_nothing_and_returns_the_collection_it_would_have_created(
    service,
):
    envelope.set_disposition("proactive_capture", "advisory")

    with pytest.raises(OpError) as error:
        served_ledger(service)

    assert error.value.code == "AUTOMATIC_CREATION_REFUSED"
    assert "title: Ledger" in error.value.details["retry_call"]["manifest_text"]
    assert "Ledger" not in served_inventory(service)


def test_an_effective_time_the_append_would_refuse_creates_nothing_on_a_served_store_vault(service):
    """Checked only by the append, after the create had committed, it left an empty collection and a saved reply."""
    with pytest.raises(OpError) as error:
        served_ledger(service, effective_at="not a date")

    assert error.value.code == "EFFECTIVE_AT_INVALID"
    assert "Ledger" not in served_inventory(service)


def _pending(monkeypatch, *, cut_over=False):
    """Make every publication attempt of a create miss its deadline, as on a loaded host, so the create answers
    `pending`; the store thread finishes it only once the returned switches turn off (`late`, `waiting`)."""
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.5)
    return late, cutovers_wait(monkeypatch) if not cut_over else [False]


def ledger_id(service) -> str:
    with closing(connection.open_reader(connection.store_path(service.root))) as reader:
        return reader.execute("SELECT collection_id FROM collections WHERE manifest_path LIKE '%Ledger%'").fetchone()[0]


def ledger_rows(service) -> list[str]:
    return [row["title"] for row in served_call(service.root, "record_memory", action="query", collection="Ledger")["rows"]]


def test_a_first_row_whose_head_cannot_be_reported_keeps_a_local_commit_without_promising_a_handoff(service, monkeypatch):
    late, waiting = _pending(monkeypatch)
    request = str(uuid.uuid4())
    renew = service.manager.client.renew

    def disconnected(token, **claims):
        with closing(connection.open_reader(connection.store_path(service.root))) as reader:
            if reader.execute("SELECT 1 FROM txns WHERE request_id = ?", (request,)).fetchone():
                raise OSError("the coordinator is unreachable")
        return renew(token, **claims)

    with monkeypatch.context() as outage:
        outage.setattr(service.manager.client, "renew", disconnected)
        with pytest.raises(OpError) as lost:
            served_ledger(service, mutation_request_id=request, idempotency_key="interrupted")
        from evermatter import write_intake_kept

        assert lost.value.code == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
        assert write_intake_kept.commit_answer(lost.value) is None
    late[0] = waiting[0] = False
    collection_id = ledger_id(service)
    _until(lambda: collection_id in routed(service.root), seconds=60)
    assert ledger_rows(service) == ["first"]


def _coordinator_outage(service, outage):
    """A coordinator that refuses every renewal while a create is pending, as `outage` stands."""
    renew = service.manager.client.renew

    def disconnected(token, **claims):
        if outage[0] and authority.PENDING_CREATE in store_meta(service.root):
            raise OSError("the coordinator is unreachable")
        return renew(token, **claims)

    return disconnected


@pytest.mark.parametrize("boundary", ["narrow", "wide"])
def test_an_unreported_create_never_renews_on_the_store_thread_and_its_retries_after_a_restart_return_the_row(
        service, monkeypatch, boundary):
    """Defect: the create, its resend and its retry each renewed the lease on the serial store thread, so an outage
    stalled every store request and, on the wide route, every write of the vault; and a retry answered saved without
    the row's receipt."""
    import threading

    from evermatter import mutation_lock, write_intake_kept

    if boundary == "wide":
        # The whole call then runs under the vault boundary, as `record_memory` leaves the narrow commands.
        monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    late, waiting = _pending(monkeypatch)
    request, outage = str(uuid.uuid4()), [True]
    boundary = service.manager._mutation_coordinator_for(service.root)
    store_thread = runtime._SERVERS[service.root].thread
    disconnected, renewals = _coordinator_outage(service, outage), []

    def renewing(token, **claims):
        renewals.append((threading.current_thread(), mutation_lock._state_for(boundary.lock_path).owner_thread))
        return disconnected(token, **claims)

    monkeypatch.setattr(service.manager.client, "renew", renewing)
    # The first call, its retry, and a resend under another key that replays the create from the store.
    for key in ("outage", "outage", "resent"):
        with pytest.raises(OpError) as uncertain:
            served_ledger(service, mutation_request_id=request, idempotency_key=key)
        assert uncertain.value.code == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
        assert write_intake_kept.commit_answer(uncertain.value) is None
    # Only the renewer renews: never the store thread, and never a thread that holds the vault boundary.
    assert all(thread is not store_thread for thread, _ in renewals)
    assert all(holder != thread.ident for thread, holder in renewals)
    outage[0] = late[0] = False
    _until(lambda: published(service.root), seconds=60)
    service.stop()
    waiting[0] = False
    runtime._SERVERS.pop(service.root, None)
    runtime._SERVED.pop(service.root, None)
    started = Service(service.root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: started.manager.status().get("collection_store", {}).get("status") == "admitted", seconds=60)
        # The retry settles against the head that the new tenure's own renewal had acknowledged.
        _until(lambda: started.manager.acknowledged_store_head() is not None, seconds=60)
        with closing(connection.open_reader(connection.store_path(service.root))) as reader:
            item_key = reader.execute("SELECT item_key FROM items WHERE collection_id = ?",
                                      (ledger_id(service),)).fetchone()[0]
        # The retry that settles the record and a later one both return the row's receipt.
        for _ in range(2):
            with pytest.raises(OpError) as settled:
                served_ledger(service, mutation_request_id=request, idempotency_key="outage")
            assert write_intake_kept.commit_answer(settled.value) is True
            assert settled.value.details["receipt"]["item_key"] == item_key
        _until(lambda: ledger_id(service) in routed(service.root), seconds=60)
        assert ledger_rows(service) == ["first"]
    finally:
        started.stop()


def test_a_retry_of_an_unreported_create_that_the_live_store_no_longer_holds_answers_lost(service, monkeypatch):
    """Defect: a retry reported the head of a store that a restore or an adoption had replaced with a copy from
    before the create, and answered saved although the row was gone."""
    from evermatter import write_intake_kept

    late, waiting = _pending(monkeypatch)
    outage = [True]
    monkeypatch.setattr(service.manager.client, "renew", _coordinator_outage(service, outage))
    with pytest.raises(OpError):
        served_ledger(service, idempotency_key="replaced")
    outage[0] = False
    # A copy from before the create holds no transaction at the create's sequence. The live store stands in for that
    # copy once the record names a sequence past its head.
    with closing(sqlite3.connect(service.manager.idempotency.path)) as conn, conn:
        key, stored = conn.execute("SELECT key, result FROM mutations WHERE state = 'outcome_unknown'").fetchone()
        record = json.loads(stored)
        record["binding"]["commit_seq"] += 1000
        conn.execute("UPDATE mutations SET result = ? WHERE key = ?", (json.dumps(record).encode(), key))

    with pytest.raises(OpError) as lost:
        served_ledger(service, idempotency_key="replaced")

    assert lost.value.code == "MUTATION_OUTCOME_UNKNOWN"
    assert write_intake_kept.commit_answer(lost.value) is None
    late[0] = waiting[0] = False


def test_a_create_that_is_not_routine_refuses_its_first_row_before_it_commits(service, monkeypatch):
    """Defect: the first row joined every store create, also one that is not routine and so confirms no head before
    it answers; a failure after that commit answered the row as saved while only this store held it."""
    from evermatter import write_intake_kept

    request = str(uuid.uuid4())
    with monkeypatch.context() as unadmitted:
        # As on a tenure that has not admitted its store: such a create publishes in its own request.
        unadmitted.setattr(authority, "routine_create", lambda intent: False)
        with pytest.raises((OpError, CollectionError, CollectionStoreError)) as refused:
            served_ledger(service, mutation_request_id=request, idempotency_key="not-routine")

    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert write_intake_kept.commit_answer(refused.value) is False
    assert "Ledger" not in served_inventory(service)
    # Once the create is routine, the same call creates the collection with its row.
    served_ledger(service, mutation_request_id=request, idempotency_key="resent")
    assert ledger_rows(service) == ["first"]


def test_a_pending_create_keeps_its_first_row(service, monkeypatch):
    """Defect: the create answered pending, so the append in the same call failed after the create's commit, and
    the call reported a commit: the row was gone, and no retry of the call could add it."""
    from evermatter import vocabulary_gate

    # As on a vault without vocabulary v2: each draft of the collection takes a fresh id, so a resend cannot draft again.
    monkeypatch.setattr(vocabulary_gate, "deterministic_memory_id", lambda: None)
    late, waiting = _pending(monkeypatch)
    # The writer lease checks a request id's shape, as a uuid4, before it keeps a commit's terminal.
    request = {"mutation_request_id": str(uuid.uuid4())}

    first = served_ledger(service, idempotency_key="first", **request)

    assert first["created_collection"]["status"] == "pending"
    # A successor must reject a stale replica even if this writer dies before its next scheduled renewal.
    recorded = service.manager.client.status().collection_store_head
    with closing(connection.open_reader(connection.store_path(service.root))) as reader:
        saved = reader.execute("SELECT commit_seq FROM txns WHERE request_id = ?",
                               (request["mutation_request_id"],)).fetchone()
        assert saved and recorded and recorded.commit_seq >= saved[0]
        assert reader.execute("SELECT store_head_hash FROM txns WHERE commit_seq = ?",
                              (recorded.commit_seq,)).fetchone()[0] == recorded.head_hash
    assert first["operation"] == "append" and first["item_key"] and first["after_item_hash"]
    assert any(warning.startswith("collection_publication_pending") for warning in first["warnings"])
    # A resend is answered from the store's record of the first call, by the same identity under another key.
    resent = served_ledger(service, idempotency_key="resent", **request)
    assert (resent["item_key"], resent["after_item_hash"]) == (first["item_key"], first["after_item_hash"])
    # The resend answers the first call's outcome, so the caller still learns which collection the call created.
    assert (resent.get("automatic"), resent.get("created_collection")) == (True, first["created_collection"])
    # Its warning says that the call need not be sent again, and so never also asks for a retry.
    waits = [warning for warning in resent["warnings"] if warning.startswith("collection_publication_")]
    assert waits and "retry" not in waits[0]
    with pytest.raises((OpError, CollectionError)) as other:
        served_ledger(service, idempotency_key="other", item={**ROW, "count": 3}, **request)
    assert other.value.code == "IDEMPOTENCY_KEY_REUSED"
    with pytest.raises((OpError, CollectionError)) as renamed:
        served_ledger(service, idempotency_key="renamed", collection="Expenses", **request)
    assert renamed.value.code == "IDEMPOTENCY_KEY_REUSED"
    collection_id = ledger_id(service)
    late[0] = waiting[0] = False
    _until(lambda: collection_id in routed(service.root), seconds=60)

    finished = served_ledger(service, idempotency_key="finished", **request)

    assert (finished["item_key"], finished["after_item_hash"]) == (first["item_key"], first["after_item_hash"])
    assert ledger_rows(service) == ["first"]


def test_a_row_that_fails_inside_the_create_leaves_no_collection(service, monkeypatch):
    """Defect: a row that the append refused after the create had committed left an empty collection behind."""
    from evermatter.collection_store import record_inputs

    real = record_inputs.append

    def refusing(*args, **kwargs):
        candidate = real(*args, **kwargs)
        return replace(candidate, error=CollectionError("INVALID_ITEM", "injected: the row is refused"))

    monkeypatch.setattr(record_inputs, "append", refusing)

    with pytest.raises((OpError, CollectionError)) as refused:
        served_ledger(service)

    assert refused.value.code == "INVALID_ITEM"
    assert "Ledger" not in served_inventory(service)


@pytest.mark.parametrize("successor", ["restart", "adopter"])
def test_a_successor_finishes_a_pending_create_with_its_first_row_once(service, monkeypatch, tmp_path, successor):
    """Defect: a row committed after its create, on the request's own answer, was lost when the host stopped first."""
    late, waiting = _pending(monkeypatch)
    assert served_ledger(service)["created_collection"]["status"] == "pending"
    collection_id = ledger_id(service)
    late[0] = False
    _until(lambda: published(service.root), seconds=60)
    service.stop()  # the flush hands off at a replica that carries the create, its row and its intent
    assert installed(service.root, f"SELECT 1 FROM store_meta WHERE key = '{authority.PENDING_CREATE}'")
    waiting[0] = False
    if successor == "adopter":
        use_adopter_state(monkeypatch, tmp_path)
    runtime._SERVERS.pop(service.root, None)
    runtime._SERVED.pop(service.root, None)
    started = Service(service.root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: collection_id in routed(service.root), seconds=60)
        assert ledger_rows(service) == ["first"]
    finally:
        started.stop()


def test_an_adopter_flushes_the_visible_marker_before_retiring_the_intent(service, monkeypatch, tmp_path):
    root = service.root
    replace = admission._replace_marker
    flushed = []

    def interrupted(*args):
        replace(*args)
        raise OSError("the directory flush did not complete")

    with monkeypatch.context() as outage:
        outage.setattr(admission, "_replace_marker", interrupted)
        def still_unavailable(*args):
            raise OSError("the directory still cannot be flushed")

        outage.setattr(admission, "_flush_installed_marker", still_unavailable)
        assert served_ledger(service)["created_collection"]["status"] == "pending"
        collection_id = ledger_id(service)
        _until(lambda: collection_id in routed(root), seconds=60)
        service.stop()
    assert installed(root, f"SELECT 1 FROM store_meta WHERE key = '{authority.PENDING_CREATE}'")
    use_adopter_state(monkeypatch, tmp_path)
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)
    flush = admission._flush_installed_marker

    def witnessed(*args):
        flush(*args)
        flushed.append(collection_id)

    monkeypatch.setattr(admission, "_flush_installed_marker", witnessed)
    started = Service(root, writer_lease.start_server_lifecycle())
    try:
        _until(lambda: started.manager.status().get("collection_store", {}).get("status") == "admitted", seconds=60)
        _until(lambda: authority.PENDING_CREATE not in store_meta(root), seconds=60)
        assert flushed and ledger_rows(started) == ["first"]
    finally:
        started.stop()


@pytest.mark.parametrize("failing", ["recovery check", "preparation check"])
def test_a_failure_after_the_create_commit_answers_for_its_row(service, monkeypatch, failing):
    """Defect: a failure after the commit answered for the collection alone, so the caller resent a saved row."""
    late, _waiting = _pending(monkeypatch, cut_over=True)
    step = {"recovery check": "_recover_create", "preparation check": "_verify_acquisition"}[failing]
    real, armed = getattr(admission, step), [True]

    def failing_once(*args, **kwargs):
        if armed[0]:
            armed[0] = False
            raise CollectionStoreError("COLLECTION_STORE_UNAVAILABLE", "injected after the create's commit")
        return real(*args, **kwargs)

    monkeypatch.setattr(admission, step, failing_once)

    if failing == "recovery check":
        answer = served_ledger(service)
        assert answer["created_collection"]["status"] == "pending" and answer["item_key"]
    else:
        with pytest.raises(OpError) as committed:
            served_ledger(service)
        assert committed.value.details["committed"] is True and "unapplied" not in committed.value.details
    collection_id = ledger_id(service)
    late[0] = False
    _until(lambda: collection_id in routed(service.root), seconds=60)
    assert ledger_rows(service) == ["first"]


def test_a_queued_create_waits_for_a_report_before_confirming_the_first_row(service, monkeypatch):
    """Defect: a queued first row whose head report failed read as saved, or its retry ended as outcome unknown."""
    from evermatter import write_intake

    late, waiting = _pending(monkeypatch)
    renew = service.manager.client.renew

    def disconnected(token, **claims):
        if authority.PENDING_CREATE in store_meta(service.root):
            raise OSError("the coordinator is unreachable")
        return renew(token, **claims)

    def state():
        return write_intake.read(service.root, ref=ref)["queued_write"]

    try:
        with monkeypatch.context() as outage:
            outage.setattr(service.manager.client, "renew", disconnected)
            with _store_thread_held_with_intake_on(service, monkeypatch):
                receipt = served_ledger(service, idempotency_key="report-outage")
            ref = receipt["queued_write"]["ref"]
            def retried_in_the_outage():
                queued = state()
                # The second attempt meets the kept claim, not the leaf: it must stay uncertain as well.
                return queued["state"] in {"applied", "failed"} or (
                    queued["attempts"] >= 2 and queued["state"] == "queued"
                    and queued.get("last_wait_reason") == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN")

            _until(retried_in_the_outage, seconds=60)
            assert state()["state"] in {"queued", "applying"}, state()
        _until(lambda: state()["state"] in {"applied", "failed"}, seconds=60)
        assert state()["state"] == "applied", state()
        head = service.manager.client.status().collection_store_head
        with closing(connection.open_reader(connection.store_path(service.root))) as reader:
            latest = reader.execute("SELECT MAX(commit_seq) FROM txns WHERE collection_id = ?",
                                    (ledger_id(service),)).fetchone()[0]
        assert head and latest and head.commit_seq >= latest
    finally:
        late[0] = waiting[0] = False
        write_intake.stop(service.root)
    _until(lambda: ledger_id(service) in routed(service.root), seconds=60)
    assert ledger_rows(service) == ["first"]


@pytest.mark.parametrize("failing", [None, "preparation check"])
def test_a_queued_first_row_of_a_pending_create_is_applied(service, monkeypatch, failing):
    """Defect: the intake's replay lost the row the same way, and the content-free committed reply that replaced
    it settled the save as applied; a failure after the create's commit must settle it as applied, not as failed."""
    from evermatter import write_intake

    late, _waiting = _pending(monkeypatch, cut_over=True)
    if failing is not None:
        real, armed = admission._verify_acquisition, [True]

        def failing_once(*args, **kwargs):
            if armed[0]:
                armed[0] = False
                raise CollectionStoreError("COLLECTION_STORE_UNAVAILABLE", "injected after the create's commit")
            return real(*args, **kwargs)

        monkeypatch.setattr(admission, "_verify_acquisition", failing_once)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            receipt = served_ledger(service, idempotency_key="first-row")
        assert receipt["state"] == "queued"
        ref = receipt["queued_write"]["ref"]
        _until(lambda: write_intake.read(service.root, ref=ref)["queued_write"]["state"] in {"applied", "failed"},
               seconds=60)
        queued = write_intake.read(service.root, ref=ref)["queued_write"]
    finally:
        write_intake.stop(service.root)

    assert queued["state"] == "applied", queued
    collection_id = ledger_id(service)
    late[0] = False
    _until(lambda: collection_id in routed(service.root), seconds=60)
    assert ledger_rows(service) == ["first"]


def test_a_first_row_that_fails_after_its_markdown_create_is_reported_unsaved_with_the_call_that_adds_it(
    file_vault, monkeypatch,
):
    """Defect: the append failed after the create's commit, and the call reported a commit: the row was gone."""
    from evermatter import records

    def failing(*_args, **_kwargs):
        raise CollectionError("INVALID_ITEM", "injected after the collection's create")

    real = records.append_record
    monkeypatch.setattr(records, "append_record", failing)

    with pytest.raises(OpError) as unsaved:
        commands.op_record_memory(file_vault, "append", collection="Ledger", item=ROW, why=WHY, new_collection=NEW)

    assert unsaved.value.details["committed"] is True
    assert unsaved.value.details["unapplied"] == {"count": 1, "positions": [0]}
    retry = unsaved.value.details["retry_call"]
    assert retry["action"] == "append" and retry["item"] == ROW and "new_collection" not in retry
    monkeypatch.setattr(records, "append_record", real)
    commands.op_record_memory(file_vault, **retry)
    rows = commands.op_record_memory(file_vault, "query", collection="Ledger")["rows"]
    assert [row["title"] for row in rows] == ["first"]


def test_a_queued_first_row_that_fails_after_its_markdown_create_fails_incomplete_with_its_input(
    vault, managers, drainer, monkeypatch,
):
    """Defect: the intake's replay lost the row the same way, and the content-free committed reply that replaced it
    settled the save as applied."""
    from evermatter import records

    def failing(*_args, **_kwargs):
        raise CollectionError("INVALID_ITEM", "injected after the collection's create")

    _writer, holder = managers
    sent = {"action": "append", "collection": "Ledger", "item": ROW, "why": WHY, "new_collection": NEW}
    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(_command("record_memory"), vault, sent), monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(records, "append_record", failing))

    queued = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")

    assert (queued["error"]["code"], queued["error"]["committed"]) == ("SAVE_INCOMPLETE", True)
    assert queued["error"]["unapplied"] == {"count": 1, "positions": [0]}
    assert queued["arguments"]["item"] == ROW


def test_an_effective_time_on_a_file_vault_is_refused_before_anything_is_created(file_vault):
    with pytest.raises(OpError) as refused:
        commands.op_record_memory(file_vault, "append", collection="Ledger", item=ROW, why=WHY, new_collection=NEW,
                                  effective_at="2026-03-01")

    assert refused.value.code == "TIMELINE_UNAVAILABLE"
    assert commands.op_record_memory(file_vault, "inspect")["collections"] == []


@pytest.mark.parametrize("labelled", [
    {"sensitivity": ["Health"]}, {"item": {**ROW, "sensitivity": ["Health"]}}, {"item": {**ROW, "sensitivity": "Health"}},
], ids=["argument", "item", "item with one string"])
def test_the_first_row_of_a_new_collection_keeps_its_sensitivity_label_on_a_file_only_vault(build, vault, labelled):
    """Refused, or stored as plain text, the label was lost and the row stood as if nobody had judged it."""

    receipt = add_record(build, **labelled)

    (row,) = commands.op_record_memory(vault, "query", collection="Ledger")["rows"]
    assert receipt["operation"] == "append" and row["sensitivity"] == ["health"]
    assert receipt["sensitivity"]["classes"] == ["health"] and receipt["sensitivity"]["basis"] == "declared"


@pytest.mark.parametrize("written", [list, "".join], ids=["list", "one string"])
def test_the_first_row_of_a_new_collection_keeps_its_sensitivity_label_on_a_served_store_vault(service, written):
    receipt = served_ledger(service, item={**ROW, "sensitivity": written(["health"])})
    served_call(service.root, "record_memory", action="append", collection="Ledger", why=WHY,
                item={**ROW, "title": "second", "sensitivity": written(["financial"])})

    rows = served_call(service.root, "record_memory", action="query", collection="Ledger")["rows"]
    assert receipt["sensitivity"]["classes"] == ["health"]
    assert {row["title"]: row["sensitivity"] for row in rows} == {"first": ["health"], "second": ["financial"]}


def test_an_empty_label_on_the_first_row_leaves_room_for_a_later_rows_label(file_vault):
    first = {"collection": "Ledger", "item": {**ROW, "sensitivity": []}, "why": WHY, "new_collection": NEW}
    commands.op_record_memory(file_vault, "append", **first)
    commands.op_record_memory(
        file_vault, "append", collection="Ledger", item={"title": "second", "sensitivity": ["health"]}, why=WHY)

    rows = commands.op_record_memory(file_vault, "query", collection="Ledger")["rows"]
    assert {row["title"]: row.get("sensitivity") or [] for row in rows} == {"first": [], "second": ["health"]}


@pytest.mark.parametrize("label", [["high"], "high"], ids=["list", "one string"])
def test_a_label_that_the_registry_does_not_hold_is_refused_before_anything_is_created(file_vault, label):
    with pytest.raises(OpError) as refused:
        commands.op_record_memory(file_vault, "append", collection="Ledger", why=WHY, new_collection=NEW,
                                  item={**ROW, "sensitivity": label})

    assert refused.value.details["field"] == "sensitivity" and "health" in refused.value.message
    # Without this, an assistant leaves out a value that was never a privacy label, and what the person said is lost.
    assert "if the value is no privacy label, give the column another name" in refused.value.message
    assert commands.op_record_memory(file_vault, "inspect")["collections"] == []


def test_the_label_does_not_count_toward_the_field_bound(file_vault):
    """At the bound the row's content fits, so its label is no reason to refuse it."""
    wide = {"title": "first", **{f"f{index}": index for index in range(automatic_collection.MAX_FIELDS - 1)}}

    receipt = commands.op_record_memory(file_vault, "append", collection="Ledger", why=WHY, new_collection=NEW,
                                        item={**wide, "sensitivity": ["health"]})

    assert receipt["sensitivity"]["classes"] == ["health"]


@pytest.mark.parametrize("existing", [False, True], ids=["first row", "later row"])
def test_a_file_vault_takes_an_effective_time_that_the_new_row_holds_itself(file_vault, existing):
    """The row keeps the date in its own field, so refusing the call saved nothing and cost a second one."""
    if existing:
        commands.op_record_memory(file_vault, "append", collection="Ledger", item=ROW, why=WHY, new_collection=NEW)
    row = {"title": "dated", "seen_on": "2026-03-01"}
    starts = {} if existing else {"new_collection": NEW}

    commands.op_record_memory(
        file_vault, "append", collection="Ledger", item=row, why=WHY, effective_at="2026-03-01", **starts)
    with pytest.raises(OpError) as refused:
        commands.op_record_memory(file_vault, "append", collection="Ledger", why=WHY, effective_at="2026-03-02",
                                  item={"title": "other", "seen_on": "2026-03-01"})

    assert refused.value.code == "TIMELINE_UNAVAILABLE" and "holds the same date" in refused.value.details["remediation"]
    rows = commands.op_record_memory(file_vault, "query", collection="Ledger")["rows"]
    assert {row["title"]: row["seen_on"] for row in rows if row["title"] != "first"} == {"dated": "2026-03-01"}


def test_a_refused_automatic_creation_creates_nothing_and_returns_the_collection_it_would_have_created(build, vault):
    envelope.set_disposition("proactive_capture", "advisory")

    refusal = add_record(build)["error"]

    assert refusal["code"] == "AUTOMATIC_CREATION_REFUSED"
    assert commands.op_record_memory(vault, "inspect")["collections"] == []
    # The retry is the confirmed create, from the manifest this call would have created; the row then fits it.
    retry = refusal["retry"]
    assert retry["tool"] == "manage_memory" and "title: Ledger" in retry["arguments"]["arguments"]["manifest_text"]

    async def confirmed(client):
        created = await _call(client, retry["tool"], retry["arguments"])
        return created, await _call(client, "add_record", {"collection": "Ledger", "item": ROW, "why": WHY})

    created, appended = _session(build(), confirmed)
    assert "automatic" not in created and appended["operation"] == "append"
    assert [row["title"] for row in commands.op_record_memory(vault, "query", collection="Ledger")["rows"]] == ["first"]


def test_a_row_without_its_natural_key_is_refused_before_anything_is_created(build, vault):
    refusal = add_record(build, item={"count": 2})

    assert refusal["error"]["code"] == "SCHEMA_REQUIRED_FIELD" and "title" in refusal["error"]["message"]
    assert commands.op_record_memory(vault, "inspect")["collections"] == []


def test_a_title_with_a_line_break_is_refused_and_creates_nothing(file_vault):
    with pytest.raises(OpError) as refused:
        commands.op_record_memory(
            file_vault, "append", collection="Ledger\nRecords automatic-create-v1 {}", item=ROW, why=WHY,
            new_collection=NEW,
        )

    assert refused.value.code == "INVALID_COLLECTION_REFERENCE"
    assert commands.op_record_memory(file_vault, "inspect")["collections"] == []


def test_a_title_with_a_pasted_no_break_space_creates_its_collection(file_vault):
    # Only a character that ends a line is refused; a no-break space pasted from a document is ordinary text.
    created = commands.op_record_memory(
        file_vault, "append", collection="Espresso\u00a0trials", item=ROW, why=WHY, new_collection=NEW
    )

    assert created["operation"] == "append"
    assert [entry["title"] for entry in commands.op_record_memory(file_vault, "inspect")["collections"]] == [
        "Espresso\u00a0trials"
    ]


def test_new_collection_for_a_title_that_names_a_collection_is_a_plain_append(file_vault):
    existing = file_create(file_vault, "Ledger")

    receipt = commands.op_record_memory(
        file_vault, "append", collection="Ledger", item={"title": "first"}, why=WHY, new_collection=NEW
    )

    inventory_rows = commands.op_record_memory(file_vault, "inspect")["collections"]
    assert receipt["operation"] == "append" and receipt["collection_id"] == existing["collection_id"]
    assert "automatic" not in receipt and "created_collection" not in receipt
    assert [row["title"] for row in inventory_rows] == ["Ledger"]


def test_a_repeated_call_adds_no_second_collection_on_a_file_only_vault(build, vault):
    first = add_record(build, key="one-call")

    same_key = add_record(build, key="one-call")
    new_key = add_record(build, key="another-call")

    assert same_key["replayed"] is True and same_key["item_key"] == first["item_key"]
    assert new_key["outcome"] == "replayed" and new_key["item_key"] == first["item_key"]
    assert [row["title"] for row in commands.op_record_memory(vault, "inspect")["collections"]] == ["Ledger"]


def test_new_collection_for_a_title_that_names_a_file_collection_on_a_served_store_vault_is_a_plain_append(service):
    _retitle(service.root, A_PATH, "Notebook")
    before = set(served_inventory(service))

    receipt = served_call(
        service.root, "record_memory", action="append", collection="Notebook", item={"title": "first"}, why=WHY,
        new_collection=NEW,
    )

    assert receipt["operation"] == "append" and "automatic" not in receipt and "created_collection" not in receipt
    assert set(served_inventory(service)) == before
    rows = served_call(service.root, "record_memory", action="query", collection="Notebook")["rows"]
    assert [row["title"] for row in rows] == ["first"]


def test_without_a_service_new_collection_still_appends_to_a_file_collection_and_refuses_a_new_title(service):
    root = service.root
    _retitle(root, A_PATH, "Notebook")
    service.stop()
    runtime._SERVERS.pop(root, None)
    runtime._SERVED.pop(root, None)

    receipt = served_call(
        root, "record_memory", action="append", collection="Notebook", item={"title": "first"}, why=WHY,
        new_collection=NEW,
    )
    with pytest.raises(OpError) as error:
        served_ledger(service)
    # A stated time names nothing to drop here: the collection would keep a timeline once the store serves it.
    with pytest.raises(OpError) as dated:
        served_ledger(service, effective_at="2026-03-01")

    assert receipt["operation"] == "append" and "created_collection" not in receipt
    assert error.value.code == dated.value.code == "COLLECTION_STORE_UNAVAILABLE"


def test_a_repeated_call_adds_no_second_collection_on_a_served_store_vault(service):
    first = served_ledger(service, idempotency_key="one-call")

    same_key = served_ledger(service, idempotency_key="one-call")
    new_key = served_ledger(service, idempotency_key="another-call")

    assert same_key["replayed"] is True and same_key["item_key"] == first["item_key"]
    assert new_key["outcome"] == "replayed" and new_key["item_key"] == first["item_key"]
    assert [title for title in served_inventory(service) if title == "Ledger"] == ["Ledger"]


def test_a_later_price_lands_in_a_file_list_in_a_known_field_in_a_new_one_and_in_an_edit(file_vault):
    """Defect: a file collection wrote the row as it was sent, so only the first price of a list was accepted."""
    def price(value, unit="EUR"):
        return {"value": value, "unit": unit}

    first = {"day": "2026-03-01", "work": "Valve", "cost": price(80), "weight": price(2, "kg")}
    commands.op_record_memory(
        file_vault, "append", collection="Repairs", item=first, why=WHY, new_collection={"natural_key": ["day"]})
    known = commands.op_record_memory(
        file_vault, "append", collection="Repairs", why=WHY,
        item={"day": "2026-03-02", "work": "Pump", "cost": price(95), "weight": price(500, "g")})
    commands.op_record_memory(
        file_vault, "append", collection="Repairs", why=WHY, new_fields=["quote"],
        item={"day": "2026-03-03", "work": "Boiler", "quote": price(2400)})

    rows = {row["day"]: row for row in commands.op_record_memory(file_vault, "query", collection="Repairs")["rows"]}
    assert (rows["2026-03-02"]["cost"], rows["2026-03-02"]["weight"]) == (95, 0.5)
    assert rows["2026-03-03"]["quote"] == 2400
    assert any("500" in line and "0.5" in line for line in known["conversions"])

    commands.op_record_memory(
        file_vault, "update", collection="Repairs", item_id=rows["2026-03-03"]["id"], changes={"quote": price(2500)},
        why=WHY)
    changed = commands.op_record_memory(file_vault, "query", collection="Repairs")["rows"]
    assert [row["quote"] for row in changed if row.get("quote")] == [2500]
