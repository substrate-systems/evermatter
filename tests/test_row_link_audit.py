"""The public audit reports only confirmed failures and names gaps in its coverage."""

from contextlib import contextmanager
from dataclasses import replace

import pytest
from test_collection_link_values import ALPHA, BETA, page
from test_collection_row_references import (
    DIARY,
    SITE_FIELD,
    SITES,
    create,
    diary_text,
    path,
    sites_text,
)
from test_collection_store_writer import store as store
from test_query_engine_analytics import seed

from evermatter import (
    audit,
    commands,
    memory_refs,
    public_surface,
    record_governance,
    request_budget,
    semantic_contract,
    vault,
)
from evermatter import structured_collections as collections
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import reference_report, runtime
from evermatter.query_engine.errors import QueryError
from evermatter.writer_lease import invoke_command

ROW = "00000000-0000-4000-8000-000000000000"
TARGET_PAGE = "Knowledge Base/Notes/Guide.md"
DEAD_PAGE = memory_refs.memory_ref(BETA)
LIVE_ROW = collections.record_ref(SITES, ROW)
LINK = "    target: {type: link}\n"
OTHER = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"


def report(store):
    command, arguments = public_surface.public_surface().resolve(
        "inspect_memory", {"operation": "maintenance.audit", "arguments": {"categories": ["row_link_reach"]}},
        commands.product_commands_for("mcp"), strict=True, passthrough=frozenset(),
    )
    with preview_store(store.root, store.handle), request_scope(owner_principal(surface="mcp")):
        with request_budget.bound_to(20):
            result = invoke_command(command, store.root, **arguments)
    return result, result["metadata"]["row_link_reach"]


def publish_page_index(store, monkeypatch):
    index = semantic_contract.LinkSnapshot(
        vault.WikilinkResolver.from_entries(store.root, [(TARGET_PAGE, "Field guide")]),
        {ALPHA: (TARGET_PAGE,)},
    )
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot", lambda root, **kwargs: (index, None))


def forbidden(*args, **kwargs):
    pytest.fail("row link audit must not parse the page corpus or build a cold link index")


def test_audit_reports_missing_rows_and_nested_links_but_skips_external_values(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD + LINK + """    links:
      type: array
      items:
        type: object
        properties:
          page: {type: link}
          vendor: {type: link, link_kind: vendor}
    external: {type: link}
    free_text: {type: string}
"""), "Diary")
    seed(store, [{"code": "Dock"}], cid=SITES)
    seed(store, [{"title": "Visit", "site": "Missing site", "target": "Field guide", "free_text": "unlinked",
                  "links": [{"page": DEAD_PAGE}, {"page": LIVE_ROW}, {"vendor": "catalogue code"}],
                  "external": "https://example.org/guide"}], cid=DIARY)
    page(store.root, "Notes/Guide.md", "Field guide", ALPHA)
    publish_page_index(store, monkeypatch)
    monkeypatch.setattr(audit, "_parse_all", forbidden)
    monkeypatch.setattr(record_governance._LinkProjector, "_walk_candidate_index", forbidden)

    answer, coverage = report(store)

    assert answer["user_summary"].startswith("1 row in 2 fields leads nowhere. 2 fields checked, 2 not checked.")
    findings = {entry["meta"]["field"]: entry["meta"] for entry in answer["findings"]}
    assert set(findings) == {"site", "links"}
    for field, value in (("site", "Missing site"), ("links", DEAD_PAGE)):
        assert findings[field] == {
            "collection": "Diary", "field": field, "rows_filled": 1, "rows_not_reaching": 1, "total": 1,
            "rows": [{"row": collections.record_ref(DIARY, ROW), "values": [value]}],
        }
    assert coverage["unchecked"] == [
        {"collection": "Diary", "path": path("Diary"), "field": field, "reason": "external, not checked"}
        for field in ("links", "external")
    ]


def test_cold_index_and_withheld_target_key_do_not_become_broken_links(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD + LINK), "Diary")
    seed(store, [{"code": "Dock"}], cid=SITES)
    seed(store, [{"title": "Visit", "site": "Dock", "target": "Field guide"}], cid=DIARY)
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot", lambda root, **kwargs: (None, "warming"))
    admit = runtime.ReadSession.admit_lookup

    def withheld(session, collection_id, **kwargs):
        lookup = admit(session, collection_id, **kwargs)
        if collection_id == SITES:
            return replace(lookup, plan=replace(lookup.plan, natural_key_withheld=True))
        return lookup

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", withheld)
    answer, coverage = report(store)

    assert answer["findings"] == []
    assert "fields_checked" not in coverage and "rows_not_reaching" not in coverage
    assert {entry["field"]: entry["reason"] for entry in coverage["unchecked"]} == {
        "site": "target unavailable", "target": "page index not ready",
    }


@pytest.mark.parametrize("keeps_busy", [False, True])
def test_busy_collection_retries_once_at_the_end(store, monkeypatch, keeps_busy):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD), "Diary")
    create(store, OTHER, diary_text(SITE_FIELD, cid=OTHER).replace("title: Diary", "title: Other"), "Other")
    seed(store, [{"title": "Visit", "site": "Missing site"}], cid=DIARY)
    seed(store, [{"title": f"Later visit {index}", "site": "Another missing site"} for index in range(25)], cid=OTHER)
    session = reference_report._session
    attempts = []

    def read(root, store_path, handle, cid, **kwargs):
        attempts.append(cid)
        if cid == DIARY and (attempts.count(DIARY) == 1 or keeps_busy):
            raise QueryError("QUERY_BUSY")
        return session(root, store_path, handle, cid, **kwargs)

    monkeypatch.setattr(reference_report, "_session", read)
    answer, coverage = report(store)

    assert attempts == [DIARY, OTHER, DIARY]
    assert [entry["meta"]["collection"] for entry in answer["findings"]] == (
        ["Other"] if keeps_busy else ["Diary", "Other"])
    assert [entry["reason"] for entry in coverage["unchecked"]] == (["busy"] if keeps_busy else [])
    other = answer["findings"][-1]["meta"]
    assert other["total"] == 25 and len(other["rows"]) == 20


@pytest.mark.parametrize("whole_request", [False, True])
def test_deadline_keeps_finished_fields_and_names_what_was_left(store, monkeypatch, whole_request):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD + LINK), "Diary")
    create(store, OTHER, diary_text(SITE_FIELD, cid=OTHER).replace("title: Diary", "title: Other"), "Other")
    seed(store, [{"title": "Visit", "site": "Missing site", "target": "Field guide"}], cid=DIARY)
    scan = reference_report._field_rows

    def expire(session, collection_id, fields, extract, **kwargs):
        if collection_id == DIARY and fields == ("target",):
            session._deadline.wall_ms = 0
            if whole_request:
                # The category's working deadline excludes the time reserved to serve its result.
                request_budget.current().deadline = 0
        return scan(session, collection_id, fields, extract, **kwargs)

    monkeypatch.setattr(reference_report, "_field_rows", expire)
    answer, coverage = report(store)

    assert [entry["meta"]["field"] for entry in answer["findings"]] == ["site"]
    assert coverage["rows_not_reaching"] == 1
    assert coverage["fields_checked"] == (1 if whole_request else 2)
    skipped = [("Diary", "target"), ("Other", "site")] if whole_request else [("Diary", "target")]
    assert [(entry["collection"], entry["field"]) for entry in coverage["unchecked"]] == skipped
    assert {entry["reason"] for entry in coverage["unchecked"]} == {"timed out"}
    assert all(set(entry) == {"collection", "path", "field", "reason"} for entry in coverage["unchecked"])


def test_audit_counts_a_true_zero_and_batches_distinct_row_refs(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(LINK), "Diary")
    create(store, OTHER, diary_text(LINK, cid=OTHER).replace("title: Diary", "title: Other"), "Other")
    seed(store, [{"code": f"Place {i}"} for i in range(1000)], cid=SITES)
    refs = [{"title": f"Visit {i}", "target": collections.record_ref(
        SITES, f"00000000-0000-4000-8000-{i:012x}")}
            for i in range(1000)]
    seed(store, refs[:100], cid=DIARY)
    seed(store, refs, cid=OTHER)
    traces = []
    open_snapshot = runtime.query_snapshot

    @contextmanager
    def traced(*args, **kwargs):
        with open_snapshot(*args, **kwargs) as snapshot:
            trace = []
            traces.append(trace)
            snapshot.connection.set_trace_callback(trace.append)
            yield snapshot

    monkeypatch.setattr(runtime, "query_snapshot", traced)
    answer, coverage = report(store)

    assert answer["findings"] == []
    assert coverage == {
        "status": "complete", "unchecked": [], "fields_checked": 2, "rows_not_reaching": 0, "fields_with_failures": 0,
    }
    assert answer["user_summary"].startswith("All checked links reach their targets.")
    small, large = traces
    assert len(small) == len(large) > 0
    assert sum("SELECT item_key,row_id FROM main.items" in sql for sql in large) == 1
