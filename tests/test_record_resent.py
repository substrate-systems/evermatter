"""An add whose row is there already is answered from that row, in the store and in files.

Defect: an add that said nothing new was refused once its row had changed since, and the advice was to save it again
under another ID, which makes a second row.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
import test_collection_field_admission as fields_admission
from fastmcp import Client
from test_collection_store_s1_gate import ROW
from test_collection_store_service import _store_thread_held_with_intake_on
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_summary import summary_text
from test_collection_store_writer import CID, KEY, OTHER, create, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import write_scope
from test_records_receipt_names_the_row import _tool
from test_records_receipt_names_the_row import served as served  # noqa: F401

from evermatter import (
    mutation_terminal,
    page_ids,
    record_formats,
    records,
    word_match,
    write_intake,
)
from evermatter import server as server_module
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError, remediation_for
from evermatter.collection_store.preview import preview_store
from evermatter.governance import policy
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    RequestPrincipal,
    request_scope,
)
from evermatter.public_tools import TOOLS

FIELDS = """    title: {type: string, required: true}
    amount: {type: number}
    spent_on: {type: date}
    shop: {type: string}
"""
TEXT = manifest_text().replace("    title: {type: string, required: true}\n    count: {type: integer}\n", FIELDS)
SENT = {"title": "Desk lamp", "amount": 12.5, "spent_on": "2026-03-01"}


def _key(receipt):
    """The row's key in a Records receipt, or the item's in a Planning one."""
    return receipt.get("item_key") or receipt["plan_id"]


class _Backend:
    """One collection of purchases, written through the store or through files."""

    def __init__(self, root, store=None):
        self.root, self.store, self.last = root, store, None

    def add(self, item, *, body=None, key=KEY, **more):
        arguments = dict(item=item, item_key=key, why="record the purchase", **more)
        if body is not None:
            arguments["body"] = body
        if self.store is not None:
            receipt = self.store.append_record(CID, **arguments)
        else:
            receipt = records.append_record(self.root, manifest_path(), **arguments)
        assert mutation_terminal.valid_collection_receipt(receipt), receipt
        self.last = receipt
        return receipt

    def edit(self, changes, **more):
        arguments = dict(item_key=_key(self.last), changes=changes, why="add what is known now",
                         expected_container_hash=self.last["after_container_hash"],
                         expected_item_version=self.last["after_item_hash"], **more)
        if self.store is not None:
            self.last = self.store.update_record(CID, **arguments)
        else:
            self.last = records.update_record(self.root, manifest_path(), **arguments)
        return self.last

    def rows(self):
        if self.store is not None:
            found = self.store.connection.execute(
                "SELECT item_key,row_version,payload_hash,values_json,body FROM items ORDER BY item_key").fetchall()
            return found, self.store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0]
        snapshot = record_formats.load_adapter(
            self.root, collections.load_manifest(self.root, self.root / manifest_path())).read()
        return [(row.identity.key, row.source.hash, row.values, row.body) for row in snapshot.records], snapshot.snapshot


@pytest.fixture(params=["store", "files"])
def purchases(request, tmp_path):
    if request.param == "store":
        store = request.getfixturevalue("store")
        store.create_collection(manifest_path(), TEXT, why="track purchases", scaffold=False)
        store.reconcile_views()
        return _Backend(store.root, store)
    root = tmp_path / "files"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Log\n")
    records.create_collection(root, manifest_path(), TEXT, why="track purchases")
    return _Backend(root)


def _is_already_saved(purchases, item, **more):
    """Send the add again; the reply is a replay of the row as it stands, and nothing is written."""
    current, before = purchases.last["after_item_hash"], purchases.rows()
    replay = purchases.add(item, **more)
    assert replay["outcome"] == "replayed"
    assert replay["before_item_hash"] == replay["after_item_hash"] == current
    assert purchases.rows() == before
    return replay


def _is_refused(purchases, item, fields, **more):
    """Send the add again; the refusal names `fields` and the row's id now, and nothing is written."""
    current, before = purchases.last, purchases.rows()
    with pytest.raises(collections.CollectionError) as refused:
        purchases.add(item, **more)
    named = page_ids.part_id(_key(current), current["after_item_hash"])
    assert refused.value.code == "RECORD_ID_CONFLICT"
    assert (refused.value.details["current_id"], refused.value.details["differing_fields"]) == (named, fields)
    assert ", ".join(fields) in refused.value.reason and named in refused.value.reason
    # The caller alone knows whether it is the same thing or another real entry, so the advice covers both.
    advice = refused.value.details["remediation"]
    assert f"If it is the same thing, edit it by its id {named}." in advice, advice
    assert "If it is another one, save it with " in advice and "tells the two apart" in advice, advice
    assert purchases.rows() == before
    return refused.value
    return refused.value


def test_the_same_add_again_is_already_saved(purchases):
    purchases.add(SENT, body="For the study.\n")
    _is_already_saved(purchases, SENT, body="For the study.\n")


def test_an_add_is_already_saved_when_its_row_got_more_since(purchases):
    purchases.add(SENT)
    purchases.edit({"shop": "Corner shop"}, body="For the study.\n")
    with word_match.notes() as said:
        _is_already_saved(purchases, SENT)
    assert len(said) == 1 and "The row also has shop, body text, which this save did not send" in said[0], said
    assert "If this is another entry, save it with " in said[0], said
    _is_already_saved(purchases, {"title": "Desk lamp"})
    with word_match.notes() as said:
        _is_already_saved(purchases, {**SENT, "shop": "Corner shop"}, body="For the study.\n")
    assert said == [], "the add sent everything that the row has"


def test_a_value_that_was_edited_back_is_already_saved(purchases):
    purchases.add(SENT)
    purchases.edit({"amount": 14})
    purchases.edit({"amount": 12.5})
    _is_already_saved(purchases, SENT)


def test_a_changed_value_is_refused_by_the_name_of_its_field(purchases):
    purchases.add(SENT)
    purchases.edit({"shop": "Corner shop"})
    refused = _is_refused(purchases, {**SENT, "amount": 13}, ["amount"])
    assert "Corner shop" not in str(refused) and "shop" not in refused.reason and "12.5" not in refused.reason
    _is_refused(purchases, {**SENT, "spent_on": "2026-03-02", "shop": "Market"}, ["spent_on", "shop"])


def test_an_add_that_was_true_before_an_edit_is_refused(purchases):
    """The first add again, word for word, is no longer what the row says."""
    purchases.add(SENT)
    purchases.edit({"amount": 14})
    _is_refused(purchases, SENT, ["amount"])


def test_another_entry_is_told_apart_by_the_key_that_the_add_can_change(purchases):
    purchases.add(SENT, key=None)
    derived = _is_refused(purchases, {**SENT, "amount": 13}, ["amount"], key=None).details["remediation"]
    assert "save it with a value in title that tells the two apart" in derived
    given = _is_refused(purchases, {**SENT, "amount": 13}, ["amount"], key=_key(purchases.last)).details["remediation"]
    assert "save it with another item_key and a value in title that tells the two apart" in given
    other = purchases.add({**SENT, "title": "Desk lamp, second", "amount": 13}, key=None)
    assert other["outcome"] == "committed" and len(purchases.rows()[0]) == 2


def test_a_row_that_no_add_wrote_is_already_saved_all_the_same(tmp_path, request):
    """A person wrote the row in its file, or an import brought it in: no add and no marker stands behind it."""
    from test_collection_store_legacy_import import CONTEXT, _capture, _items

    from evermatter.collection_store import legacy_import

    store = request.getfixturevalue("store")
    root, path = _items(tmp_path, text=TEXT, values=SENT, body="For the study.\n")
    with _capture(tmp_path, root, path) as (audit, captured):
        store.connection.execute("BEGIN")
        legacy_import.import_legacy_collection(store.connection, captured, audit=audit, context=CONTEXT)
        store.connection.commit()
    replies = []
    for purchases in (_Backend(root), _Backend(root, store)):
        ((_key_of_row, *_rest),) = purchases.rows()[0]
        again = purchases.add({"title": "Desk lamp", "amount": 12.5})
        assert again["outcome"] == "replayed" and again["item_key"] == KEY
        _is_already_saved(purchases, SENT, body="For the study.\n")
        _is_refused(purchases, {**SENT, "amount": 13}, ["amount"])
        purchases.edit({"shop": "Corner shop"})
        _is_already_saved(purchases, SENT)
        _is_refused(purchases, {**SENT, "shop": "Market"}, ["shop"])
        replies.append(sorted(name for name, value in again.items() if value is None))
    in_file, in_store = replies
    # Only the reply of the file row has no transition to name.
    assert set(in_file) - set(in_store) == {"audit_correlation"}


def test_a_plan_item_in_files_is_already_saved_as_in_the_store(tmp_path):
    from evermatter import planning

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/log.md").write_text("# Log\n")
    path = manifest_path("planning")
    records.create_collection(tmp_path, path, manifest_text("planning"), why="plan the work")

    def add(item, **more):
        return planning.add(tmp_path, path, item=item, plan_id=KEY, why="plan it", **more)

    first = add({"title": "Paint the hall"}, body="Two coats.\n")
    assert add({"title": "Paint the hall"})["outcome"] == "replayed"
    planning.update(tmp_path, path, plan_id=KEY, changes={"status": "cancelled"}, why="not now",
                    expected_container_hash=first["after_container_hash"],
                    expected_item_version=first["after_item_hash"])
    again = add({"title": "Paint the hall"})
    assert again["outcome"] == "replayed" and mutation_terminal.valid_planning_receipt(again)
    with pytest.raises(collections.CollectionError) as refused:
        add({"title": "Paint the hall", "status": "candidate"})
    assert refused.value.details["differing_fields"] == ["status"]


def test_a_differing_add_with_a_new_field_declares_nothing_in_files(tmp_path):
    """The refusal says that nothing was changed, so the field may not stay behind in the collection's file."""
    from evermatter.record_memory import record_memory

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/log.md").write_text("# Log\n")
    records.create_collection(tmp_path, manifest_path(), TEXT, why="track purchases")
    _Backend(tmp_path).add(SENT)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.md")}
    for key in ({"item_key": KEY}, {}):
        with pytest.raises(OpError) as refused:
            record_memory(tmp_path, "append", collection=CID, item={"title": "Desk lamp", "colour": "red"},
                          new_fields=["colour"], why="record the purchase", **key)
        assert refused.value.code == ("RECORD_ID_CONFLICT" if key else "RECORD_NATURAL_KEY_CONFLICT")
        if key:
            assert refused.value.details["differing_fields"] == ["colour"]
            assert {path: path.read_bytes() for path in tmp_path.rglob("*.md")} == before


def test_a_new_field_value_is_refused_and_not_dropped(purchases):
    purchases.add(SENT)
    _is_refused(purchases, {**SENT, "shop": "Corner shop"}, ["shop"])


def test_the_text_of_the_row_counts_only_when_it_was_sent(purchases):
    purchases.add(SENT, body="For the study.\n")
    purchases.edit({"shop": "Corner shop"})
    _is_already_saved(purchases, SENT)
    _is_refused(purchases, SENT, ["body"], body="For the hall.\n")
    _is_refused(purchases, SENT, ["body"], body="")


def test_values_compare_in_the_form_that_a_save_stores(purchases):
    purchases.add({**SENT, "title": "Caf\u00e9 table", "amount": 12})
    purchases.edit({"shop": "Corner shop"})
    _is_already_saved(purchases, {**SENT, "title": "Cafe\u0301 table", "amount": "12"})
    _is_already_saved(purchases, {**SENT, "title": "Caf\u00e9 table", "amount": 12.0})


def test_one_id_or_natural_key_finds_the_row_without_a_key(purchases):
    """`title` names the row, so an add that gives no key at all finds it."""
    purchases.add(SENT, key=None)
    purchases.edit({"shop": "Corner shop"})
    _is_already_saved(purchases, SENT, key=None)
    _is_refused(purchases, {**SENT, "amount": 13}, ["amount"], key=None)


@pytest.mark.parametrize(("sent", "held", "same"), [
    ({"amount": None}, {}, True),
    ({"amount": None}, {"amount": None}, True),
    ({"amount": None}, {"amount": 5}, False),
    ({"amount": 5}, {}, False),
    ({"amount": 0}, {}, False),
    ({"amount": 1}, {"amount": True}, False),
    ({"amount": 5}, {"amount": 5.0}, True),
    ({"amount": 5}, {"amount": "5"}, False),
    ({"tags": []}, {}, False),
    ({"tags": ["a", "b"]}, {"tags": ["b", "a"]}, False),
    ({"shop": ""}, {}, False),
    ({"place": {"a": 1, "b": 2}}, {"place": {"b": 2, "a": 1}}, True),
    ({}, {"amount": 5}, True),
])
def test_the_rule_for_one_value(sent, held, same):
    from evermatter import record_resend

    assert record_resend.differing_fields(sent, None, held, "") == ([] if same else list(sent))


def test_a_long_refusal_stays_within_the_message_limit():
    from evermatter import record_resend

    names = [f"a_rather_long_field_name_{index}" for index in range(60)]
    reason = record_resend.conflict(KEY, "0" * 64, names).reason
    assert len(reason.encode()) <= collections.REFUSAL_MESSAGE_MAX_BYTES
    assert page_ids.part_id(KEY, "0" * 64) in reason


def test_a_retracted_row_comes_back_and_is_not_called_saved(store):  # noqa: F811
    purchases = _Backend(store.root, store)
    store.create_collection(manifest_path(), summary_text(), why="track purchases", scaffold=False)
    added = purchases.add({"title": "Desk lamp", "count": 1})
    store.retract_record(CID, item_key=KEY, why="returned", expected_container_hash=added["after_container_hash"],
                         expected_item_version=added["after_item_hash"])
    again = purchases.add({"title": "Desk lamp", "count": 1})
    assert again["outcome"] == "committed" and again["after_item_hash"] != added["after_item_hash"]
    purchases.edit({"count": 2})
    _is_already_saved(purchases, {"title": "Desk lamp"})


def test_a_plan_item_that_moved_on_is_already_saved(store):  # noqa: F811
    """The defaults that Planning gives an add were not sent, so a later status does not make it another item."""
    create(store, "planning")
    purchases = _Backend(store.root, store)
    purchases.add({"title": "Paint the hall"})
    with word_match.notes() as said:
        _is_already_saved(purchases, {"title": "Paint the hall"})
    assert said == [], "a default of the type is nothing that the row gained"
    purchases.edit({"status": "cancelled"})
    with word_match.notes() as said:
        _is_already_saved(purchases, {"title": "Paint the hall"})
    assert len(said) == 1 and "The row also has status, " in said[0], said
    _is_refused(purchases, {"title": "Paint the hall", "status": "candidate"}, ["status"])


def test_a_time_that_the_row_does_not_hold_is_named_as_left_out(store):  # noqa: F811
    create(store)
    purchases = _Backend(store.root, store)
    purchases.add({"title": "Desk lamp", "count": 1}, effective_at="2025-03-01")
    purchases.edit({"count": 2}, effective_at="2025-04-01")
    assert "input_omitted" not in _is_already_saved(purchases, {"title": "Desk lamp"}, effective_at="2025-03-01")
    left_out = _is_already_saved(purchases, {"title": "Desk lamp", "count": 2}, effective_at="2025-03-01")
    assert left_out["input_omitted"] == ["effective_at"] and "2025-03-01" in " ".join(left_out["warnings"])


def test_a_prepared_add_still_always_creates(store):  # noqa: F811
    create(store)
    purchases = _Backend(store.root, store)
    purchases.add({"title": "Desk lamp", "count": 1})
    with pytest.raises(collections.CollectionError, match="RECORD_ID_CONFLICT"):
        store.append_record(CID, item={"title": "Desk lamp", "count": 1}, item_key=KEY, why="prepare",
                            _prepare=lambda prepared: None)


def test_an_add_never_confirms_a_link_that_its_caller_reads_as_a_marker(store, tmp_path, monkeypatch):  # noqa: F811
    """A caller who may read the whole row, but not a page that it links to, could guess the link one add at a time."""
    from evermatter import record_resend

    notes = store.root / "Knowledge Base/Notes"
    for name in ("Withheld/quiet-otter", "Open/loud-otter"):
        (notes / name).parent.mkdir(parents=True, exist_ok=True)
        (notes / f"{name}.md").write_text(f"---\ntype: insight\ntitle: {name.split('/')[1]}\n---\n# Page\n")
    write_scope(store.root, paths="Notes/Withheld/**")
    scope_id = next(iter(policy.load(store.root).scopes))
    config = tmp_path / "host-boundary.json"
    config.write_text(json.dumps({"version": 1, "default_denied_scope_ids": [scope_id], "clients": [{
        "issuer": "urn:fixture:issuer", "client_id": "configured-client", "denied_scope_ids": [scope_id]}]}))
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
    limited = RequestPrincipal(
        "owner", surface="mcp", issuer_family="mcp-oauth:fixture", remote_owner=True,
        client_binding=ClientBinding("urn:fixture:issuer", "configured-client"),
        origin_session=OriginSessionBinding("fixture-session", "fixture-generation", "fixture-audience"))

    def refused(root, body):
        return record_resend.refusal(root, KEY, "0" * 64, sent={"title": "Desk lamp"}, body=body,
                                     held={"title": "Desk lamp", "count": 2}, held_body=body, apart="another item_key")

    withheld, readable = "See [[Notes/Withheld/quiet-otter]].\n", "See [[Notes/Open/loud-otter]].\n"
    with preview_store(store.root, store.handle):
        assert refused(store.root, withheld) is None  # the owner reads the link, so the row is simply there
        with request_scope(limited):
            right = refused(store.root, withheld)
            wrong = record_resend.refusal(store.root, KEY, "0" * 64, sent={"title": "Desk lamp"}, body="See it.\n",
                                          held={"title": "Desk lamp", "count": 2}, held_body=withheld, apart="another item_key")
            assert refused(store.root, readable) is None
    assert (right.reason, right.details) == (wrong.reason, wrong.details)
    assert right.details["differing_fields"] == ["body"] and "otter" not in str(right)


def test_the_general_advice_covers_the_same_thing_and_another_one():
    for code, key in (("RECORD_ID_CONFLICT", "item_key"), ("PLAN_ID_CONFLICT", "plan_id")):
        advice = remediation_for(code)
        assert "If it is the same thing, edit it by its current id." in advice, advice
        assert "If it is another one" in advice and f"another {key}" in advice and "Do not" not in advice, advice


def test_a_taken_file_name_has_advice_of_its_own(tmp_path):
    """No row has this ID then, so "edit the row that has it" would send the agent nowhere."""
    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/log.md").write_text("# Log\n")
    records.create_collection(tmp_path, manifest_path(), TEXT, why="track purchases")
    _Backend(tmp_path).add(SENT)
    manifest = collections.load_manifest(tmp_path, tmp_path / manifest_path())
    snapshot = record_formats.load_adapter(tmp_path, manifest).read()
    with pytest.raises(collections.CollectionError) as refused:
        records._new_item_path(tmp_path, manifest, KEY, SENT, snapshot)
    assert refused.value.code == "RECORD_ID_CONFLICT"
    assert "file name" in collections.collection_remediation(refused.value)


def test_a_caller_who_may_not_see_a_field_learns_nothing_from_an_add(store):  # noqa: F811
    """A right guess, a wrong guess and a free ID get one refusal, which names no field, value or row id."""
    fields_admission.create(store)
    current = store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()
    refusals = []
    for key, place in ((KEY, "invented-place"), (KEY, "another-place"), (OTHER.replace("2", "3"), "invented-place")):
        with pytest.raises(OpError) as refused:
            fields_admission.tool(store, "record_memory", who=fields_admission.GUEST, action="append", collection=CID,
                                  item_key=key, item={"title": KEY, "label": place}, why="guess")
        refusals.append((refused.value.code, refused.value.message, refused.value.remediation))
    assert len(set(refusals)) == 1 and refusals[0][0] != "RECORD_ID_CONFLICT", refusals
    assert "label" not in str(refusals[0]) and "place" not in str(refusals[0])
    assert store.connection.execute("SELECT COUNT(*) FROM txns").fetchone() == current


def test_the_reply_says_already_saved_and_the_refusal_leads_to_one_edit(served, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr("evermatter.row_refusal._READ_SECONDS", 20.0)

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as client:
            add = {"collection": CID, "why": "Track dispatch", "item": {"title": "Panel shipment"}}
            await _tool(client, "add_record", add)
            row = await _row(client, "Panel shipment")
            await _tool(client, "edit_record", {
                "collection": CID, "why": "Count it", "record": row["id"], "changes": {"count": 3}})
            # Another reason makes it another call, so the answer comes from the row and not from the first reply.
            again = await _tool(client, "add_record", {**add, "why": "Track the dispatch again"})
            assert again["user_summary"].startswith("Already saved Panel shipment in Work ("), again
            assert "The row also has count, which this save did not send and did not change" in again["user_summary"], again
            refused = await _tool(client, "add_record", {
                **add, "why": "Track the dispatch again", "item": {"title": "Panel shipment", "count": 4}})
            error = refused["error"]
            assert error["code"] == "RECORD_ID_CONFLICT" and "count" in error["message"], refused
            assert error["current_values"] == {"count": 3}, "the caller decides from what the row holds"
            assert "If it is another one, save it with a value in title" in error["message"], refused
            assert "Read the row first" not in error["message"], "its values are there already"
            current = (await _row(client, "Panel shipment"))["id"]
            assert current in error["message"]
            edited = await _tool(client, "edit_record", {
                "collection": CID, "why": "Count again", "record": current, "changes": {"count": 4}})
            assert edited["outcome"] == "committed", edited

    asyncio.run(run())


async def _row(client, title: str) -> dict:
    rows = (await _tool(client, "query_records", {"collection": CID}))["rows"]
    return next(row for row in rows if row["title"] == title)


def test_an_add_that_waited_says_already_saved(served, service, monkeypatch) -> None:  # noqa: F811
    async def run() -> dict:
        async with Client(server_module.build_server(require_auth=False)) as client:
            row = await _row(client, "Canonical")
            await _tool(client, "edit_record", {
                "collection": CID, "why": "Count it", "record": row["id"], "changes": {"count": 3}})
            with _store_thread_held_with_intake_on(service, monkeypatch):
                queued = await _tool(client, "record_memory", {
                    "action": "append", "collection": CID, "why": "Add it again", "item_key": ROW,
                    "item": {"title": "Canonical"}})
            assert queued.get("state") == "queued", queued
            read_back: dict = {}
            deadline = time.monotonic() + 30
            while read_back.get("queued_write", {}).get("state") != "applied" and time.monotonic() < deadline:
                read_back = await _tool(client, "inspect_memory", {
                    "operation": "review.queued_write", "arguments": {"ref": queued["queued_write"]["ref"]}})
                await asyncio.sleep(0.1)
            return read_back

    try:
        read_back = asyncio.run(run())
    finally:
        write_intake.stop(service.root)
    assert read_back["queued_write"]["state"] == "applied", read_back
    assert read_back["user_summary"].startswith("Already saved Canonical in Work ("), read_back
    assert "The row also has count" in read_back["user_summary"], read_back


def test_delete_fields_beside_options_is_the_option_that_it_is(served) -> None:  # noqa: F811
    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as client:
            async def edit(changes: dict, **more) -> dict:
                current = (await _row(client, "Canonical"))["id"]
                return await _tool(client, "edit_record", {
                    "collection": CID, "why": "Correct it", "record": current, "changes": changes, **more})

            await edit({"count": 3})
            twice = await edit({}, delete_fields=["count"], options={"delete_fields": ["title"]})
            assert twice["error"]["code"] == "INVALID_ARGUMENT", twice
            assert "given twice with different values" in twice["error"]["message"], twice
            assert "is not a field" not in twice["error"]["message"], twice
            assert (await _row(client, "Canonical"))["count"] == 3
            cleared = await edit({}, delete_fields=["count"])
            assert cleared.get("outcome") == "committed", cleared
            assert (await _row(client, "Canonical")).get("count") is None

    asyncio.run(run())


def test_edit_record_reads_the_moved_option_and_does_not_advertise_it():
    model = TOOLS["edit_record"].model
    call = {"collection": "Purchases", "record": "abcdefg.abcd", "changes": {}, "why": "Clear it"}
    for sent, options in (
        ({"delete_fields": ["shop"]}, {"delete_fields": ["shop"]}),
        ({"delete_fields": ["shop"], "options": {"delete_fields": ["shop"]}}, {"delete_fields": ["shop"]}),
        ({"delete_fields": ["shop"], "options": {"new_fields": ["size"]}},
         {"new_fields": ["size"], "delete_fields": ["shop"]}),
        ({"delete_fields": None, "options": {"delete_fields": ["shop"]}}, {"delete_fields": ["shop"]}),
        ({"delete_fields": None}, None),
    ):
        assert model.model_validate({**call, **sent}).options == options
    assert "delete_fields" not in model.model_json_schema()["properties"]
