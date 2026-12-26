"""A flat `query_records` reply over MCP stays inside one byte budget, whatever a row or a query holds.

Each test drives the tool the way a host does and measures the complete MCP result that the host receives.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import contextmanager
from pathlib import Path

import pytest
import record_fixtures
from test_agent_tool_surface import _call, _session
from test_agent_tool_surface import build as build
from test_collection_store_writer import store as store

from evermatter import command_surface
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope

BUDGET = 32 * 1024
COLLECTION = "Publications ledger"
#: The ledger collection with its long-text column declared, as a collection that shows summaries would.
MANIFEST = record_fixtures.LEDGER_MANIFEST_TEXT.replace(
    "---\n\nOne ordinary", "item_presentation:\n  version: 1\n  title: slug\n  long_text: [exact_text]\n---\n\nOne ordinary")
#: Escapes, quotes, line breaks and characters outside the basic plane: what JSON escaping grows.
AWKWARD = 'He said "stop" \\ and left.\nTab\u00e9 \u4e2d\u6587 \U0001f600 end. ' * 400


PROSE = "Paragraph of prose. " * 1500
CATALOGUE_ID = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghijklmnopqrstuvwxyz"
STORED_ROUTE = {"tool": "record_memory", "args": {"action": "query", "collection": "Archive"}}


def _entry(slug: str, text: str, **extra: object) -> dict[str, object]:
    return record_fixtures.ledger_item(slug=slug, exact_text=text, **extra)


def _wire_bytes(reply) -> int:
    """The bytes of the MCP result that FastMCP builds from a leaf's `reply`, before the SDK stamps it."""
    from fastmcp.tools.base import ToolResult
    from mcp.types import CallToolResult

    content, structured = ToolResult(structured_content=dict(reply)).to_mcp_result()
    return len(CallToolResult(content=content, structuredContent=structured).model_dump_json(
        by_alias=True, exclude_none=True).encode("utf-8"))


async def _setup(client, entries):
    created = await _call(client, "manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "manifest_text": MANIFEST,
        "why": "Track published entries", "scaffold": True}})
    assert "error" not in created, created
    for entry in entries:
        added = await _call(client, "add_record", {"collection": COLLECTION, "item": entry, "why": "Log an entry"})
        assert "error" not in added, added


async def _query(client, arguments):
    """One call, with the size of the complete MCP result the host receives."""
    result = await client.call_tool_mcp("query_records", {"collection": COLLECTION, **arguments})
    wire = result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")
    return result.structured_content, len(wire)


async def _read_all(client, arguments):
    """Follow `more` to the end: the replies, each within budget, and the rows and fragments they carried."""
    replies, more = [], None
    while True:
        reply, size = await _query(client, {**arguments, **({"more": more} if more else {})})
        assert size <= BUDGET, (size, {key: reply.get(key) for key in ("returned", "total_matched", "error")})
        assert "error" not in reply, reply
        replies.append(reply)
        more = reply.get("continuation")
        if not more:
            return replies


def _joined(replies):
    """The rows of a read in order, with each fragmented row rebuilt from its fragments."""
    rows, pending = [], []
    for reply in replies:
        rows += reply["rows"]
        if fragment := reply.get("fragment"):
            assert fragment["start"] == sum(len(piece) for piece in pending)
            pending.append(fragment["text"])
            assert fragment["end"] == sum(len(piece) for piece in pending)
            if fragment["end"] == fragment["total"]:
                text = "".join(pending)
                # The dispatcher must preserve the slices that the released-row digest describes.
                assert hashlib.sha256(text.encode()).hexdigest() == fragment["sha256"]
                rows.append(json.loads(text)["row"])
                pending = []
    assert not pending
    return rows


def _entries() -> list[dict[str, object]]:
    return [
        _entry("small", "Short.", details={"example": STORED_ROUTE}),
        _entry("awkward", AWKWARD, details={"nested": {"deep": ["a", {"b": "ü\"\\"}]}, "revision": 3}),
        # One stored value holds at most 32 KiB, so a row past the old 64 KiB cap spreads over several values.
        # A catalogue identifier is safe in its field. Scanning serialized fragments as prose can redact it.
        _entry("huge", PROSE, channels=[f"{n} {PROSE}" for n in range(3)],
               details={"catalogue_id": CATALOGUE_ID, "example": STORED_ROUTE}),
        _entry("tail", "Last.", channels=["digest"]),
    ]


def test_a_full_read_follows_more_within_the_budget_and_returns_every_row_exactly(build) -> None:
    entries = _entries()

    async def scenario(client):
        await _call(client, "memory_settings", {"change": {"reporting_detail": "technical"}})
        await _setup(client, entries)
        predicate = [{"column": "slug", "op": "in", "value": [f"no-such-slug-{n:04d}" for n in range(300)] + [e["slug"] for e in entries]}]
        return await _read_all(client, {"filters": predicate, "options": {"detail": "full"}, "limit": 100})

    replies = _session(build(), scenario)

    rows = {row["slug"]: row for row in _joined(replies)}
    assert set(rows) == {entry["slug"] for entry in entries}
    for entry in entries:
        for name in ("exact_text", "details", "metrics", "channels", "word_count"):
            assert rows[entry["slug"]][name] == entry[name], (entry["slug"], name)
    assert any(reply.get("fragment") for reply in replies), "the oversized row must arrive as fragments"
    assert all("technical details" in reply["reporting_detail"] for reply in replies)


def test_a_plain_browse_omits_declared_long_text_and_every_other_selection_keeps_it(build) -> None:
    entries = [_entry("small", "Short."), _entry("medium", "Some prose. " * 200), _entry("tail", "Last.")]

    async def scenario(client):
        await _setup(client, entries)
        browse, _ = await _query(client, {})
        full, _ = await _query(client, {"options": {"detail": "full"}})
        named, _ = await _query(client, {"columns": ["slug", "exact_text"]})
        filtered, _ = await _query(client, {"filters": [{"column": "slug", "op": "eq", "value": "tail"}]})
        sorted_, _ = await _query(client, {"sort_by": "slug", "limit": 1})
        return browse, full, named, filtered, sorted_

    browse, full, named, filtered, sorted_ = _session(build(), scenario)

    assert {row["slug"] for row in browse["rows"]} == {"small", "medium", "tail"}
    assert all("exact_text" not in row for row in browse["rows"]) and "word_count" in browse["rows"][0]
    assert browse["projection"]["omitted_columns"] == 1
    assert {row["slug"]: row["exact_text"] for row in full["rows"]}["small"] == "Short."
    assert {row["slug"]: row["exact_text"] for row in named["rows"]}["tail"] == "Last."
    assert filtered["rows"][0]["exact_text"] == "Last." and filtered["projection"]["omitted_columns"] == 0
    assert "exact_text" in sorted_["rows"][0]


# Each case fits the page whole only when no cursor is reserved, so it must sit in that narrow window.
# Every result carries the serverInfo stamp with the packaged icon, and the page reserves the `store` block's
# bound, so a change to icon.svg or to `serving_vault.BLOCK_MAX_BYTES` moves the window. So does a field that every
# row or every reply carries; recalibrate to the largest count that still fits whole.
@pytest.mark.parametrize("repetitions", [(6788,), (3220, 3220)])
def test_rows_that_fit_share_a_whole_page_even_if_the_estimate_reserves_a_cursor(build, repetitions) -> None:
    entries = [_entry(f"entry-{index}", "a " * count) for index, count in enumerate(repetitions)]

    async def scenario(client):
        await _setup(client, entries)
        filters = [{"column": "slug", "op": "startswith", "value": "entry-"}]
        return await _query(client, {"filters": filters})

    reply, size = _session(build(), scenario)

    assert size <= BUDGET
    assert "plain language" in reply["reporting_detail"]
    assert {row["slug"]: row["exact_text"] for row in reply["rows"]} == {
        entry["slug"]: entry["exact_text"] for entry in entries}
    assert reply["continuation"] is None and "fragment" not in reply


def test_full_and_browse_reads_handle_declared_fields_beyond_the_inference_window(build, vault) -> None:
    from evermatter import query_data, record_formats, structured_collections

    path = record_fixtures.setup_ledger_collection(vault)
    path.write_text(MANIFEST.replace("    details:\n", "    memo: {type: string}\n    details:\n")
                    .replace("long_text: [exact_text]", "long_text: [exact_text, memo]"), encoding="utf-8")
    manifest = structured_collections.load_manifest(vault, path)
    entries = [_entry(f"filler-{index}", "Short.") for index in range(query_data.INFERENCE_ROWS - 1)]
    entries.extend([_entry("match-a", "Ordinary prose. " * 600),
                    _entry("match-b", "Ordinary prose. " * 600, memo="An optional field.")])
    for index, entry in enumerate(entries, start=1):
        key = f"00000000-0000-4000-8000-{index:012x}"
        item = path.parent / "Entries" / f"{index:04d}.md"
        item.write_text(record_formats.render_markdown_item(manifest, entry, key), encoding="utf-8")

    async def scenario(client):
        filters = [{"column": "slug", "op": "startswith", "value": "match-"}]
        full = await _read_all(client, {"filters": filters, "options": {"detail": "full"}, "limit": 2})
        browse = await _read_all(client, {"limit": 100})
        return full, browse

    full, browse = _session(build(), scenario)

    assert {row["slug"]: row.get("memo") for row in _joined(full)} == {
        "match-a": None, "match-b": "An optional field."}
    for page in browse:
        if any(row["slug"] == "match-b" for row in page["rows"]):
            assert page["projection"]["omitted_columns"] == 2
            assert all("memo" not in row for row in page["rows"])
            break
    else:
        pytest.fail("the browse missed the last record")


def test_a_continuation_is_refused_for_a_different_query_or_a_changed_source(build) -> None:
    entries = [_entry(f"row-{n}", f"Text {n}.") for n in range(4)]

    async def scenario(client):
        await _setup(client, entries)
        first, _ = await _query(client, {"limit": 2})
        token = first["continuation"]
        other_filter, _ = await _query(client, {"limit": 2, "more": token, "filters": [{"column": "slug", "op": "neq", "value": "x"}]})
        other_projection, _ = await _query(client, {"limit": 2, "more": token, "options": {"detail": "full"}})
        edited = await _call(client, "edit_record", {
            "collection": COLLECTION, "record": first["rows"][0]["id"], "changes": {"word_count": 7}, "why": "Correct"})
        assert "error" not in edited, edited
        stale, _ = await _query(client, {"limit": 2, "more": token})
        return first, other_filter, other_projection, stale

    first, other_filter, other_projection, stale = _session(build(), scenario)

    assert first["returned"] == 2 and first["continuation"]
    for refused in (other_filter, other_projection):
        assert refused["error"]["code"] == "INVALID_RECORD_CONTINUATION" and not refused.get("rows")
    assert stale["error"]["code"] == "STALE_RECORD_SNAPSHOT" and not stale.get("rows")


def test_a_file_dataset_keeps_its_query_descriptor(build, vault) -> None:
    directory = vault / "Knowledge Base/Records/Readings"
    directory.mkdir(parents=True)
    (directory / "readings.json").write_text('[{"reading_id":"a-1","value":12}]', encoding="utf-8")
    (directory / "_collection.md").write_text("""---
type: collection
exomem_id: 4b90b34f-319f-4d8d-8c92-e45124501870
title: Readings
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: dataset
  source: readings.json
  format_version: 1
item_schema:
  natural_key: [reading_id]
  fields:
    reading_id: {type: string, required: true}
    value: {type: number, required: true}
---
""", encoding="utf-8")
    filters = [{"column": "reading_id", "op": "eq", "value": "a-1"}]

    async def scenario(client):
        return await _call(client, "query_records", {"collection": "Readings", "filters": filters})

    reply = _session(build(), scenario)

    assert reply["query"]["filters"] == filters
    assert [row["value"] for row in reply["rows"]] == [12]
    assert "projection" not in reply and "rendered" not in reply


STORE_ID = "7c1d2a90-3b8e-4f55-9a4c-0d6e1f2b3a44"
STORE_MANIFEST = f"""---
type: collection
exomem_id: {STORE_ID}
title: Archive
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [edition]
  fields:
    edition: {{type: string, required: true}}
    notes: {{type: string}}
    tags: {{type: array, items: {{type: string}}}}
    catalogue_id: {{type: string}}
---
"""


def test_a_page_fits_with_the_short_ids_next_to_stored_ids(build, vault) -> None:
    from evermatter import record_formats, structured_collections

    directory = vault / "Knowledge Base/Records/Archive"
    (directory / "Items").mkdir(parents=True)
    path = directory / "_collection.md"
    path.write_text("""---
type: collection
exomem_id: 4b90b34f-319f-4d8d-8c92-e45124501870
title: Archive
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Items
  format_version: 1
item_schema:
  natural_key: [edition]
  fields:
    edition: {type: string, required: true}
    id: {type: string}
    notes: {type: string}
---
""", encoding="utf-8")
    manifest = structured_collections.load_manifest(vault, path)
    entries = [{"edition": f"a{index}", "id": "publisher-id", "notes": "ordinary paragraph " * 90}
               for index in range(8)]
    for index, entry in enumerate(entries):
        key = f"00000000-0000-4000-8000-{index:012d}"
        (directory / "Items" / f"{index}.md").write_text(
            record_formats.render_markdown_item(manifest, entry, key), encoding="utf-8")

    async def scenario(client):
        return await _read_all(client, {"collection": "Archive", "options": {"detail": "full"}})

    rows = _joined(_session(build(), scenario))

    expected = {entry["edition"]: (entry["id"], entry["notes"]) for entry in entries}
    assert {row["edition"]: (row["id"], row["notes"]) for row in rows} == expected
    assert len({row["row_id"] for row in rows}) == len(entries)


def _serve_store(tmp_path, monkeypatch, scenario):
    """Run `scenario` on an MCP client of a vault that serves one store-backed collection."""
    from test_collection_store_service import _served_vault, coordinator, offline_create

    from evermatter import server, writer_lease

    root = _served_vault(tmp_path, monkeypatch, STORE_MANIFEST)
    scaffold = Path(server.__file__).with_name("_scaffold") / "_Schema"
    shutil.copytree(scaffold, root / "Knowledge Base" / "_Schema", dirs_exist_ok=True)
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, tmp_path / "c.md", "Knowledge Base/Records/Archive/_collection.md",
                              why="Start the archive") == 0
        try:
            return _session(server.build_server(require_auth=False), scenario)
        finally:
            writer_lease.reset_managers_for_tests()


async def _add_store_rows(client, rows):
    for row in rows:
        added = await _call(client, "add_record", {"collection": "Archive", "item": row, "why": "Archive an item"})
        assert "error" not in added, added


def test_a_keyed_store_read_keeps_the_row_and_its_body_together(tmp_path, monkeypatch) -> None:
    key = "57119bcf-1213-463d-9f8c-f2a374fbbe91"
    body = "The original Markdown body.\n\n" * 800

    async def scenario(client):
        added = await _call(client, "add_record", {
            "collection": "Archive", "item": {"edition": "A", "notes": PROSE},
            "body": body, "options": {"item_key": key}, "why": "Archive the item",
        })
        assert "error" not in added, added
        return await _call(client, "query_records", {"collection": "Archive", "options": {"item_key": key}})

    reply = _serve_store(tmp_path, monkeypatch, scenario)

    assert not reply.get("is_error"), reply.get("text")
    assert "error" not in reply, reply.get("error")
    assert reply["body"] == body
    assert reply["rows"][0]["notes"] == PROSE
    assert reply["continuation"] is None and "fragment" not in reply


def test_a_read_right_after_a_save_waits_out_a_brief_store_lock(tmp_path, monkeypatch) -> None:
    import sqlite3

    from evermatter.collection_store import connection

    key = "57119bcf-1213-463d-9f8c-f2a374fbbe91"
    locked = {"armed": False, "opens": 0}
    real_open = connection._open_read_only

    def open_store(path, busy_timeout_ms, *args, **kwargs):
        # SQLite fails at once on a locked store when the opener does not wait; with a wait it succeeds.
        if locked["armed"]:
            locked["opens"] += 1
        if locked["armed"] and busy_timeout_ms == 0:
            raise sqlite3.OperationalError("database is locked")
        return real_open(path, busy_timeout_ms, *args, **kwargs)

    monkeypatch.setattr(connection, "_open_read_only", open_store)

    async def scenario(client):
        added = await _call(client, "add_record", {
            "collection": "Archive", "item": {"edition": "A", "notes": PROSE},
            "options": {"item_key": key}, "why": "Archive the item",
        })
        assert "error" not in added, added
        locked["armed"] = True
        return await _call(client, "query_records", {"collection": "Archive", "options": {"item_key": key}})

    reply = _serve_store(tmp_path, monkeypatch, scenario)

    assert not reply.get("is_error"), reply.get("text")
    assert reply["rows"][0]["notes"] == PROSE
    assert locked["opens"] > 0, "the read opened the store while the fault was armed"


def test_a_store_collection_page_stops_at_the_last_row_that_fits_and_reads_no_further(tmp_path, monkeypatch) -> None:
    from evermatter.collection_store import reader

    rows = [{"edition": f"e{n:02d}", "notes": f"{n} " + "Archive prose with \"quotes\" and é. " * 300} for n in range(12)]
    rows.append({"edition": "huge", "notes": PROSE, "tags": [f"{n} {PROSE}" for n in range(3)],
                 "catalogue_id": CATALOGUE_ID})
    hydrated: list[int] = []
    statements: list[str] = []
    original_init = reader._Selecting.__init__
    original_span = reader.call_spans.span

    def trace(self, adapter, manifest, snapshot, admitted):
        original_init(self, adapter, manifest, snapshot, admitted)
        admitted.session.connection.set_trace_callback(statements.append)

    @contextmanager
    def count_rows(name, fields=None, **options):
        with original_span(name, fields, **options) as measured:
            yield measured
        if name == "store.materialize":
            hydrated.append(measured["items"])

    async def scenario(client):
        await _add_store_rows(client, rows)
        monkeypatch.setattr(reader._Selecting, "__init__", trace)
        monkeypatch.setattr(reader.call_spans, "span", count_rows)
        compact = {"collection": "Archive", "columns": ["edition"]}
        lookup_counts = []
        for limit in (1, len(rows)):
            statements.clear()
            reply, size = await _query(client, {**compact, "limit": limit})
            assert reply["returned"] == limit and size <= BUDGET
            # SQL statement verbs are fixed. Count reads at the connection, including typed lookups.
            lookup_counts.append(sum(sql.lstrip().upper().startswith(("SELECT", "WITH")) for sql in statements))
        assert 0 < lookup_counts[1] <= lookup_counts[0] + 2, lookup_counts
        hydrated.clear()
        # Naming the columns skips the default-column inference, which reads its own leading rows.
        return await _read_all(client, {"collection": "Archive", "columns": ["edition", "notes", "tags", "catalogue_id"],
                                        "limit": 100})

    replies = _serve_store(tmp_path, monkeypatch, scenario)

    got = {row["edition"]: row for row in _joined(replies)}
    assert set(got) == {row["edition"] for row in rows}
    assert all(got[row["edition"]]["notes"] == row["notes"] for row in rows)
    assert got["huge"]["tags"] == rows[-1]["tags"]
    assert got["huge"]["catalogue_id"] == CATALOGUE_ID
    assert len(replies) > 3 and replies[0]["returned"] < len(rows)
    # Each page reads the rows it returns and one more to see that the next does not fit.
    delivered = sum(len(reply["rows"]) for reply in replies) + sum(1 for reply in replies if reply.get("fragment"))
    assert len(rows) <= sum(hydrated) <= delivered + len(replies), (hydrated, delivered)


@pytest.mark.parametrize("encoding", ["json", "typed", "typed-residual"])
def test_linked_store_rows_release_their_distinct_targets_in_one_batch(store, monkeypatch, encoding) -> None:
    import sqlite3

    from test_collection_link_values import LOG, log_text
    from test_collection_row_references import path
    from test_collection_store_summary import summary_text
    from test_collection_store_writer import CID, manifest_path, manifest_text
    from test_governance_egress import _through_dispatcher

    from evermatter import context_refs, structured_collections as collections
    from evermatter.collection_store import reader, tokens
    from evermatter.collection_store.row_labels import RowLabels

    original = manifest_text() if encoding == "json" else summary_text()
    source = original.replace("    count: {type: integer}",
                              "    count: {type: integer}\n    links: {type: array, items: {type: link}}\n"
                              "    detail: {type: string}")
    if encoding == "typed-residual":
        created = store.create_collection(manifest_path(), original, why="Track items")
        store.revise_collection(CID, manifest_text=source, expected_manifest_hash=tokens.manifest_hash(original),
                                expected_container_hash=created["after_container_hash"], why="Track links")
    else:
        store.create_collection(manifest_path(), source, why="Track linked items")
    store.create_collection(path("Log"), log_text(), why="Track targets")
    expected = {}
    for number in range(12):
        key = f"00000000-0000-4000-8000-{number:012x}"
        store.append_record(LOG, item={"label": f"Target {number}"}, item_key=key, why="Record target")
        ref = context_refs.spellings(collections.record_ref(LOG, key))[number % 2]
        links = [ref, "Notes/Unwritten"]
        title = f"Source {number}"
        # A packed read of the unselected details can exceed SQLite's result cap and split to single rows.
        store.append_record(CID, item={"title": title, "links": links, "detail": "Details " * 3_000}, why="Record links")
        expected[title] = [context_refs.emitted(ref), "Notes/Unwritten"]  # a read emits either spelling in the current scheme

    release = RowLabels._release
    batches = []

    def observe(self, target, refs):
        batches.append((target, len(refs)))
        return release(self, target, refs)

    original_init = reader._Selecting.__init__
    statements = []

    def trace(self, adapter, manifest, snapshot, admitted):
        original_init(self, adapter, manifest, snapshot, admitted)
        admitted.session.connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 40_000)
        admitted.session.connection.set_trace_callback(statements.append)

    monkeypatch.setattr(RowLabels, "_release", observe)
    monkeypatch.setattr(reader._Selecting, "__init__", trace)

    counts = []
    for limit in (1, len(expected)):
        statements.clear()
        batches.clear()
        with preview_store(store.root, store.handle), request_scope(owner_principal(surface="mcp")), \
                command_surface.rendering_scope("query_records"):
            reply = _through_dispatcher(store.root, "record_memory", action="query", collection=CID,
                                        columns=["title", "links"], limit=limit)
        assert batches == [(LOG, limit)]
        counts.append(sum(sql.lstrip().upper().startswith(("SELECT", "WITH")) for sql in statements))

    assert {row["title"]: row["links"] for row in reply["rows"]} == expected
    assert 0 < counts[1] <= counts[0] + 2, counts


# What a caller may not read, and a credential block that a fragment boundary could cut in half.
HIDDEN = 7777777
KEY_BLOCK = ("-----BEGIN RSA PRIVATE KEY-----\n"
             + "\n".join(f"SECRETBODY{n:03d}" + "A" * 60 for n in range(25))
             + "\n-----END RSA PRIVATE KEY-----")
# One stored value holds at most 32 KiB, so the row spreads over several values.
BIG_NOTES = [("Prose that fills the row. " * 300 + KEY_BLOCK) * 3 for _ in range(5)]


@contextmanager
def _row_over_the_budget(store):
    """A store collection whose one row passes the budget, with a field only its owner may read."""
    from test_collection_store_writer import CID, KEY, manifest_path, manifest_text

    text = manifest_text().replace(
        "    count: {type: integer}", "    count: {type: integer, classification: location}\n    notes: {type: array, items: {type: string}}")
    store.create_collection(manifest_path(), text, why="create")
    receipt = store.append_record(
        CID, item={"title": "Big", "count": HIDDEN, "notes": BIG_NOTES}, item_key=KEY, why="capture")
    with preview_store(store.root, store.handle):
        yield CID, KEY, receipt


def _fragments(store, who, cid, token=None):
    """One flat full-detail query as `who`; the reply, which carries one fragment of the oversized row."""
    from test_governance_egress import _through_dispatcher

    with request_scope(who), command_surface.rendering_scope("query_records"):
        return _through_dispatcher(store.root, "record_memory", action="query", collection=cid,
                                   detail="full", continuation=token)


def test_a_fragment_never_carries_a_field_or_credential_the_caller_may_not_see(store) -> None:
    from test_governance_egress import _external

    with _row_over_the_budget(store) as (cid, _key, _receipt):
        pieces, token = [], None
        while True:
            reply = _fragments(store, _external(), cid, token)
            assert reply["fragment"]["start"] == sum(len(piece) for piece in pieces)
            pieces.append(reply["fragment"]["text"])
            assert _wire_bytes(reply) <= BUDGET
            token = reply.get("continuation")
            if not token:
                break

    assert len(pieces) > 1
    text = "".join(pieces)
    assert json.loads(text)["row"]["title"] == "Big" and "count" not in json.loads(text)["row"]
    assert str(HIDDEN) not in text
    # A key block that a boundary splits must not leak as two halves that each look harmless.
    assert not any("SECRETBODY" in piece for piece in pieces)


def _link_world(store):
    """A collection whose one row links to a page and passes the budget."""
    from test_collection_link_values import ALPHA, K1, LINKS, LOG, log_text, page

    page(store.root, "Notes/Alpha.md", "Alpha", ALPHA)
    store.create_collection("Knowledge Base/Records/Log/_collection.md", log_text(
        LINKS + "    notes: {type: array, items: {type: string}}\n"), why="declare", scaffold=False)
    store.append_record(LOG, item={"label": "big", "page": "Alpha", "notes": BIG_NOTES}, item_key=K1, why="record")
    return LOG, store.root / "Knowledge Base/Notes/Alpha.md"


def test_a_continuation_is_refused_when_a_link_in_the_row_shows_something_else(store) -> None:
    """The row's stored values and snapshot stay the same, but the page it links to is gone, so its link reads differently."""
    with preview_store(store.root, store.handle):
        cid, linked = _link_world(store)
        first = _fragments(store, owner_principal(), cid)
        assert first["continuation"] and first["fragment"]["start"] == 0
        linked.unlink()
        with pytest.raises(Exception, match="INVALID_RECORD_CONTINUATION") as refused:
            _fragments(store, owner_principal(), cid, first["continuation"])

    assert "SECRETBODY" not in str(refused.value) and "Prose that fills" not in str(refused.value)


def test_a_continuation_is_refused_when_the_source_changed_between_fragments(store) -> None:
    with _row_over_the_budget(store) as (cid, key, receipt):
        first = _fragments(store, owner_principal(), cid)
        assert first["continuation"] and first["fragment"]["start"] == 0
        store.update_record(cid, item_key=key, changes={"title": "Edited"}, why="correct",
                            expected_container_hash=receipt["after_container_hash"],
                            expected_item_version=receipt["after_item_hash"])
        with pytest.raises(Exception, match="STALE_RECORD_SNAPSHOT") as refused:
            _fragments(store, owner_principal(), cid, first["continuation"])

    assert "SECRETBODY" not in str(refused.value) and "Prose that fills" not in str(refused.value)


def test_a_fragment_cannot_resume_after_its_field_release_is_revoked(store) -> None:
    import yaml
    from conftest import initialize_vault_state_offline
    from test_collection_field_admission import GRANT, GUEST, govern, release_document, tool

    from evermatter.governance.policy import governance_root
    from evermatter.init import _SCAFFOLD

    initialize_vault_state_offline(store.root, source="field release fixture")
    policy_root = governance_root(store.root)
    policy_root.mkdir(parents=True, exist_ok=True)
    (policy_root / "README.md").write_bytes((_SCAFFOLD / "_Governance/README.md").read_bytes())
    with _row_over_the_budget(store) as (cid, _key, _receipt):
        basis = tool(store, "record_memory", action="inspect", collection=cid)["field_release_basis"]
        document = yaml.safe_load(release_document(basis))
        document["field_release"]["paths"] = [{"path": "count", "subtree": False}]
        proposal = govern(store, operation="propose", intent="Release a reviewed count",
                          documents={"grants/collection-location.yaml": yaml.safe_dump(document)},
                          selector_paths=[basis["path"]], target_ceiling=6, duration="standing")
        govern(store, operation="commit", proposal_id=proposal["proposal_id"])
        first = _fragments(store, GUEST, cid)
        assert first["continuation"] and str(HIDDEN) in first["fragment"]["text"]

        govern(store, operation="revoke", scope="standing", grant_id=GRANT)
        fresh = _fragments(store, GUEST, cid)
        assert str(HIDDEN) not in fresh["fragment"]["text"]
        with pytest.raises(Exception, match="(INVALID_RECORD_CONTINUATION|STALE_RECORD_SNAPSHOT)") as refused:
            _fragments(store, GUEST, cid, first["continuation"])

    assert str(HIDDEN) not in str(refused.value)
