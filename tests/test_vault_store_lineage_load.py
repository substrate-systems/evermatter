"""Class inheritance at the store's load target (propagate-sensitivity-through-derivation, task 5.1).

A measurement, not a gate: it runs only with `-m lineage_load`, never in the ordinary suites. It builds the
load target (20,000 pages, about 120,000 edges, a Source that 10,000 notes cite) and measures, on the real
batch path, the in-boundary time of each write, the staging time inside it, the retry rate of sourced
writes while a hub walk holds the preparation slot, unaffected reads, the restricted first read after the
commit, a write that meets an abandoned slot, and a rename that repairs 300 citers' links. The in-boundary
time is the batch write's own wall time, which the service's mutation boundary wraps. Results go to
`EVERMATTER_LINEAGE_LOAD_OUT` as JSON when set.
"""

from __future__ import annotations

import json
import os
import random
import statistics
import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import planned, served  # noqa: F401

from evermatter import commands, semantic_contract
from evermatter import vault as vault_module
from evermatter.governance import page_admission, policy
from evermatter.governance.principal import library_scope
from evermatter.vault_store import (
    derivation,
    lineage_carry,
    lineage_stage,
    page_lifetimes,
    page_sensitivity,
    read,
    write,
)

pytestmark = pytest.mark.lineage_load

PAGES, HUB_CITERS, LINKS_PER_PAGE, RENAME_CITERS = 20_000, 10_000, 6, 300
HOLD_BAR_SECONDS, FIRST_READ_TARGET_SECONDS = 0.100, 1.0
CHUNK = 500
HUB, RENAMED_TARGET = "Knowledge Base/Sources/Hub.md", "Knowledge Base/Notes/Assay.md"
CLASS_SCOPE, RESIDUAL = "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FB0"


def _note(index: int, cites: str | None, rng: random.Random) -> bytes:
    links = " ".join(f"[[Filler {rng.randrange(PAGES)}]]" for _ in range(LINKS_PER_PAGE))
    sources = f"sources: ['[[{cites}]]']\n" if cites else ""
    return f"---\ntype: note\n{sources}---\n# Filler {index}\n\n{links}\n".encode()


def _settle(root, writer):  # noqa: F811
    """Drain as the store thread does between requests, in one-second slices, until nothing is owed."""
    while derivation.drain(root, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS).cut:
        pass
    while derivation._OWED.pop(root, None) is not None:
        derivation.drain(root, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS)


def _commit_retrying(root, writer, change):  # noqa: F811
    """Commit as a writer does: on the retry outcome, let the store thread drain one slice and try again."""
    for _ in range(500):
        try:
            return write.commit(writer, change)
        except lineage_carry.LineagePending:
            derivation.drain(root, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS)
    raise AssertionError("a build write never sealed its lineage preparation")


def _quantiles(values):
    ordered = sorted(values)
    if not ordered:
        return {"count": 0}
    return {"count": len(ordered), "p50": statistics.median(ordered), "max": ordered[-1],
            "p99": ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))]}


def test_class_inheritance_at_the_load_target(served, writer, monkeypatch):  # noqa: F811
    # The service runs with the corpus cache on; the suite turns it off, and each write would then
    # rebuild its link resolver from a walk of every page.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    rng = random.Random(20261130)
    staging: list[float] = []
    real_stage = lineage_carry.stage

    def timed_stage(*args, **keywords):
        started = time.perf_counter()
        try:
            return real_stage(*args, **keywords)
        finally:
            staging.append(time.perf_counter() - started)

    monkeypatch.setattr(lineage_carry, "stage", timed_stage)
    compiled = policy.compile_documents({
        "scopes/classes.yaml": f"governance_version: 1\nid: {CLASS_SCOPE}\nsensitivity: [health]\n".encode(),
        "scopes/rest.yaml": f"governance_version: 1\nid: {RESIDUAL}\nresidual: true\n".encode(),
    })
    results: dict[str, object] = {"pages": PAGES, "hub_citers": HUB_CITERS, "links_per_page": LINKS_PER_PAGE}

    # Build: the hub Source, a small Source for sourced writes, its 300-citer rename target, and filler notes.
    build_started = time.monotonic()
    with library_scope():
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "seed", puts=(
            write.PagePut(HUB, b"---\ntype: source\nsensitivity: [health]\n---\n# Hub\n"),
            write.PagePut("Knowledge Base/Sources/Side.md", b"---\ntype: source\nsensitivity: [health]\n---\n# Side\n"),
            write.PagePut(RENAMED_TARGET, b"---\ntype: note\nsensitivity: [health]\n---\n# Assay\n"),
        )))
        for start in range(0, PAGES, CHUNK):
            puts = []
            for index in range(start, min(PAGES, start + CHUNK)):
                cites = "Hub" if index < HUB_CITERS else ("Assay" if index < HUB_CITERS + RENAME_CITERS else None)
                puts.append(write.PagePut(f"Knowledge Base/Notes/Filler {index}.md", _note(index, cites, rng)))
            _commit_retrying(served, writer, write.StoreChange(write.Origin.GOVERNED, "build", puts=tuple(puts)))
            _settle(served, writer)
    results["build_seconds"] = time.monotonic() - build_started
    # The service builds the corpus before it admits writers; each store commit then advances it.
    semantic_contract.warm_corpus_context(served)
    semantic_contract.warm_writer_enrichment(served)
    staging.clear()

    def unaffected_read() -> float:
        path = f"Knowledge Base/Notes/Filler {rng.randrange(HUB_CITERS + RENAME_CITERS, PAGES)}.md"
        started = time.perf_counter()
        with read.request_snapshot(served):
            page_admission.scopes_many(served, [path], compiled)
        return time.perf_counter() - started

    def sourced_write(index: int) -> tuple[float, bool]:
        path = f"Knowledge Base/Notes/Sourced {index}.md"
        text = "---\ntype: note\nsources: ['[[Side]]']\ninherited_sensitivity: [health]\n---\n# Sourced\n"
        started = time.perf_counter()
        try:
            vault_module.batch_atomic_write([planned(served, path, text)], vault_root=served, post_commit_fanout=False)
            return time.perf_counter() - started, True
        except lineage_carry.LineagePending:
            return time.perf_counter() - started, False

    baseline_reads = [unaffected_read() for _ in range(50)]
    baseline_writes = [sourced_write(index)[0] for index in range(20)]
    _settle(served, writer)

    # Hub raise: the writer retries on the pending outcome while the store thread walks between requests.
    with read.request_snapshot(served), read.snapshot(served) as view:
        hub_before = view.page(HUB).body.decode()
    raised = hub_before.replace("sensitivity: [health]", "sensitivity: [health, financial]")
    attempts, during_reads, during_writes, refused_writes = [], [], [], 0
    walk_started = time.monotonic()
    with library_scope():
        while True:
            started = time.perf_counter()
            try:
                vault_module.batch_atomic_write([planned(served, HUB, raised)], vault_root=served,
                                                post_commit_fanout=False)
                attempts.append(time.perf_counter() - started)
                break
            except lineage_carry.LineagePending:
                attempts.append(time.perf_counter() - started)
            elapsed, committed = sourced_write(1000 + len(attempts))
            during_writes.append(elapsed)
            refused_writes += not committed
            during_reads.append(unaffected_read())
            derivation.drain(served, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS)
    committed_at = time.monotonic()
    results["hub_raise"] = {
        "attempts": len(attempts), "seconds_to_commit": committed_at - walk_started,
        "attempt_in_boundary": _quantiles(attempts),
        "sourced_writes_during_walk": len(during_writes), "sourced_writes_refused": refused_writes,
        "sourced_write_in_boundary": _quantiles(during_writes),
    }

    # The restricted first read right after the commit: the citers are pending, so they are withheld.
    sample = [f"Knowledge Base/Notes/Filler {index}.md" for index in rng.sample(range(HUB_CITERS), 50)]
    started = time.perf_counter()
    with read.request_snapshot(served):
        withheld = page_admission.scopes_many(served, sample, compiled)
    results["restricted_first_read_seconds"] = time.perf_counter() - started
    results["restricted_first_read_released"] = len(withheld)
    _settle(served, writer)
    results["seconds_until_citers_current"] = time.monotonic() - committed_at
    with read.request_snapshot(served), read.snapshot(served) as view:
        stamps = page_lifetimes.by_path(view.connection, sample)
        proofs = page_sensitivity.current(view.connection, [(path, stamps[path].identity) for path in sample])
    results["citers_with_raised_class"] = sum("financial" in proof.classes.effective for proof in proofs.values())

    # A write that meets an abandoned slot: it gets the retry outcome at once instead of waiting.
    planned_note = lineage_carry.plan_and_amend(
        served, {"Knowledge Base/Notes/Abandoned.md": "---\ntype: note\nsources: ['[[Side]]']\n---\n# Gone\n"})[0]
    with derivation.scope(served):
        with read.request_snapshot(served), read.snapshot(served) as view:
            base, = view.connection.execute("SELECT generation FROM lineage_head").fetchone()
        lineage_stage.prepare(writer.handle.transaction, planned_note, base_generation=base,
                              commit_paths=["Knowledge Base/Notes/Abandoned.md"], budget_seconds=5)
    elapsed, committed = sourced_write(5000)
    results["write_meeting_abandoned_slot"] = {"in_boundary_seconds": elapsed, "committed": committed,
                                               "slot_lease_seconds": lineage_stage.LEASE_SECONDS}
    with derivation.scope(served):
        lineage_stage.tend(writer.handle.transaction,
                           clock=lambda: time.monotonic() + lineage_stage.LEASE_SECONDS + 1)

    # A rename that repairs 300 citers' links.
    rename_attempts = []
    with library_scope():
        while True:
            started = time.perf_counter()
            try:
                moved = commands.op_move_file(served, RENAMED_TARGET, "Knowledge Base/Notes/Assay results.md")
                rename_attempts.append(time.perf_counter() - started)
                break
            except lineage_carry.LineagePending:
                rename_attempts.append(time.perf_counter() - started)
                derivation.drain(served, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS)
    results["rename_300_citers"] = {"attempts": len(rename_attempts), "outcome": moved.get("outcome", "committed"),
                                    "in_boundary": _quantiles(rename_attempts)}
    results["staging_in_boundary"] = _quantiles(staging)
    results["unaffected_read"] = {"baseline": _quantiles(baseline_reads), "during_walk": _quantiles(during_reads)}
    results["sourced_write_baseline"] = _quantiles(baseline_writes)

    out = os.environ.get("EVERMATTER_LINEAGE_LOAD_OUT")
    if out:
        with open(out, "w", encoding="utf-8") as handle:
            json.dump(results, handle, indent=2, sort_keys=True)
    print(json.dumps(results, indent=2, sort_keys=True))

    assert results["citers_with_raised_class"] == len(sample)
    assert results["restricted_first_read_released"] == 0
    assert results["staging_in_boundary"]["max"] <= HOLD_BAR_SECONDS, results["staging_in_boundary"]
    assert results["restricted_first_read_seconds"] <= FIRST_READ_TARGET_SECONDS
