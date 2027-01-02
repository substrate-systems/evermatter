"""The public audit reports only confirmed failures and names gaps in its coverage."""

import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_collection_link_values import ALPHA, BETA, page
from test_collection_row_references import (
    DIARY,
    SITE_FIELD,
    SITES,
    SITES_SEEN_FIELD,
    create,
    diary_text,
    path,
    sites_text,
)
from test_collection_store_conversion import env, served  # noqa: F401
from test_collection_store_writer import store as store
from test_query_engine_analytics import seed

from evermatter import (
    access,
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


def report(store, *, who=None):
    root = store if isinstance(store, Path) else store.root
    bind = nullcontext() if isinstance(store, Path) else preview_store(root, store.handle)
    command, arguments = public_surface.public_surface().resolve(
        "inspect_memory", {"operation": "maintenance.audit", "arguments": {"categories": ["row_link_reach"]}},
        commands.product_commands_for("mcp"), strict=True, passthrough=frozenset(),
    )
    with bind, request_scope(who or owner_principal(surface="mcp")):
        with request_budget.bound_to(20):
            result = invoke_command(command, root, **arguments)
    return result, result.get("metadata", {}).get("row_link_reach")


def publish_page_index(store, monkeypatch, title="Field guide"):
    index = semantic_contract.LinkSnapshot(
        vault.WikilinkResolver.from_entries(store.root, [(TARGET_PAGE, title)]),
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

    assert answer["user_summary"].startswith("1 row in 2 fields leads nowhere. 4 fields checked, 0 not checked.")
    findings = {entry["meta"]["field"]: entry["meta"] for entry in answer["findings"]}
    assert set(findings) == {"site", "links"}
    for field, value in (("site", "Missing site"), ("links", DEAD_PAGE)):
        assert findings[field] == {
            "collection": "Diary", "field": field, "rows_filled": 1, "rows_not_reaching": 1, "total": 1,
            "rows": [{"row": collections.record_ref(DIARY, ROW), "values": [value]}],
        }
    assert coverage["status"] == "complete" and coverage["unchecked"] == []
    assert coverage["out_of_scope"] == [
        {"collection": "Diary", "path": path("Diary"), "field": field, "reason": "external link"}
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
    assert answer["user_summary"].startswith("The row link check is incomplete")
    assert "fields_checked" not in coverage and "rows_not_reaching" not in coverage
    assert {entry["field"]: entry["reason"] for entry in coverage["unchecked"]} == {
        "site": "target unavailable", "target": "page index not ready",
    }


@pytest.mark.parametrize("keeps_busy", [False, True])
def test_busy_collection_retries_once_at_the_end(store, monkeypatch, keeps_busy):
    from evermatter import row_link_audit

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
    slept = []
    monkeypatch.setattr(row_link_audit, "time", SimpleNamespace(sleep=lambda seconds: slept.append(seconds)))
    answer, coverage = report(store)

    assert attempts == [DIARY, OTHER, DIARY]
    delay, = slept
    assert 0 < delay < 20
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
    assert answer["user_summary"].startswith("The row link check is incomplete")
    assert "audit.row_link_reach" in answer["budget"]["truncated"]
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
        "status": "complete", "unchecked": [], "out_of_scope": [], "fields_checked": 2, "rows_not_reaching": 0, "fields_with_failures": 0,
    }
    assert answer["user_summary"].startswith("All checked links reach their targets.")
    small, large = traces
    assert len(small) == len(large) > 0
    assert sum("SELECT item_key,row_id FROM main.items" in sql for sql in large) == 1


def test_a_non_owner_cannot_run_the_check(store):
    from test_governance_egress import _external

    answer, coverage = report(store, who=_external())
    assert answer == {"available": False, "reason": "audience_restricted"}
    assert coverage is None


def test_presentation_tables_keep_declared_references_and_links(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    table = """record_presentation:
  version: 1
  summary: [title]
  tables:
    - field: visits
      label: Visits
      columns:
        - {field: site, label: Site, type: string}
        - {field: page, label: Page, type: link, link_kind: note}
        - {field: legacy, label: Legacy, type: link, link_kind: note}
        - {field: shop, label: Shop, type: link, link_kind: vendor}
"""
    fields = f"""    visits:
      type: array
      items:
        type: object
        properties:
          site: {{type: string, references: {{collection: {SITES}}}}}
          page: {{type: link}}
          legacy: {{type: string}}
          shop: {{type: string}}
"""
    create(store, DIARY, diary_text(fields, extra=table), "Diary")
    seed(store, [{"title": "Visit", "visits": [{"site": "Missing site", "page": DEAD_PAGE,
                                               "legacy": "old link", "shop": "catalogue code"},
                                              {"legacy": "Field guide"}]}], cid=DIARY)
    page(store.root, "Notes/Guide.md", "Field guide", ALPHA)
    publish_page_index(store, monkeypatch)
    answer, coverage = report(store)

    assert coverage["status"] == "complete" and coverage["unchecked"] == []
    assert coverage["out_of_scope"] == [
        {"collection": "Diary", "path": path("Diary"), "field": "visits.shop", "reason": "external link"},
    ]
    assert {item["meta"]["field"]: item["meta"]["rows"][0]["values"] for item in answer["findings"]} == {
        "visits.site": ["Missing site"], "visits": [DEAD_PAGE], "visits.legacy": ["old link"],
    }


def test_only_collections_with_link_fields_and_declared_hierarchy_are_excluded(store):
    from test_collection_store_writer import create as make_planning

    make_planning(store, "planning")
    for title, cid, fields in (("Paper", DIARY, LINK), ("Text", SITES, "")):
        text = diary_text(fields, cid=cid).replace("title: Diary", f"title: {title}")
        text = text.replace("view_mode: summary\n", "").replace("strategy: sqlite", "strategy: markdown-items")
        file = store.root / path(title)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    feed = diary_text(LINK, cid=OTHER, extra="derived: true\n").replace("title: Diary", "title: Feed")
    create(store, OTHER, feed, "Feed")
    plain_feed = diary_text("", cid="33333333-3333-4333-8333-333333333333", extra="derived: true\n")
    create(store, "33333333-3333-4333-8333-333333333333", plain_feed.replace("title: Diary", "title: Plain"), "Plain")
    answer, coverage = report(store)

    assert answer["findings"] == []
    assert coverage["status"] == "complete" and not coverage["unchecked"]
    assert {(item["collection"], item["field"], item["reason"]) for item in coverage["out_of_scope"]} == {
        ("Work", "parent", "collection hierarchy"), ("Work", "area", "collection hierarchy"),
        ("Paper", "target", "file collection"), ("Feed", "target", "derived collection"),
    }
    for exclusion in ("Planning parent and area", "file and derived collections", "text fields that declare no target"):
        assert exclusion in answer["user_summary"]


def test_absent_and_withheld_target_collections_report_only_the_callers_values(store, monkeypatch):
    create(store, DIARY, diary_text(LINK), "Diary")
    target = collections.record_ref(SITES, ROW)
    seed(store, [{"title": f"Visit {index}", "target": target} for index in range(22)], cid=DIARY)
    missing, coverage = report(store)
    assert missing["findings"] == []
    assert coverage["status"] == "partial"
    assert missing["user_summary"].split(".")[0] == (
        "The row link check is incomplete, and 22 rows point to a list that is gone or not open to you"
    )
    gap, = coverage["unchecked"]
    assert gap["total"] == 22 and len(gap["rows"]) == 20
    assert gap["rows"][0] == {"row": collections.record_ref(DIARY, ROW), "values": [target]}
    assert coverage["rows_pointing_to_unavailable_lists"] == 22
    assert "rows_not_reaching" not in coverage

    create(store, SITES, sites_text(), "Sites")
    admit = runtime.ReadSession.admit_lookup

    def withheld(session, collection_id, **kwargs):
        if collection_id == SITES:
            raise QueryError("COLLECTION_NOT_FOUND")
        return admit(session, collection_id, **kwargs)

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", withheld)
    restricted, restricted_coverage = report(store)
    assert restricted["user_summary"] == missing["user_summary"]
    assert restricted["findings"] == missing["findings"]
    assert restricted_coverage == coverage


def file_list(store, title, cid):
    text = diary_text(LINK, cid=cid).replace("title: Diary", f"title: {title}")
    text = text.replace("view_mode: summary\n", "").replace("strategy: sqlite", "strategy: markdown-items")
    file = store.root / path(title)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def test_a_list_kept_in_files_is_named_as_such_only_to_a_caller_who_may_see_it(store):
    create(store, DIARY, diary_text(LINK), "Diary")
    seed(store, [{"title": "Visit", "target": collections.record_ref(OTHER, ROW)}], cid=DIARY)
    absent = report(store)

    file_list(store, "Paper", OTHER)
    _, coverage = report(store)
    assert [entry["reason"] for entry in coverage["unchecked"]] == [
        "point to a list kept in files, which this check does not read"]
    assert "rows_pointing_to_unavailable_lists" not in coverage
    assert "Paper" in {entry["collection"] for entry in coverage["out_of_scope"]}

    folder = Path(path("Paper")).parent.relative_to("Knowledge Base")
    (store.root / "Knowledge Base/_access.yaml").write_text(f"excluded:\n  - {folder}\n", encoding="utf-8")
    assert report(store) == absent


def test_access_rules_that_nobody_can_read_leave_the_check_incomplete(store):
    """Every list is hidden then, so the reply must not say that there is nothing to check."""
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD), "Diary")
    access._CACHE.clear()  # what a new process starts with
    (store.root / "Knowledge Base/_access.yaml").symlink_to("gone.yaml")
    assert access._policy_state(store.root)[2]
    answer, coverage = report(store)
    assert coverage["status"] == "partial"
    assert coverage["unchecked"] == [{"scope": "collection catalogue", "reason": "access rules cannot be read"}]
    assert answer["user_summary"].startswith("The row link check is incomplete.")


@pytest.mark.parametrize("code", ["COLLECTION_NOT_FOUND", "QUERY_UNAVAILABLE"])
def test_a_reference_that_no_row_fills_leaves_no_gap(store, monkeypatch, code):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD), "Diary")
    seed(store, [{"title": "Visit"}], cid=DIARY)
    refuse_target(monkeypatch, SITES, code)
    answer, coverage = report(store)

    assert coverage["status"] == "complete" and coverage["fields_checked"] == 1
    assert answer["user_summary"].startswith("All checked links reach their targets.")


def test_one_unreadable_target_leaves_the_dead_links_to_other_lists(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, OTHER, diary_text("", cid=OTHER).replace("title: Diary", "title: Other"), "Other")
    create(store, DIARY, diary_text("    links: {type: array, items: {type: link}}\n"), "Diary")
    dead = collections.record_ref(OTHER, ROW)
    seed(store, [{"title": "Visit", "links": [LIVE_ROW, dead]}], cid=DIARY)
    refuse_target(monkeypatch, SITES, "QUERY_UNAVAILABLE")
    answer, coverage = report(store)

    assert [entry["reason"] for entry in coverage["unchecked"]] == ["target unavailable"]
    finding, = answer["findings"]
    assert finding["meta"]["rows"][0]["values"] == [dead]


def test_a_list_whose_schema_changed_since_discovery_says_so(store, monkeypatch):
    create(store, DIARY, diary_text(LINK), "Diary")
    seed(store, [{"title": "Visit", "target": DEAD_PAGE}], cid=DIARY)
    discover = collections.discover_served

    def earlier(root, **kwargs):
        manifests, unreadable = discover(root, **kwargs)
        return tuple(replace(manifest, manifest_stable_hash="earlier") for manifest in manifests), unreadable

    monkeypatch.setattr(collections, "discover_served", earlier)
    answer, coverage = report(store)

    assert answer["findings"] == []
    assert [entry["reason"] for entry in coverage["unchecked"]] == ["collection changed during the check"]


def refuse_target(monkeypatch, refused, code):
    admit = runtime.ReadSession.admit_lookup

    def refuse(session, collection_id, **kwargs):
        if collection_id == refused:
            raise QueryError(code)
        return admit(session, collection_id, **kwargs)

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", refuse)


def test_reference_target_that_cannot_open_retains_caller_samples(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD), "Diary")
    seed(store, [{"title": "Visit", "site": "Dock"}], cid=DIARY)
    admit = runtime.ReadSession.admit_lookup

    def unavailable(session, collection_id, **kwargs):
        if collection_id == SITES:
            raise QueryError("COLLECTION_NOT_FOUND")
        return admit(session, collection_id, **kwargs)

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", unavailable)
    answer, coverage = report(store)

    assert answer["findings"] == []
    gap, = coverage["unchecked"]
    assert gap["reason"] == "point to a list that is gone or not open to you"
    assert gap["total"] == 1
    assert gap["rows"] == [{"row": collections.record_ref(DIARY, ROW), "values": ["Dock"]}]


def test_withheld_rows_read_exactly_like_missing_rows_across_both_resolvers(store, monkeypatch):
    from evermatter.query_engine import reference_resolution

    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD + LINK), "Diary")
    seed(store, [{"title": "Visit", "site": "Dock", "target": LIVE_ROW}], cid=DIARY)
    missing, coverage = report(store)
    assert coverage["status"] == "complete" and coverage["rows_not_reaching"] == 1
    assert {item["meta"]["field"] for item in missing["findings"]} == {"site", "target"}

    seed(store, [{"code": "Dock"}], cid=SITES)
    monkeypatch.setattr(reference_resolution, "row_released", lambda *args: False)
    monkeypatch.setattr(reference_resolution, "rows_released", lambda *args: set())
    withheld, withheld_coverage = report(store)

    assert withheld["findings"] == missing["findings"]
    assert withheld["user_summary"] == missing["user_summary"]
    assert withheld_coverage == coverage


def test_row_ref_resolves_by_item_key_without_a_natural_key_label(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(LINK), "Diary")
    seed(store, [{"code": "Dock"}], cid=SITES)
    seed(store, [{"title": "Visit", "target": LIVE_ROW}], cid=DIARY)
    admit = runtime.ReadSession.admit_lookup

    def hide_label(session, collection_id, **kwargs):
        lookup = admit(session, collection_id, **kwargs)
        return (replace(lookup, plan=replace(lookup.plan, natural_key_withheld=True))
                if collection_id == SITES else lookup)

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", hide_label)
    answer, coverage = report(store)

    assert answer["findings"] == []
    assert coverage["status"] == "complete" and coverage["fields_checked"] == 1


def test_pending_identity_and_an_ambiguous_title_do_not_erase_a_proven_missing_row(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text("    links: {type: array, items: {type: link}}\n"), "Diary")
    dead_row = collections.record_ref(SITES, ROW)
    seed(store, [{"title": "Visit", "links": [DEAD_PAGE, "Field guide", dead_row]}], cid=DIARY)
    other_page = "Knowledge Base/Notes/Other.md"
    page(store.root, "Notes/Guide.md", "Field guide", ALPHA)
    page(store.root, "Notes/Other.md", "Field guide", BETA)
    index = semantic_contract.LinkSnapshot(
        vault.WikilinkResolver.from_entries(store.root, [(TARGET_PAGE, "Field guide"), (other_page, "Field guide")]),
        {},
    )
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot", lambda root, **kwargs: (index, None))
    monkeypatch.setattr(memory_refs, "reference_owner_lookup", lambda *args, **kwargs: lambda identity: None)
    answer, coverage = report(store)

    assert answer["user_summary"].startswith("The row link check is incomplete")
    gaps = {entry["reason"]: entry for entry in coverage["unchecked"]}
    assert set(gaps) == {"page index not ready", "several pages match"}
    shared = gaps["several pages match"]
    assert shared["total"] == 1 and shared["rows"] == [
        {"row": collections.record_ref(DIARY, ROW), "values": ["Field guide"]}]
    finding, = answer["findings"]
    assert finding["meta"]["rows"] == [{"row": collections.record_ref(DIARY, ROW), "values": [dead_row]}]


def test_file_links_use_the_read_resolver_and_external_uris_stay_out_of_scope(store, monkeypatch):
    from evermatter import context_refs

    create(store, DIARY, diary_text("    links: {type: array, items: {type: link}}\n"), "Diary")
    target = "Knowledge Base/Evidence/scan.pdf"
    file = store.root / target
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"%PDF-1.4")
    missing = target.replace("scan", "missing")
    invalid = "[[Evidence/scan.pdf|one|two]]"
    seed(store, [{"title": "Visit", "links": [target, "[[Evidence/scan.pdf]]", context_refs.vault_ref(target), missing,
                                             invalid, "mailto:reader@example.org", "ftp://example.org/doc",
                                             "urn:sample:123"]}],
         cid=DIARY)
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot", forbidden)
    answer, coverage = report(store)

    assert coverage["status"] == "complete" and coverage["unchecked"] == []
    assert coverage["out_of_scope"][0]["reason"] == "external link"
    finding, = answer["findings"]
    assert finding["meta"]["rows"] == [{"row": collections.record_ref(DIARY, ROW), "values": [missing, invalid]}]


def test_a_title_with_a_colon_is_a_title_and_not_an_external_link(store, monkeypatch):
    create(store, DIARY, diary_text("    links: {type: array, items: {type: link}}\n"), "Diary")
    page(store.root, "Notes/Guide.md", "Recipe: Soup", ALPHA)
    seed(store, [{"title": "Visit", "links": ["Recipe: Soup", "Decision: keep the shed", "https://example.org/a",
                                             "https://example.org/my file.pdf", "mailto:a@example.org, b@example.org"]}], cid=DIARY)
    publish_page_index(store, monkeypatch, "Recipe: Soup")
    answer, coverage = report(store)

    finding, = answer["findings"]
    assert finding["meta"]["rows"] == [
        {"row": collections.record_ref(DIARY, ROW), "values": ["Decision: keep the shed"]}]
    assert [entry["reason"] for entry in coverage["out_of_scope"]] == ["external link"]


@pytest.mark.parametrize("reference", [False, True], ids=["link", "reference"])
@pytest.mark.parametrize("limit, bound", [("max_state_bytes", 2048), ("max_row_visits", 61)])
def test_a_field_over_a_bound_leaves_the_next_field_checkable(store, monkeypatch, reference, limit, bound):
    from evermatter.audit import ROW_LINK_REACH

    create(store, SITES, sites_text(), "Sites")
    fields = SITE_FIELD + SITE_FIELD.replace("    site:", "    small:") if reference else LINK + LINK.replace(
        "    target:", "    small:")
    first = "site" if reference else "target"
    values = (f"Dock {i:03d}" if reference else collections.record_ref(SITES, f"00000000-0000-4000-8000-{i:012x}")
              for i in range(60))
    small = "Missing dock" if reference else LIVE_ROW
    create(store, DIARY, diary_text(fields), "Diary")
    seed(store, [{"title": f"Visit {index}", first: raw, "small": small} for index, raw in enumerate(values)], cid=DIARY)
    monkeypatch.setitem(runtime.PROFILES["row_link_audit"], limit, bound)
    answer, coverage = report(store)

    assert answer["user_summary"].startswith("The row link check is incomplete")
    assert coverage["fields_checked"] == 1
    assert [(entry["field"], entry["reason"]) for entry in coverage["unchecked"]] == [(first, "too large")]
    assert [(entry["category"], entry["meta"]["field"]) for entry in answer["findings"]] == [(ROW_LINK_REACH, "small")]


def test_a_moved_commit_rechecks_the_whole_affected_collection(store, monkeypatch):
    from evermatter.collection_store import connection

    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD + LINK), "Diary")
    seed(store, [{"title": "Visit", "site": "Missing", "target": LIVE_ROW}], cid=DIARY)
    session = reference_report._session
    scans = []
    opened = 0

    @contextmanager
    def move_after_read(*args, **kwargs):
        nonlocal opened
        opened += 1
        with session(*args, **kwargs) as reader:
            yield reader
            if opened == 1:
                raise connection.CommitMoved

    scan = reference_report._field_rows

    def traced(*args, **kwargs):
        scans.append(args[2])
        return scan(*args, **kwargs)

    monkeypatch.setattr(reference_report, "_session", move_after_read)
    monkeypatch.setattr(reference_report, "_field_rows", traced)
    answer, coverage = report(store)

    assert opened == 2
    assert scans == [("site",), ("site",), ("target",), ("target",)] * 2
    assert coverage["status"] == "complete" and coverage["rows_not_reaching"] == 1
    assert [item["meta"]["field"] for item in answer["findings"]] == ["site", "target"]


def test_missing_value_examples_are_bounded_and_keep_each_composite_key_part(store):
    from test_collection_row_references_composite_end_to_end import (
        CATALOGUE,
        LOANS,
        catalogue_text,
        loans_text,
    )

    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITES_SEEN_FIELD), "Diary")
    create(store, CATALOGUE, catalogue_text(), "Catalogue")
    create(store, LOANS, loans_text("declared"), "Loans")
    docks = [f"Dock {index}" for index in range(8)]
    seed(store, [{"title": "Visit", "sites_seen": docks}], cid=DIARY)
    seed(store, [{"loan_id": "Loan", "lending_library": "Dockside", "item_mark": "A1"}], cid=LOANS)
    answer, coverage = report(store)

    assert coverage["status"] == "complete"
    examples = {entry["meta"]["field"]: entry["meta"]["rows"][0] for entry in answer["findings"]}
    assert examples["sites_seen"]["values"] == docks[:5]
    assert examples["sites_seen"]["values_omitted"] == 3
    assert examples["item_mark"]["values"] == [{"library": "Dockside", "shelfmark": "A1"}]
    assert all("1 row in " in entry["detail"] and " has a link" in entry["detail"] for entry in answer["findings"])


@pytest.mark.parametrize("rows, link", [(100_000, False), (30_000, True)], ids=["row-bound", "bind-string-bound"])
@pytest.mark.timeout(100)
def test_audit_admits_large_sources_and_splits_row_lookup_batches(store, rows, link):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(LINK if link else SITE_FIELD), "Diary")
    seed(store, ({"title": f"Visit {index}", "target": collections.record_ref(
        SITES, f"00000000-0000-4000-8000-{index:012x}")} if link else
        {"title": f"Visit {index}", "site": f"Missing {index % 5}"} for index in range(rows)), cid=DIARY)

    answer, coverage = report(store)
    assert coverage["status"] == "complete" and coverage["rows_not_reaching"] == rows
    finding, = answer["findings"]
    assert finding["meta"]["total"] == rows and len(finding["meta"]["rows"]) == 20


def test_served_audit_discovers_without_a_bound_writer_and_follows_a_retired_item(served, monkeypatch):  # noqa: F811
    from test_collection_store_conversion import WORK, call, convert, item_files

    from evermatter.collection_store.preview import bound_writer

    retired, = item_files(served, WORK)
    convert(served, WORK)
    assert not (served / retired).exists()
    assert call(served, "read_memory", path=retired)["store_row"]["title"] == "One"
    call(served, "record_memory", action="create", why="declare", manifest_path=path("Diary"),
         manifest_text=diary_text("    links: {type: array, items: {type: link}}\n"))
    dead = retired.replace("/Items/", "/Never-stored/")
    # A loaded machine can still be publishing the new list, and then asks for the same call again.
    for left in reversed(range(100)):
        try:
            call(served, "record_memory", action="append", collection=DIARY, why="record",
                 item={"title": "Visit", "links": [retired, f"[[{retired}]]", dead]})
            break
        except Exception as error:  # noqa: BLE001 - the code tells, whichever layer raised it
            if getattr(error, "code", None) != "COLLECTION_STORE_BUSY" or not left:
                raise
            time.sleep(0.1)
    scans = []
    discover = collections.discover_served

    def discovery(root, **kwargs):
        scans.append(bound_writer(root))
        return discover(root, **kwargs)

    monkeypatch.setattr(collections, "discover_served", discovery)
    assert bound_writer(served) is None
    answer, coverage = report(served)

    assert scans == [None]
    assert coverage["status"] == "complete"
    findings = [item["meta"] for item in answer["findings"] if item["meta"]["collection"] == "Diary"]
    finding, = findings
    row, = finding["rows"]
    assert row["values"] == [dead]


def test_unreadable_source_field_keeps_its_own_reason(store, monkeypatch):
    create(store, SITES, sites_text(), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD + LINK), "Diary")
    seed(store, [{"title": "Visit", "site": "Dock", "target": LIVE_ROW}], cid=DIARY)
    scan = reference_report._field_rows

    def unreadable(session, collection_id, fields, extract, **kwargs):
        if fields == ("site",):
            raise QueryError("QUERY_UNAVAILABLE")
        return scan(session, collection_id, fields, extract, **kwargs)

    monkeypatch.setattr(reference_report, "_field_rows", unreadable)
    answer, coverage = report(store)

    assert [(entry["field"], entry["reason"]) for entry in coverage["unchecked"]] == [
        ("site", "source collection or field unreadable"),
    ]
    assert [entry["meta"]["field"] for entry in answer["findings"]] == ["target"]
    assert answer["user_summary"].startswith("The row link check is incomplete")


def test_a_withheld_page_and_a_missing_page_have_the_same_audit_result(store, monkeypatch):
    from evermatter.collection_store.governance import OperationAuthorization

    create(store, DIARY, diary_text(LINK), "Diary")
    seed(store, [{"title": "Visit", "target": TARGET_PAGE}], cid=DIARY)
    missing, coverage = report(store)
    assert coverage["status"] == "complete" and coverage["rows_not_reaching"] == 1

    page(store.root, "Notes/Guide.md", "Field guide", ALPHA)
    allowed = OperationAuthorization.allows_file

    def hide(operation, relative):
        return relative != TARGET_PAGE and allowed(operation, relative)

    monkeypatch.setattr(OperationAuthorization, "allows_file", hide)
    withheld, withheld_coverage = report(store)

    assert withheld["findings"] == missing["findings"]
    assert withheld["user_summary"] == missing["user_summary"]
    assert withheld_coverage == coverage
