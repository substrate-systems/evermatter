"""recall_parity reach: what one recall call serves and one search finds, scored against keyed pages.

The capture is proved end to end in a child process, as the command line runs it. The scorer is proved
on captured answers written here, so each expected share can be counted by hand. Every page, title and
turn is invented.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
from recall_parity import cli, private, reach

from evermatter import memory_refs, structured_collections

BENCHMARKS = Path(__file__).resolve().parents[1] / "benchmarks"
NOTES = "Knowledge Base/Notes"
MANIFEST = "Knowledge Base/Records/Orders/_collection.md"
SHED_ID = "11111111-1111-4111-8111-111111111111"
ORDERS_ID = "22222222-2222-4222-8222-222222222222"


def _page(
    vault: Path, rel: str, title: str, body: str = "Plain.", identity: str | None = None
) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    id_line = f"exomem_id: {identity}\n" if identity else ""
    path.write_text(
        f"---\ntype: insight\ntitle: {title}\n{id_line}---\n# {title}\n\n{body}\n", encoding="utf-8"
    )


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    vault = tmp_path / "snapshot"
    for name in ("lead", "position", "stance", "slice", "linked", "pointer", "absent"):
        _page(vault, f"{NOTES}/{name}.md", name.title())
    _page(vault, f"{NOTES}/shed.md", "Shed", identity=SHED_ID)
    _page(vault, MANIFEST, "Orders")
    return vault


def _lead(path: str, *links: str) -> dict:
    return {
        "ref": path,
        "read_ref": path,
        "title": "t",
        "links": [{"target_ref": link, "title": "l"} for link in links],
    }


def _packet(
    leads: list[dict] = (),
    positions: list[str] = (),
    stances: list[str] = (),
    slice_refs: list[str] = (),
    missing: list[dict] = (),
) -> dict:
    return {
        "abstained": False,
        "missing": list(missing),
        "task_context": {"candidates": list(leads), "methods": {"items": []}},
        "positions": {"items": [{"ref": ref, "text": "x", "title": "t"} for ref in positions]},
        "stance": {"items": [{"ref": ref, "text": "x", "title": "t"} for ref in stances]},
        "turn_slice": {"items": [{"kind": "record", "ref": ref} for ref in slice_refs]},
    }


def _row(
    case_id: str,
    packet: dict | None,
    search_refs: list[str],
    *,
    recall_ok: bool = True,
    recall_ms: float = 1.0,
) -> dict:
    recall = {
        "ok": recall_ok,
        "ms": recall_ms,
        "result": packet,
        "error": None if recall_ok else {"kind": "exception", "detail": "x"},
    }
    search = {
        "ok": True,
        "ms": 1.0,
        "result": {},
        "error": None,
        "refs": search_refs,
        "not_a_result": None,
    }
    return {"case_id": case_id, "recall": recall, "search": search}


def _cases(tmp_path: Path, cases: list[dict]) -> tuple[Path, str]:
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _arm(
    root: Path,
    arm: str,
    vault: Path,
    sha: str,
    rows: list[dict],
    *,
    valid: bool = True,
    collections: dict | None = None,
    snapshot_sha256: str | None = None,
    embedding_digest: str | None = None,
    records_digest: str | None = None,
    legacy: bool = False,
    freeze_references: bool = False,
) -> None:
    directory = reach.reach_dir(root, "r1", arm)
    if not legacy:
        snapshot_sha256 = snapshot_sha256 or reach.snapshot_digest(vault)
    private.write_json(
        directory / "manifest.json",
        {
            "valid": valid,
            "invalid_reason": None if valid else "the probes never became ready; nothing is scored",
            "vault": str(vault),
            **({
                "snapshot_sha256": snapshot_sha256,
                "snapshot_digest_version": 1 if legacy else reach.SNAPSHOT_DIGEST_VERSION,
            } if snapshot_sha256 else {}),
            **({"reference_map": asdict(reach.build_resolver(vault, collections))} if freeze_references else {}),
            "cases_sha256": sha,
            "profile": "embeddings" if embedding_digest else "lexical",
            "embedding_seed": {"sha256": embedding_digest} if embedding_digest else None,
            "records_collections": collections,
            "records_store_copied": collections is not None,
            "records_input_sha256": records_digest,
        },
    )
    with private.open_new(directory / "captures.jsonl") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _score(
    tmp_path: Path,
    snapshot: Path,
    cases: list[dict],
    base_rows: list[dict],
    cand_rows: list[dict],
    **arm_kwargs,
) -> dict:
    cases_path, sha = _cases(tmp_path, cases)
    root = tmp_path / "private"
    _arm(root, "base", snapshot, sha, base_rows, **arm_kwargs)
    _arm(root, "cand", snapshot, sha, cand_rows, **arm_kwargs)
    return reach.score_reach(root, "r1", cases_path, base="base", cand="cand")


def test_a_page_is_served_as_a_lead_position_or_stance_and_linked_from_a_served_lead(
    tmp_path: Path, snapshot: Path
) -> None:
    names = ("lead", "position", "stance", "slice", "linked", "pointer", "absent")
    refs = [f"{NOTES}/{name}.md" for name in names]
    case = {"id": "c1", "turn": "an invented turn", "decisive_refs": refs}
    packet = _packet(leads=[_lead(refs[0], refs[4])], positions=[refs[1]], stances=[refs[2]])
    # A turn-slice item carries the page's text, so it is served; a pointer only names the page.
    packet["turn_slice"] = {"items": [{"ref": refs[3]}]}
    packet["pointers"] = [{"ref": refs[5]}]
    search = [refs[0], refs[4]]

    report = _score(
        tmp_path, snapshot, [case], [_row("c1", packet, search)], [_row("c1", packet, search)]
    )

    [row] = report["per_case"]
    assert row["base"]["recall_a"] == pytest.approx(4 / 7)
    assert row["base"]["recall_ab"] == pytest.approx(6 / 7)
    assert row["base"]["search_found"] == pytest.approx(2 / 7)
    assert report["paired"]["recall_a"]["mean"] == 0


def test_a_memory_ref_in_the_packet_or_in_search_resolves_through_the_snapshot_id(
    tmp_path: Path, snapshot: Path
) -> None:
    case = {"id": "c1", "turn": "t", "decisive_refs": [f"{NOTES}/shed.md"]}
    memory_ref = f"exomem://memory/{SHED_ID}"
    packet = _packet(leads=[{"ref": memory_ref, "title": "t"}])

    report = _score(
        tmp_path, snapshot, [case], [_row("c1", packet, [memory_ref])], [_row("c1", packet, [])]
    )

    assert report["per_case"][0]["base"]["recall_a"] == 1.0
    assert report["per_case"][0]["base"]["search_found"] == 1.0
    assert report["per_case"][0]["cand"]["search_found"] == 0.0


def test_a_record_key_counts_a_served_row_of_its_collection_and_a_linked_manifest(
    tmp_path: Path, snapshot: Path
) -> None:
    collections = {ORDERS_ID: MANIFEST}
    row_ref = structured_collections.record_ref(ORDERS_ID, "order-1")
    cases = [
        {"id": "served", "turn": "t", "decisive_refs": ["records:Orders:order-1"]},
        {"id": "linked", "turn": "t", "decisive_refs": ["records:Orders:order-2"]},
        {"id": "unmapped", "turn": "t", "decisive_refs": ["records:Unknown:order-3"]},
    ]
    served = _packet(slice_refs=[row_ref])
    linked = _packet(leads=[_lead(f"{NOTES}/lead.md", MANIFEST)])
    nothing = _packet()
    rows = [_row("served", served, []), _row("linked", linked, []), _row("unmapped", nothing, [])]

    report = _score(tmp_path, snapshot, cases, rows, rows, collections=collections)

    by_case = {row["case_id"]: row["base"] for row in report["per_case"]}
    assert (by_case["served"]["recall_a"], by_case["served"]["recall_ab"]) == (1.0, 1.0)
    assert (by_case["linked"]["recall_a"], by_case["linked"]["recall_ab"]) == (0.0, 1.0)
    assert (by_case["unmapped"]["recall_a"], by_case["unmapped"]["recall_ab"]) == (0.0, 0.0)
    assert report["coverage"]["references_unmapped"] == 1
    assert report["coverage"]["cases_with_unmapped_references"] == 1
    # Tier B from a manifest is readable on its own: one key served a row, one only named the manifest.
    assert by_case["linked"]["record_keys_linked_only"] == 1
    counts = report["arms"]["base"]["record_keys"]
    assert (counts["total"], counts["served"], counts["linked_only"]) == (3, 1, 1)


def test_a_record_key_that_names_its_row_is_served_only_by_that_row(tmp_path: Path, snapshot: Path) -> None:
    # A packet that shows a collection's newest rows has not served the row the answer needs.
    collections = {ORDERS_ID: MANIFEST}
    decisive = {"ref": "records:Orders:order-1", "collection_id": ORDERS_ID, "item_key": "order-1"}
    cases = [
        {"id": "exact", "turn": "t", "decisive_refs": [decisive]},
        {"id": "sibling", "turn": "t", "decisive_refs": [decisive]},
    ]
    exact = _packet(slice_refs=[structured_collections.record_ref(ORDERS_ID, "order-1")])
    sibling = _packet(slice_refs=[structured_collections.record_ref(ORDERS_ID, "order-9")])
    rows = [_row("exact", exact, []), _row("sibling", sibling, [])]

    report = _score(tmp_path, snapshot, cases, rows, rows, collections=collections)

    by_case = {row["case_id"]: row["base"] for row in report["per_case"]}
    assert (by_case["exact"]["recall_a"], by_case["exact"]["recall_ab"]) == (1.0, 1.0)
    assert (by_case["sibling"]["recall_a"], by_case["sibling"]["recall_ab"]) == (0.0, 1.0)


def test_a_row_display_key_or_reference_in_its_values_cannot_prove_exact_identity(
    tmp_path: Path, snapshot: Path
) -> None:
    decisive = {"ref": "records:Orders:order-1", "collection_id": ORDERS_ID, "item_key": "item-1"}
    cases = [{"id": "c1", "turn": "t", "decisive_refs": [decisive]}]
    target_ref = structured_collections.record_ref(ORDERS_ID, "item-1")
    collection = {"ref": memory_refs.memory_ref(ORDERS_ID)}
    base = _packet()
    base["records"] = {
        "entries": [{"collection": collection, "rows": [{"key": "order-1", "values": {"memo": target_ref}}]}]
    }
    cand = _packet()
    cand["subject_records"] = {"entries": [{"collection": collection, "newest": [{"ref": target_ref}]}]}

    report = _score(
        tmp_path, snapshot, cases, [_row("c1", base, [])], [_row("c1", cand, [])],
        collections={ORDERS_ID: MANIFEST},
    )

    [result] = report["per_case"]
    assert (result["base"]["recall_a"], result["base"]["recall_ab"]) == (0.0, 1.0)
    assert report["arms"]["base"]["record_keys"]["identity_unverified"] == 1
    assert result["cand"]["recall_a"] == 1.0
    assert report["arms"]["cand"]["record_keys"]["identity_unverified"] == 0


@pytest.mark.parametrize(
    ("collection", "item"), [(ORDERS_ID, 1), ("not-an-id", "order-1")]
)
def test_an_invalid_exact_key_does_not_get_credit_from_a_sibling(
    tmp_path: Path, snapshot: Path, collection: str, item: str | int
) -> None:
    bad_key = {"ref": "records:Orders:order-1", "collection_id": collection, "item_key": item}
    cases = [{"id": "c1", "turn": "t", "decisive_refs": [bad_key]}]
    sibling = _packet(slice_refs=[structured_collections.record_ref(ORDERS_ID, "order-2")])
    rows = [_row("c1", sibling, [])]

    with pytest.raises(reach.ReachError, match="an exact Records reference needs"):
        _score(tmp_path, snapshot, cases, rows, rows, collections={ORDERS_ID: MANIFEST})


def test_exact_row_scoring_uses_the_canonical_collection_identity(tmp_path: Path, snapshot: Path) -> None:
    collection = "abcdefab-2222-4222-8222-222222222222"
    key = {"ref": "records:Orders:order-1", "collection_id": collection.upper(), "item_key": "item-1"}
    cases = [{"id": "c1", "turn": "t", "decisive_refs": [key]}]
    served = _packet(slice_refs=[structured_collections.record_ref(collection, "item-1")])
    rows = [_row("c1", served, [])]

    report = _score(tmp_path, snapshot, cases, rows, rows, collections={collection: MANIFEST})

    assert report["arms"]["base"]["record_keys"]["served"] == 1


@pytest.mark.parametrize(
    ("base_input", "candidate_input", "reason"),
    [
        ({"collections": {ORDERS_ID: MANIFEST}}, {}, "different Records collection coverage"),
        ({"embedding_digest": "base"}, {"embedding_digest": "candidate"}, "same index seed"),
        ({}, {"legacy": True}, "different snapshot digest versions"),
        (
            {"collections": {ORDERS_ID: MANIFEST}, "records_digest": "a" * 64},
            {"collections": {ORDERS_ID: MANIFEST}},
            "both arms must record the Records input digest",
        ),
    ],
)
def test_reach_refuses_to_pair_arms_with_different_input_coverage(
    tmp_path: Path, snapshot: Path, base_input: dict, candidate_input: dict, reason: str
) -> None:
    cases_path, sha = _cases(tmp_path, [{"id": "c1", "turn": "t"}])
    root = tmp_path / "private"
    rows = [_row("c1", _packet(), [])]
    _arm(root, "base", snapshot, sha, rows, **base_input)
    _arm(root, "cand", snapshot, sha, rows, **candidate_input)

    with pytest.raises(reach.ReachError, match=reason):
        reach.score_reach(root, "r1", cases_path, base="base", cand="cand")
    with pytest.raises(reach.ReachError, match=reason):
        reach.stability(root, "r1", cases_path, base="base", cand="cand")


def test_scoring_requires_the_records_variant_to_be_declared(tmp_path: Path, snapshot: Path) -> None:
    cases_path, sha = _cases(
        tmp_path, [{"id": "c1", "turn": "t", "decisive_refs": [f"{NOTES}/lead.md"]}]
    )
    root = tmp_path / "private"
    rows = [_row("c1", _packet(), [])]
    collections = {ORDERS_ID: MANIFEST}
    _arm(root, "base", snapshot, sha, rows, collections=collections, records_digest="before")
    _arm(root, "cand", snapshot, sha, rows, collections=collections, records_digest="after")

    with pytest.raises(reach.ReachError, match="use --records-variant"):
        reach.score_reach(root, "r1", cases_path, base="base", cand="cand")

    report = reach.score_reach(root, "r1", cases_path, base="base", cand="cand", records_variant=True)
    assert report["records_comparison"]["variant_declared"]
    assert report["records_comparison"]["inputs"]["cand"]["input_sha256"] == "after"


def test_paired_differences_skip_ambiguous_cases_and_report_an_interval(
    tmp_path: Path, snapshot: Path
) -> None:
    target = f"{NOTES}/lead.md"
    cases = [{"id": f"c{n}", "turn": "t", "decisive_refs": [target]} for n in range(4)]
    cases.append({"id": "unsure", "turn": "t", "decisive_refs": [target], "ambiguous": True})
    base_rows = [_row(f"c{n}", _packet(), []) for n in range(4)] + [_row("unsure", _packet(), [])]
    served = _packet(leads=[_lead(target)])
    cand_rows = [_row(f"c{n}", served if n < 3 else _packet(), []) for n in range(4)] + [
        _row("unsure", served, [])
    ]

    report = _score(tmp_path, snapshot, cases, base_rows, cand_rows)

    assert report["coverage"]["scored"] == 4
    assert report["coverage"]["undecided_ambiguous"] == 1
    paired = report["paired"]["recall_a"]
    assert paired["mean"] == pytest.approx(0.75)
    low, high = paired["ci95"]
    assert low <= 0.75 <= high


def test_each_arm_reports_recall_latency_and_the_packets_that_ran_out_of_budget(
    tmp_path: Path, snapshot: Path
) -> None:
    target = f"{NOTES}/lead.md"
    cases = [{"id": f"c{n}", "turn": "t", "decisive_refs": [target]} for n in range(5)]
    starved = [{"role": "task_context", "reason": "budget"}]
    failed = [{"role": "anchors", "reason": "lane_failed"}]
    loading = [{"role": "task_context", "reason": "links_loading"}]
    capped = [{"role": "ambiguity", "reason": "lane_truncated"}]
    base_rows = [_row(f"c{n}", _packet(), [], recall_ms=10.0 * (n + 1)) for n in range(5)]
    base_rows[1] = _row("c1", _packet(missing=starved), [], recall_ms=20.0)
    base_rows[2] = _row("c2", _packet(missing=capped), [], recall_ms=30.0)
    cand_rows = [
        _row("c0", _packet(missing=failed), [], recall_ms=15.0),
        _row("c1", _packet(missing=starved + failed), [], recall_ms=25.0),
        _row("c2", _packet(missing=loading), [], recall_ms=35.0),
        _row("c3", None, [], recall_ok=False, recall_ms=900.0),
        _row("c4", _packet(), [], recall_ms=55.0),
    ]

    report = _score(tmp_path, snapshot, cases, base_rows, cand_rows)

    base, cand = report["arms"]["base"], report["arms"]["cand"]
    # `lane_truncated` is a cap on a list, not a budget miss; five calls at 10..50 ms.
    assert base["recall_gaps"] == {
        "reasons": ["budget", "lane_failed", "links_loading"],
        "packets": 1,
        "case_ids": ["c1"],
    }
    assert (base["recall_latency"]["p50_ms"], base["recall_latency"]["p95_ms"]) == (30.0, 48.0)
    assert base["recall_latency"]["max_ms"] == 50.0
    assert cand["recall_gaps"]["case_ids"] == ["c0", "c1", "c2"]
    # A failed call is counted by kind and has no latency, so it never reads as a 900 ms maximum.
    assert cand["recall_latency"]["errors"] == {"exception": 1}
    assert (cand["recall_latency"]["ok"], cand["recall_latency"]["max_ms"]) == (4, 55.0)


def test_a_full_reply_is_scored_on_the_packet_its_compact_part_leaves_out(
    tmp_path: Path, snapshot: Path
) -> None:
    from evermatter import recall_summary

    lead, linked = f"{NOTES}/lead.md", f"{NOTES}/linked.md"
    case = {"id": "c1", "turn": "t", "decisive_refs": [lead, linked]}
    packet = _packet(leads=[_lead(lead, linked)])
    packet["task_context"]["missing"] = [{"role": "task_context", "reason": "lane_failed"}]
    # The compact part keeps the lead and trims its links to what an agent reads, and drops the block's `missing`; `full` keeps them aside.
    packet["task_context"]["candidates"][0]["links"][0]["origin"] = "wikilink"
    reply = recall_summary.project(packet, "full")
    assert "origin" not in reply["task_context"]["candidates"][0]["links"][0]
    assert "missing" not in reply["task_context"]

    report = _score(tmp_path, snapshot, [case], [_row("c1", reply, [])], [_row("c1", reply, [])])

    [row] = report["per_case"]
    assert row["base"]["recall_ab"] == pytest.approx(1.0)
    assert report["arms"]["base"]["recall_gaps"]["case_ids"] == ["c1"]


def test_an_arm_whose_probes_never_became_ready_is_never_scored(
    tmp_path: Path, snapshot: Path
) -> None:
    case = {"id": "c1", "turn": "t", "decisive_refs": [f"{NOTES}/lead.md"]}

    with pytest.raises(reach.ReachError, match="never scored"):
        _score(tmp_path, snapshot, [case], [], [], valid=False)


def test_stability_lists_every_dropped_lead_and_both_packet_sizes(
    tmp_path: Path, snapshot: Path
) -> None:
    case = {"id": "c1", "turn": "t"}
    leads = [f"{NOTES}/{name}.md" for name in ("lead", "linked", "absent")]
    base = _packet(leads=[_lead(ref) for ref in leads])
    cand = _packet(leads=[_lead(leads[0])])
    cases_path, sha = _cases(tmp_path, [case])
    root = tmp_path / "private"
    _arm(root, "base", snapshot, sha, [_row("c1", base, [])])
    _arm(root, "cand", snapshot, sha, [_row("c1", cand, [])])

    report = reach.stability(root, "r1", cases_path, base="base", cand="cand")

    [row] = report["per_case"]
    assert row["retained"] == pytest.approx(1 / 3)
    assert row["dropped_leads"] == ["Notes/linked", "Notes/absent"]
    assert row["packet_bytes"]["base"] > row["packet_bytes"]["cand"]
    assert report["dropped_leads_total"] == 2


def test_stability_shows_each_query_latency_and_missing_reasons_for_both_arms(
    tmp_path: Path, snapshot: Path
) -> None:
    cases = [{"id": "c1", "turn": "t"}, {"id": "c2", "turn": "t"}]
    starved = [{"role": "task_context", "reason": "budget"}]
    capped = [{"role": "ambiguity", "reason": "lane_truncated"}]
    cases_path, sha = _cases(tmp_path, cases)
    root = tmp_path / "private"
    _arm(
        root,
        "base",
        snapshot,
        sha,
        [_row("c1", _packet(), [], recall_ms=40.0), _row("c2", _packet(), [], recall_ms=60.0)],
    )
    _arm(
        root,
        "cand",
        snapshot,
        sha,
        [
            _row("c1", _packet(missing=starved + capped), [], recall_ms=400.0),
            _row("c2", _packet(), [], recall_ms=65.0),
        ],
    )

    report = reach.stability(root, "r1", cases_path, base="base", cand="cand")

    first, second = report["per_case"]
    assert first["recall_ms"] == {"base": 40.0, "cand": 400.0}
    assert first["missing"] == {
        "base": [],
        "cand": ["task_context:budget", "ambiguity:lane_truncated"],
    }
    assert second["missing"] == {"base": [], "cand": []}
    assert report["arms"]["base"]["recall_gaps"]["packets"] == 0
    assert report["arms"]["cand"]["recall_gaps"]["case_ids"] == ["c1"]
    assert report["arms"]["cand"]["recall_latency"]["max_ms"] == 400.0
    # Per query, so each query's own cost cancels: ratios 10 and 65/60.
    assert report["latency_ratio"]["queries"] == 2
    assert report["latency_ratio"]["geometric_mean"] == pytest.approx((10 * 65 / 60) ** 0.5)


def test_stability_accepts_a_control_subset_without_answer_keys(tmp_path: Path, snapshot: Path) -> None:
    cases = [
        {"id": "c1", "turn": "first", "decisive_refs": [f"{NOTES}/lead.md"]},
        {"id": "c2", "turn": "second", "decisive_refs": [f"{NOTES}/shed.md"]},
    ]
    _cases_path, sha = _cases(tmp_path, cases)
    root = tmp_path / "private"
    rows = [_row(case["id"], _packet(), []) for case in cases]
    _arm(root, "base", snapshot, sha, rows)
    _arm(root, "cand", snapshot, sha, rows)
    control = tmp_path / "control.json"
    control.write_text(json.dumps([{"id": "c2", "turn": "second"}]), encoding="utf-8")

    report = reach.stability(root, "r1", control, base="base", cand="cand")

    assert [row["case_id"] for row in report["per_case"]] == ["c2"]


def test_readiness_waits_until_both_tools_answer_for_real() -> None:
    warming = {
        "ok": True,
        "error": None,
        "result": {"result": {"error": {"code": "RETRIEVAL_INDEX_WARMING"}}},
    }
    found = {"ok": True, "error": None, "result": {"hits": [{"path": "a.md"}]}}
    answered = {"ok": True, "error": None, "result": {"abstained": False}}
    unavailable = {
        "ok": True,
        "error": None,
        "result": {"abstained": True, "abstention": {"reason": "unavailable"}},
    }
    # The search answers on the second round and the recall on the third: one tool being ready is not enough.
    rounds = iter([(warming, answered), (found, unavailable), (found, answered)])
    current: dict = {}

    def call(tool: str, _arguments: dict) -> dict:
        if tool == "search_memory":
            current["round"] = next(rounds)
            return current["round"][0]
        return current["round"][1]

    readiness = reach.wait_until_ready(call, "a turn", timeout_s=60, poll_s=0)

    assert readiness["ready"] is True
    assert readiness["probes"] == 3
    assert readiness["final"] == {"search_memory": "ready", "recall_context": "ready"}


def test_readiness_gives_up_at_the_bound_and_names_what_never_answered() -> None:
    warming = {
        "ok": True,
        "error": None,
        "result": {"result": {"error": {"code": "RETRIEVAL_INDEX_WARMING"}}},
    }
    answered = {"ok": True, "error": None, "result": {"abstained": False}}

    def call(tool: str, _arguments: dict) -> dict:
        return warming if tool == "search_memory" else answered

    readiness = reach.wait_until_ready(call, "a turn", timeout_s=0.05, poll_s=0.01)

    assert readiness["ready"] is False
    assert readiness["final"]["search_memory"] == "refused:RETRIEVAL_INDEX_WARMING"
    assert readiness["final"]["recall_context"] == "ready"


def test_an_in_process_call_runs_on_the_mcp_request_budget() -> None:
    from evermatter import request_budget

    class Server:
        async def call_tool(self, tool: str, arguments: dict, *, run_middleware: bool) -> SimpleNamespace:
            budget = request_budget.current()
            return SimpleNamespace(structured_content={"seconds": None if budget is None else budget.seconds})

    row = reach.ToolCaller(Server())("recall_context", {"turn": "a turn"})

    # Without it, recall falls back to the REST door's shorter budget and drops its later stages.
    assert row["ok"]
    assert row["result"]["seconds"] == request_budget.budget_seconds()


def test_a_search_that_never_stops_warming_names_the_component() -> None:
    still_warming = {
        "ok": True,
        "error": None,
        "result": {
            "hits": [],
            "notice": "Search is still starting up, so these results may miss related pages.",
            "warming": {"components": ["value_lane"], "since_s": None},
        },
    }
    answered = {"ok": True, "error": None, "result": {"abstained": False}}

    def call(tool: str, _arguments: dict) -> dict:
        return still_warming if tool == "search_memory" else answered

    readiness = reach.wait_until_ready(call, "a turn", timeout_s=0.05, poll_s=0.01)

    assert readiness["ready"] is False
    assert readiness["search_warming"] == ["value_lane"]


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(path.relative_to(root).as_posix().encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def test_the_capture_runs_in_isolation_and_leaves_the_snapshot_alone(
    tmp_path: Path, snapshot: Path
) -> None:
    """The command line, in a child process: ready answers, the snapshot unchanged, no state outside the arm."""
    from evermatter.init import init_vault

    init_vault(snapshot, force=True)
    for name in ("shed", "lead"):
        _page(
            snapshot,
            f"{NOTES}/{name}.md",
            f"{name.title()} repair",
            f"The {name} roof needs repair before winter.",
        )
    cases_path, _ = _cases(
        tmp_path,
        [
            {
                "id": "c1",
                "turn": "shed roof repair before winter",
                "decisive_refs": [f"{NOTES}/shed.md"],
            }
        ],
    )
    untouched_state = tmp_path / "live-state"
    before = _tree_digest(snapshot)
    environment = {
        **os.environ,
        "PYTHONPATH": str(BENCHMARKS),
        "XDG_STATE_HOME": str(untouched_state),
        "EVERMATTER_STATE_ROOT": str(tmp_path / "other-live-state"),
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1:1",
        "EVERMATTER_DISABLE_WARMUP": "1",  # an inherited switch; the capture must override it
    }

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "recall_parity",
            "reach-capture",
            "--private-dir",
            str(tmp_path / "private"),
            "--run",
            "r1",
            "--arm",
            "base",
            "--vault",
            str(snapshot),
            "--cases",
            str(cases_path),
            "--ready-timeout",
            "120",
            "--poll",
            "2",
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=180,
    )

    assert completed.returncode == 0, completed.stderr[-2000:]
    directory = reach.reach_dir(tmp_path / "private", "r1", "base")
    manifest = private.read_json(directory / "manifest.json")
    assert manifest["valid"] is True
    assert manifest["profile"] == "lexical"
    assert manifest["readiness"]["final"] == {"search_memory": "ready", "recall_context": "ready"}
    assert manifest["readiness"]["warmup"]["identity_inventory"] is True
    # An arm inherits no graph; recall without one serves every lead with no links.
    assert manifest["readiness"]["warmup"]["graph"] is True
    [row] = private.read_jsonl(directory / "captures.jsonl")
    assert row["recall"]["ok"] and row["search"]["ok"]
    # A page without an identity is named by its path, one with an identity by its memory ref.
    assert any(ref.endswith("shed.md") for ref in row["search"]["refs"])
    assert _tree_digest(snapshot) == before
    assert manifest["snapshot_sha256"] == reach.snapshot_digest(snapshot)
    assert (directory / "vault" / NOTES / "shed.md").is_file(), "the arm served its own copy"
    assert not untouched_state.exists()
    assert not (tmp_path / "other-live-state").exists()


def test_the_records_store_is_copied_into_the_arm_and_the_source_is_never_written(
    tmp_path: Path, snapshot: Path
) -> None:
    from evermatter.collection_store import connection

    source = tmp_path / "records.sqlite"
    with connection.open_writer(source, lease_check=lambda: True):
        pass
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    arm_dir = reach.reach_dir(tmp_path / "private", "r1", "base")

    with reach.isolated_environment(arm_dir, snapshot, embeddings=False):
        collections, digest = reach.copy_records_store(source, snapshot)
        copied = connection.store_path(snapshot)

        assert copied.is_file() and arm_dir in copied.parents
        with pytest.raises(reach.ReachError, match="immutable"):
            reach.copy_records_store(source, snapshot)

    assert collections == {}
    assert len(digest) == 64
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_competing_capture_cannot_remove_the_winning_arm(
    tmp_path: Path, snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "private"
    arm = reach.reach_dir(root, "run", "base")
    cases_path, _ = _cases(tmp_path, [{"id": "c1", "turn": "t"}])
    mkdir = Path.mkdir

    def claim(self: Path, *args, **kwargs):
        if self == arm:
            mkdir(arm, parents=True)
            (arm / "winner").write_text("first run", encoding="utf-8")
        return mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", claim)
    with pytest.raises(reach.ReachError, match="already exist"):
        reach.capture_arm(root, run="run", arm="base", vault=snapshot, cases_path=cases_path)

    assert (arm / "winner").read_text(encoding="utf-8") == "first run"


def test_capture_refuses_to_copy_into_a_git_checkout_through_a_symlink(
    tmp_path: Path, snapshot: Path
) -> None:
    root = tmp_path / "private"
    root.mkdir()
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    (root / "reach").symlink_to(checkout, target_is_directory=True)
    cases_path, _ = _cases(tmp_path, [{"id": "c1", "turn": "t"}])

    with pytest.raises(reach.ReachError, match="output path crosses a symlink"):
        reach.capture_arm(root, run="run", arm="base", vault=snapshot, cases_path=cases_path)

    assert not (checkout / "run").exists()


def test_capture_refuses_a_snapshot_symlink(tmp_path: Path, snapshot: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("outside the snapshot", encoding="utf-8")
    (snapshot / "linked.md").symlink_to(outside)
    root = tmp_path / "private"
    cases_path, _ = _cases(tmp_path, [{"id": "c1", "turn": "t"}])

    with pytest.raises(reach.ReachError, match="snapshot contains a symlink"):
        reach.capture_arm(root, run="run", arm="base", vault=snapshot, cases_path=cases_path)

    assert outside.read_text(encoding="utf-8") == "outside the snapshot"
    assert not reach.reach_dir(root, "run", "base").exists()


def test_snapshot_digest_records_file_boundaries(tmp_path: Path) -> None:
    one_file, two_files = tmp_path / "one-file", tmp_path / "two-files"
    one_file.mkdir()
    two_files.mkdir()
    (one_file / "a.dat").write_bytes(b"x\0b.md\0y")
    (two_files / "a.dat").write_bytes(b"x")
    (two_files / "b.md").write_bytes(b"y")

    assert reach.snapshot_digest(one_file) != reach.snapshot_digest(two_files)


def test_embedding_seed_requires_current_vectors(tmp_path: Path, snapshot: Path) -> None:
    import numpy as np

    from evermatter import embeddings

    arm = reach.reach_dir(tmp_path / "private", "run", "base")
    with reach.isolated_environment(arm, snapshot, embeddings=True):
        index = embeddings.get_embedding_index(snapshot)
        with pytest.raises(reach.ReachError, match="holds no vectors"):
            reach.check_embedding_seed(snapshot)

        vector = np.ones((1, index.dim), dtype=np.float32)
        index.upsert_file(f"{NOTES}/only-in-another-vault.md", ["other vault"], vector, 1.0)
        with pytest.raises(reach.ReachError, match="does not match the frozen vault"):
            reach.check_embedding_seed(snapshot)


def test_current_embedding_seed_can_serve_the_captured_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np

    from evermatter import embeddings, semantic_index
    from evermatter import find as find_module

    vault, path = tmp_path / "small-vault", f"{NOTES}/shed.md"
    _page(vault, path, "Shed inspection", "The shed roof needs repair before winter.")
    arm = reach.reach_dir(tmp_path / "private", "run", "base")
    with reach.isolated_environment(arm, vault, embeddings=True):
        index = embeddings.get_embedding_index(vault)
        vector = np.ones((1, index.dim), dtype=np.float32)
        mtime = (vault / path).stat().st_mtime
        page = find_module._CACHE.get(vault / path, vault)
        chunks = embeddings._chunks_for_page(vault, page)
        index.upsert_file(path, chunks, np.repeat(vector, len(chunks), axis=0), mtime)
        parent = semantic_index.build_parent_index_state(vault, vault / path)
        index.upsert_semantic_units(parent, np.repeat(vector, len(parent.occurrences), axis=0), mtime)
        monkeypatch.setattr(embeddings, "encode_query", lambda *args: vector[0])

        reach.check_embedding_seed(vault)
        reach.check_embedding_search(vault, "When should the shed roof be repaired?")

        _page(vault, path, "Shed inspection", "The roof was replaced last month.")
        os.utime(vault / path, (mtime, mtime))
        with pytest.raises(reach.ReachError, match="does not match the frozen vault"):
            reach.check_embedding_seed(vault)

        # A same-mtime incremental pass can refresh the semantic coverage
        # while leaving the old passage rows untouched.
        find_module.clear_cache()
        parent = semantic_index.build_parent_index_state(vault, vault / path)
        index.upsert_semantic_units(parent, np.repeat(vector, len(parent.occurrences), axis=0), mtime)
        with pytest.raises(reach.ReachError, match="holds stale passage text"):
            reach.check_embedding_seed(vault)


@pytest.mark.parametrize("absolute", [True, False])
def test_reference_capture_refuses_a_records_path_outside_the_vault(
    tmp_path: Path, snapshot: Path, absolute: bool
) -> None:
    outside = tmp_path / "outside" / "_collection.md"
    _page(tmp_path, "outside/_collection.md", "Outside Records")
    path = str(outside) if absolute else "../outside/_collection.md"

    with pytest.raises(reach.ReachError, match="manifest path escapes the frozen vault"):
        reach.build_resolver(snapshot, {ORDERS_ID: path})


def test_scoring_retains_the_frozen_reference_map_after_a_page_changes(
    tmp_path: Path, snapshot: Path
) -> None:
    key = f"{NOTES}/shed.md"
    cases_path, sha = _cases(tmp_path, [{"id": "c1", "turn": "t", "decisive_refs": [key]}])
    root = tmp_path / "private"
    packet = _packet(leads=[_lead(memory_refs.memory_ref(SHED_ID))])
    rows = [_row("c1", packet, [])]
    for arm in ("base", "cand"):
        _arm(root, arm, snapshot, sha, rows, freeze_references=True)
    _page(snapshot, key, "Shed", identity=ORDERS_ID)

    report = reach.score_reach(root, "r1", cases_path, base="base", cand="cand")

    assert report["arms"]["base"]["recall_a"] == 1.0
    assert report["arms"]["cand"]["recall_a"] == 1.0


def test_an_old_capture_cannot_score_against_a_changed_vault(tmp_path: Path, snapshot: Path) -> None:
    key = f"{NOTES}/shed.md"
    cases_path, sha = _cases(tmp_path, [{"id": "c1", "turn": "t", "decisive_refs": [key]}])
    root = tmp_path / "private"
    rows = [_row("c1", _packet(leads=[_lead(memory_refs.memory_ref(SHED_ID))]), [])]
    for arm in ("base", "cand"):
        _arm(root, arm, snapshot, sha, rows)
    _page(snapshot, key, "Shed", identity=ORDERS_ID)

    with pytest.raises(reach.ReachError, match="legacy references changed"):
        reach.score_reach(root, "r1", cases_path, base="base", cand="cand")


def test_scoring_refuses_an_unframed_snapshot_digest(tmp_path: Path, snapshot: Path) -> None:
    cases_path, sha = _cases(tmp_path, [{"id": "c1", "turn": "t"}])
    root = tmp_path / "private"
    rows = [_row("c1", _packet(), [])]
    for arm in ("base", "cand"):
        _arm(root, arm, snapshot, sha, rows, legacy=True, snapshot_sha256="a" * 64)

    with pytest.raises(reach.ReachError, match="lack a current vault fingerprint"):
        reach.score_reach(root, "r1", cases_path, base="base", cand="cand")


def test_an_arm_serves_the_semantic_index_its_seed_holds(tmp_path: Path, snapshot: Path) -> None:
    """The warm-up never builds an index, so an embeddings arm only has vectors when the seed's
    serving sidecar lands where the product looks for it, its active pointer included."""
    from evermatter import index_paths, state_paths

    seed = tmp_path / "seed"
    space = index_paths.space_sidecar_name("a vector space")
    with reach.isolated_environment(seed, snapshot, embeddings=True):
        seed_state = state_paths.ensure_vault_state_dir(snapshot)
        with sqlite3.connect(seed_state / space) as built:
            built.execute("CREATE TABLE chunks (path TEXT)")
            built.execute("INSERT INTO chunks VALUES ('Knowledge Base/Notes/shed.md')")
        built.close()
        (seed_state / index_paths.ACTIVE_SIDECAR_POINTER).write_text(f"{space}\n")
    arm_dir = reach.reach_dir(tmp_path / "private", "r1", "base")
    # An arm runs on its own copy of the snapshot, so its state directory has another name than the seed's.
    copy = shutil.copytree(snapshot, arm_dir / "vault")

    with reach.isolated_environment(arm_dir, copy, embeddings=True):
        from evermatter import state_migration

        assert state_migration.bootstrap_fresh_state(copy)
        seeded = reach.copy_embedding_index(seed, copy)
        serving = index_paths.sidecar_path(copy)
        state_migration.require_vault_state_ready(copy)  # start-up accepts the seeded state

        assert arm_dir in serving.parents and serving.name == space
        with sqlite3.connect(f"file:{serving}?mode=ro", uri=True) as copied:
            assert copied.execute("SELECT path FROM chunks").fetchall() == [
                ("Knowledge Base/Notes/shed.md",)
            ]
        copied.close()
        with pytest.raises(reach.ReachError, match="immutable"):
            reach.copy_embedding_index(seed, copy)

    assert seeded["sidecar"] == space
    assert seeded["sha256"] == hashlib.sha256(serving.read_bytes()).hexdigest()


def test_arms_match_by_snapshot_digest_so_a_moved_snapshot_still_scores(tmp_path: Path, snapshot: Path) -> None:
    """A snapshot moved to lasting storage keeps its bytes; arms that read different bytes never pair."""
    case = {"id": "c1", "turn": "t", "decisive_refs": [f"{NOTES}/lead.md"]}
    cases_path, sha = _cases(tmp_path, [case])
    root = tmp_path / "private"
    moved = shutil.copytree(snapshot, tmp_path / "moved")
    digest = reach.snapshot_digest(snapshot)
    _arm(root, "base", snapshot, sha, [_row("c1", _packet(), [])], snapshot_sha256=digest)
    _arm(root, "cand", moved, sha, [_row("c1", _packet(leads=[_lead(f"{NOTES}/lead.md")]), [])],
         snapshot_sha256=digest)
    report = reach.score_reach(root, "r1", cases_path, base="base", cand="cand")
    assert report["paired"]["recall_a"]["mean"] == 1.0

    _arm(root, "other", moved, sha, [_row("c1", _packet(), [])], snapshot_sha256="0" * 64)
    with pytest.raises(reach.ReachError, match="different snapshots"):
        reach.score_reach(root, "r1", cases_path, base="base", cand="other")


def test_the_score_command_writes_its_report_inside_the_private_directory(
    tmp_path: Path, snapshot: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = {"id": "c1", "turn": "t", "decisive_refs": [f"{NOTES}/lead.md"]}
    cases_path, sha = _cases(tmp_path, [case])
    root = tmp_path / "private"
    _arm(root, "base", snapshot, sha, [_row("c1", _packet(), [])])
    _arm(root, "cand", snapshot, sha, [_row("c1", _packet(leads=[_lead(f"{NOTES}/lead.md")]), [])])

    exit_code = cli.main(
        [
            "reach-score",
            "--private-dir",
            str(root),
            "--run",
            "r1",
            "--cases",
            str(cases_path),
            "--base",
            "base",
            "--cand",
            "cand",
        ]
    )

    output = capsys.readouterr().out
    report = private.read_json(reach.reach_dir(root, "r1") / "score-base-vs-cand.json")
    assert exit_code == 0
    assert "report:" in output
    assert report["paired"]["recall_a"]["mean"] == 1.0
    assert report["coverage"]["scored"] == 1
