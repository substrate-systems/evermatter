"""`query_records` with `timeline`: one field's spans over effective time (OpenSpec record-value-timeline 5.1-5.5, 6.1).

Each case names the failure only it catches. Store collections run on the real CollectionWriter, in the JSON
encoding (one view file per row) and the typed one (a summary view). The lamps, shelves and dates are invented,
and every date lies in March 2026 or before, before any write, so each case holds whenever it runs.

The stocked lamps and their `location` spans:

- L-17: Shelf A from 2026-03-01, Shelf B from 2026-03-01T14:00:00Z, Shelf C from 2026-03-07.
- L-18: Shelf A from 2026-02-20 and Shelf D from 2026-03-03; its `status` became "lent" on 2026-02-25.
- L-19: Shelf E from 2026-03-10.
"""

from __future__ import annotations

import asyncio
import functools
import shutil
import sqlite3
import time
from contextlib import contextmanager

import pytest
from _public_call import public_call
from fastmcp import Client
from test_collection_field_admission import GUEST
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_writer import CID
from test_governance_egress import _external, write_rule, write_scope
from test_record_timeline_schema import LAMPS, equipment_manifest
from test_records_receipt_names_the_row import served as served  # noqa: F401

from evermatter import context_refs, memory_refs, semantic_contract
from evermatter import server as server_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    connection,
    snapshot,
    timeline_index,
    timeline_query,
    typed_storage,
)
from evermatter.collection_store.preview import preview_store
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.query_engine import runtime as query_runtime
from evermatter.query_engine import validation
from evermatter.record_memory import record_memory

LAMPS_PATH = "Knowledge Base/Records/Lamps/_collection.md"
SOURCE = "Knowledge Base/Sources/inventory.md"
OWNER = owner_principal(surface="mcp")
L17 = {"column": "asset_tag", "op": "eq", "value": "L-17"}
L18 = {"column": "asset_tag", "op": "eq", "value": "L-18"}
MARCH_CHANGES = {"field": "location", "from": "2026-03-01", "to": "2026-03-31", "changes": True}
#: The queries of task 5.2, by name; the index must answer each exactly as the versions do.
QUERIES = {
    "one row": {"filters": [L17], "timeline": {"field": "location"}},
    "at an instant": {"timeline": {"field": "location", "at": "2026-03-02T00:00:00Z"}},
    "at a date": {"timeline": {"field": "location", "value": {"op": "eq", "value": "Shelf A"}, "at": "2026-03-01"}},
    "a range": {"timeline": {"field": "location", "from": "2026-03-05", "to": "2026-03-08"}},
    "changes": {"timeline": MARCH_CHANGES},
    "newest first": {"timeline": MARCH_CHANGES, "descending": True},
    "with columns": {"filters": [L18], "timeline": {"field": "location"}, "columns": ["status"]},
    "a page": {"timeline": MARCH_CHANGES, "limit": 2},
    "every span": {"timeline": {"field": "location"}},
}


def manifest(encoding):
    text = equipment_manifest(LAMPS, "Lamps")
    if encoding == "typed":
        text = text.replace("lifecycle: active\n", "lifecycle: active\nview_mode: summary\n")
    return text


@contextmanager
def stocked(tmp_path, encoding, *, text=None):
    """A writer on a new store holding the stocked lamps in the given encoding."""
    root = tmp_path / "vault"
    (root / "Knowledge Base/Sources").mkdir(parents=True)
    (root / SOURCE).write_text("---\ntype: source\nexomem_id: 0c9a3f1e-1111-4222-8333-944455556666\n---\n\n"
                               "The March stock count.\n")
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as handle, \
            library_scope():
        writer = CollectionWriter(root, handle)
        writer.create_collection(LAMPS_PATH, text or manifest(encoding), why="declare", scaffold=False)
        stored = typed_storage.collection_encoding(writer.connection, LAMPS)
        assert (stored == typed_storage.JSON_V1) == (encoding == "json-v1")
        keys = {}
        keys["L-17"] = add(writer, {"asset_tag": "L-17", "location": "Shelf A"}, "2026-03-01")
        edit(writer, keys["L-17"], {"location": "Shelf B"}, effective_at="2026-03-01T14:00:00Z")
        edit(writer, keys["L-17"], {"location": "Shelf C"}, effective_at="2026-03-07")
        keys["L-18"] = add(writer, {"asset_tag": "L-18", "location": "Shelf A", "status": "in service"}, "2026-02-20")
        edit(writer, keys["L-18"], {"status": "lent"}, effective_at="2026-02-25")
        edit(writer, keys["L-18"], {"location": "Shelf D"}, effective_at="2026-03-03")
        keys["L-19"] = add(writer, {"asset_tag": "L-19", "location": "Shelf E"}, "2026-03-10")
        writer.keys = keys
        yield writer


@pytest.fixture(params=["json-v1", "typed"])
def lamps(request, tmp_path):
    with stocked(tmp_path, request.param) as writer:
        yield writer


@pytest.fixture
def typed_lamps(tmp_path):
    """The stocked lamps in a collection that can retract a row: a typed one with a summary view."""
    with stocked(tmp_path, "typed") as writer:
        yield writer


def add(writer, item, effective_at):
    return writer.append_record(LAMPS, item=item, why="stock", effective_at=effective_at)["item_key"]


def edit(writer, key, changes, **arguments):
    container, version = writer.current_guards(LAMPS, key)
    return writer.update_record(LAMPS, item_key=key, changes=changes, expected_container_hash=container,
                                expected_item_version=version, why=arguments.pop("why", "move"), **arguments)


def query(writer, who=OWNER, **arguments):
    with request_scope(who), preview_store(writer.root, writer.handle):
        return record_memory(writer.root, "query", collection=LAMPS, **arguments)


def refused(writer, **arguments):
    with pytest.raises(OpError) as raised:
        query(writer, **arguments)
    return raised.value


def from_index(monkeypatch, writer, **arguments):
    """The reply that the span index gives, by lowering the direct bound below every selection."""
    with monkeypatch.context() as patched:
        patched.setattr(timeline_query, "DIRECT_BOUND", 0)
        return query(writer, **arguments)


def from_versions(monkeypatch, writer, **arguments):
    """The reply that the versions give, as for a field whose index is not ready."""
    with monkeypatch.context() as patched:
        patched.setattr(timeline_index, "ready", lambda *_: None)
        reply = query(writer, **arguments)
    assert reply["timeline"]["source"] == "versions"
    return reply


def build(writer, *, batch=1):
    """Run the serving store thread's steps: seed the requested indexes, then build them batch by batch."""
    writer.seed_timeline_indexes()
    while timeline_index.due(writer.connection, LAMPS):
        writer.backfill_derived(LAMPS, limit=batch, projection=False, rollup=False, references=False)


def tags(writer, who=OWNER):
    """Each lamp's asset tag by the row `id` that `who` reads; a partial reader's ids differ from the owner's."""
    return {row["id"]: row["asset_tag"] for row in query(writer, who, columns=["asset_tag"])["rows"]}


def spans(writer, reply, who=OWNER):
    """(asset tag, value, effective from, effective to) of each span, in reply order."""
    named = tags(writer, who)
    return [(named[span["id"]], span.get("value"), span["effective_from"], span["effective_to"])
            for span in reply["spans"]]


# --- 5.1 the argument and its refusals ------------------------------------------------------------------------


# Each argument meets a different check of the facade first, so each is its own case.
@pytest.mark.parametrize("arguments", [
    {"sort_by": "location"}, {"aggregate": "count"}, {"date_from": "2026-03-01"}, {"view": "Shelved"},
    {"query": {"version": 1}}, {"item_key": "44444444-4444-4444-8444-444444444444"}, {"output_format": "csv"},
])
def test_a_timeline_query_refuses_an_argument_it_does_not_honour_and_names_it(lamps, arguments):
    """A sort or a date bound that a timeline silently ignored would answer a different question than was asked."""
    [name] = arguments

    error = refused(lamps, timeline={"field": "location"}, **arguments)

    assert (error.code, error.details["argument"]) == ("TIMELINE_ARGUMENT_INVALID", name)
    assert name in error.details["remediation"]


@pytest.mark.parametrize(("timeline", "argument"), [
    ({"field": "location", "at": "2026-03-01", "from": "2026-02-01"}, "timeline.at"),
    ({"field": "location", "changes": True}, "timeline.changes"),
    ({"field": "location", "from": "2026-03-08", "to": "2026-03-01"}, "timeline.to"),
    ({"field": "location", "at": "1 March"}, "timeline.at"),
    ({"field": "location", "when": "2026-03-01"}, "timeline.when"),
    ({"field": "location", "value": {"op": "near", "value": "Shelf A"}}, "timeline.value.op"),
    ({"field": "location", "value": {"op": "eq", "value": 3}}, "timeline.value.value"),
    ({"field": "location", "value": {"op": "eq", "value": None}}, "timeline.value.value"),
    ({"field": "location", "value": {"op": "in", "value": [
        f"Shelf {number}" for number in range(validation.LIMITS["membership_values"] + 1)]}}, "timeline.value.value"),
])
def test_a_malformed_timeline_is_refused_naming_its_part(lamps, timeline, argument):
    """A window or a value that cannot mean what was sent would answer as an empty timeline, which reads as a fact."""
    error = refused(lamps, timeline=timeline)

    assert (error.code, error.details["argument"]) == ("TIMELINE_ARGUMENT_INVALID", argument)
    assert error.details["remediation"]


def test_a_field_that_is_not_a_top_level_scalar_is_refused(tmp_path):
    """An array or a nested path has no single value at a time, so its spans would mean nothing."""
    root = tmp_path / "vault"
    root.mkdir()
    text = equipment_manifest(LAMPS, "Lamps").replace(
        "    status: {type: string}\n", "    status: {type: string}\n    labels: {type: array, items: {type: string}}\n")
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as handle, \
            library_scope():
        writer = CollectionWriter(root, handle)
        writer.create_collection(LAMPS_PATH, text, why="declare", scaffold=False)

        for field in ("labels", "location.room"):
            error = refused(writer, timeline={"field": field})
            assert (error.code, error.details["argument"]) == ("TIMELINE_FIELD_NOT_SCALAR", "timeline.field")


def test_an_undeclared_field_is_refused_with_the_fields_it_can_name(lamps):
    error = refused(lamps, timeline={"field": "no_such_field"})

    assert error.code == "QUERY_FIELD_UNKNOWN"
    assert error.details["allowed"] == ["asset_tag", "location", "status"]


# --- 5.2 answers from the versions ----------------------------------------------------------------------------


def test_one_rows_timeline_lists_every_span_with_its_times(lamps):
    reply = query(lamps, **QUERIES["one row"])

    assert reply["timeline"] == {"field": "location", "window": None, "source": "versions"}
    assert (reply["returned"], reply["total_matched"], reply["truncated"], reply["continuation"]) == (3, 3, False, None)
    first, moved, last = reply["spans"]
    assert spans(lamps, reply) == [("L-17", "Shelf A", "2026-03-01", "2026-03-01T14:00:00Z"),
                                   ("L-17", "Shelf B", "2026-03-01T14:00:00Z", "2026-03-07"),
                                   ("L-17", "Shelf C", "2026-03-07", None)]
    assert first["first"] is True and "previous" not in first
    assert (moved["previous"], last["previous"]) == ("Shelf A", "Shelf B")
    assert {span["effective_basis"] for span in reply["spans"]} == {"stated"}
    # The write time is the commit of the write that recorded the span's start.
    written = [row[0] for row in lamps.connection.execute(
        "SELECT t.committed_at FROM txns t JOIN audit_effects e ON e.txn_id=t.txn_id JOIN item_rows i "
        "ON i.row_id=e.row_id WHERE i.item_key=? ORDER BY t.txn_id", (lamps.keys["L-17"],))]
    assert [span["written_at"] for span in reply["spans"]] == written
    # An owner reads the whole row, so each span names its write and the reason given for it.
    assert [span["why"] for span in reply["spans"]] == ["stock", "move", "move"]
    assert all(span["transition_id"] and span["sources"] == [] for span in reply["spans"])


def test_an_instant_returns_the_spans_that_contain_it(lamps):
    reply = query(lamps, **QUERIES["at an instant"])

    assert spans(lamps, reply) == [("L-18", "Shelf A", "2026-02-20", "2026-03-03"),
                                   ("L-17", "Shelf B", "2026-03-01T14:00:00Z", "2026-03-07")]
    assert reply["timeline"]["window"] == {"from": "2026-03-02T00:00:00Z", "to": "2026-03-02T00:00:00.000001Z"}


def test_a_date_returns_every_span_that_overlaps_its_utc_day(lamps):
    """A date read as its first instant would drop the Shelf B span that began that afternoon."""
    held_shelf_a = query(lamps, **QUERIES["at a date"])
    one_lamp = query(lamps, filters=[L17], timeline={"field": "location", "at": "2026-03-01"})

    assert spans(lamps, held_shelf_a) == [("L-18", "Shelf A", "2026-02-20", "2026-03-03"),
                                          ("L-17", "Shelf A", "2026-03-01", "2026-03-01T14:00:00Z")]
    assert [span[1] for span in spans(lamps, one_lamp)] == ["Shelf A", "Shelf B"]
    assert one_lamp["timeline"]["window"] == {"from": "2026-03-01T00:00:00Z", "to": "2026-03-02T00:00:00Z"}


def test_a_range_returns_the_spans_that_overlap_it_through_its_last_day(lamps):
    reply = query(lamps, **QUERIES["a range"])

    assert spans(lamps, reply) == [("L-17", "Shelf B", "2026-03-01T14:00:00Z", "2026-03-07"),
                                   ("L-18", "Shelf D", "2026-03-03", None),
                                   ("L-17", "Shelf C", "2026-03-07", None)]
    assert reply["timeline"]["window"] == {"from": "2026-03-05T00:00:00Z", "to": "2026-03-09T00:00:00Z"}


def test_changes_list_the_spans_that_started_in_the_window_with_the_value_before(lamps):
    reply = query(lamps, **QUERIES["changes"])

    assert [(tag, value) for tag, value, _, _ in spans(lamps, reply)] == [
        ("L-17", "Shelf A"), ("L-17", "Shelf B"), ("L-18", "Shelf D"), ("L-17", "Shelf C"), ("L-19", "Shelf E")]
    assert [span.get("previous", "first" if span.get("first") else None) for span in reply["spans"]] == [
        "first", "Shelf A", "Shelf A", "Shelf B", "first"]


def test_descending_lists_the_newest_span_first(lamps):
    oldest_first = spans(lamps, query(lamps, **QUERIES["changes"]))

    assert spans(lamps, query(lamps, **QUERIES["newest first"])) == oldest_first[::-1]


def test_columns_add_each_rows_current_values(lamps):
    """A column is the row's value now, not at the span: L-18 was "in service" when it reached Shelf A."""
    reply = query(lamps, **QUERIES["with columns"])

    assert [(span["value"], span["columns"]) for span in reply["spans"]] == [
        ("Shelf A", {"status": "lent"}), ("Shelf D", {"status": "lent"})]


def test_a_continuation_resumes_the_same_spans_and_is_refused_after_a_write(lamps):
    whole = query(lamps, **QUERIES["changes"])["spans"]
    pages = [query(lamps, **QUERIES["a page"])]
    while pages[-1]["continuation"] is not None:
        pages.append(query(lamps, **QUERIES["a page"], continuation=pages[-1]["continuation"]))

    assert [page["returned"] for page in pages] == [2, 2, 1]
    assert [span for page in pages for span in page["spans"]] == whole
    assert {page["total_matched"] for page in pages} == {5}
    edit(lamps, lamps.keys["L-19"], {"status": "lent"})
    assert refused(lamps, **QUERIES["a page"], continuation=pages[0]["continuation"]).code == "STALE_RECORD_SNAPSHOT"


def test_two_moves_stated_on_one_date_both_stay_and_keep_their_order(lamps):
    """A zero-length span that merged away would hide a move; an order by date alone could split a page twice."""
    key = add(lamps, {"asset_tag": "L-20", "location": "Shelf A"}, "2026-02-01")
    edit(lamps, key, {"location": "Shelf B"}, effective_at="2026-03-01")
    edit(lamps, key, {"location": "Shelf C"}, effective_at="2026-03-01")
    one_lamp = [{"column": "asset_tag", "op": "eq", "value": "L-20"}]

    every = query(lamps, filters=one_lamp, timeline={"field": "location"})
    first = query(lamps, filters=one_lamp, timeline=MARCH_CHANGES, limit=1)
    second = query(lamps, filters=one_lamp, timeline=MARCH_CHANGES, limit=1, continuation=first["continuation"])

    assert spans(lamps, every)[1:] == [("L-20", "Shelf B", "2026-03-01", "2026-03-01"),
                                       ("L-20", "Shelf C", "2026-03-01", None)]
    assert [span["value"] for span in (*first["spans"], *second["spans"])] == ["Shelf B", "Shelf C"]
    assert second["continuation"] is None


def test_a_move_placed_after_the_point_it_follows_shows_the_time_it_takes_effect(lamps):
    """A current move orders no earlier than the point before it, but each span showed its own stated or written
    time, so the span before such a move ended before it started."""
    key = add(lamps, {"asset_tag": "L-20", "location": "Shelf A"}, "2026-02-01")
    edit(lamps, key, {"location": "Shelf B"}, effective_at="2026-03-12T09:00:00Z")
    # The same day as the latest point, so the move is current; its date alone would order it before that point.
    edit(lamps, key, {"location": "Shelf C"}, effective_at="2026-03-12")

    reply = query(lamps, filters=[{"column": "asset_tag", "op": "eq", "value": "L-20"}], timeline={"field": "location"})

    assert spans(lamps, reply) == [("L-20", "Shelf A", "2026-02-01", "2026-03-12T09:00:00Z"),
                                   ("L-20", "Shelf B", "2026-03-12T09:00:00Z", "2026-03-12T09:00:00Z"),
                                   ("L-20", "Shelf C", "2026-03-12T09:00:00Z", None)]


def test_a_retracted_row_has_no_spans(typed_lamps):
    """A retracted lamp still on Shelf A in a timeline would contradict every other query, which treats it as absent."""
    container, version = typed_lamps.current_guards(LAMPS, typed_lamps.keys["L-18"])
    typed_lamps.retract_record(LAMPS, item_key=typed_lamps.keys["L-18"], expected_container_hash=container,
                               expected_item_version=version, why="sold")

    reply = query(typed_lamps, **QUERIES["at a date"])

    assert spans(typed_lamps, reply) == [("L-17", "Shelf A", "2026-03-01", "2026-03-01T14:00:00Z")]
    assert reply["total_matched"] == 1


# --- 5.3 governance -------------------------------------------------------------------------------------------


@pytest.fixture(params=["json-v1", "typed"])
def classified_lamps(request, tmp_path):
    """The stocked lamps with `location` classified, so a guest reads each lamp's tag and status but not where it is."""
    text = manifest(request.param).replace("    location: {type: string}\n",
                                           "    location: {type: string, classification: location}\n")
    with stocked(tmp_path, request.param, text=text) as writer:
        yield writer


def without(span, *names):
    return {name: value for name, value in span.items() if name not in {"id", *names}}


def test_a_withheld_field_is_refused_as_an_undeclared_one(classified_lamps):
    """A refusal that differed would tell a guest the collection holds a location it may not read."""
    withheld = refused(classified_lamps, who=GUEST, timeline={"field": "location"})
    undeclared = refused(classified_lamps, who=GUEST, timeline={"field": "no_such_field"})

    assert withheld.code == "QUERY_FIELD_UNKNOWN"
    assert (withheld.code, str(withheld), withheld.details) == (undeclared.code, str(undeclared), undeclared.details)
    assert "location" not in str(withheld.details)


def test_a_field_reader_gets_the_values_and_times_but_not_the_writes(classified_lamps):
    """A transition id, a reason or a source page names a write that also changed the withheld location."""
    writes = ("transition_id", "why", "sources")
    owner = query(classified_lamps, timeline={"field": "status"})
    guest = query(classified_lamps, who=GUEST, timeline={"field": "status"})

    assert all(set(writes) <= span.keys() for span in owner["spans"])
    assert [without(span) for span in guest["spans"]] == [without(span, *writes) for span in owner["spans"]]
    assert spans(classified_lamps, guest, GUEST) == spans(classified_lamps, owner)


def withhold(writer, key):
    """Withhold one lamp's row from external callers: a scope on its ref, at ceiling 0."""
    write_scope(writer.root, paths="Unrelated/**")
    scope = writer.root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [exomem://record/{LAMPS}/{key}]\n")
    write_rule(writer.root, ceiling=0)


def test_a_withheld_row_leaves_no_span_total_or_continuation_trace(lamps):
    """A span, a count or a stale continuation of a withheld lamp would show that the lamp exists."""
    hidden = lamps.keys["L-18"]
    withhold(lamps, hidden)
    stranger = _external()
    owner = query(lamps, **QUERIES["every span"])
    others = [span for span, (tag, *_) in zip(owner["spans"], spans(lamps, owner), strict=True) if tag != "L-18"]

    seen = query(lamps, who=stranger, **QUERIES["every span"])
    seen_tags = [tag for tag, *_ in spans(lamps, seen, stranger)]
    one_lamp = query(lamps, who=stranger, filters=[L18], timeline={"field": "location"})
    no_lamp = query(lamps, who=stranger, filters=[{"column": "asset_tag", "op": "eq", "value": "L-99"}],
                    timeline={"field": "location"})
    first = query(lamps, who=stranger, **QUERIES["a page"])
    edit(lamps, hidden, {"location": "Shelf M"}, effective_at="2026-03-15")
    second = query(lamps, who=stranger, **QUERIES["a page"], continuation=first["continuation"])

    assert "L-18" not in seen_tags
    assert ([without(span) for span in seen["spans"]], seen["total_matched"]) == (
        [without(span) for span in others], len(others))
    assert (one_lamp["spans"], one_lamp["total_matched"]) == ([], 0)
    assert one_lamp == no_lamp
    assert (first["total_matched"], second["total_matched"]) == (4, 4)
    assert [without(span) for span in (*first["spans"], *second["spans"])] == [
        without(span) for span in others if span["effective_from"] >= "2026-03-01"]


PUBLIC_MANUAL = "11111111-1111-4111-8111-111111111111"
RESTRICTED_MANUAL = "22222222-2222-4222-8222-222222222222"


@pytest.fixture(params=["json-v1", "typed"])
def manual_lamps(request, tmp_path):
    """The stocked lamps with a `manual` link field, and two manual pages: one open, one in a folder guests may not read."""
    text = manifest(request.param).replace("    status: {type: string}\n", "    status: {type: string}\n"
                                           "    manual: {type: link}\n")
    with stocked(tmp_path, request.param, text=text) as writer:
        for path, title, identity in (("Manuals/Open Guide.md", "Open Guide", PUBLIC_MANUAL),
                                      ("Manuals/Withheld/Restricted Guide.md", "Restricted Guide", RESTRICTED_MANUAL)):
            page = writer.root / "Knowledge Base" / path
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(f"---\nexomem_id: {identity}\ntitle: {title}\n---\n# {title}\n")
        yield writer


def test_a_link_to_a_page_the_caller_may_not_read_reads_as_absent_in_past_and_current_spans(manual_lamps):
    """A span that named a withheld manual, long past or current, would leak a page the caller cannot open."""
    writer = manual_lamps
    # A title resolves to a new reference, so a span names the page in the emitted spelling.
    open_ref = memory_refs.memory_ref(PUBLIC_MANUAL)
    restricted_ref = memory_refs.memory_ref(RESTRICTED_MANUAL)
    key = add(writer, {"asset_tag": "L-20", "manual": "Restricted Guide"}, "2026-03-02")
    edit(writer, key, {"manual": "Open Guide"}, effective_at="2026-03-05")
    edit(writer, key, {"manual": "Restricted Guide"}, effective_at="2026-03-08")
    write_scope(writer.root, paths="Manuals/Withheld/**")
    write_rule(writer.root, ceiling=0)
    asking = {"filters": [{"column": "asset_tag", "op": "eq", "value": "L-20"}], "timeline": {"field": "manual"}}

    owner = query(writer, **asking)
    guest = query(writer, who=_external(), **asking)

    assert [(span.get("value"), span["effective_from"]) for span in owner["spans"]] == [
        (restricted_ref, "2026-03-02"), (open_ref, "2026-03-05"), (restricted_ref, "2026-03-08")]
    assert [(span.get("value"), span.get("missing"), span["effective_from"]) for span in guest["spans"]] == [
        (None, True, "2026-03-02"), (open_ref, None, "2026-03-05"), (None, True, "2026-03-08")]
    assert not [trace for trace in (RESTRICTED_MANUAL, "Restricted Guide", "Withheld") if trace in str(guest)]


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_timeline_that_names_a_page_in_either_scheme_reads_the_spans_that_link_it(manual_lamps, scheme):
    """A span shows a link in the current scheme, so a page named in the old one, as older notes keep it, matched
    no span and no row."""
    writer = manual_lamps
    key = add(writer, {"asset_tag": "L-20", "manual": "Open Guide"}, "2026-03-02")
    edit(writer, key, {"manual": "Restricted Guide"}, effective_at="2026-03-05")
    open_page, restricted_page = (f"{scheme}://memory/{identity}" for identity in (PUBLIC_MANUAL, RESTRICTED_MANUAL))

    named = query(writer, timeline={"field": "manual", "value": {"op": "eq", "value": open_page}})
    linked = query(writer, filters=[{"column": "manual", "op": "eq", "value": restricted_page}],
                   timeline={"field": "manual"})

    assert [(span.get("value"), span["effective_from"]) for span in named["spans"]] == [
        (memory_refs.memory_ref(PUBLIC_MANUAL), "2026-03-02")]
    assert [span["effective_from"] for span in linked["spans"]] == ["2026-03-02", "2026-03-05"]


def test_back_to_back_hidden_links_read_as_one_span_to_a_reader_who_may_not_see_them(manual_lamps, monkeypatch):
    """Two absent spans in a row would tell a guest that one withheld manual replaced another, and when."""
    writer = manual_lamps
    withheld_second_manual(writer)
    open_ref = memory_refs.memory_ref(PUBLIC_MANUAL)
    key = add(writer, {"asset_tag": "L-20", "manual": "Open Guide"}, "2026-03-02")
    edit(writer, key, {"manual": "Restricted Guide"}, effective_at="2026-03-05")
    edit(writer, key, {"manual": "Second Guide"}, effective_at="2026-03-08")
    edit(writer, key, {"manual": "Open Guide"}, effective_at="2026-03-11")
    write_scope(writer.root, paths="Manuals/Withheld/**")
    write_rule(writer.root, ceiling=0)
    lamp = [{"column": "asset_tag", "op": "eq", "value": "L-20"}]
    asking = {"every span": {"filters": lamp, "timeline": {"field": "manual"}},
              "inside the second": {"filters": lamp, "timeline": {"field": "manual", "from": "2026-03-09",
                                                                  "to": "2026-03-10"}},
              "changes": {"filters": lamp, "timeline": {"field": "manual", "from": "2026-03-06", "changes": True}},
              # Every lamp, and a value predicate, read the index's other two shapes of query.
              "every lamp": {"timeline": {"field": "manual", "from": "2026-03-06"}},
              "absent": {"timeline": {"field": "manual", "value": {"op": "missing"}}}}

    owner = query(writer, **asking["every span"])
    guest = {name: query(writer, who=_external(), **arguments) for name, arguments in asking.items()}
    pytest.raises(OpError, from_index, monkeypatch, writer, who=_external(), **asking["every span"])
    build(writer)
    indexed = {name: from_index(monkeypatch, writer, who=_external(), **arguments)
               for name, arguments in asking.items()}

    def read(reply):
        return [(span.get("value"), span.get("previous"), span["effective_from"], span["effective_to"])
                for span in reply["spans"]], reply["total_matched"]

    assert owner["total_matched"] == 4
    assert read(guest["every span"]) == ([(open_ref, None, "2026-03-02", "2026-03-05"),
                                          (None, open_ref, "2026-03-05", "2026-03-11"),
                                          (open_ref, None, "2026-03-11", None)], 3)
    assert guest["every span"]["spans"][2]["previous_missing"] is True
    assert read(guest["inside the second"]) == ([(None, open_ref, "2026-03-05", "2026-03-11")], 1)
    assert read(guest["changes"]) == ([(open_ref, None, "2026-03-11", None)], 1)
    for name, reply in indexed.items():
        assert reply["timeline"]["source"] == "index", name
        assert {**reply, "timeline": guest[name]["timeline"]} == guest[name], name


def withheld_second_manual(writer):
    """A second manual in the folder guests may not read, so a link can change from one hidden page to another."""
    page = writer.root / "Knowledge Base" / "Manuals/Withheld/Second Guide.md"
    page.write_text("---\nexomem_id: 33333333-3333-4333-8333-333333333333\ntitle: Second Guide\n---\n# Second Guide\n")


def test_two_hidden_links_set_on_one_date_read_as_one_span_at_that_date(manual_lamps, monkeypatch):
    """A zero-length hidden span at the window's start answered beside its run, so the guest saw one span twice."""
    writer = manual_lamps
    withheld_second_manual(writer)
    key = add(writer, {"asset_tag": "L-20", "manual": "Open Guide"}, "2026-03-02")
    edit(writer, key, {"manual": "Restricted Guide"}, effective_at="2026-03-05")
    edit(writer, key, {"manual": "Second Guide"}, effective_at="2026-03-05")
    edit(writer, key, {"manual": "Open Guide"}, effective_at="2026-03-11")
    write_scope(writer.root, paths="Manuals/Withheld/**")
    write_rule(writer.root, ceiling=0)
    lamp = [{"column": "asset_tag", "op": "eq", "value": "L-20"}]
    asking = {"from": {"filters": lamp, "timeline": {"field": "manual", "from": "2026-03-05"}},
              "at": {"filters": lamp, "timeline": {"field": "manual", "at": "2026-03-05"}}}

    direct = {name: query(writer, who=_external(), **arguments) for name, arguments in asking.items()}
    pytest.raises(OpError, from_index, monkeypatch, writer, who=_external(), **asking["from"])
    build(writer)
    indexed = {name: from_index(monkeypatch, writer, who=_external(), **arguments) for name, arguments in asking.items()}

    for reply in (*direct.values(), *indexed.values()):
        hidden = [span for span in reply["spans"] if span.get("missing")]
        assert [(span["effective_from"], span["effective_to"]) for span in hidden] == [("2026-03-05", "2026-03-11")]
    assert (direct["from"]["total_matched"], direct["at"]["total_matched"]) == (2, 1)
    for name in asking:
        assert {**indexed[name], "timeline": direct[name]["timeline"]} == direct[name], name


def test_a_hidden_run_that_ends_at_a_window_start_does_not_answer_it(manual_lamps, monkeypatch):
    """A zero-length hidden span at the window's start answered for its whole run, though the run ended there,
    so L-20 showed an absent span that L-21, the same history without the hidden step, did not."""
    writer = manual_lamps
    withheld_second_manual(writer)
    twenty = add(writer, {"asset_tag": "L-20", "manual": "Restricted Guide"}, "2026-03-02")
    edit(writer, twenty, {"manual": "Second Guide"}, effective_at="2026-03-05")
    edit(writer, twenty, {"manual": "Open Guide"}, effective_at="2026-03-05")
    twenty_one = add(writer, {"asset_tag": "L-21", "manual": "Restricted Guide"}, "2026-03-02")
    edit(writer, twenty_one, {"manual": "Open Guide"}, effective_at="2026-03-05")
    write_scope(writer.root, paths="Manuals/Withheld/**")
    write_rule(writer.root, ceiling=0)
    guest = _external()

    def per_lamp(window, read, **arguments):
        reply = read(writer, who=guest, timeline={"field": "manual", **window}, **arguments)
        found = {"L-20": [], "L-21": []}
        for tag, value, start, end in spans(writer, reply, guest):
            if tag in found:
                found[tag].append((value, start, end))
        return found

    windows = [{"from": "2026-03-05"}, {"at": "2026-03-05"}]
    replies = [per_lamp(window, query) for window in windows]
    pytest.raises(OpError, from_index, monkeypatch, writer, who=guest, timeline={"field": "manual"})
    build(writer)
    whole = functools.partial(from_index, monkeypatch)
    pair = [{"column": "asset_tag", "op": "in", "value": ["L-20", "L-21"]}]
    replies += [per_lamp(window, whole) for window in windows]
    replies += [per_lamp(window, query, filters=pair) for window in windows]

    for found in replies:
        manual = memory_refs.memory_ref(PUBLIC_MANUAL)
        assert found["L-20"] == found["L-21"] == [(manual, "2026-03-05", None)]


def test_a_merged_hidden_span_keeps_its_place_whatever_hidden_change_the_window_passes(manual_lamps, monkeypatch):
    """Sorted by the span that answered, L-20 moved past lamps that began later once the window passed its hidden
    change, which told the guest when that change happened."""
    writer = manual_lamps
    withheld_second_manual(writer)
    key = add(writer, {"asset_tag": "L-20", "manual": "Open Guide"}, "2026-03-01")
    edit(writer, key, {"manual": "Restricted Guide"}, effective_at="2026-03-02")
    edit(writer, key, {"manual": "Second Guide"}, effective_at="2026-03-08")
    edit(writer, key, {"manual": "Open Guide"}, effective_at="2026-03-11")
    add(writer, {"asset_tag": "L-21", "manual": "Open Guide"}, "2026-03-04")
    add(writer, {"asset_tag": "L-22", "manual": "Open Guide"}, "2026-03-07")
    write_scope(writer.root, paths="Manuals/Withheld/**")
    write_rule(writer.root, ceiling=0)
    guest = _external()

    three = [{"column": "asset_tag", "op": "in", "value": ["L-20", "L-21", "L-22"]}]

    def order(window, read, **arguments):
        reply = read(writer, who=guest, timeline={"field": "manual", **window}, **arguments)
        return [tag for tag, *_ in spans(writer, reply, guest) if tag in ("L-20", "L-21", "L-22")]

    # Before the hidden change, on its date, after it, and from its date; the last one also newest first.
    windows = [{"at": "2026-03-07"}, {"at": "2026-03-08"}, {"at": "2026-03-09"}, {"from": "2026-03-08"}]
    direct = [order(window, query) for window in windows] + [order(windows[1], query, descending=True)]
    pytest.raises(OpError, from_index, monkeypatch, writer, who=guest, timeline={"field": "manual"})
    build(writer)
    whole = functools.partial(from_index, monkeypatch)
    indexed = [order(window, whole) for window in windows] + [order(windows[1], whole, descending=True)]
    # A ready index reads a small filtered selection row by row, and lists a field's values from the window once
    # they pass the seek limit; both routes must still see the span that ends where the window starts.
    by_row = [order(window, query, filters=three) for window in windows]
    monkeypatch.setattr(timeline_index, "SEEK_LIMIT", 1)
    many_values = [order(window, whole) for window in windows]
    # One span a page crosses from the spans that began before the window to those that start in it.
    paged, reply = [], {"continuation": None}
    for _ in range(12):
        reply = whole(writer, who=guest, timeline={"field": "manual", "from": "2026-03-08"}, filters=three, limit=1,
                      **({"continuation": reply["continuation"]} if reply["continuation"] else {}))
        paged += [tag for tag, *_ in spans(writer, reply, guest)]
        if not reply["continuation"]:
            break

    # From 8 March, L-20 answers again with the open manual it gets back on 11 March.
    expected = [["L-20", "L-21", "L-22"]] * 3 + [["L-20", "L-21", "L-22", "L-20"]]
    assert direct == indexed == [*expected, ["L-22", "L-21", "L-20"]]
    assert by_row == many_values == expected
    assert paged == expected[3]


def test_a_restricted_link_timeline_stops_at_the_records_budget_on_every_route(manual_lamps, monkeypatch):
    """Each link decision may check a page's access, and a window can hold one per row; a route that decided them
    outside the read's budget ran on for seconds instead of refusing."""
    writer = manual_lamps
    add(writer, {"asset_tag": "L-20", "manual": "Restricted Guide"}, "2026-03-02")
    write_scope(writer.root, paths="Manuals/Withheld/**")
    write_rule(writer.root, ceiling=0)
    timelines = ({"field": "manual", "from": "2026-03-01"},
                 {"field": "manual", "from": "2026-03-01", "value": {"op": "exists"}})

    def refusals(read):
        with monkeypatch.context() as tight:
            tight.setitem(query_runtime.PROFILES["records"], "timeout_ms", 0)
            return [pytest.raises(OpError, read, writer, who=_external(), timeline=timeline).value
                    for timeline in timelines]

    # The versions answer before the index is built, then the index over every row.
    found = refusals(query)
    pytest.raises(OpError, from_index, monkeypatch, writer, who=_external(), timeline={"field": "manual"})
    build(writer)
    found += refusals(functools.partial(from_index, monkeypatch))

    assert [refused.code for refused in found] == ["QUERY_TIMEOUT"] * 4
    assert all("narrow from and to" in refused.details["remediation"] for refused in found)


def test_filters_that_read_every_row_name_their_cause_when_the_budget_runs_out(manual_lamps, monkeypatch):
    """Every such refusal said to filter on a field that is not a link, though a guest's filter on a plain field
    reads every row too, and only asking without filters helps it."""
    writer = manual_lamps
    by_manual = {"column": "manual", "op": "eq", "value": "Open Guide"}
    with monkeypatch.context() as tight:
        tight.setitem(query_runtime.PROFILES["records"], "timeout_ms", 0)
        guest = pytest.raises(OpError, query, writer, who=_external(), timeline={"field": "location"},
                              filters=[L17]).value
        owner = pytest.raises(OpError, query, writer, timeline={"field": "location"}, filters=[by_manual]).value

    assert [guest.code, owner.code] == ["QUERY_TIMEOUT"] * 2
    assert "without filters" in guest.details["remediation"]
    assert "manual" in owner.details["remediation"] and "without filters" not in owner.details["remediation"]
    assert "ask the collection's owner" in guest.details["remediation"] and "owner" not in owner.details["remediation"]


def test_filters_on_a_link_name_the_cause_that_reads_every_row_first(tmp_path, monkeypatch):
    """A field that shadows a system column also reads every row, and filtering on a plain field would not help."""
    text = manifest("json-v1").replace("    status: {type: string}\n", "    status: {type: string}\n"
                                       "    manual: {type: link}\n    ambiguous: {type: string}\n")
    by_manual = {"column": "manual", "op": "eq", "value": "Open Guide"}
    with stocked(tmp_path, "json-v1", text=text) as writer, monkeypatch.context() as tight:
        tight.setitem(query_runtime.PROFILES["records"], "timeout_ms", 0)
        refused = pytest.raises(OpError, query, writer, timeline={"field": "location"}, filters=[by_manual]).value

    assert refused.code == "QUERY_TIMEOUT"
    assert "manual" not in refused.details["remediation"] and "without filters" in refused.details["remediation"]
    assert "owner" not in refused.details["remediation"]


def test_a_link_timeline_is_refused_while_the_link_index_is_coming(manual_lamps, monkeypatch):
    """Without the index every bare-title link reads as absent, so an answer then would report false absences."""
    writer = manual_lamps
    add(writer, {"asset_tag": "L-20", "manual": "Open Guide"}, "2026-03-02")
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot", lambda root, **_: (None, "generation pending"))
    monkeypatch.setattr(semantic_contract, "link_corpus_coming", lambda root, declined: True)

    refused = pytest.raises(OpError, query, writer, timeline={"field": "manual"}).value

    assert refused.code == "LINK_INDEX_WARMING"
    assert refused.details["retry_after_ms"] > 0


# --- 5.4 the span index ---------------------------------------------------------------------------------------


def test_the_index_answers_every_query_as_the_versions_do(lamps, monkeypatch):
    direct = {name: query(lamps, **arguments) for name, arguments in QUERIES.items()}

    warming = pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["one row"]).value
    build(lamps)

    assert warming.code == "TIMELINE_WARMING"
    assert warming.details["retry_after_ms"] > 0 and warming.details["progress"] == {"percent_built": 0}
    for name, arguments in QUERIES.items():
        indexed = from_index(monkeypatch, lamps, **arguments)
        assert indexed["timeline"]["source"] == "index", name
        assert {**indexed, "timeline": direct[name]["timeline"]} == direct[name], name


#: One value predicate for each kind of filter operator: presence, equality, inequality, order and text.
PREDICATES = {
    "exists": {"field": "status", "value": {"op": "exists"}},
    "missing": {"field": "status", "value": {"op": "missing"}},
    "in": {"field": "location", "value": {"op": "in", "value": ["Shelf A", "Shelf E"]}},
    "nin": {"field": "location", "value": {"op": "nin", "value": ["Shelf A", "Shelf C"]}},
    "gt": {"field": "location", "value": {"op": "gt", "value": "Shelf B"}, "at": "2026-03-08"},
    "contains": {"field": "location", "value": {"op": "contains", "value": "elf D"}},
}


def test_the_index_decides_each_value_predicate_as_the_versions_do(lamps, monkeypatch):
    """The index reads the spans of the values that answer and the versions fold every span; a read that missed a
    value, or met one twice, would add or drop spans. An empty status reads as absent to both."""
    edit(lamps, lamps.keys["L-19"], {"status": ""}, effective_at="2026-03-12")
    direct = {name: query(lamps, timeline=timeline) for name, timeline in PREDICATES.items()}
    for field in ("location", "status"):
        pytest.raises(OpError, from_index, monkeypatch, lamps, timeline={"field": field})
    build(lamps)

    assert [direct[name]["total_matched"] for name in PREDICATES] == [2, 3, 3, 3, 2, 1]
    for name, timeline in PREDICATES.items():
        indexed = from_index(monkeypatch, lamps, timeline=timeline)
        assert indexed["timeline"]["source"] == "index", name
        assert {**indexed, "timeline": direct[name]["timeline"]} == direct[name], name
    with monkeypatch.context() as patched:
        patched.setattr(timeline_index, "SEEK_LIMIT", 1)  # as for a field of many values: the read scans its window
        for name, timeline in PREDICATES.items():
            scanned = from_index(monkeypatch, lamps, timeline=timeline)
            assert {**scanned, "timeline": direct[name]["timeline"]} == direct[name], name


@pytest.fixture(params=["json-v1", "typed"])
def checked_lamps(request, tmp_path):
    """The stocked lamps with a `checked_on` date: L-17 was checked in March, L-18 in February and again in March,
    and L-19 never."""
    text = manifest(request.param).replace("    status: {type: string}\n",
                                           "    status: {type: string}\n    checked_on: {type: date}\n")
    with stocked(tmp_path, request.param, text=text) as writer:
        edit(writer, writer.keys["L-17"], {"checked_on": "2026-03-05"}, effective_at="2026-03-05")
        edit(writer, writer.keys["L-18"], {"checked_on": "2026-02-27"}, effective_at="2026-02-27")
        edit(writer, writer.keys["L-18"], {"checked_on": "2026-03-04"}, effective_at="2026-03-04")
        yield writer


#: Predicates that a filter decides by its own rules: a text operator reads a date as its text, and an inequality
#: holds for an absent value.
FILTER_RULES = {
    "startswith on a date": ("checked_on", {"op": "startswith", "value": "2026-03"}),
    "ne with an absent value": ("status", {"op": "ne", "value": "lent"}),
    "nin with an absent value": ("status", {"op": "nin", "value": ["lent"]}),
}


def test_a_timeline_value_decides_each_span_as_a_filter_decides_a_current_value(checked_lamps, monkeypatch):
    """A timeline that judged values by rules of its own would answer "which rows hold this now" differently from
    the same predicate in filters: a date read as text matched nothing, and an absent status was never unequal."""
    def selected(field, value):
        return sorted(row["asset_tag"] for row in query(checked_lamps, columns=["asset_tag"],
                                                        filters=[{"column": field, **value}])["rows"])

    def holding_now(reply):
        named = tags(checked_lamps)
        return sorted(named[span["id"]] for span in reply["spans"] if span["effective_to"] is None)

    direct = {name: query(checked_lamps, timeline={"field": field, "value": value})
              for name, (field, value) in FILTER_RULES.items()}
    for field in ("checked_on", "status"):
        pytest.raises(OpError, from_index, monkeypatch, checked_lamps, timeline={"field": field})
    build(checked_lamps)

    assert {name: selected(*predicate) for name, predicate in FILTER_RULES.items()} == {
        "startswith on a date": ["L-17", "L-18"], "ne with an absent value": ["L-17", "L-19"],
        "nin with an absent value": ["L-17", "L-19"]}
    for name, (field, value) in FILTER_RULES.items():
        assert holding_now(direct[name]) == selected(field, value), name
        indexed = from_index(monkeypatch, checked_lamps, timeline={"field": field, "value": value})
        assert indexed["timeline"]["source"] == "index", name
        assert {**indexed, "timeline": direct[name]["timeline"]} == direct[name], name


def test_an_index_page_reads_the_store_as_often_at_any_size(lamps, monkeypatch):
    """A store read per span, row or source on the page would make a full page of a large timeline cost hundreds.
    Newest first, both pages hold a span that the count names as its source."""
    container = lamps.current_guards(LAMPS, lamps.keys["L-19"])[0]
    lamps.bulk_upsert_records(LAMPS, rows=[{"item": {"asset_tag": tag, "location": "Shelf K"}}
                                           for tag in ("L-17", "L-18", "L-19")],
                              why="count", expected_container_hash=container, source=SOURCE, effective_at="2026-03-20")
    pytest.raises(OpError, from_index, monkeypatch, lamps, timeline={"field": "location"})
    build(lamps)
    counts = []
    for limit in (1, 9):
        statements = []
        lamps.handle.connection.set_trace_callback(statements.append)
        try:
            reply = from_index(monkeypatch, lamps, timeline={"field": "location"}, descending=True, limit=limit)
        finally:
            lamps.handle.connection.set_trace_callback(None)
        assert (reply["timeline"]["source"], reply["returned"]) == ("index", limit)
        counts.append(len(statements))
    assert counts[0] == counts[1]


@pytest.mark.parametrize("value", [{"op": "eq", "value": "Shelf A"}, {"op": "in", "value": ["Shelf A", "Shelf D"]}],
                         ids=["one value", "several values"])
def test_an_index_read_of_equal_values_seeks_those_values(typed_lamps, monkeypatch, value):
    """A read of equal values through the by-start index visits every span that started before the window ends,
    so one shelf costs as much as every shelf (design D7). SQLite names the index each read searches."""
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, timeline={"field": "location"})
    build(typed_lamps)
    statements = []
    typed_lamps.handle.connection.set_trace_callback(statements.append)
    try:
        reply = from_index(monkeypatch, typed_lamps, timeline={"field": "location", "value": value, "at": "2026-03-02"})
    finally:
        typed_lamps.handle.connection.set_trace_callback(None)

    reads = [statement for statement in statements if "field_spans WHERE" in statement]
    searched = {detail for statement in reads
                for *_, detail in typed_lamps.connection.execute(f"EXPLAIN QUERY PLAN {statement}")
                if "field_spans" in detail}
    assert reply["timeline"]["source"] == "index" and len(reads) == 3  # the field's values, the count and the page
    assert searched and all("USING PRIMARY KEY" in detail for detail in searched), searched


def test_a_ready_index_answers_a_small_selection(lamps, monkeypatch):
    """Folding the versions of a selection near the direct bound costs far more than its index read, so a small
    selection that ignored a ready index would answer slower than a large one."""
    pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["one row"])
    build(lamps)

    reply = query(lamps, **QUERIES["one row"])

    assert reply["timeline"]["source"] == "index"
    assert reply == {**from_versions(monkeypatch, lamps, **QUERIES["one row"]), "timeline": reply["timeline"]}


def test_a_small_selection_reads_its_own_rows_from_the_index(typed_lamps, monkeypatch):
    """SQLite reads a filtered window through the by-start index, every row's spans in it, so a one-row read from a
    ready index would cost as much as a read of every row. SQLite names the index each read searches."""
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, timeline={"field": "location"})
    build(typed_lamps)
    for value in [None, {"op": "ne", "value": "Shelf A"}]:
        statements = []
        typed_lamps.handle.connection.set_trace_callback(statements.append)
        try:
            reply = query(typed_lamps, filters=[L17], timeline={"field": "location", "at": "2026-03-02"}
                          | ({"value": value} if value else {}))
        finally:
            typed_lamps.handle.connection.set_trace_callback(None)

        searched = {detail for statement in statements if "field_spans" in statement
                    for *_, detail in typed_lamps.connection.execute(f"EXPLAIN QUERY PLAN {statement}")
                    if "field_spans" in detail}
        assert reply["timeline"]["source"] == "index" and reply["total_matched"] == 1
        assert searched and all("field_spans_by_row (row_id=?" in detail for detail in searched), searched


def test_a_large_selection_before_the_build_is_refused_never_answered_short(lamps, monkeypatch):
    """A warming index answered as it stands would return a partial list that reads as the whole timeline."""
    from_index_refusal = pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["every span"]).value
    lamps.seed_timeline_indexes()
    lamps.backfill_derived(LAMPS, limit=1, projection=False, rollup=False, references=False)

    building = pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["every span"]).value

    assert from_index_refusal.code == building.code == "TIMELINE_WARMING"
    assert 0 < building.details["progress"]["percent_built"] < 100
    assert building.details["retry_after_ms"] > 0


def indexed_fields(writer):
    return [field for (field,) in writer.connection.execute("SELECT field_path FROM field_span_state ORDER BY 1")]


def test_a_guest_starts_a_fields_index_while_the_collection_has_room(typed_lamps, monkeypatch):
    """A limit counted wrongly would stop a guest's first index, and its large timeline would never answer."""
    monkeypatch.setattr(timeline_index, "FIELD_LIMIT", 2)
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, timeline={"field": "location"})
    build(typed_lamps)

    warming = pytest.raises(OpError, from_index, monkeypatch, typed_lamps, who=GUEST,
                            timeline={"field": "status"}).value
    build(typed_lamps)

    assert warming.code == "TIMELINE_WARMING"
    assert from_index(monkeypatch, typed_lamps, who=GUEST, timeline={"field": "status"})["timeline"]["source"] == \
        "index"


def test_a_guest_is_told_what_still_answers_once_the_collection_holds_its_most_indexes(typed_lamps, monkeypatch):
    """Without a limit any reader could make the store keep an index of every field current on every write."""
    monkeypatch.setattr(timeline_index, "FIELD_LIMIT", 1)
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, timeline={"field": "location"})
    build(typed_lamps)

    refused = pytest.raises(OpError, from_index, monkeypatch, typed_lamps, who=GUEST,
                            timeline={"field": "status"}).value
    build(typed_lamps)

    assert refused.code == "TIMELINE_INDEX_LIMIT"
    assert refused.details["limit"] == 1
    assert "filters" in refused.details["remediation"] and "owner" in refused.details["remediation"]
    assert indexed_fields(typed_lamps) == ["location"]


def test_a_guest_request_that_finds_the_collection_full_when_seeded_starts_nothing(typed_lamps, monkeypatch):
    """Two guests who each found room before either index was seeded would both take the last place."""
    monkeypatch.setattr(timeline_index, "FIELD_LIMIT", 1)
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, who=GUEST, timeline={"field": "status"})
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, who=_external(), timeline={"field": "location"})

    build(typed_lamps)
    retried = pytest.raises(OpError, from_index, monkeypatch, typed_lamps, who=GUEST, timeline={"field": "status"})

    assert indexed_fields(typed_lamps) == ["location"]
    assert retried.value.code == "TIMELINE_INDEX_LIMIT"


def test_the_owner_starts_an_index_past_the_limit(typed_lamps, monkeypatch):
    """The owner reads the whole collection, and the limit exists to bound what other readers make it keep."""
    monkeypatch.setattr(timeline_index, "FIELD_LIMIT", 1)
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, who=GUEST, timeline={"field": "location"})
    build(typed_lamps)

    warming = pytest.raises(OpError, from_index, monkeypatch, typed_lamps, timeline={"field": "status"}).value
    build(typed_lamps)

    assert warming.code == "TIMELINE_WARMING"
    assert indexed_fields(typed_lamps) == ["location", "status"]


def test_a_small_selection_answers_directly_whatever_the_limit(typed_lamps, monkeypatch):
    """A small collection needs no index, so a full one must not refuse a timeline it reads from the versions."""
    monkeypatch.setattr(timeline_index, "FIELD_LIMIT", 0)

    reply = query(typed_lamps, who=GUEST, timeline={"field": "status"})

    assert reply["timeline"]["source"] == "versions" and reply["total_matched"] > 0
    assert indexed_fields(typed_lamps) == []


def test_writes_keep_a_built_index_current(typed_lamps, monkeypatch):
    """Each kind of write changes spans differently; an index that missed one would answer from a stale history."""
    keys = typed_lamps.keys
    pytest.raises(OpError, from_index, monkeypatch, typed_lamps, **QUERIES["every span"])
    build(typed_lamps)

    def agree():
        direct = from_versions(monkeypatch, typed_lamps, **QUERIES["every span"])
        indexed = from_index(monkeypatch, typed_lamps, **QUERIES["every span"])
        assert {**indexed, "timeline": direct["timeline"]} == direct
        return spans(typed_lamps, direct)

    edit(typed_lamps, keys["L-19"], {"location": "Shelf F"}, effective_at="2026-03-12")
    assert ("L-19", "Shelf F", "2026-03-12", None) in agree()
    edit(typed_lamps, keys["L-18"], {"location": "Repair Bench"}, effective_at="2026-02-27")  # a past point
    assert ("L-18", "Repair Bench", "2026-02-27", "2026-03-03") in agree()
    move = edit(typed_lamps, keys["L-17"], {"location": "Shelf G"}, effective_at="2026-03-08")["audit_correlation"]
    edit(typed_lamps, keys["L-17"], {"location": "Shelf H"}, corrects=move, why="it was Shelf H")
    assert ("L-17", "Shelf H", "2026-03-08", None) in agree()
    container = typed_lamps.current_guards(LAMPS, keys["L-19"])[0]
    counted = typed_lamps.bulk_upsert_records(
        LAMPS, rows=[{"item": {"asset_tag": "L-19", "location": "Shelf J"}},
                     {"item": {"asset_tag": "L-21", "location": "Shelf K"}}],
        why="count", expected_container_hash=container, source=SOURCE, effective_at="2026-03-20")
    assert counted["committed"] is True
    assert {("L-19", "Shelf J", "2026-03-20", None), ("L-21", "Shelf K", "2026-03-20", None)} <= set(agree())
    assert [span["sources"] for span in query(typed_lamps, **QUERIES["every span"])["spans"]
            if span["value"] in {"Shelf J", "Shelf K"}] == [[SOURCE], [SOURCE]]
    container, version = typed_lamps.current_guards(LAMPS, keys["L-18"])
    typed_lamps.retract_record(LAMPS, item_key=keys["L-18"], expected_container_hash=container,
                               expected_item_version=version, why="sold")
    assert "L-18" not in {tag for tag, *_ in agree()}
    add(typed_lamps, {"asset_tag": "L-18", "location": "Shelf L"}, "2026-03-21")  # brought back
    assert ("L-18", "Shelf L", "2026-03-21", None) in agree()


def test_an_edit_costs_the_same_however_many_fields_are_indexed(typed_lamps, monkeypatch):
    """Maintenance that rereads a row and rewrites its entries for each indexed field makes every edit cost more
    for each field someone once queried, though the edit changed one field. Inserted entries are left out of the
    count: each edit adds one location span to a row that holds one more each time."""
    key = typed_lamps.keys["L-19"]

    def statements_of(changes, effective_at):
        statements = []
        typed_lamps.handle.connection.set_trace_callback(statements.append)
        try:
            edit(typed_lamps, key, changes, effective_at=effective_at)
        finally:
            typed_lamps.handle.connection.set_trace_callback(None)
        return [statement for statement in statements if not statement.startswith("INSERT INTO field_spans")]

    for field in ("location", "status"):
        pytest.raises(OpError, from_index, monkeypatch, typed_lamps, timeline={"field": field})
        build(typed_lamps)
        if field == "location":
            with_one = statements_of({"location": "Shelf F"}, "2026-03-12")
    with_two = statements_of({"location": "Shelf G"}, "2026-03-14")
    edit(typed_lamps, key, {"status": "lent"}, effective_at="2026-03-13")

    assert len(with_two) == len(with_one)
    for field in ("location", "status"):
        direct = from_versions(monkeypatch, typed_lamps, timeline={"field": field})
        indexed = from_index(monkeypatch, typed_lamps, timeline={"field": field})
        assert {**indexed, "timeline": direct["timeline"]} == direct, field


def test_a_field_removed_or_retyped_loses_its_index(lamps, monkeypatch):
    """An index kept across a type change would compare values under the old type's keys."""
    encoding = "json-v1" if typed_storage.collection_encoding(lamps.connection, LAMPS) == typed_storage.JSON_V1 \
        else "typed"
    declared = manifest(encoding).replace(
        "    status: {type: string}\n", "    status: {type: string}\n    notes: {type: string}\n    bay: {type: string}\n")
    revise(lamps, declared)
    for field in ("notes", "bay"):
        pytest.raises(OpError, from_index, monkeypatch, lamps, timeline={"field": field})
    build(lamps)
    built = lamps.connection.execute("SELECT count(*) FROM field_spans").fetchone()[0]

    revise(lamps, declared.replace("    bay: {type: string}\n", "").replace(
        "    notes: {type: string}\n", "    notes: {type: integer}\n"))

    assert built > 0
    assert lamps.connection.execute("SELECT field_path,ready FROM field_span_state").fetchall() == [("notes", 0)]
    assert lamps.connection.execute("SELECT count(*) FROM field_spans").fetchone() == (0,)
    assert pytest.raises(OpError, from_index, monkeypatch, lamps, timeline={"field": "notes"}).value.code == \
        "TIMELINE_WARMING"


def test_an_index_of_an_earlier_key_format_rebuilds_when_a_query_asks(lamps, monkeypatch):
    """After an upgrade that changes how values compare, an index no write reaches would stay warming for good."""
    pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["every span"])
    build(lamps)
    monkeypatch.setattr(timeline_index, "KEY_FORMAT", timeline_index.KEY_FORMAT + 1)

    stale = pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["every span"]).value
    build(lamps)

    assert stale.code == "TIMELINE_WARMING"
    assert from_index(monkeypatch, lamps, **QUERIES["every span"])["timeline"]["source"] == "index"


def revise(writer, text):
    with request_scope(OWNER), preview_store(writer.root, writer.handle):
        guards = record_memory(writer.root, "inspect", collection=LAMPS)["lifecycle_guards"]
    writer.revise_collection(LAMPS, manifest_text=text, **guards, why="revise")


def test_a_restored_copy_warms_rather_than_read_a_copied_index(lamps, monkeypatch, tmp_path):
    pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["every span"])
    build(lamps)
    stage = tmp_path / "stage"
    stage.mkdir()
    with monkeypatch.context() as staging:
        staging.setattr(connection, "store_path", lambda _root: lamps.handle.path)
        with snapshot.staged_collection_snapshot(lamps.root, directory=stage, deadline=time.monotonic() + 10) as artifact:
            shutil.copy(artifact.path, tmp_path / "restored.sqlite")
    copy = sqlite3.connect(tmp_path / "restored.sqlite")
    try:
        assert copy.execute("SELECT (SELECT count(*) FROM field_spans),(SELECT count(*) FROM field_span_state)"
                            ).fetchone() == (0, 0)
    finally:
        copy.close()

    with connection.open_writer(tmp_path / "restored.sqlite", lease_check=lambda: True) as handle:
        restored = CollectionWriter(lamps.root, handle)
        assert pytest.raises(OpError, from_index, monkeypatch, restored, **QUERIES["every span"]).value.code == \
            "TIMELINE_WARMING"


# --- 5.5 inspect ----------------------------------------------------------------------------------------------


def test_inspect_lists_each_timeline_index_and_its_state(lamps, monkeypatch):
    def listed():
        with request_scope(OWNER), preview_store(lamps.root, lamps.handle):
            return record_memory(lamps.root, "inspect", collection=LAMPS)["timeline_indexes"]

    before = listed()
    pytest.raises(OpError, from_index, monkeypatch, lamps, **QUERIES["every span"])
    lamps.seed_timeline_indexes()
    lamps.backfill_derived(LAMPS, limit=1, projection=False, rollup=False, references=False)
    during = listed()
    build(lamps)

    assert before == []
    assert during == [{"field": "location", "state": "building"}]
    assert listed() == [{"field": "location", "state": "ready"}]


# --- 6.1 describe ---------------------------------------------------------------------------------------------


def test_a_client_that_reads_only_describe_records_corrects_and_reads_a_late_move(tmp_path):
    """Guidance whose example a client could not run as written would teach a call the server refuses."""
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as handle, \
            library_scope(), request_scope(OWNER), preview_store(root, handle):
        def call(arguments):
            return record_memory(root, **arguments)

        writer = CollectionWriter(root, handle)
        writer.create_collection(LAMPS_PATH, manifest("typed"), why="declare", scaffold=False)
        add(writer, {"asset_tag": "L-17", "location": "Shelf A"}, "2026-03-01")
        guide = call({"action": "describe"})["timeline"]
        late_move, correction, during_march, on_shelf_a = (step["call"] for step in guide["example"])

        def filled(step, **extra):
            """The step with the row's key and guards, which a client reads as for any edit."""
            [row] = call({"action": "query", "collection": step["collection"], "filters": [L17],
                          "columns": ["asset_tag"]})["rows"]
            guards = call({"action": "inspect", "collection": step["collection"]})["lifecycle_guards"]
            return {**step, "item_key": row["record_id"], "expected_item_version": row["item_version"],
                    "expected_container_hash": guards["expected_container_hash"], **extra}

        moved = call(filled(late_move))
        corrected = call(filled(correction, corrects=moved["timeline"]["transition_id"]))
        march = call(during_march)
        shelf_a = call(on_shelf_a)

    assert "timeline.transition_id" in correction["corrects"]
    assert moved["timeline"]["effective_at"] == "2026-03-07"
    assert corrected["outcome"] == "committed"
    assert [(span["value"], span["effective_from"], span["effective_to"]) for span in march["spans"]] == [
        ("Shelf A", "2026-03-01", "2026-03-07"), ("Shelf D", "2026-03-07", None)]
    assert [(span["value"], span["effective_from"]) for span in shelf_a["spans"]] == [("Shelf A", "2026-03-01")]


def test_an_agent_corrects_a_late_change_with_the_id_its_public_reply_shows(served):  # noqa: F811
    """Guidance that names an id the public reply leaves out gives an agent no way to correct a change it recorded.

    The real MCP server serves a summary collection; every call is the public tool call an agent sends."""
    lamp = {"column": "title", "op": "eq", "value": "Lamp L-17"}

    async def run():
        async with Client(server_module.build_server(require_auth=False)) as client:
            async def tool(name, arguments):
                return (await client.call_tool(*public_call(name, arguments), raise_on_error=False)).structured_content

            added = await tool("add_record", {"collection": CID, "item": {"title": "Lamp L-17", "count": 1},
                                              "effective_at": "2026-03-01", "why": "stock count"})

            async def row_id():
                [row] = (await tool("query_records", {"collection": CID, "filters": [lamp]}))["rows"]
                return row["id"]

            moved = await tool("edit_record", {"collection": CID, "record": await row_id(), "changes": {"count": 2},
                                               "effective_at": "2026-03-07", "why": "a second lamp came on 7 March"})
            fixed = await tool("edit_record", {"collection": CID, "record": await row_id(), "changes": {"count": 3},
                                               "options": {"corrects": moved["timeline"]["transition_id"]},
                                               "why": "two more came, not one"})
            read = await tool("query_records", {"collection": CID, "filters": [lamp], "timeline": {"field": "count"}})
            return added, fixed, read

    added, fixed, read = asyncio.run(run())

    assert fixed["outcome"] == "committed"
    assert [(span["value"], span["effective_from"], span["effective_to"], span["transition_id"])
            for span in read["spans"]] == [
        (1, "2026-03-01", "2026-03-07", added["timeline"]["transition_id"]),
        (3, "2026-03-07", None, fixed["timeline"]["transition_id"])]
