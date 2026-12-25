"""What the read door adds for a lookup (design D10): which public calls it takes, what the engine is told, the release of
a reply that also says things of no single page, and what the shadow makes of two lookups that differ.

The engine is the stand-in of ``test_read_door_serve``. ``native/test_read_door_lookups.py`` asks the real one.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import itertools
import json
import os
import time
import typing

import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_read_door_on import on  # noqa: F401 - the fixture is used by name
from test_read_door_search import QUERY, logged
from test_read_door_serve import OTHER, PAGE, ask  # noqa: F401 - the fixture is used by name
from test_read_door_shadow import halves, mcp, shadow  # noqa: F401 - the fixtures are used by name

from evermatter import (
    audit,
    command_surface,
    commands,
    curation,
    read_door,
    read_door_lookups,
    read_door_names,
    read_door_search,
    read_door_serve,
    read_door_shadow,
    read_engine_address_state,
    read_engine_audit_fields_state,
    read_engine_audit_state,
    read_engine_browse_state,
    read_engine_connect_state,
    read_engine_curation_state,
    read_engine_dataset_state,
    read_engine_graph_context_state,
    read_engine_lists_state,
    read_engine_map_state,
    read_engine_queue_state,
    read_engine_registry_reads_state,
    read_engine_relation_suggest_state,
    read_engine_review_item_state,
    read_engine_review_state,
    read_engine_search_state,
    read_engine_suggest_state,
    read_engine_upkeep_state,
    reply_judge,
)
from evermatter.collection_store import connection
from evermatter.governance import egress
from evermatter.read_door_process import DOOR

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

SHELF = "Knowledge Base/Shelf"
TABLE = "Knowledge Base/Shelf/tools.csv"
SWITCH = "EVERMATTER_READ_DOOR_"


@pytest.fixture
def look(ask, vault, monkeypatch):  # noqa: F811
    """Ask the door for a lookup. The parts of its state come from the store, which this vault has none of."""
    for file, text in ((f"{SHELF}/oak.md", "# Oak\n"), (f"{SHELF}/tools/saw.md", "# Saw\n"), (TABLE, "tool\nsaw\n")):
        (vault / file).parent.mkdir(parents=True, exist_ok=True)
        (vault / file).write_text(text, encoding="utf-8")
    for command in read_door.LOOKUPS:
        monkeypatch.setenv(SWITCH + command.upper(), "on")
    monkeypatch.setattr(read_engine_browse_state, "browse_frame_state", lambda _root: {"of": "browse"})
    monkeypatch.setattr(read_engine_dataset_state, "dataset_frame_state", lambda _root: {"of": "dataset"})
    monkeypatch.setattr(read_engine_connect_state, "connect_frame_state", lambda _root: {"of": "connect"})
    monkeypatch.setattr(read_engine_address_state, "address_frame_state", lambda _root: {"of": "address"})
    monkeypatch.setattr(read_engine_suggest_state, "suggest_frame_state", lambda _root: {"of": "suggest"})
    monkeypatch.setattr(read_engine_review_state, "review_frame_state", lambda: {"of": "review"})
    monkeypatch.setattr(read_engine_upkeep_state, "upkeep_frame_state", lambda _root: {"sidecar": {"file": "worker.sqlite"}})
    monkeypatch.setattr(read_engine_lists_state, "lists_frame_state", lambda: {"of": "lists"})
    monkeypatch.setattr(read_engine_map_state, "map_frame_state", lambda _root: {"of": "map"})
    monkeypatch.setattr(read_engine_graph_context_state, "graph_context_frame_state", lambda _root: {"of": "graph_context"})
    monkeypatch.setattr(
        read_engine_relation_suggest_state, "relation_suggest_frame_state", lambda _root: {"of": "relation_suggest"})
    monkeypatch.setattr(
        read_engine_registry_reads_state, "registry_reads_frame_state", lambda _root, subject: {"of": "registry_reads", "about": subject})
    monkeypatch.setattr(read_engine_audit_state, "audit_frame_state", lambda _root, _categories: {"of": "audit"})
    monkeypatch.setattr(
        read_engine_review_item_state, "frame_state", lambda _root, mode, ref: ({mode: {"of": mode, "about": ref}}, ["worker.sqlite"]))
    monkeypatch.setattr(read_door_search, "frame_state", lambda _root: ({"of": "search"}, []))
    monkeypatch.setattr(read_engine_curation_state, "curation_frame_state", lambda _root: {"of": "curation"})
    return ask


def listing(*entries: tuple[str, str]) -> dict:
    return {"path": SHELF, "entries": [{"name": path.rpartition("/")[2], "type": kind, "path": path} for path, kind in entries],
            "truncated": False, "next_cursor": None}


def overview(**more) -> dict:
    return {
        "scope_note": "Every file.", "root": SHELF, "totals": {"files": 2, "dirs": 1}, "kb": {"present": True, "path": SHELF},
        "tree": [{"path": "", "depth": 0, "sample_names": ["oak.md"]}, {"path": "tools", "depth": 1, "sample_names": ["saw.md"]}],
        "junk": {"zero_byte": [], "sync_conflicts": [], "counts": {"zero_byte": 0}}, "largest": [], "oldest_unmodified": [],
        "skipped": {"dirs": ["tools/.cache"], "oversized_files": 0}, "warnings": [], **more}


def below(*names: str) -> list[dict]:
    """The records of an overview: each file by its place below the folder."""
    return [{"path": f"{SHELF}/{name}", "fragment": json.dumps(name)} for name in names]


def prepared(sources: list[str], connections: list[str], **more) -> dict:
    """A note to prepare. It names its Sources without the extension, and the pages that it could cite with it."""
    named = [path.removesuffix(".md") for path in sources]
    return {
        "suggested_note_type": "insight", "suggested_title": "Oak", "suggested_sources": named,
        "suggested_connections": connections, "outline_scope": "optional_single_destination", "candidate_status": "unreviewed",
        "outline_markdown": "# Oak", "semantic_compilation": {
            "state": "unassessed", "full_source_reads": [{"tool": "read_memory", "args": {"path": path, "include_raw": True}} for path in sources],
            "preparation_route": {"tool": "compile_source", "args": {"sources": sources}}},
        "source_excerpts": [{"path": path, "title": "Oak", "excerpt": "Oak.", "excerpt_scope": "opening_only", "source_kind": "article"}
                            for path in named], "warnings": [], **more}


def history(*paths: str) -> dict:
    """How a page changed, the oldest version first."""
    versions = [{"path": path, "title": "Oak", "status": "active", "date": "2026-02-01", "transition": None, "claims": {
        "title": "Oak", "type": "insight", "lede": "Oak.", "sections": [], "outline": []}} for path in paths]
    return {"target_path": paths[-1], "truncation": [], "timelines": [{
        "chain_id": paths[-1], "topic_anchor": paths[-1], "versions": versions,
        "span": {"from": "2026-01-01", "to": "2026-02-01", "n_versions": len(paths)}}]}


def tagged(*paths: str) -> dict:
    return {"summary": {"shop": len(paths)}, "findings": [
        {"path": path, "line_number": 3, "row_text": "Oak <!-- shop:quay -->", "tags": {"shop": "quay"}} for path in paths]}


def suggested(*paths: str) -> list[dict]:
    return [{"path": path, "title": "Oak", "type": "insight", "why": "semantic #1", "excerpt": "Oak."} for path in paths]


def proposed(*paths: str) -> dict:
    """What the background worker proposes for these pages."""
    named = {"ref": "evermatter://review/upkeep/a1", "fingerprint": "f1"}
    items = [{
        **named, "id": "a1", "family": "upkeep_link", "kind": "link.missing", "label": "Link", "subject": {"ref": "b2", "title": "Oak"},
        "evidence": [{"ref": "c3", "title": "Saw", "spelling": "Saws"}], "evidence_count": 1, "why": "both name one tool",
        "disposition": {"state": "open", "delivered_before": 0, "family": "quiet"},
        "route": {"tool": "edit_note", "args": {"path": path, "operation": {"kind": "replace_tags", "field": "tags"}}, "choose": []},
        "context_route": {"tool": "review_item_context", "args": {"ref": named["ref"]}},
        "dispose": {"tool": "decide_review_item", "args": {"action": "dismiss", "item_id": "a1"}, "actions": ["dismiss"]},
        "permission": "ask"} for path in paths]
    return {"mode": "upkeep", "mutated": False, "setting": "on", "items": items, "families": {}, "evidence_complete": {},
            "integrity": {}, "truncated": False, "status": "available"}


def finding(path: str, *paths: str, category: str = "index_drift", **meta) -> dict:
    return {"category": category, "severity": "warn", "path": path, "detail": "Oak.", "proposed_fix": "Plane it.",
            **({"paths": list(paths)} if paths else {}), **({"meta": meta} if meta else {})}


def audited(*findings: dict, legacy: tuple[dict, ...] = (), **more) -> dict:
    """The report of an audit."""
    backlog = {"code": "relation_backlog", "severity": "info", "kind": "legacy_backlog", "observed_count": len(legacy), "samples": [
        {**one, "raw_severity": "warn", "presentation": "legacy_backlog"} for one in legacy]}
    return {"detail": "actionable", "findings": list(findings), "summary": {one["category"]: 1 for one in findings},
            **({"legacy_backlog": backlog} if legacy else {}), "presentation": {"actionable_count": len(findings)}, **more}


def reviewed(path: str, *related: str, **meta) -> dict:
    """One item of a review, as a list shows it."""
    named = {"item_id": "a1", "ref": "evermatter://review/a1", "target_ref": "evermatter://memory/a1", "related_refs": [],
             "fingerprint": "f1", "state": "open"}
    return {"path": path, "score": 1.5, "severity": "warn", "categories": ["unfinished_experiments"], "proposed_fix": "Plane it.", **named,
            "reasons": [{"category": "unfinished_experiments", "rank": 1, "detail": "Oak.", "related_paths": list(related),
                         "meta": {"signal_version": "v1", **meta}}]}


def disputed(path: str, other: str) -> dict:
    """The item of a page that contradicts another, after the owner let both sides of the pair stand."""
    item = reviewed(path, other)
    pair = {"category": "corpus_contradictions", "pair_ref": "evermatter://review/b2", "stance": "competing"}
    return {**item, "categories": ["corpus_contradictions"], "reasons": [{**item["reasons"][0], **pair}]}


def ranked(*items: dict) -> dict:
    """A list of findings that wait for a review."""
    return {"items": list(items), "summary": {"unfinished_experiments": len(items)}, "shown": len(items), "total": 3, "truncated": 1,
            "upstream_truncated": 0, "note": "Showing 1 of 3.", "all_total": 3, "state_summary": {"open": 3}}


def resting(path: str, other: str, **more) -> dict:
    """What a finding about the page at ``path`` rests on, where each other part names ``other``."""
    changed = history(other, path)["timelines"][0]
    places = [{"node_key": f"file:{one}", "kind": "file", "path": one, "anchor": None, "title": "Oak", "ref": "r1",
               "line_start": None, "line_end": None} for one in (path, other)]
    return {
        "item": reviewed(path, other),
        "target": {"path": path, "ref": "r1", "title": "Oak", "type": "insight", "status": "active", "body": "It sheds.",
                   "frontmatter": {"type": "insight", "sources": ["[[Old oak]]"]}, "body_truncated": False, "body_chars": 9,
                   "content_hash": "a", "mtime": 1.5},
        "related": {"available": True, "items": [{"path": other, "ref": "r2", "title": "Oak", "type": "insight", "status": None,
                                                  "excerpt": "Oak."}], "shown": 1, "total": 1, "truncated": False},
        "provenance": {"available": True, "sources": [{"path": other, "ref": "r2", "exists": True}],
                       "evidence": [{"path": other, "ref": "r2", "exists": False}]},
        "graph": {"available": True, "reason": None, "nodes": places, "truncation": [], "shown_nodes": 2, "shown_edges": 1,
                  "truncated_nodes": 0, "truncated_edges": 0, "edges": [{
                      **edge(path, other), "relation_label": "links to", "raw_relation": None, "origin": "body", "source_anchor": None,
                      "source_ref": "r1"}]},
        "history": {"available": True, "items": [{"date": "2026-02-01", "op": "edit", "summary": "Oak."}], "shown": 1, "total": 1,
                    "truncated": False},
        "evolution": {"available": True, "reason": None, "target_path": path, "truncation": [], "timelines": [
            {**changed, "versions": [{**one, "ref": "r1"} for one in changed["versions"]]}]},
        "availability": {"target": True, "related": True, "provenance": True, "graph": True, "history": True, "evolution": True},
        "truncation": ["body capped at 9 chars"], **more}


def two_sides(path: str, other: str) -> dict:
    """What a proposal of the background worker about ``path`` rests on, with ``other`` as its evidence."""
    side = {"ref": "r1", "title": "Oak", "content_hash": "a", "excerpt": "Oak.", "truncated": False}
    item = proposed(path)["items"][0]
    return {"mode": "upkeep", "mutated": False, "ref": item["ref"], "fingerprint": "f1", "expected_fingerprint": "f1", "item": item,
            "subject": {"path": path, **side}, "evidence": [{"path": other, "role": "evidence", **side}], "route": item["route"],
            "permission": "ask"}


def opened(*paths: str) -> dict:
    """The pages for a plan, each of them cut."""
    return {"action": "work-item", "mutated": False, "pages": [
        {"path": path, "content": "Oak.", "content_hash": "a", "chars": 9000, "truncated": True} for path in paths],
        "truncation": {"pages": list(paths), "disclosed": True}, "registry_ids": {"schemas": "a"},
        "step_schemas": {"edit": {"required": ["path"], "allowed": ["path"]}}}


def advanced(*paths: str) -> dict:
    """How far a run has come that wrote these pages, and what stopped it then."""
    receipts = [{"version": 1, "attempt": 1, "ordinal": at, "step_id": f"s{at}", "operation_id": "a", "outcome": "committed",
                 "result_digest": "b", "effect": {"kind": "edit", "path": path}} for at, path in enumerate(paths)]
    return {"action": "status", "mutated": False, "run_id": RUN["run_id"], "plan_id": "a", "plan_fingerprint": "b", "phase": "partial",
            "committed_steps": ["s0"], "failed_step": "s1", "retryable": False, "next_action": None, "recovery": None,
            "active_step": "s1", "receipts": [*receipts, {"version": 1, "outcome": "failed", "error_code": "CURATION_BINDING_STALE",
                                                          "retryable": False}]}


def step(kind: str, args: dict, path: str, left: str, **prepared) -> tuple[dict, dict]:
    """One step of a plan and its binding: it finds a page at ``path`` and leaves one at ``left``."""
    return {"step_id": kind, "kind": kind, "args": args}, {
        "ordinal": 0, "step_id": kind, "kind": kind, "path": path, "before_hash": "a", "expected_absent": True, "prepared": prepared,
        "postcondition": {"path": left, "content_hash": "b"}, "preimage": "See [[Old oak]].",
        "effect_before": [{"path": path, "content_hash": "a"}, {"path": left, "absent": True}],
        "effect_after": [{"path": path, "absent": True}, {"path": left, "exists": True}]}


def planned(*steps: tuple[dict, dict], **more) -> dict:
    """The preview of a plan of these steps."""
    return {"action": "preview", "mutated": False, "run_id": RUN["run_id"], "plan_id": "a", "plan_fingerprint": "b", "title": "The shelf",
            "actions": [one for one, _binding in steps], "binding_manifest": [binding for _one, binding in steps],
            "binding_health": "stale", "blockers": [{"code": "CURATION_REGISTRY_CHANGED", "registry": "schemas", "reason": "it changed"}],
            "warnings": ["Not all was checked."], "compensation_classes": ["unmove"], **more}


def every_step(path: str, other: str) -> dict:
    """The preview of a plan with a step of each kind that names pages in a way of its own."""
    edit = {"path": path, "why": "It is so.", "operation": {
        "kind": "patch_frontmatter", "field": "sources", "value": [other, "[[Old oak]]"], "expected_hash": "a", "edits": [
            {"old_string": "Oak", "new_string": "An oak", "replace_all": False}]}}
    cited = {"title": "Oak", "content": "See [[Old oak]].", "sources": [other], "bridge_of": other, "tags": ["wood"]}
    whole = planned(
        step("edit", edit, path, path, pointer=True, restore=[[1, 1, ["Oak"], ["An oak"]]]),
        step("create-note", cited, other, other, destination=other, draft_id="a", draft_token="b"),
        step("supersede", {**cited, "old_path": path}, path, other, destination=other, relation_review_hash="c"),
        step("move", {"old_path": path, "new_path": other, "fields": {"project": "shop", "sources": [path]},
                      "project_folders": {"shop": "Shop"}}, path, other, destination=other,
             rename_after=[{"path": other, "content_hash": "b"}], restore=[]),
        step("repoint-links", {"referrers": [path]}, path, path, moves=[[path, other]], renames=[[path, other, []]],
             pages=[{"path": path, "before_hash": "a", "after_hash": "b", "append_only": False, "restore": []}],
             referrers=[{"path": other, "outcome": "kept"}], preview_digest="a", mentions_unchecked=True),
        step("accept-relation", {"ref": "a1", "why": "It fits."}, path, path, candidate={
            "from": path, "to": other, "relation_type": "supports", "method": "frontmatter_sources",
            "evidence": {"source_path": path, "field": "sources"}}),
        ownership_question={"kind": "ownership", "question": "Whose is it?", "steps": [{"step_id": "move", "project": "shop"}]})
    whole["blockers"].append({"code": "CURATION_BINDING_STALE", "path": other, "reason": "content hash changed"})
    return whole


def summed(path: str, other: str) -> dict:
    """The preview of a plan that Evermatter derived: what its owner approved."""
    def group(*rows) -> dict:
        return {"count": len(rows), "shown": list(rows), "truncated": False}

    whole = {name: value for name, value in planned().items() if name not in ("actions", "binding_manifest", "compensation_classes")}
    return {**whole, "blocker_count": 1, "summary": {
        "steps": 2, "by_kind": {"move": 2}, "referrers_rewritten": 1, "moves": group({"from": path, "to": other}),
        "corrected_in_place": group(path), "sources_gaining_key": group(path), "unchanged": group(other), "deferred_to_next_batch": group(other),
        "sources_losing_key": group({"path": path, "key": "shop"}), "warnings": ["Not all was checked."],
        "sources_keeping_old_key": group({"path": path, "keeps": ["shop"], "other_citers": 2}),
        "refused": group({"page": other, "code": "RELOCATE_NOT_IN_PROJECT", "reason": "it is not there"}),
        "sources_unchecked": group({"page": other, "reason": "it is long"}), "registers_project": {"key": "shop", "note": "It is new."}}}


def graph(*nodes: dict, edges: tuple[dict, ...] = (), **more) -> dict:
    """What stands around the page of the first of these places."""
    return {"available": True, "seed": {"path": nodes[0]["path"], "query": None}, **more, "graph": {
        "available": True, "reason": None, "seeds": [nodes[0]], "nodes": list(nodes), "edges": list(edges), "truncation": [],
        "warnings": []}}


def node(path: str, **metadata) -> dict:
    return {"node_key": f"file:{path}", "kind": "file", "path": path, "anchor": None, "title": "Oak", "metadata": metadata}


def related(to: str, start: str = PAGE, **evidence) -> dict:
    """One relation to suggest."""
    return {"candidates": [{"from": start, "to": to, "relation_type": "relates_to", "method": "shared_source", "evidence": evidence}],
            "warnings": [], "model_suggestions_available": False, "mutated": False}


def trash(*entries: dict, notes: tuple[str, ...] = (), files: tuple[str, ...] = ()) -> dict:
    return {"entries": list(entries), "count": len(entries), "orphan_sidecars": list(notes), "orphan_files": list(files)}


def thrown(kind: str = "file", original: str = PAGE) -> dict:
    """What the trash says of one thing in it."""
    return {"trash_path": f"{BIN}/oak.md", "meta_path": f"{BIN}/oak.md.json", "original_path": original, "trashed_at": "2026-02-01",
            "kind": kind, "file_count": 1, "inbound_link_count_at_trash": 0, "force_orphan_used": False,
            "force_superseded_used": False, "allow_curated_used": False}


def waiting(*paths: str) -> dict:
    """The files that wait for a decision."""
    return {"kind": "held", "outcome": "Files wait.", "returned": len(paths), "total": len(paths), "truncated": False,
            "resolve_with": "Ask.", "items": [{
                "path": path, "kind": "edit", "detected_at": "2026-02-01", "file": {"exists": True, "sha256": "a", "size": 2},
                "store": {"revision": 3, "sha256": "b"}, "resolvable": True, "keep_mine_possible": True, "choices": ["mine"],
                "item_version": "c", "diagnostics": {"held_store_revision": 3, "held_sha256": "b"}} for path in paths]}


def registry(**more) -> dict:
    return {"subject": "relations", "content_hash": "a", "effective_digest": "b", "total": 1, "returned": 1, "counts": "available",
            "entries": [{"key": "part_of", "status": "active", "origin": "core", "count": 2}], "findings": [], "save": {"verbs": []},
            "continuation": None, "count_source": "graph authored edges", **more}


def versions(*paths: str) -> dict:
    return {"subject": "relations", "versions": [{"version": "v", "at": "2026-02-01", "path": path} for path in paths]}


def edge(source: str, target: str) -> dict:
    """A link from one page to another, as a graph and the map show it."""
    return {"edge_key": "a", "src_key": f"file:{source}", "dst_key": f"file:{target}", "relation_type": "links_to", "source_path": source}


def drawn(*paths: str, edges: tuple[dict, ...] = ()) -> dict:
    """The map."""
    return {"state": "complete", "available": True, "reason": None, "snapshot": {"registry_hash": "a"}, "observed_at": "2026-02-01",
            "nodes": [{"node_key": f"file:{path}", "path": path, "title": "Oak", "incoming_edges": 1} for path in paths],
            "edges": list(edges), "vocabulary": [], "counts": {"drawn_nodes": len(paths), "eligible_nodes": 7},
            "ranking_complete": True, "truncation": []}


BIN = "Knowledge Base/_trash/2026-02-01"
BINNED = [{"path": f"{BIN}/oak.md"}, {"path": f"{BIN}/oak.md.json"}]
FILES, TRASH, HELD = {"operation": "list", "path": SHELF}, {"operation": "trash-list"}, {"mode": "held"}
GRAPH, CONTEXT = {"operation": "graph-context", "path": PAGE}, {"operation": "context", "path": PAGE}
RELATIONS, MAP = {"operation": "suggest-relations", "path": PAGE}, {"max_nodes": 9}
REGISTRY, VERSIONS = {"operation": "inspect", "subject": "relations"}, {"operation": "history", "subject": "relations"}
BROWSE, OVERVIEW = {"path": SHELF, "mode": "list"}, {"path": SHELF}
INBOUND = {"operation": "inbound-links", "target": "Oak"}
ENTITY = {"operation": "resolve-entity", "name": "Oak"}
URL = {"url": "https://example.test/oak"}
LINKS = {"operation": "suggest-links", "path": PAGE}
NOTE = {"sources": [OTHER]}
CHANGED, TAGS = {"mode": "evolution", "path": PAGE}, {"mode": "provenance", "key": "shop"}
UPKEEP = {"mode": "upkeep", "limit": 3}
PREPARED = {"mode": "compilation", "sources": [OTHER]}
AUDIT = {"mode": "audit", "categories": ["index_drift", "unfinished_experiments"]}
ITEM, SETTINGS = {"mode": "item", "ref": "evermatter://review/a1"}, {"mode": "dispositions"}
#: A finding of a review, and what the background worker proposes. Their context is a command of its own.
OPENED, PROPOSAL = ({"ref": f"evermatter://review/{kind}{'a1' * 12}"} for kind in ("", "upkeep/"))
LIMITS = ("max_body_chars", "max_related_pages", "max_graph_nodes", "max_graph_edges", "max_history", "max_evolution_versions")
#: What each action reads of a curation: a run, or the pages for a plan.
RUN = {"mode": "curation", "curation_action": "status", "run_id": "cur-20260201-0123456789ab"}
PLAN, WORK = {**RUN, "curation_action": "preview"}, {"mode": "curation", "curation_action": "work-item", "paths": [PAGE]}
LISTS = ("stale", "unprocessed-sources", "activation", "relation-debt", "contradiction")


def test_the_public_read_tool_brings_a_lookup_by_its_operation(monkeypatch):
    """Catches a lookup that no public call reaches, a door that takes every operation of the public read tool for one, and
    an operation that the engine does not answer and that the shadow forgets."""
    for command in read_door.COMMANDS:
        monkeypatch.setenv(SWITCH + command.upper(), "shadow")
    routes = read_door_serve.shadowed()

    def asked(operation, tool="inspect_memory", path="/mcp"):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": tool, "arguments": operation if operation is None else {"operation": operation, "arguments": {}}}})
        return routes.command({"type": "http", "method": "POST", "path": path, "headers": []}, body.encode())

    assert {operation: asked(operation) for operation in (
        "files.folders", "files.overview", "dataset.query", "connections.inbound_links", "connections.resolve_entity",
        "connections.resolve_relation", "connections.suggest_links", "sources.by_url", "sources.compile",
        "review.evolution", "review.provenance", "review.held", "review.item_context", "connections.context", "connections.graph_context",
        "connections.suggest_relations", "files.list", "files.trash", "schema.inspect", "schema.history", "graph.map",
        "maintenance.audit", "curation.work_item", "curation.status", "curation.preview",
    )} == {
        "files.folders": "browse_memory", "files.overview": "browse_memory", "dataset.query": "query_dataset",
        "connections.inbound_links": "connect_memory", "connections.resolve_entity": "connect_memory",
        "connections.resolve_relation": "connect_memory", "connections.suggest_links": "connect_memory",
        "sources.by_url": "inspect_source_url", "sources.compile": "compile_source",
        "review.evolution": "review_memory", "review.provenance": "review_memory", "review.held": "review_memory",
        "maintenance.audit": "maintain_memory", "curation.work_item": "maintain_memory", "curation.status": "maintain_memory",
        "curation.preview": "maintain_memory", "review.item_context": "review_item_context", "connections.context": "connect_memory", "connections.graph_context": "connect_memory",
        "connections.suggest_relations": "connect_memory", "files.list": "manage_memory_file",
        "files.trash": "manage_memory_file", "schema.inspect": "schema_memory", "schema.history": "schema_memory",
        "graph.map": "viewer_map"}
    assert asked("files.delete") is asked("plans.status") is asked("files") is asked(7) is asked(None) is None
    assert asked("files.folders", tool="read_page") == "read_memory", "a tool of one command needs no operation"
    assert asked(None, tool="list_review_items") == "review_memory", "the lists of a review have a tool of their own"
    assert asked(None, tool="decide_review_item") is None, "and what decides one of them writes"
    assert asked("files.folders", path="/api/browse_memory") == "browse_memory"
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "off")
    assert "browse_memory" not in {**read_door_serve.shadowed().tools}.values()


@pytest.mark.parametrize(("command", "arguments", "reply", "operation", "beside"), [
    ("browse_memory", BROWSE, listing((PAGE, "file")), "browse", set()),
    ("query_dataset", {"path": TABLE}, {"path": TABLE, "rows": []}, "dataset", set()),
    ("connect_memory", INBOUND, {"target": PAGE, "inbound": [], "count": 0}, "connect", {"search"}),
    ("connect_memory", LINKS, suggested(PAGE), "suggest", {"search"}),
    ("inspect_source_url", URL, {"state": "none", "sources": [], "count": 0}, "address", set()),
    ("review_memory", CHANGED, history(PAGE), "review", {"search"}),
    ("review_memory", TAGS, tagged(PAGE), "review", set()),
    ("compile_source", NOTE, prepared([PAGE], [PAGE]), "suggest", {"search"}),
    ("connect_memory", CONTEXT, {"available": True, "documents": [{"path": PAGE}]}, "connect", {"search", "graph_context"}),
    ("connect_memory", GRAPH, graph(node(PAGE)), "connect", {"search", "graph_context"}),
    ("connect_memory", RELATIONS, related(PAGE), "connect", {"search", "relation_suggest"}),
    ("review_memory", HELD, waiting(PAGE), "lists", {"browse"}),
    ("manage_memory_file", FILES, listing((PAGE, "file")), "lists", {"browse"}),
    ("manage_memory_file", TRASH, trash(files=(PAGE,)), "lists", {"browse"}),
    ("schema_memory", REGISTRY, registry(), "registry_reads", set()),
    ("schema_memory", VERSIONS, versions(PAGE), "registry_reads", set()),
    ("viewer_map", MAP, drawn(PAGE), "map", {"search"}),
], ids=["a folder", "a dataset", "links to a page", "links to suggest", "an address", "a history", "tags", "a note to prepare",
        "a context", "a graph", "relations to suggest", "held files", "files", "the trash", "a registry", "its versions", "the map"])
def test_the_engine_gets_the_commands_own_arguments_and_the_state_of_its_operation(
        look, command, arguments, reply, operation, beside):
    """Catches a lookup that goes to the engine as the public tool spells it, to another operation than the one that
    answers it, or without the part that it is decided by."""
    records = [{"path": path, "whole": command == "query_dataset"} for path in (PAGE, TABLE)]
    assert look(command, arguments, reply, records)[0] == "served"
    frame = look.frames[-1]
    assert (frame["operation"], frame["args"]) == (operation, arguments)
    parts = {name: part["of"] for name, part in frame["state"].items() if name != "read"}
    assert parts == {part: part for part in {operation, *beside}}
    assert "surface" in frame["state"]["read"]
    if operation == "registry_reads":
        assert frame["state"]["registry_reads"]["about"] == arguments["subject"]


def test_files_are_listed_without_an_operation(look):
    """Catches a call whose operation is the tool's own default, which the door leaves out of the frame: the engine would
    not know a list from the trash."""
    defaults = read_door_serve._defaults("manage_memory_file")
    assert defaults["operation"] == "list"
    way, reply, _ = look("manage_memory_file", {**defaults, "path": SHELF}, listing((PAGE, "file")), [{"path": PAGE}])
    assert (way, reply) == ("served", listing((PAGE, "file")))
    assert look.frames[-1]["args"] == FILES and look.frames[-1]["operation"] == "lists"


@pytest.mark.parametrize("worked", [True, False], ids=["a file", "no file"])
def test_the_upkeep_list_is_read_from_the_workers_own_file(look, vault, worked):
    """Catches a list that the engine is asked for without the file that holds it, and one for which the engine is told of
    a file that no worker has written."""
    file = connection.store_path(vault).parent / "worker.sqlite"
    file.parent.mkdir(parents=True, exist_ok=True)
    if worked:
        file.write_bytes(b"rows")
    assert look("review_memory", UPKEEP, proposed(PAGE), [{"path": PAGE}])[0] == "served"
    frame = look.frames[-1]
    assert (frame["operation"], frame["args"]) == ("review", UPKEEP)
    assert set(frame["state"]) == {"read", "upkeep"} and ("worker.sqlite" in frame["store"]["files"]) is worked


def every(command: str = "review_memory", /, **given) -> dict:
    """The arguments of a call as the surface hands them over: with the tool's own default for each other one."""
    return {**read_door_serve._defaults(command), **given}


@pytest.mark.parametrize("more", [{}, {"suggested_title": "Oak"}], ids=["its Sources", "a title"])
def test_a_note_to_prepare_is_one_question_whichever_tool_asks_it(look, more):
    """Catches a review that is asked in a form of its own: the engine knows no mode where it prepares a note."""
    reply = prepared([OTHER], [PAGE])
    assert look("compile_source", {**NOTE, **more}, reply, [{"path": OTHER}, {"path": PAGE}])[0] == "served"
    for asked in ({**PREPARED, **more}, every(**PREPARED, **more)):
        assert look("review_memory", asked, reply, [{"path": OTHER}, {"path": PAGE}])[:2] == ("served", reply)
        ours, theirs = look.frames[-1], look.frames[0]
        assert [ours[part] for part in ("operation", "args")] == ["suggest", {**NOTE, **more}]
        assert ours["state"] == theirs["state"] and ours["args"] == theirs["args"]


@pytest.mark.parametrize("arguments", [
    {"mode": "compilation"}, {"mode": "compilation", "sources": []}, {**PREPARED, "query": "oak"}, {**PREPARED, "path": PAGE},
    {**PREPARED, "family": "oak"}, {**PREPARED, "window_days": 7}, {**PREPARED, "continuation": "a"}, {**PREPARED, "limit": 3},
    {"mode": "audit"}, {"mode": "audit", "categories": []}, {"mode": "audit", "categories": "index_drift"},
    {"mode": "audit", "categories": ["index_drift", 7]}, {"mode": "audit", "categories": ["index_drift", "a check to come"]},
    {"mode": "audit", "categories": list(audit.DUPLICATE_CATEGORIES)}, {**AUDIT, "detail": "some"}, {**AUDIT, "legacy_sample_limit": -1},
    {**AUDIT, "legacy_sample_limit": True}, {**AUDIT, "path": PAGE}, {**AUDIT, "family": "oak"}, {**AUDIT, "window_days": 7},
    {**AUDIT, "continuation": "a"}, {**AUDIT, "state": "all"},
    {"mode": "item"}, {"mode": "item", "ref": ""}, {**ITEM, "path": PAGE}, {**ITEM, "state": "all"}, {**ITEM, "window_days": 7},
    {**SETTINGS, "path": PAGE}, {**SETTINGS, "family": "oak"}, {**SETTINGS, "ref": "evermatter://review/a1"},
    {**SETTINGS, "window_days": 0}, {**SETTINGS, "window_days": "7"},
], ids=["no Source", "an empty list", "a topic", "a page", "a family", "a window", "a place to go on", "a limit",
        "every check", "no check", "a check without a list", "a number for a check", "an unknown check", "both checks of copies",
        "an unknown detail", "fewer samples than none", "a switch for a number", "an audit of a page", "an audit of a family",
        "an audit with a window", "an audit that goes on", "an audit with a state", "no item", "an empty reference", "an item with a page",
        "an item with a state", "an item with a window", "the settings with a page", "the settings of a family",
        "the settings with a reference", "a window of no day", "a window as a text"])
def test_a_review_that_python_words_or_turns_away_never_reaches_the_engine(look, arguments):
    """Catches an argument that Python refuses, or resolves to a page first, and that the door leaves out of the question."""
    for asked in (arguments, every(**arguments)):
        assert look("review_memory", asked, {})[0] == "args_unported"
    assert look.frames == []


@pytest.mark.parametrize(("asked", "sent"), [
    (AUDIT, {"categories": AUDIT["categories"]}),
    ({**AUDIT, "categories": ["index_drift", "index_drift"]}, {"categories": ["index_drift", "index_drift"]}),
    ({**AUDIT, "detail": "full", "legacy_sample_limit": 3},
     {"categories": AUDIT["categories"], "detail": "full", "legacy_sample_limit": 3}),
    ({**AUDIT, "categories": [audit.DUPLICATE_CATEGORIES[0]]}, {"categories": [audit.DUPLICATE_CATEGORIES[0]]}),
], ids=["two groups", "a check that is named twice", "the whole report", "one check of copies"])
def test_an_audit_is_asked_for_with_its_three_arguments(look, asked, sent):
    """Catches an audit that goes to the engine with the mode or a default of the tool, or as a review."""
    # ``maintain_memory`` audits where nobody names a mode.
    bare = {name: value for name, value in asked.items() if name != "mode"}
    for command, given in (("review_memory", asked), ("review_memory", every(**asked)), ("maintain_memory", asked),
                           ("maintain_memory", bare), ("maintain_memory", every("maintain_memory", **bare))):
        assert look(command, given, audited(finding(PAGE)), [{"path": PAGE}])[:2] == ("served", audited(finding(PAGE)))
        frame = look.frames[-1]
        assert (frame["operation"], frame["args"]) == ("audit", sent)
        assert set(frame["state"]) == {"read", "audit"}


def test_every_category_of_each_group_is_one_that_the_door_asks_for(look):
    """Catches a second list of the categories, which a later group would have to be entered in."""
    served = read_engine_audit_state.served_categories()
    assert {"index_drift", "unfinished_experiments", "relation_registry", "corpus_contradictions"} <= served
    for category in sorted(served):
        assert look("review_memory", {"mode": "audit", "categories": [category]}, audited())[0] == "served", category


@pytest.mark.parametrize(("categories", "state", "files", "searches"), [
    (["index_drift"], {"indexes": {"files": {"one": "copies.sqlite", "two": "originals/table.sqlite"}, "isolation": {
        "vectors": "vectors.sqlite", "claims": "claims.sqlite", "deferred": None, "images": "images.sqlite", "budget": 9}}},
     ["copies.sqlite", "originals/table.sqlite", "vectors.sqlite", "claims.sqlite", "images.sqlite"], False),
    (["owner_identity"], {"links": {"owner": {"file": "catalogue.sqlite"}}}, ["catalogue.sqlite"], False),
    (["relation_registry"], {"fields": {"owner": None}}, [], True),
    (["relation_debt"], {"fields": {"owner": None}}, [], True),
    (["owner_relation_missing"], {"fields": {"owner": {"catalogue": "catalogue.sqlite"}}}, ["catalogue.sqlite"], True),
    (["corpus_contradictions"], {"contradictions": {}}, [], True),
    (["name_drift"], {"pages": {"names": {"batch": 1}}}, [], True),
    (["note_cohesion"], {"pages": {"names": None}}, [], False),
], ids=["the indexes", "the owner's page", "the relations", "pages without one", "the owner's relations", "contradictions", "names", "one page alone"])
def test_an_audit_gets_the_files_and_the_search_that_its_checks_read(  # noqa: PLR0913
        look, vault, monkeypatch, categories, state, files, searches):
    """Catches a check that the engine is asked for without a file that it opens, which it then refuses, or without what a
    search reads."""
    monkeypatch.setattr(read_engine_audit_state, "audit_frame_state", lambda _root, _categories: state)
    monkeypatch.setattr(read_door_search, "frame_state", lambda _root: ({"of": "search"}, ["search.sqlite"]))
    store = connection.store_path(vault)
    store.parent.mkdir(parents=True, exist_ok=True)
    known = {"copies.sqlite", "originals/table.sqlite", "vectors.sqlite", "claims.sqlite", "images.sqlite", "catalogue.sqlite", "search.sqlite"}
    (store.parent / "originals").mkdir()
    for name in known:
        (store.parent / name).write_bytes(b"rows")
    assert look("review_memory", {"mode": "audit", "categories": categories}, audited())[0] == "served"
    frame = look.frames[-1]
    assert known & set(frame["store"]["files"]) == {*files, *(["search.sqlite"] if searches else [])}
    assert set(frame["state"]) == {"read", "audit", *(["search"] if searches else [])}


def test_a_registry_that_moves_under_an_audit_passes_by_its_name(look, monkeypatch):
    """Catches an audit that ends as a fault of the door while a registry is saved."""
    def moved(_root, _categories):
        raise read_engine_audit_fields_state.RegistryMoved("it changed")
    monkeypatch.setattr(read_engine_audit_state, "audit_frame_state", moved)
    assert look("review_memory", AUDIT, {})[0] == "vocabulary_moved" and look.frames == []


def test_an_audit_is_told_of_the_budget_that_its_request_has(vault):
    """Catches a report without the coverage of its checks: Python adds it where the request has a budget, as each public
    call has and a call of the command line has not."""
    asked = "audit", {"categories": ["unfinished_experiments"]}, vault
    assert read_door_lookups.frame_state(*asked)[0]["audit"]["common"]["budgeted"] is False
    with command_surface.mcp_request_context("a1", tool="review_memory", arguments=AUDIT):
        assert read_door_lookups.frame_state(*asked)[0]["audit"]["common"]["budgeted"] is True


def choices(name: str) -> set:
    """The words that ``maintain_memory`` takes for this argument, from its own signature."""
    def words(hint) -> set:
        return {word for part in typing.get_args(hint) for word in (words(part) or {part})} - {type(None)}

    return words(typing.get_type_hints(commands.op_maintain_memory)[name])


#: What the flags of a mode can say: that it writes, that it only plans, and nothing.
FLAGS = [{}, *({flag: value} for flag in ("dry_run", "apply") for value in (True, False))]


@pytest.fixture
def unasked(look, monkeypatch):
    """The way of a call that must be known before a slot, the read gate and the engine are asked."""
    def never(*_what, **_how):
        raise AssertionError("known before a slot, the gate and the engine are asked")

    monkeypatch.setattr(read_door_serve, "_slot", never)

    def way(arguments: dict) -> str:
        found = {look("maintain_memory", given, {})[0] for given in (arguments, every("maintain_memory", **arguments))}
        assert len(found) == 1 and look.frames == [], (arguments, found)
        return found.pop()

    return way


def test_no_mode_of_the_maintenance_but_the_audit_starts_work_in_the_door(unasked):
    """Catches a mode that writes or plans a write, today or in a later release, and that the engine is asked for."""
    command = next(one for one in commands.product_commands_for("mcp") if one.name == "maintain_memory")
    ways = {}
    for mode in sorted(choices("mode") - {"audit", "curation"}):
        for flags in FLAGS:
            asked = {"mode": mode, "categories": AUDIT["categories"], **flags}
            read = commands.invocation_is_read_only(command, asked)
            ways[mode, *flags.items()] = unasked(asked)
            assert ways[mode, *flags.items()] == ("args_unported" if read else "not_a_read"), asked
    assert ways["fix", ("dry_run", False)] == ways["held-resolve",] == ways["maintenance-job-cancel",] == "not_a_read"
    assert ways["fix",] == ways["maintenance-job",] == "args_unported"


def test_only_the_actions_of_a_curation_that_read_start_work_in_the_door(unasked, look):
    """Catches an action that writes, today or in a later release, and that the engine is asked for."""
    reads = {"work-item": WORK, "status": RUN, "preview": PLAN}
    assert reads.keys() == curation.READ_ONLY_ACTIONS == read_door_lookups._CURATED.keys()
    writes = choices("curation_action") - reads.keys()
    assert {"apply", "resume", "propose", "revert"} <= writes
    for action in writes:
        for flags in FLAGS:
            assert unasked({"mode": "curation", "curation_action": action, "run_id": RUN["run_id"], **flags}) == "not_a_read", action
    for asked in ({"mode": "curation"}, {**RUN, "curation_action": "sharpen"}, {**RUN, "curation_action": None}):
        assert unasked(asked) == "not_a_read"


@pytest.mark.parametrize("asked", [
    *({name: value for name, value in one.items() if name != "run_id"} for one in (RUN, PLAN)),
    *({**one, "run_id": run} for one in (RUN, PLAN) for run in ("cur-1", "", "../runs", RUN["run_id"] + "\n", RUN["run_id"].upper(), 7)),
    {**WORK, "paths": []}, {**WORK, "paths": None}, {**WORK, "paths": [PAGE] * 13}, {**WORK, "refs": ["a"] * 12}, {**WORK, "paths": [7]},
    {**WORK, "paths": PAGE}, *({**one, **more} for one in (WORK, RUN, PLAN) for more in (
        {"review_ref": "a1"}, {"hydration_recheck": 1}, {"plan_id": "a"}, {"why": "It is time."}, {"dry_run": True}, {"detail": "full"},
        {"categories": []}, {"expected_plan_fingerprint": "a"}, {"cursor": "a"}, {"vocabulary_ref": "a1"}, {"path": PAGE})),
    {**WORK, "run_id": RUN["run_id"]}, {**RUN, "paths": [PAGE]}, {**PLAN, "refs": []}], ids=str)
def test_a_read_of_a_curation_that_python_words_never_reaches_the_engine(unasked, asked):
    """Catches a run that is none, or an argument of another action, that waits for the engine's refusal."""
    assert unasked(asked) == "args_unported"


@pytest.mark.parametrize(("asked", "reply"), [
    (WORK, lambda: opened(PAGE)), ({"mode": "curation", "curation_action": "work-item", "refs": ["evermatter://memory/a1"]}, lambda: opened(PAGE)),
    ({**WORK, "refs": ["a"] * 11}, lambda: opened(PAGE)), (RUN, lambda: advanced(PAGE)), (PLAN, lambda: every_step(PAGE, PAGE)),
    (PLAN, lambda: summed(PAGE, PAGE)),
], ids=["a page", "a reference", "as many as there can be", "a run", "a plan", "a derived plan"])
def test_a_read_of_a_curation_is_an_operation_of_its_own(look, asked, reply):
    """Catches a read of a curation that the engine is asked for without its mode, with a default of the tool, or without its
    state."""
    for given in (asked, every("maintain_memory", **asked)):
        assert look("maintain_memory", given, reply(), [{"path": PAGE}])[:2] == ("served", reply())
        frame = look.frames[-1]
        assert (frame["operation"], frame["args"]) == ("curation", asked)
        assert set(frame["state"]) == {"read", "curation"} and frame["state"]["curation"] == {"of": "curation"}


def test_a_registry_that_moves_under_a_curation_passes_by_its_name(look, monkeypatch):
    """Catches a read of a curation that ends as a fault of the door while a vocabulary is saved."""
    def moved(_root):
        raise read_engine_search_state.OverlayMoved("it changed")

    monkeypatch.setattr(read_engine_curation_state, "curation_frame_state", moved)
    assert look("maintain_memory", RUN, {})[0] == "vocabulary_moved" and look.frames == []


def test_a_page_that_a_plan_will_make_is_told_from_one_that_is_only_named(look):
    """Catches a plan that never leaves because one of its pages is not there yet, and one that names a page of which the
    engine says nothing. The engine sends a record for each page that a plan names, with revision 0 where there is none."""
    to_come = f"{SHELF}/Leg vise.md"
    move = planned(step("move", {"old_path": PAGE, "new_path": to_come}, PAGE, to_come, destination=to_come))
    held = {"path": PAGE, "revision": 3}
    assert look("maintain_memory", PLAN, move, [held, {"path": to_come, "revision": 0}])[0] == "served"
    assert look("maintain_memory", PLAN, move, [held])[::2] == ("unrecorded", [])


@pytest.mark.parametrize("prepared", [
    {"renames": [[PAGE, PAGE, [".bak"]]]}, {"relations_left_out": [{"target": "Oak"}]}, {"rename_after": ["Oak"]}], ids=str)
def test_what_a_step_was_prepared_to_do_beyond_its_pages_is_the_workers(look, prepared):
    """Catches the rest of the name of a file beside a moved page, which has no record, or an edge that a step leaves out."""
    asked = "maintain_memory", PLAN
    assert look(*asked, planned(step("move", {}, PAGE, PAGE)), [{"path": PAGE}])[0] == "served", "control"
    assert look(*asked, planned(step("move", {}, PAGE, PAGE, **prepared)), [{"path": PAGE}])[::2] == ("unrecorded", [])


@pytest.mark.parametrize("file", [PAGE, OTHER])
def test_a_page_that_an_earlier_step_writes_first_needs_its_record(look, file):
    """Catches a page that stands in a reply as the name of a field."""
    one, binding = step("edit", {"path": PAGE}, PAGE, PAGE)
    way = look("maintain_memory", PLAN, planned((one, {**binding, "chained": {file: "s0"}})), [{"path": PAGE}])[0]
    assert way == ("served" if file == PAGE else "unrecorded")


@pytest.mark.parametrize("more", [
    {"categories": None}, {"categories": []}, {"categories": ["a check to come"]}, {"detail": "some"}, {"legacy_sample_limit": 51},
    {"run_id": "a1"}, {"curation_action": "status"}, {"dry_run": True}, {"rebuild_graph": True}, {"cursor": "a"}, {"path": PAGE},
    {"vocabulary_ref": "a1"}, {"exclude_groups": []}, {"acknowledge_skipped": False}, {"why": "It is time."}], ids=str)
def test_an_audit_with_what_only_another_mode_takes_is_the_workers(unasked, more):
    """Catches an argument that Python turns away before it comes to the mode, and that the engine never hears of."""
    asked = {"categories": AUDIT["categories"], **more}
    assert unasked(asked) == unasked({"mode": "audit", **asked}) == "args_unported"


@pytest.mark.parametrize("mode", ["sharpen", "", "Audit", None, 7])
def test_a_mode_that_there_is_not_asks_for_no_slot_and_no_engine(unasked, look, mode):
    """Catches a word that the registry of the modes does not know and that the door takes for an audit."""
    with pytest.raises(egress.SelectorCoverageError):
        unasked({**AUDIT, "mode": mode})
    assert look.frames == [] and look.attempts[-1].reason == "error" and not look.attempts[-1].served


@pytest.mark.parametrize(("asked", "sent"), [
    (SETTINGS, SETTINGS), ({**SETTINGS, "window_days": 7}, {**SETTINGS, "window_days": 7}), (ITEM, ITEM)],
    ids=["the settings", "a shorter window", "an item"])
def test_the_settings_and_an_item_are_reviews_with_the_state_of_their_own(look, vault, asked, sent):
    """Catches a review that the engine is asked for without its mode, its state or the worker's own file."""
    store = connection.store_path(vault)
    store.parent.mkdir(parents=True, exist_ok=True)
    (store.parent / "worker.sqlite").write_bytes(b"rows")
    reply, records = (reviewed(PAGE), [{"path": PAGE}]) if asked is ITEM else ({"note": "Oak."}, [])
    for given in (asked, every(**asked)):
        assert look("review_memory", given, reply, records)[0] == "served"
        frame = look.frames[-1]
        assert (frame["operation"], frame["args"]) == ("review", sent)
        assert frame["state"][asked["mode"]] == {"of": asked["mode"], "about": asked.get("ref")}
        assert set(frame["state"]) == {"read", asked["mode"]} and "worker.sqlite" in frame["store"]["files"]


@pytest.mark.parametrize("asked", [
    OPENED, PROPOSAL, {**OPENED, "expected_fingerprint": "f1"}, {**OPENED, **dict.fromkeys(LIMITS, 1)}, {**OPENED, "max_history": 0},
    {**PROPOSAL, "max_body_chars": 1, "max_related_pages": 1}, {"ref": OPENED["ref"].replace("evermatter", "exomem").upper()},
], ids=["a finding", "a proposal", "a fingerprint", "each limit", "no history", "the limits of a proposal", "another spelling"])
def test_a_context_is_a_review_with_a_mode_that_the_command_has_not(look, vault, asked):
    """Catches a context that the engine is asked for as an item, with a default of the tool, or without the worker's file."""
    store = connection.store_path(vault)
    store.parent.mkdir(parents=True, exist_ok=True)
    (store.parent / "worker.sqlite").write_bytes(b"rows")
    for given in (asked, every("review_item_context", **asked)):
        assert look("review_item_context", given, {"truncation": []}, [])[0] == "served"
        frame = look.frames[-1]
        assert (frame["operation"], frame["args"]) == ("review", {"mode": "item-context", **asked})
        assert frame["state"]["item-context"] == {"of": "item-context", "about": asked["ref"]}
        assert set(frame["state"]) == {"read", "item-context"} and "worker.sqlite" in frame["store"]["files"]


@pytest.mark.parametrize("asked", [
    {}, {"ref": ""}, {"ref": 7}, {"ref": "Oak"}, {"ref": "evermatter://review/a1"}, {"ref": f"evermatter://vault/{PAGE}"},
    *({"ref": f"evermatter://review/{kind}/{'a1' * 12}"} for kind in ("vocabulary", "adoption", "recent_promotions", "relation")),
    {"ref": "evermatter://review/upkeep/a1"}, {**OPENED, "continuation": "a"}, {**PROPOSAL, "continuation": "a"}, {**OPENED, "path": PAGE},
    {**OPENED, "expected_fingerprint": 7}, *({**OPENED, limit: value} for limit in LIMITS for value in (-1, None, "3", True, 2.5)),
    *({**PROPOSAL, limit: 1} for limit in LIMITS[2:])], ids=str)
def test_a_context_that_python_words_or_makes_never_reaches_the_engine(look, monkeypatch, asked):
    """Catches a reference of another kind of item, or a limit that is none, that waits for the engine's refusal."""
    def never(*_what, **_how):
        raise AssertionError("known before a slot, the gate and the engine are asked")

    monkeypatch.setattr(read_door_serve, "_slot", never)
    for given in (asked, every("review_item_context", **asked)):
        assert look("review_item_context", given, {})[0] == "args_unported"
    assert look.frames == []


def test_the_graph_that_moves_under_a_context_passes_by_its_name(look, monkeypatch):
    """Catches a context that ends as a fault of the door while a vocabulary is saved, or while the store is away."""
    for error, said in ((read_engine_search_state.OverlayMoved("it changed"), "vocabulary_moved"),
                        (connection.CollectionStoreError("STORE_AWAY", "no store"), "store_closed")):
        def moved(_root, _mode, _ref, error=error):
            raise error
        monkeypatch.setattr(read_engine_review_item_state, "frame_state", moved)
        assert look("review_item_context", OPENED, {})[0] == said and look.frames == []


@pytest.mark.parametrize("mode", LISTS)
def test_a_list_of_what_waits_for_a_review_is_the_workers_while_its_pass_is_unknown(look, vault, monkeypatch, mode):
    """Catches a list that the door makes anew, where the worker shows the findings of its last pass and says when that was.
    The state for the engine is there for the day on which the door can know it."""
    for more in ({}, {"limit": 3}, {"state": "all"}, {"categories": ["disconnected"]}, {"family": "oak"}, {"path": PAGE}):
        assert look("review_memory", {"mode": mode, **more}, ranked())[0] == "args_unported"
    assert look.frames == []
    monkeypatch.setattr(read_engine_queue_state, "queue_frame_state", lambda _root, asked: {"of": asked})
    monkeypatch.setattr(
        read_engine_audit_state, "audit_frame_state", lambda _root, categories, day: {"of": categories, "by": day})
    monkeypatch.setattr(read_door_search, "frame_state", lambda _root: ({"of": "search"}, ["search.sqlite"]))
    checks = {"relation-debt": ("relation_debt",), "contradiction": ("corpus_contradictions",)}.get(mode)
    audit_part = {"audit": {"of": checks, "by": dt.datetime.now(dt.UTC).date()}} if checks else {}
    assert read_door_lookups.frame_state("review", {"mode": mode}, vault) == (
        {"review": {"of": "review"}, "queue": {"of": mode}, "search": {"of": "search"}, **audit_part}, ["search.sqlite"])


REVIEWS = {
    "a finding": (AUDIT, lambda path: audited(finding(PAGE), finding(path))),
    "what a finding is about besides": (AUDIT, lambda path: audited(finding(PAGE, PAGE, path))),
    "a legacy sample": (AUDIT, lambda path: audited(legacy=(finding(PAGE), finding(path)))),
    "a page in what a check tells": (AUDIT, lambda path: audited(finding(PAGE, heads=[PAGE, path]))),
    "one of the copies": (AUDIT, lambda path: audited(finding(PAGE, members=[{"path": PAGE}, {"path": path, "lane": "Sources"}]))),
    "a member of a chain": (AUDIT, lambda path: audited(finding(PAGE, members=[PAGE, path]))),
    "a file that a skill links to": (AUDIT, lambda path: audited(finding(PAGE, **{"class": "broken_link", "target": path}))),
    "a page that tells of a name": (AUDIT, lambda path: audited(finding(PAGE, contexts=[{"path": path, "excerpt": "Oak."}]))),
    "an entity that a name could be": (AUDIT, lambda path: audited(finding(PAGE, resolution_candidates=[{"path": path, "title": "Oak"}]))),
    "an entity beside a name": (AUDIT, lambda path: audited(finding(PAGE, co_occurring_resolved_entities=[path]))),
    "a page that refers to a part": (AUDIT, lambda path: audited(finding(PAGE, referring_pages={"paths": [path], "total": 1}))),
    "a skill that is off": (AUDIT, lambda path: audited(metadata={"switched_off_skills": {"paths": [path]}})),
    "a collection without a plan": (AUDIT, lambda path: audited(metadata={"recurring_outcomes": {"unlinked": [{"collection": path}]}})),
    **{f"an item of {mode}": ({"mode": mode}, lambda path: ranked(reviewed(PAGE), reviewed(path))) for mode in LISTS},
    "what an item relates": ({"mode": "stale"}, lambda path: ranked(reviewed(PAGE, PAGE, path))),
    "what was made of a Source": (
        {"mode": "unprocessed-sources"}, lambda path: ranked(reviewed(PAGE, derivatives=[{"reference": "Oak", "path": path}]))),
    "what to do next": (
        {"mode": "activation"}, lambda path: ranked(reviewed(PAGE, next_actions=[{"tool": "read_memory", "args": {"path": path}}]))),
    "one item": (ITEM, lambda path: reviewed(path)),
    "what one item relates": (ITEM, lambda path: reviewed(PAGE, PAGE, path)),
}


@pytest.mark.parametrize("kind", REVIEWS)
def test_a_page_that_a_review_names_without_a_record_never_leaves(kind):
    """Catches a page in a report, a list or an item whose release nobody decided, and a field that a form lacks."""
    asked, reply = REVIEWS[kind]
    assert not read_door_names.unrecorded("review_memory", asked, reply(PAGE), [{"path": PAGE}]), "control"
    assert read_door_names.unrecorded("review_memory", asked, reply(OTHER), [{"path": PAGE}])


@pytest.mark.parametrize("place", ["", "Knowledge Base/", "/state/receipts/a1.json"], ids=["nothing", "a folder", "a receipt"])
def test_only_an_audit_may_name_a_place_that_is_no_page(place):
    """Catches a finding about the whole vault that never leaves, and the same freedom in the reply of another review."""
    assert not read_door_names.unrecorded("review_memory", AUDIT, audited(finding(place, place)), [])
    for asked, reply in ((ITEM, reviewed(place)), ({"mode": "stale"}, ranked(reviewed(place)))):
        # Nobody has to decide on an empty text.
        assert read_door_names.unrecorded("review_memory", asked, reply, []) is bool(place)


def test_the_word_that_a_broken_chain_has_is_its_pages_own():
    """Catches a finding that never leaves because the page wrote a name which leads nowhere."""
    told = audited(finding(PAGE, defect="dangling_pointer", pointer="supersedes", target="Old oak"))
    assert not read_door_names.unrecorded("review_memory", AUDIT, told, [{"path": PAGE}])


def test_links_are_what_the_connections_are_asked_for_without_an_operation(look):
    """Catches a call whose operation is the tool's own default, which the door leaves out of the frame: the engine would
    prepare a note. Also a default of this tool that is not the default of the function which answers."""
    defaults = read_door_serve._defaults("connect_memory")
    assert defaults["operation"] == "suggest-links"
    way, reply, _ = look("connect_memory", {**defaults, "path": PAGE}, suggested(OTHER), [{"path": OTHER}])
    assert (way, reply) == ("served", suggested(OTHER))
    assert look.frames[-1]["args"] == LINKS and look.frames[-1]["operation"] == "suggest"
    links = inspect.signature(commands.op_suggest_links).parameters
    assert {name: defaults[name] for name in ("limit", "scope")} == {name: links[name].default for name in ("limit", "scope")}


def test_what_a_lookup_cannot_be_served_for_is_known_before_the_engine_works(look, monkeypatch):
    """Catches a save, a contract or a list for review that waits for the engine's refusal, and a vault that moved while its state was
    read or whose store is away, which ends as a fault of the door."""
    assert look("connect_memory", {"operation": "accept-relation", "path": PAGE}, {})[0] == "not_a_read"
    assert look("manage_memory_file", {"operation": "create", "path": PAGE}, {})[0] == "not_a_read"
    assert look("schema_memory", {"operation": "inspect", "name": "plan"}, {})[0] == "args_unported", "a contract"
    assert look("schema_memory", {"operation": "infer", "subject": "relations"}, {})[0] == "args_unported"
    assert look("review_memory", {"mode": "stale"}, {})[0] == "args_unported"
    assert look("review_memory", {"mode": "contradiction"}, {})[0] == "args_unported"
    assert look("review_memory", {}, {})[0] == "args_unported", "without a mode it lists what needs attention"
    assert look.frames == []

    def fails(error):
        def state(_root):
            raise error
        return state

    monkeypatch.setattr(read_engine_connect_state, "connect_frame_state", fails(read_engine_search_state.OverlayMoved()))
    assert look("connect_memory", ENTITY, {})[0] == "vocabulary_moved"
    monkeypatch.setattr(read_engine_address_state, "address_frame_state", fails(connection.CollectionStoreError("STORE_AWAY", "no store")))
    assert look("inspect_source_url", URL, {})[0] == "store_closed"
    assert look.frames == []


@pytest.mark.parametrize(("command", "arguments", "reply", "records"), [
    ("browse_memory", BROWSE, listing((f"{SHELF}/tools", "directory")), []),
    ("browse_memory", BROWSE, {**listing(), "diagnostics": {"skipped_entries": [{"name": "a", "path": f"{SHELF}/a", "code": "GONE"}]}}, []),
    ("browse_memory", OVERVIEW, overview(), below("oak.md", "tools/saw.md")),
    ("connect_memory", INBOUND, {"target": "Oak", "inbound": [], "count": 0}, []),
    ("connect_memory", {"operation": "resolve-relation", "query": "holds", "path": PAGE, "target": "Oak"},
     {"candidates": [{"key": "part_of"}], "context": {"path": PAGE, "target": "Oak"}}, []),
    ("inspect_source_url", URL, {"state": "none", "url": URL["url"], "sources": [], "count": 0}, []),
    ("connect_memory", LINKS, [], []),
    ("review_memory", {"mode": "evolution", "query": "oak"}, {"query": "oak", "timelines": [], "truncation": []}, []),
    ("review_memory", TAGS, tagged(), []),
    ("review_memory", UPKEEP, proposed(), []),
    ("connect_memory", GRAPH, graph(node(OTHER), node(f"{SHELF}/gone.md", placeholder=True), edges=(edge(OTHER, f"{SHELF}/gone.md"),)),
     [{"path": OTHER}]),
    ("connect_memory", GRAPH, graph(node(OTHER, origin="semantic_block", owner="Oak")), [{"path": OTHER}]),
    ("connect_memory", {"operation": "suggest-relations", "draft_title": "Elm"}, related(OTHER, "draft:Elm"), [{"path": OTHER}]),
    ("manage_memory_file", FILES, listing((f"{SHELF}/tools", "directory")), []),
    ("manage_memory_file", TRASH, trash(), []),
    ("manage_memory_file", TRASH, trash(thrown("directory")), BINNED[1:]),
    ("manage_memory_file", TRASH, trash(thrown(original="")), BINNED),
    ("review_memory", HELD, waiting(), []),
    ("schema_memory", REGISTRY, registry(), []),
    ("schema_memory", VERSIONS, versions(), []),
    ("viewer_map", MAP, drawn(), []),
    ("review_memory", AUDIT, audited(finding("Knowledge Base/")), []),
    ("review_memory", SETTINGS, {"dispositions": [], "effect": {"families": {}}, "note": "Oak."}, []),
], ids=["a folder", "a file that no process could open", "an overview", "no link", "no page", "no Source", "no link to suggest",
        "no history", "no tag", "no proposal", "a link to nothing", "a field that an author gave a block", "a draft", "a folder of files",
        "an empty trash", "a folder in the trash", "a file from nowhere", "no held file", "a registry", "no version", "an empty map",
        "a finding about the vault", "the settings of the review"])
def test_what_is_of_no_single_page_leaves_while_the_governance_stands(look, vault, command, arguments, reply, records):
    """Catches a folder, a count or "there is none" that the door hands back because no record stands for it, and one that
    it lets go under a policy which changed after the frame was built."""
    way, served, _ = look(command, arguments, reply, records)
    assert (way, served) == ("served", reply)
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    # The trash holds the records of its files, and a policy lets none of them go.
    said = "withheld" if records and arguments is TRASH else "governance_moved"
    assert look(command, arguments, reply, records, meanwhile=deny)[::2] == (said, [])


@pytest.mark.parametrize(("command", "arguments", "reply", "intents"), [
    ("read_memory", {"path": OTHER}, {"path": OTHER, "body": "# Deploy", "cited_by": {"state": "ready", "items": [], "count": 7}}, ()),
    ("ask_memory", QUERY, {"user_summary": "Found 1 match.", "hits": [{"path": OTHER, "title": "Deploy"}]}, (logged([OTHER]),)),
    ("connect_memory", {"operation": "inbound-links", "target": "Deploy"}, {"target": OTHER, "inbound": [], "count": 0}, ()),
    ("browse_memory", {"path": SHELF, "mode": "list"}, {**listing((OTHER, "file")), "truncated": True, "next_cursor": "1"}, ()),
    ("connect_memory", {**LINKS, "limit": 1}, suggested(OTHER), ()),
    ("review_memory", {"mode": "evolution", "query": "oak", "limit": 1}, history(OTHER), ()),
    ("compile_source", NOTE, prepared([OTHER], []), ()),
    ("connect_memory", {"operation": "graph-context", "path": OTHER}, graph(node(OTHER)), ()),
    ("schema_memory", REGISTRY, registry(), ()),
    ("viewer_map", MAP, drawn(OTHER), ()),
    ("review_memory", AUDIT, audited(finding(OTHER)), ()),
    ("review_memory", ITEM, reviewed(OTHER), ()),
], ids=["a count beside the listed rows", "a place in a ranking", "another page of the name", "a file after the cut",
        "a better link", "a longer history", "a page that a note leaves out", "a graph that was cut", "a relation that is counted",
        "a page that is not drawn", "a page without a finding", "a page that an item was checked against"])
def test_a_page_that_only_decided_a_reply_holds_it_back_once_it_is_withheld(
        look, vault, monkeypatch, command, arguments, reply, intents):
    """Catches a reply that a page decided which it does not show. No record names that page. The page that the reply shows
    may still leave under the new policy, so only the comparison of the governance can hold the reply back."""
    monkeypatch.setenv(SWITCH + command.upper(), "on")
    asked = command, arguments, reply, [{"path": OTHER}]
    assert look(*asked, intents=intents)[0] == "served"
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert look(*asked, intents=intents, meanwhile=deny)[::2] == ("governance_moved", [])
    assert look(*asked, intents=intents)[0] == "served", "control: the page that it shows is not withheld"


@pytest.mark.parametrize(("command", "arguments", "reply", "records"), [
    ("browse_memory", BROWSE, listing((f"{SHELF}/tools", "directory"), (PAGE, "file")), [{"path": OTHER}]),
    ("browse_memory", OVERVIEW, overview(), below("oak.md")),
    ("browse_memory", OVERVIEW, overview(), below("oak.md", "saw.md")),
    ("browse_memory", OVERVIEW, overview(largest=[{"path": "tools/elm.pdf", "bytes": 9}]), below("oak.md", "tools/saw.md")),
    ("browse_memory", OVERVIEW, overview(oldest_unmodified=[{"path": "yew.md"}]), below("oak.md", "tools/saw.md")),
    ("browse_memory", OVERVIEW, overview(junk={"zero_byte": ["ash.md"], "sync_conflicts": []}), below("oak.md", "tools/saw.md")),
    ("query_dataset", {"path": TABLE}, {"path": TABLE, "rows": [{"path": "a"}]}, [{"path": "a"}]),
    ("connect_memory", INBOUND, {"target": PAGE, "inbound": [{"path": OTHER}], "count": 1}, [{"path": PAGE}]),
    ("connect_memory", INBOUND, {"inbound": [], "derived_mentions": {"mentions": [{"path": OTHER}]}}, []),
    ("connect_memory", ENTITY, {"status": "candidate", "candidates": [{"path": OTHER}]}, []),
    ("connect_memory", {"operation": "resolve-relation", "query": "holds"},
     {"unregistered_pressure": [{"count": 1, "examples": [{"path": OTHER, "anchor": None}]}]}, []),
    ("inspect_source_url", URL, {"state": "found", "sources": [{"path": OTHER}], "count": 1}, []),
    ("inspect_source_url", URL, {"state": "found", "sources": [], "same_bytes": {"path": OTHER}}, []),
    ("connect_memory", LINKS, suggested(PAGE, OTHER), [{"path": PAGE}]),
    ("review_memory", CHANGED, history(OTHER, PAGE), [{"path": PAGE}]),
    ("review_memory", CHANGED, {**history(PAGE), "target_path": OTHER}, [{"path": PAGE}]),
    ("review_memory", CHANGED, {"target_path": PAGE, "timelines": [], "truncation": []}, []),
    ("review_memory", CHANGED, {"target_path": PAGE, "timelines": [{**history(PAGE)["timelines"][0], "chain_id": OTHER}]}, [{"path": PAGE}]),
    ("review_memory", CHANGED, {"target_path": PAGE, "timelines": [{**history(PAGE)["timelines"][0], "topic_anchor": OTHER}]}, [{"path": PAGE}]),
    ("review_memory", TAGS, tagged(PAGE, OTHER), [{"path": PAGE}]),
    ("review_memory", UPKEEP, proposed(PAGE, OTHER), [{"path": PAGE}]),
    ("connect_memory", INBOUND, {"target": OTHER, "inbound": [], "count": 0}, []),
    ("connect_memory", INBOUND, {"target": "Oak", "derived_mentions": {"mentions": [], "continuation": OTHER}}, []),
    ("connect_memory", {"operation": "resolve-relation", "query": "holds", "path": PAGE}, {"context": {"path": OTHER}}, []),
    ("compile_source", NOTE, prepared([PAGE], [], semantic_compilation={"full_source_reads": [{"args": {"path": OTHER}}]}), [{"path": PAGE}]),
    ("compile_source", NOTE, prepared([PAGE], [], semantic_compilation={"preparation_route": {"args": {"sources": [OTHER]}}}),
     [{"path": PAGE}]),
    ("compile_source", NOTE, prepared([PAGE], [OTHER]), [{"path": PAGE}]),
    ("review_memory", PREPARED, prepared([PAGE], [OTHER]), [{"path": PAGE}]),
    ("compile_source", NOTE, prepared([PAGE], [], suggested_sources=[OTHER.removesuffix(".md")]), [{"path": PAGE}]),
    ("compile_source", NOTE, prepared([OTHER], [PAGE], suggested_sources=[]), [{"path": PAGE}]),
    ("connect_memory", CONTEXT, {"available": True, "documents": [{"path": PAGE}], "neighborhood": [{"path": OTHER}]}, [{"path": PAGE}]),
    ("connect_memory", GRAPH, graph(node(PAGE), node(OTHER)), [{"path": PAGE}]),
    ("connect_memory", GRAPH, graph(node(PAGE), edges=({"edge_key": "a", "source_path": OTHER},)), [{"path": PAGE}]),
    ("connect_memory", RELATIONS, related(OTHER), [{"path": PAGE}]),
    ("connect_memory", RELATIONS, related(PAGE, OTHER), [{"path": PAGE}]),
    ("connect_memory", RELATIONS, related(PAGE, shared_source=OTHER), [{"path": PAGE}]),
    ("review_memory", HELD, waiting(PAGE, OTHER), [{"path": PAGE}]),
    ("manage_memory_file", FILES, listing((PAGE, "file"), (OTHER, "file")), [{"path": PAGE}]),
    ("manage_memory_file", TRASH, trash(thrown()), BINNED),
    ("manage_memory_file", TRASH, trash(thrown()), [{"path": PAGE}, BINNED[0]]),
    ("manage_memory_file", TRASH, trash(thrown()), [{"path": PAGE}, BINNED[1]]),
    ("manage_memory_file", TRASH, trash(notes=(OTHER,)), []),
    ("manage_memory_file", TRASH, trash(files=(OTHER,)), []),
    ("schema_memory", VERSIONS, versions(PAGE, OTHER), [{"path": PAGE}]),
    ("viewer_map", MAP, drawn(PAGE, OTHER), [{"path": PAGE}]),
    ("viewer_map", MAP, drawn(PAGE, edges=({"edge_key": "a", "source_path": OTHER},)), [{"path": PAGE}]),
    ("viewer_map", MAP, drawn(PAGE, edges=(edge(PAGE, OTHER),)), [{"path": PAGE}]),
    ("connect_memory", GRAPH, graph(node(PAGE), edges=(edge(PAGE, OTHER),)), [{"path": PAGE}]),
    ("connect_memory", GRAPH, graph(node(PAGE), node(OTHER, placeholder=False)), [{"path": PAGE}]),
    ("connect_memory", GRAPH, graph(node(PAGE, origin="file", owner="Oak")), [{"path": PAGE}]),
    ("connect_memory", CONTEXT, graph(node(PAGE), claims={OTHER: {}}), [{"path": PAGE}]),
    ("connect_memory", CONTEXT, graph(node(PAGE), semantic_blocks={OTHER: []}), [{"path": PAGE}]),
    ("connect_memory", CONTEXT, graph(node(PAGE), history={OTHER: []}), [{"path": PAGE}]),
    ("connect_memory", CONTEXT, graph(node(PAGE), neighborhood=[{"path": PAGE, "referenced_by": [OTHER]}]), [{"path": PAGE}]),
    ("connect_memory", RELATIONS, related(PAGE, matches=[{"target": OTHER}]), [{"path": PAGE}]),
    ("manage_memory_file", TRASH, trash(thrown("a kind to come")), BINNED[1:]),
], ids=["a file", "a sample", "a sample of another folder", "the largest", "the oldest", "an empty file", "a dataset", "a link",
        "a mention", "an entity", "an example", "a Source", "the same bytes", "a link to suggest", "an earlier version",
        "the page of a history", "a page without a history", "the head of a chain", "the page that a topic was found by", "a tag", "a proposal",
        "the page that is linked to", "where to go on", "the page of a relation", "a Source to read whole",
        "a Source to prepare again", "a page to cite", "a page to cite in a review", "a Source of a note", "an excerpt", "a neighbour", "a place in a graph",
        "what states an edge", "a relation", "the start of a relation", "a shared Source", "a held file", "a listed file",
        "where a file was", "the note of a trashed file", "a trashed file", "a note alone", "a file alone", "a version",
        "a page of the map", "what states an edge of the map", "the end of an edge of the map", "the end of an edge",
        "a place that a page has", "a field that no author gave", "the claims of a page", "the blocks of a page",
        "the history of a page", "what a neighbour is linked from", "what two pages answer", "a thing of an unknown kind"])
def test_a_file_that_no_record_names_never_leaves(look, command, arguments, reply, records):
    """Catches a name that the engine shows and that nobody decided the release of."""
    assert look(command, arguments, reply, records)[::2] == ("unrecorded", [])


#: A reply of each kind, with the arguments that it answers and its records.
REPLIES = {
    "a list": ("browse_memory", BROWSE, listing((PAGE, "file")), [{"path": PAGE}]),
    "an overview": ("browse_memory", OVERVIEW, overview(tree=[
        {"path": "", "depth": 0, "name_patterns": [{"pattern": "plank N.md", "count": 2}], "sample_names": ["oak.md"]},
        {"path": "tools", "depth": 1, "sample_names": ["saw.md"]}]), below("oak.md", "tools/saw.md")),
    "a dataset": ("query_dataset", {"path": TABLE}, {"path": TABLE, "provenance": {"size": 9}}, [{"path": TABLE, "whole": True}]),
    "links to a page": ("connect_memory", INBOUND, {"target": PAGE, "inbound": [{"path": PAGE}], "derived_mentions": {
        "mentions": [{"path": PAGE}]}}, [{"path": PAGE}]),
    "an entity": ("connect_memory", ENTITY, {"candidates": [{"path": PAGE}]}, [{"path": PAGE}]),
    "a relation": ("connect_memory", {"operation": "resolve-relation", "query": "holds"}, {"unregistered_pressure": [{
        "raw_relation": "holds", "examples": [{"path": PAGE}]}], "extensions": {"total": 1}, "context": {"path": None}}, [{"path": PAGE}]),
    "links to suggest": ("connect_memory", LINKS, suggested(PAGE), [{"path": PAGE}]),
    "an address": ("inspect_source_url", URL, {"sources": [{"path": PAGE}], "same_bytes": {"path": PAGE}}, [{"path": PAGE}]),
    "a history": ("review_memory", CHANGED, history(PAGE), [{"path": PAGE}]),
    "tags": ("review_memory", TAGS, {"findings": tagged(PAGE)["findings"]}, [{"path": PAGE}]),
    "a note to prepare": ("compile_source", NOTE, prepared([PAGE], [PAGE]), [{"path": PAGE}]),
    "a note to prepare, as a review": ("review_memory", PREPARED, prepared([PAGE], [PAGE]), [{"path": PAGE}]),
    "what stands around a page": ("connect_memory", CONTEXT, graph(
        node(PAGE, origin="file"), edges=({**edge(PAGE, PAGE), "metadata": {"line": "- holds [[Oak]]"}},),
        documents=[{"path": PAGE, "title": "Oak", "body": "Oak."}], claims={PAGE: {"title": "Oak", "sections": ["Use"]}},
        semantic_blocks={PAGE: [{"type": "risk", "metadata": {"owner": "Oak"}, "relations": [{"kind": "holds", "target": "[[Oak]]"}]}]},
        provenance=[{"path": PAGE, "sources": ["Oak"]}], supersession=[{"path": PAGE, "supersedes": ["Old oak"]}],
        history={PAGE: [{"date": "2026-02-01", "op": "edit", "summary": "Oak."}]},
        neighborhood=[{"path": PAGE, "title": "Oak", "referenced_by": [PAGE]}]), [{"path": PAGE}]),
    "relations to suggest": ("connect_memory", RELATIONS, related(
        PAGE, shared_source=PAGE, units=[{"anchor": "Oak"}], matches=[{"question": "Oak?", "target": PAGE}]), [{"path": PAGE}]),
    "files": ("manage_memory_file", FILES, listing((PAGE, "file")), [{"path": PAGE}]),
    "the trash": ("manage_memory_file", TRASH, trash(thrown(), notes=(PAGE,), files=(PAGE,)), [{"path": PAGE}, *BINNED]),
    "held files": ("review_memory", HELD, waiting(PAGE), [{"path": PAGE}]),
    "a registry": ("schema_memory", REGISTRY, registry(), []),
    "its versions": ("schema_memory", VERSIONS, versions(PAGE), [{"path": PAGE}]),
    "the map": ("viewer_map", MAP, {**drawn(PAGE, edges=({**edge(PAGE, PAGE), "relation_identity": {"instance": "core"}},)),
                                    "vocabulary": [{"family": "link"}], "truncation": [{"stage": "nodes", "limit": 9}]}, [{"path": PAGE}]),
    "an audit": ("review_memory", AUDIT, audited(
        finding(PAGE, PAGE, heads=[PAGE], members=[{"path": PAGE, "lane": "Sources"}]), legacy=(finding(PAGE),),
        metadata={"switched_off_skills": {"paths": [PAGE]}, "duplicates": {"content": {"spanning": {"verified": "re-hashed"}}}}),
        [{"path": PAGE}]),
    "what a finding rests on": ("review_item_context", OPENED, resting(PAGE, PAGE), [{"path": PAGE}]),
    "what a proposal rests on": ("review_item_context", PROPOSAL, two_sides(PAGE, PAGE), [{"path": PAGE}]),
    "an audit of the maintenance": ("maintain_memory", {"categories": AUDIT["categories"]}, audited(finding(PAGE, PAGE)), [{"path": PAGE}]),
    "the pages for a plan": ("maintain_memory", WORK, opened(PAGE), [{"path": PAGE}]),
    "a run": ("maintain_memory", RUN, advanced(PAGE), [{"path": PAGE}]),
    "a plan": ("maintain_memory", PLAN, every_step(PAGE, PAGE), [{"path": PAGE}]),
    "a derived plan": ("maintain_memory", PLAN, summed(PAGE, PAGE), [{"path": PAGE}]),
    "an item": ("review_memory", ITEM, {**reviewed(PAGE, PAGE), "state_detail": {"action": "snooze"}}, [{"path": PAGE}]),
    "an item of two pages that contradict": ("review_memory", ITEM, disputed(PAGE, PAGE), [{"path": PAGE}]),
    "an item of the worker": ("review_memory", ITEM, {"mode": "item", "mutated": False, "item": proposed(PAGE)["items"][0]},
                              [{"path": PAGE}]),
}
#: The parts of a reply whose fields are the owner's own, or came from the worker with the request.
OPEN = {"tags": {"findings.tags"}, "what stands around a page": {"semantic_blocks.*.metadata"},
        "a registry": {"entries", "findings", "save"}, "the map": {"snapshot"},
        "an item of the worker": {"item.route.args.operation", "item.context_route", "item.dispose"},
        "what a proposal rests on": {"item.route.args.operation", "item.context_route", "item.dispose", "route.args.operation"},
        "the pages for a plan": {"registry_ids", "step_schemas"}, "a derived plan": {"summary.by_kind"},
        # The names of these are the owner's fields and projects.
        "a plan": {"actions.args.fields", "actions.args.project_folders"}}
#: The parts of a context whose keys are pages.
BY_PAGE = {"claims", "semantic_blocks", "history"}


def with_a_field(part: object, value: object, closed: set[str], place: str = ""):
    """A copy of this part of a reply for each entry in it, where that entry has one field more, which nobody declared."""
    if isinstance(part, dict):
        if place not in BY_PAGE:
            yield {**part, "nobody_declared": value}
        for field, held in part.items():
            within = f"{place}.{'*' if place in BY_PAGE else field}".removeprefix(".")
            if within not in closed:
                yield from ({**part, field: more} for more in with_a_field(held, value, closed, within))
    elif isinstance(part, list):
        for at, held in enumerate(part):
            yield from ([*part[:at], more, *part[at + 1:]] for more in with_a_field(held, value, closed, place))


@pytest.mark.parametrize("kind", REPLIES)
def test_a_text_in_a_field_that_nobody_declared_never_leaves(look, kind):
    """Catches a field that the engine adds to a reply, that names a page, and that the door does not know. A number in such
    a field names nothing, so the reply leaves."""
    command, arguments, reply, records = REPLIES[kind]
    assert look(command, arguments, reply, records)[0] == "served", "control"
    for value in (OTHER, "Oak", [OTHER], {"path": OTHER}, [{"target": "Oak"}]):
        more = list(with_a_field(reply, value, OPEN.get(kind, set())))
        assert more and [look(command, arguments, one, records)[::2] for one in more] == [("unrecorded", [])] * len(more)
    more = list(with_a_field(reply, 7, OPEN.get(kind, set())))
    assert [look(command, arguments, one, records)[0] for one in more] == ["served"] * len(more)


def paths_in(part: object, place: tuple = ()):
    """Where a reply names ``OTHER``."""
    if isinstance(part, (dict, list)):
        for key, value in part.items() if isinstance(part, dict) else enumerate(part):
            yield from paths_in(value, (*place, key))
    elif part in (OTHER, f"file:{OTHER}"):
        yield place


def without(part: object, place: tuple) -> object:
    """This reply with ``PAGE`` for the ``OTHER`` page in this ``place``."""
    if not place:
        return part.replace(OTHER, PAGE)
    copy = part.copy()
    copy[place[0]] = without(part[place[0]], place[1:])
    return copy


@pytest.mark.parametrize(("command", "asked", "named"), [
    ("review_item_context", OPENED, resting), ("review_item_context", PROPOSAL, two_sides), ("maintain_memory", WORK, opened),
    ("maintain_memory", RUN, advanced), ("maintain_memory", PLAN, every_step), ("maintain_memory", PLAN, summed),
], ids=["a finding", "a proposal", "the pages for a plan", "a run", "a plan", "a derived plan"])
def test_each_page_that_a_context_or_a_curation_names_needs_its_record(look, command, asked, named):
    """Catches a field that names a page and that the form takes for words: each is tried alone."""
    for one, other in ((PAGE, OTHER), (OTHER, PAGE)):
        reply = named(one, other)
        places = list(paths_in(reply))
        assert places and look(command, asked, reply, [{"path": PAGE}, {"path": OTHER}])[0] == "served", "control"
        for kept in places:
            alone = reply
            for place in places:
                alone = alone if place == kept else without(alone, place)
            assert look(command, asked, alone, [{"path": PAGE}])[::2] == ("unrecorded", []), kept


def test_a_reply_without_a_form_is_the_workers():
    """Catches a lookup that the door offers before anybody said what its fields name."""
    asked = "connect_memory", {"operation": "an-operation-to-come"}
    assert read_door_names.unrecorded(*asked, {"note": "Oak"}, [{"path": PAGE}])
    assert not read_door_names.unrecorded(*asked, {"count": 0, "notes": []}, [])


def test_a_page_withheld_while_the_engine_looked_does_not_leave(look, vault):
    """Catches a listing whose files are decided by the state that the engine was sent."""
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    asked = (("browse_memory", BROWSE, listing((PAGE, "file"))), ("connect_memory", LINKS, suggested(PAGE)),
             ("review_memory", CHANGED, history(PAGE)), ("compile_source", NOTE, prepared([PAGE], [])),
             ("review_memory", PREPARED, prepared([PAGE], [])), ("review_memory", AUDIT, audited(finding(PAGE))),
             ("maintain_memory", AUDIT, audited(finding(PAGE))),
             ("review_memory", ITEM, reviewed(PAGE)), ("review_item_context", OPENED, resting(PAGE, PAGE)),
             ("review_item_context", PROPOSAL, two_sides(PAGE, PAGE)), ("maintain_memory", WORK, opened(PAGE)),
             ("maintain_memory", RUN, advanced(PAGE)), ("maintain_memory", PLAN, every_step(PAGE, PAGE)))
    assert [look(*shown, [{"path": PAGE}])[0] for shown in asked] == ["served"] * len(asked)
    assert look(*asked[0], [{"path": PAGE}], meanwhile=deny)[::2] == ("withheld", [])
    assert [look(*shown, [{"path": PAGE}])[::2] for shown in asked] == [("withheld", [])] * len(asked)


def test_the_whole_text_of_a_dataset_is_decided_and_a_list_is_not(look, monkeypatch):
    """Catches a dataset whose rows leave although the caller may only know that the file is there."""
    decided, among = [], egress.release_among

    def noted(root, paths, *, level, **how):
        paths = list(paths)
        decided.extend((path, level) for path in paths)
        return among(root, paths, level=level, **how)

    monkeypatch.setattr(egress, "release_among", noted)
    assert look("query_dataset", {"path": TABLE}, {"path": TABLE, "rows": []}, [{"path": TABLE, "whole": True}])[0] == "served"
    assert set(decided) == {(TABLE, egress.LEVEL_FULL)}
    decided.clear()
    assert look("browse_memory", BROWSE, listing((TABLE, "file")), [{"path": TABLE, "whole": False}])[0] == "served"
    assert set(decided) == {(TABLE, egress.RELEASE_FLOOR)}


# -- the shadow --------------------------------------------------------------------------------------------------------


COUNTED = overview()
RECOUNTED = overview(totals={"files": 3, "dirs": 1})
#: A folder that only the engine names.
FOUND = overview(tree=[*COUNTED["tree"], {"path": "hidden", "depth": 1, "sample_names": []}])
#: Why a command whose one read was not compared may not be turned on.
UNCOMPARED = f"too_many_not_compared: 1 of the 1 reads that the engine answered ({read_door_shadow.FILES_MOVED} 1)"


@pytest.fixture
def looked(halves, monkeypatch):  # noqa: F811
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "shadow")
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: ())
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({"read_page": "browse_memory"}))
    halves.upstream.advertise(None, DOOR.shadowed)
    return halves


@pytest.mark.parametrize(("door", "again", "counts", "blocks"), [
    ([RECOUNTED, COUNTED], (200, mcp(COUNTED)), {"same": 1}, None),
    ([RECOUNTED, RECOUNTED], (200, mcp(RECOUNTED)), {"same": 1}, None),
    ([RECOUNTED, RECOUNTED], (200, mcp(COUNTED)), {"differs": 1}, "$.reply.totals.files:value"),
    ([FOUND, FOUND], (200, mcp(COUNTED)), {"differs": 1}, "governance"),
    ([FOUND, COUNTED], (200, mcp(COUNTED)), {"same": 1}, None),
    ([RECOUNTED, None], (200, mcp(COUNTED)), {read_door_shadow.FILES_MOVED: 1}, UNCOMPARED),
    ([FOUND, FOUND], (500, b""), {read_door_shadow.FILES_MOVED: 1}, UNCOMPARED),
], ids=["a file that came", "a file that the worker sees next", "a wrong count", "a folder that only the engine names",
        "a folder that went", "no door the second time", "no worker the second time"])
def test_the_first_difference_of_a_lookup_is_read_once_more(looked, door, again, counts, blocks):
    """Catches a picture saved between two reads that counts as a fault of the engine or as a page that it gives away, and a
    count or a folder name that is wrong each time and passes as equal, or without a word."""
    def answer(attempt):
        attempt.command = "browse_memory"
        reply = door[len(looked.asked) - 1]
        return None if reply is None else mcp(reply)

    looked.answer, looked.again = answer, again
    asyncio.run(looked.read(mcp(COUNTED)))
    found = looked.counted("browse_memory")
    assert found["reads"] == 1 and len(looked.asked) == 2
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    named = [reason for reason in found["blocks_a_switch"] if not reason.startswith("not known yet")]
    assert blocks in named if blocks else named == [], found
    if blocks != "governance":
        assert "governance" not in named


def test_what_only_the_door_kept_back_of_a_lookup_counts_at_once(looked):
    """Catches a release that the worker made and the door refused, and that waits for a second look."""
    def kept_back(attempt):
        attempt.command, attempt.reason = "browse_memory", "withheld"
        attempt.kept_back = {read_door.mark({"kind": "withheld", "path": PAGE}): "withheld $.records[]"}

    looked.answer = kept_back
    asyncio.run(looked.read(mcp(COUNTED)))
    found = looked.counted("browse_memory")
    assert found["only_the_door_kept_back"] == 1 and found["blocks_a_switch"][0] == "governance" and len(looked.asked) == 1


@pytest.mark.parametrize(("second", "withdrawn"), [(COUNTED, []), (RECOUNTED, ["browse_memory"])], ids=["once", "twice"])
def test_a_served_lookup_that_differs_is_given_back_only_when_it_differs_again(on, monkeypatch, second, withdrawn):  # noqa: F811
    """Catches a command that goes back to the worker for a file that came between two reads, and a wrong count that is
    served on."""
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "browse_memory"}))

    waits = []

    def engine(attempt):
        attempt.command = "browse_memory"
        waits.append(attempt.repeat)
        return mcp(RECOUNTED if len(on.in_door) < 2 else second)

    async def scenario():
        async with on:
            on.engine = engine
            on.worker = lambda: mcp(COUNTED)
            assert await on.read(gets=RECOUNTED) == "served"
            return await on.compared("browse_memory")

    found = asyncio.run(scenario())
    assert list(DOOR.status()["withdrawn"]) == withdrawn and len(on.in_door) == 2
    assert (found["same"]["count"], found["differs"]["count"]) == ((0, 1) if withdrawn else (1, 0)), found
    assert waits == [False, True], "only the second look waits for a slot"


def test_a_served_lookup_that_nobody_could_compare_again_stays_a_difference(on, monkeypatch):  # noqa: F811
    """Catches a wrong reply that a caller has and that the status puts down to a file, because the worker had no answer
    the second time."""
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "browse_memory"}))

    def engine(attempt):
        attempt.command = "browse_memory"
        return mcp(FOUND)

    async def scenario():
        async with on:
            on.engine = engine
            on.worker = lambda: mcp(COUNTED) if len(on.in_worker) < 2 else b"no reply"
            assert await on.read(gets=FOUND) == "served"
            return await on.compared("browse_memory")

    found = asyncio.run(scenario())
    assert found["differs"]["count"] == 1 and found["not_compared"] == {} and len(on.in_door) == 2, found
    assert {"governance", read_door_shadow.FILES_MOVED} < set(found["classes"]["differs"])
    assert "governance" in found["blocks_a_switch"] and read_door_shadow.FILES_MOVED not in found["blocks_a_switch"]
    assert list(DOOR.status()["withdrawn"]) == [], "one look proves nothing, as for a page read"


def test_what_the_door_keeps_back_the_second_time_explains_no_wrong_reply(on, monkeypatch):  # noqa: F811
    """Catches a wrong reply that a caller has and that leaves the status, because the door handed the second one back with
    something that only it kept back. That says as little for the first reply as no second one."""
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "browse_memory"}))

    def engine(attempt):
        attempt.command = "browse_memory"
        if len(on.in_door) < 2:
            return mcp(RECOUNTED)
        attempt.reason, attempt.kept_back = "withheld", {read_door.mark({"kind": "withheld", "path": PAGE}): "withheld $.records[]"}
        return None

    async def scenario():
        async with on:
            on.engine, on.worker = engine, lambda: mcp(COUNTED)
            assert await on.read(gets=RECOUNTED) == "served"
            return await on.compared("browse_memory")

    found = asyncio.run(scenario())
    assert len(on.in_door) == 2 and found["differs"]["count"] == 1, found
    assert "$.reply.totals.files:value" in found["classes"]["differs"]


def held(size: int, *names: str, **more: object) -> dict:
    """An overview of a folder whose largest files, one or those of these ``names``, have this size."""
    return overview(totals={"files": 2, "dirs": 1, "bytes": size},
                    largest=[{"path": name, "bytes": size} for name in names or ("oak.md",)], **more)


#: An overview with a folder that only the engine names.
HIDDEN = [*COUNTED["tree"], {"path": "hidden", "depth": 1, "sample_names": []}]
#: The largest files of a folder before and after they changed places, so that both replies say something new.
THEN, NOW = ("oak.md", "saw.md"), ("saw.md", "oak.md")


@pytest.mark.parametrize(("door", "worker", "moves", "counts", "withdrawn"), [
    ([held(1), held(3)], [held(2), held(4)], False, {read_door_shadow.FILES_MOVED: 1}, False),
    ([held(1), held(4)], [held(2), held(3)], False, {read_door_shadow.FILES_MOVED: 1}, False),
    ([held(1), held(3)], [held(2), held(4)], True, {read_door_shadow.FILES_MOVED: 1}, False),
    ([held(1), held(2)], [held(2), held(2)], False, {"same": 1}, False),
    ([held(1), held(1)], [held(2), held(3)], False, {"differs": 1}, True),
    ([held(1), held(3)], [held(2), held(2)], False, {"differs": 1}, True),
    ([held(1, warnings=["x"]), held(3, warnings=["x"])], [held(2), held(4)], False, {"differs": 1}, True),
    ([held(1, tree=HIDDEN), held(3, tree=HIDDEN)], [held(2), held(4)], False, {"differs": 1}, True),
    ([held(1, *THEN, "unseen.md"), held(3, *NOW, "unseen.md")], [held(2, *THEN), held(4, *NOW)], False, {"differs": 1}, True),
    ([held(1, *THEN, "unseen.md"), held(3, *NOW)], [held(2, *THEN), held(4, *NOW)], False,
     {read_door_shadow.FILES_MOVED: 1}, False),
    ([held(1), held(3)], [held(2), b"no reply"], False, {"differs": 1}, False),
], ids=["written all the time", "the worker reads first", "beside commits", "written once", "an old size each time",
        "a size of the engine's own", "a warning that is wrong each time", "a folder that only the engine names each time",
        "a file that only the engine names each time, among files that change", "a file that only the engine names once",
        "no worker the second time"])
def test_a_folder_whose_files_change_all_the_time_is_not_compared(  # noqa: PLR0913
        on, monkeypatch, door, worker, moves, counts, withdrawn):  # noqa: F811
    """Catches a table in a folder that a device writes all the time and that takes every folder from the engine, or that
    counts as an equal reply; and an engine whose own fault such a table excuses."""
    commits = itertools.count()
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, next(commits) if moves else 0),))
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "browse_memory"}))

    def engine(attempt):
        attempt.command = "browse_memory"
        return mcp(door[len(on.in_door) - 1])

    def works():
        reply = worker[len(on.in_worker) - 1]
        return reply if isinstance(reply, bytes) else mcp(reply)

    async def scenario():
        async with on:
            on.engine, on.worker = engine, works
            assert await on.read(gets=door[0]) == "served"
            return await on.compared("browse_memory")

    found = asyncio.run(scenario())
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert list(DOOR.status()["withdrawn"]) == (["browse_memory"] if withdrawn else [])
    assert len(on.in_door) == len(on.in_worker) == 2


def table(read: str, rows: int = 2) -> dict:
    """A reply about a dataset that was read from the bytes ``read``."""
    return {"path": TABLE, "total_rows": rows, "rows": [{"path": f"{read}.md"}], "provenance": {"sha256": read * 64}}


@pytest.mark.parametrize(("door", "worker", "counts", "withdrawn"), [
    ([table("1"), table("3")], [table("2"), table("4")], {read_door_shadow.FILES_MOVED: 1}, []),
    ([table("1"), table("3")], [table("2"), table("3")], {"same": 1}, []),
    ([table("1", 3), table("1", 3)], [table("1"), table("1")], {"differs": 1}, ["query_dataset"]),
    ([table("1", 3), table("1")], [table("1"), table("1")], {"differs": 1}, []),
    ([table("1"), table("1")], [table("2"), table("2")], {"differs": 1}, ["query_dataset"]),
    ([table("1"), table("1")], [table("2"), table("3")], {read_door_shadow.FILES_MOVED: 1}, []),
], ids=["written all the time", "written once", "a wrong count each time", "a wrong count once", "an old file each time",
        "an old file while it is written"])
def test_the_bytes_that_both_read_decide_about_a_dataset(on, monkeypatch, door, worker, counts, withdrawn):  # noqa: F811
    """Catches a table that a device writes all the time and that takes every dataset from the engine, and an engine that is
    wrong about the bytes it names and is excused by the saves of other pages. A save lies between any two reads here."""
    commits = itertools.count()
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, next(commits)),))
    monkeypatch.setenv(SWITCH + "QUERY_DATASET", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "query_dataset"}))

    def engine(attempt):
        attempt.command = "query_dataset"
        return mcp(door[len(on.in_door) - 1])

    async def scenario():
        async with on:
            on.engine, on.worker = engine, lambda: mcp(worker[len(on.in_worker) - 1])
            assert await on.read(gets=door[0]) == "served"
            return await on.compared("query_dataset")

    found = asyncio.run(scenario())
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert list(DOOR.status()["withdrawn"]) == withdrawn and len(on.in_door) == len(on.in_worker) == 2


def test_only_the_second_look_of_a_comparison_waits_for_a_slot(look, monkeypatch):
    """Catches a wrong lookup that nobody looks at again, because callers hold every slot at that moment; and a caller who
    waits for a slot instead of getting the worker's answer."""
    class Busy:
        """The slot of the long reads, which another read gives back after a moment."""

        def acquire(self, timeout: float) -> bool:
            time.sleep(min(timeout, 0.05))
            return timeout > 0.05

        def release(self) -> None:
            """Nobody else takes it."""

    asked = ("browse_memory", BROWSE, listing((PAGE, "file")), [{"path": PAGE}])
    monkeypatch.setattr(read_door_serve, "_long", Busy())
    assert look(*asked)[0] == look(*asked, shadow=True)[0] == "slots"
    began = time.monotonic()
    assert look(*asked, shadow=True, repeat=True)[0] == "served"
    assert look.attempts[-1].started - began >= 60 + 0.05, "the wait is no part of the time that the read has"
    assert read_door_serve.REPEAT_SECONDS + read_door.budget_ms("browse_memory", copy=True) / 1000 < read_door.SETTLE_SECONDS
    monkeypatch.setattr(read_door_serve, "REPEAT_SECONDS", 0.01)
    assert look(*asked, shadow=True, repeat=True)[0] == "slots"


def test_the_two_slots_of_a_second_look_share_one_wait(look, monkeypatch):
    """Catches a second look that waits for the slot of the long reads and then as long again for the other one: the ingress
    would give up on it before it ends."""
    waits = []

    class Slow:
        """A slot that comes free after most of the wait."""

        def acquire(self, timeout: float) -> bool:
            waits.append(timeout)
            time.sleep(timeout * 0.75)
            return True

        def release(self) -> None:
            """Nobody else takes it."""

    monkeypatch.setattr(read_door_serve, "REPEAT_SECONDS", 0.2)
    monkeypatch.setattr(read_door_serve, "_long", Slow())
    monkeypatch.setattr(read_door_serve, "_slots", Slow())
    assert look("browse_memory", BROWSE, listing((PAGE, "file")), [{"path": PAGE}], shadow=True, repeat=True)[0] == "served"
    assert len(waits) == 2 and 0 < waits[1] <= 0.25 * 0.2 + 0.001 < waits[0] <= 0.2


def test_the_names_of_a_lookups_fields_are_known_and_the_owners_are_not(vault):
    """Catches a difference in a lookup that the status can only show as an unknown field."""
    def keys(part):
        if isinstance(part, dict):
            for key, value in part.items():
                yield key
                yield from keys(value)
        elif isinstance(part, list):
            for value in part:
                yield from keys(value)

    replies = [overview(), listing((PAGE, "file")), suggested(PAGE), history(PAGE), prepared([PAGE], [PAGE]), tagged(PAGE), proposed(PAGE),
               graph(node(PAGE, placeholder=True), edges=({"edge_key": "a", "source_path": PAGE},)), trash(thrown()),
               related(PAGE, shared_source=OTHER), waiting(PAGE), registry(), versions(PAGE), drawn(PAGE),
               resting(PAGE, PAGE), two_sides(PAGE, PAGE), advanced(PAGE), summed(PAGE, PAGE),
               # The names of a page's own fields and of the projects are the owner's.
               json.loads(json.dumps(every_step(PAGE, PAGE)).replace('"project": "shop", ', "").replace('{"shop": "Shop"}', "{}")),
               {**opened(PAGE), "registry_ids": curation.registry_identities(vault), "step_schemas": curation.step_schemas()}, audited(finding(PAGE, PAGE), legacy=(finding(PAGE),)), ranked(reviewed(PAGE, PAGE), disputed(PAGE, PAGE)),
               # What a check tells, and what it counts, by the names that its form has.
               *(read_door_names._signal(read_door_names._FILE)(None), read_door_names.FORMS["audit"]["metadata"]),
               {"coverage": dict.fromkeys(read_engine_audit_state.served_categories())}]
    # What stands beside a result in every reply, and what a name with many meanings leaves out.
    replies.append(dict.fromkeys((
        "category", "entity_family", "entity_type", "key", "max_comments", "omitted_candidate_count", "reporting_detail",
        "store", "vault_id")))
    assert {key for key in keys(replies) if reply_judge.name(key) == "*"} == {"shop"}, "the key of a tag is the owner's"
    assert reply_judge.name("blade_width") == "*"
