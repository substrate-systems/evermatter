"""Global inventory recomposes canonical reflection under each request's authority."""

import datetime as dt
from dataclasses import replace

from test_collection_claims import _write_observation
from test_collection_store_service import OWNER, call
from test_collection_store_service import service as service
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, OTHER, manifest_path, manifest_text
from test_governance_egress import _external, write_rule, write_scope

from evermatter import commands, due_state, writer_lease
from evermatter.collection_store import runtime
from evermatter.governance.principal import request_scope


def test_inventory_rechecks_withheld_canonical_reflectors(service):
    """An unchanged projection must not expose a reflector that this request cannot read."""
    root = service.root
    identity = "77777777-7777-4777-8777-777777777777"
    path = manifest_path().replace("Work", "Reflections")
    text = sqlite_text(manifest_text().replace(CID, identity)
        .replace("title: Work", "title: Reflections")
        .replace("lifecycle: active\n", "lifecycle: active\nclaims:\n  terms: [account, subscriptions]\n")
        .replace("    count: {type: integer}\n", "    sources: {type: array, items: {type: link}}\n"))
    call(root, "record_memory", action="create", manifest_path=path,
         manifest_text=text, why="observe reflection")
    _observation, reference = _write_observation(root)
    call(root, "record_memory", action="append", collection=identity, item_key=OTHER,
         item={"title": "Reflected", "sources": [reference]}, why="reflect observation")
    with request_scope(OWNER):
        runtime._SERVERS[root].call(lambda: due_state.reconcile(
            root, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)))
    projection = due_state.state_path(root).read_bytes()

    before = call(root, "record_memory", action="inspect", collection=identity)
    assert before["coverage"]["unreflected_refs"] == []
    reflected = call(root, "record_memory", action="inspect")
    assert next(row for row in reflected["collections"]
                if row["collection_id"] == identity)["unreflected"] == 0

    write_scope(root, paths="Unrelated/**")
    scope = root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [exomem://record/{identity}/{OTHER}]\n")
    write_rule(root, ceiling=0)
    command = next(command for command in commands.product_commands_for("mcp")
                   if command.name == "record_memory")
    with request_scope(_external()):
        withheld = writer_lease.invoke_command(command, root, action="inspect")
    hidden = next(row for row in withheld["collections"] if row["collection_id"] == identity)
    assert (hidden["committed"], hidden["unreflected"]) == (0, 1)
    write_rule(root, ceiling=6)
    with request_scope(replace(_external(), authorization_session_id="later-session")):
        released = writer_lease.invoke_command(command, root, action="inspect")
    visible = next(row for row in released["collections"] if row["collection_id"] == identity)
    assert (visible["committed"], visible["unreflected"]) == (1, 0)
    assert due_state.state_path(root).read_bytes() == projection


def test_inventory_reads_no_collection_rows_and_each_manifest_once_however_many_collections(service):
    """Defect: an inventory that found one observation rebuilt the routing claims from every collection's rows,
    so its reads grew with the collections: one row read and a second manifest load for each."""
    from test_records_reads_last_commit import with_spans

    root = service.root
    identity = "77777777-7777-4777-8777-777777777777"
    text = sqlite_text(manifest_text().replace(CID, identity)
        .replace("title: Work", "title: Reflections")
        .replace("lifecycle: active\n", "lifecycle: active\nclaims:\n  terms: [account, subscriptions]\n"))
    call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Reflections"),
         manifest_text=text, why="observe reflection")
    _write_observation(root)
    with request_scope(OWNER):
        runtime._SERVERS[root].call(lambda: due_state.reconcile(
            root, now=dt.datetime(2026, 9, 3, 12, tzinfo=dt.UTC)))

    def inventory_reads():
        reply, spans = with_spans(lambda: call(root, "record_memory", action="inspect"))
        counts = {row["name"]: row["count"] for row in spans}
        observed = next(row for row in reply["collections"] if row["collection_id"] == identity)
        assert observed["unreflected"] == 1
        return (len(reply["collections"]), counts.get("store.authorized_rows", 0),
                counts.get("records.inventory_store_manifest", 0))

    few = inventory_reads()
    for number in range(3):
        other = f"77777777-7777-4777-8777-77777777780{number}"
        call(root, "record_memory", action="create",
             manifest_path=manifest_path().replace("Work", f"Other {number}"),
             manifest_text=sqlite_text(manifest_text().replace(CID, other)
                                       .replace("title: Work", f"title: Other {number}")),
             why="grow the inventory")
        call(root, "record_memory", action="append", collection=other, item_key=OTHER,
             item={"title": f"Row {number}"}, why="give it a row")
    many = inventory_reads()
    assert many[0] == few[0] + 3
    assert (few[1], many[1]) == (0, 0)
    # Each new collection costs its one discovery load and no other.
    assert many[2] - few[2] == 3
