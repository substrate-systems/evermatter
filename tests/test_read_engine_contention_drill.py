"""The read-engine contention drill (serve-search-reads-from-a-rust-core, D13).

A store-mode vault at the load target answers a mix of requests while background work contends for the
interpreter, once per read engine, with the two engines paired on one runner in A/B then B/A order. The drill
reports each stage's p50 and p95, how much of it each engine served, and the figures that bound what any other
engine can gain. It judges the 0.7 bound, prints a verdict line and asserts nothing about it: a miss is a
finding for the owner, never a failed job.

    EVERMATTER_READ_ENGINE_DRILL_REPORT   the report's path; the drill runs only when it is set
    EVERMATTER_READ_ENGINE_DRILL_ENGINES  the two engines, `python,oracle` by default
    EVERMATTER_READ_ENGINE_DRILL_REPEATS  pairs, 5 by default
    EVERMATTER_READ_ENGINE_DRILL_SECONDS  the measured window of one arm, 90 by default

The oracle engine replays a tape that one extra `python` run records first, on its own copy of the vault. A run is
INVALID, and the verdict neither meets nor misses the bar, when that recording captured no index operation of
activation or find, or when an oracle arm answered under 90% of those operations from the tape: the arms would then
run the same code. A stage serves a request when its reply is neither refused nor degraded (D13), read from the
reply's own fields; the report names each unserved reason and each arm's tape counts by stage.
The embedding and CLIP lanes stay off on hosted runners (no model), so the index stages measured there are the
lexical ones that activation and the carry run: the vector and CLIP seams are covered by the seam tests. The
activations enter through the MCP door, under the live MCP path's request budget, and the report's `conditions`
names that choice, the vault's size and the background load, each with its reason.

    EVERMATTER_READ_ENGINE_DRILL_MODELS=1 loads the models on a host that has them: the arms run with the embedding
    and CLIP lanes on, the generated pages carry semantic units, the seed holds generated pictures, and a seed
    process builds every chunk, unit and CLIP vector before any arm copies it. A run whose recording then captured no
    vector-family operation of activation or find is INVALID.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

import pytest
from test_collection_store_migration import stop_writer
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401
from test_collection_store_s1_gate import _until
from test_records_contention_drill import views_settled
from test_served_write_load import Save, remember, save, warm_half
from test_vault_store_graph_readers import (
    CLAIM,
    EVIDENCE,
    GENERATED,
    KEEPER,
    KEEPER_PAGE,
    PAGES,
    RECALL_TURN,
    RIVAL,
    commit_linked,
    drill_subprocess_env,
    host_identity,
    linked_page,
    service_warm_up,
)
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_rederive import project
from test_vault_store_served import commit, store_thread

REPORT = os.environ.get("EVERMATTER_READ_ENGINE_DRILL_REPORT")
ENGINES = tuple(os.environ.get("EVERMATTER_READ_ENGINE_DRILL_ENGINES", "python,oracle").split(","))
REPEATS = int(os.environ.get("EVERMATTER_READ_ENGINE_DRILL_REPEATS", "5"))
SECONDS = float(os.environ.get("EVERMATTER_READ_ENGINE_DRILL_SECONDS", "90"))
#: The bar of D13: the second engine's p95 over the first's, as the median of the pairs.
BOUND = 0.7
SERVED_FLOOR = 0.95
MEMORY_CEILING = 1.1
STAGES = ("activation/owner", "activation/restricted", "find", "save")
#: The stages whose index operations the tape records and replays: a save acknowledges and reads no index.
INDEXED_STAGES = ("activation/owner", "activation/restricted", "find")
#: A run whose oracle arm answers less than this share of its index operations from the tape compares python with
#: python for the rest, so the verdict refuses it.
TAPE_HIT_FLOOR = 0.9
#: How long an arm waits, with no load yet, for both activations to serve before its window opens.
READY_SECONDS = 900.0
#: The engine operations whose time and served share the report names.
INDEX_OPERATIONS = (
    "admitted_frequencies", "admitted_rank", "carry_statistics", "select_chunks", "search", "best_chunks",
    "search_semantic_units", "clip_search_above_chance", "dense_reading", "related_band",
)
#: The tape's names for the operations that read vectors: the read engine's own closed set, beside its lexical
#: `admitted_*` and `carry_statistics`. A dense reading's taped lookups are named `dense.<lookup>`.
VECTOR_OPERATIONS = (
    "select_chunks", "search", "best_chunks", "search_semantic_units", "clip_search_above_chance", "related_band",
)
#: Every tenth generated page carries the tag that the restricted caller's policy withholds.
WITHHELD_EVERY = 10
TOMBSTONED = (10, 20, 30)
UPLOAD_THREADS = 2
MODELS = os.environ.get("EVERMATTER_READ_ENGINE_DRILL_MODELS") == "1"
# Opt-in: each arm traces its allocations and reports what its resident memory holds. It slows the arm, so its ratios are not read.
MEMORY = os.environ.get("EVERMATTER_READ_ENGINE_DRILL_MEMORY") == "1"
#: A performance-profile service's model settings, which every arm and the seed process run under when MODELS is
#: on. The recall encoder is the default one, so no setting names it; each arm reports what it resolved.
MODEL_ENV = {
    "EVERMATTER_DEVICE": "gpu",
    "EVERMATTER_SEMANTIC_SEGMENTS": "1",
    "EVERMATTER_PRELOAD_MODELS": "1",
    "EVERMATTER_ACTIVATION_TURN_SLICE": "on",
}
#: Typed observations per generated page when MODELS is on: `EVERMATTER_SEMANTIC_SEGMENTS` only times recordings,
#: so the pages' own observation lines are what give the unit index rows.
UNITS_PER_PAGE = 2
PICTURES = 200
PICTURE_FOLDER = "Knowledge Base/Pictures/Drill"
LOG = logging.getLogger("read_engine_drill")


def percentile(values, pct):
    """Nearest-rank percentile (the repository's one definition) of unsorted values; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(pct / 100.0 * len(ordered))) - 1]


# --------------------------------------------------------------------------------------------------------------- #
# Judging (pure, and tested below)
# --------------------------------------------------------------------------------------------------------------- #


def stage_p95(arm, stage):
    return percentile(arm["stages"].get(stage, {}).get("ms", []), 95)


def served_share(arm, stage):
    row = arm["stages"].get(stage)
    return None if not row or not row["requests"] else row["served"] / row["requests"]


def tape_totals(arm, stages=INDEXED_STAGES):
    """Tape outcomes (`recorded`, `hit`, `miss`) summed over the given stages of one arm. An arm without a tape sums to zero."""
    totals = defaultdict(int)
    for stage, operations in ((arm or {}).get("tape", {}).get("by_stage", {})).items():
        if stage in stages:
            for outcomes in operations.values():
                for outcome, number in outcomes.items():
                    totals[outcome] += number
    return totals


def vector_recorded(arm, stages=INDEXED_STAGES):
    """Answers that one arm's tape recorded for vector-family operations over the given stages."""
    return sum(
        outcomes.get("recorded", 0)
        for stage, operations in ((arm or {}).get("tape", {}).get("by_stage", {})).items() if stage in stages
        for op, outcomes in operations.items() if op in VECTOR_OPERATIONS or op.startswith("dense.")
    )


def tape_problems(arms, record, *, repeats, models=False):
    """Why a run cannot be judged: its tape never carried the load it is meant to bound. Empty for a valid run.

    The oracle's gain bound is the python run against a run that replays python's own answers. If the recording
    captured nothing, or an oracle arm answered under 90% of its index operations from the tape, the arms ran the
    same code and their ratio says nothing, so the verdict is neither MET nor MISSED. With the models loaded, a
    recording without one vector-family operation bounds the lexical stages alone, which is not what that run is for.
    """
    problems, figures = [], {"record_captured": None, "oracle": {}}
    captured = tape_totals(record)["recorded"] if record else 0
    figures["record_captured"] = captured
    if captured == 0:
        problems.append("the record arm captured no index operation of activation or find")
    if models:
        figures["record_vector_captured"] = vector_recorded(record)
        if figures["record_vector_captured"] == 0:
            problems.append("with the models loaded, the record arm captured no vector-family operation of activation or find")
    for repeat in range(repeats):
        arm = arms.get((repeat, "oracle"))
        if arm is None:
            continue
        totals = tape_totals(arm)
        hit, miss = totals["hit"], totals["miss"]
        figures["oracle"][str(repeat)] = {"hit": hit, "miss": miss}
        if hit + miss == 0 or hit / (hit + miss) < TAPE_HIT_FLOOR:
            problems.append(
                f"oracle arm {repeat} answered {hit} of {hit + miss} index operations of activation and find from the "
                f"tape (floor {TAPE_HIT_FLOOR:.0%})"
            )
    return problems, figures


def verdict(arms, first, second, *, repeats, record=None, models=False):
    """The bar of D13 for two engines: the median of the pairs, each figure computed from the arms alone.

    `arms` maps `(repeat, engine)` to the arm's report; `record` is the recording arm's report when `oracle` runs.
    A figure that cannot be computed is None and fails the bar that needs it: an unknown is never a pass. A run
    whose tape did not carry the load is INVALID, which the bar does not judge.
    """
    figures = {"engines": [first, second], "repeats": repeats, "pairs": []}
    problems, figures["tape"] = (
        tape_problems(arms, record, repeats=repeats, models=models) if "oracle" in (first, second) else ([], {})
    )
    figures["invalid"] = problems
    ratios, memory = [], []
    for repeat in range(repeats):
        a, b = arms.get((repeat, first)), arms.get((repeat, second))
        if a is None or b is None:
            figures["pairs"].append(None)
            continue
        pair = {"repeat": repeat}
        for stage in ("activation/owner", "activation/restricted", "find"):
            base, other = stage_p95(a, stage), stage_p95(b, stage)
            pair[stage] = None if not base or other is None else other / base
        ratios.append(pair)
        if a.get("peak_rss_mb") and b.get("peak_rss_mb"):
            memory.append(b["peak_rss_mb"] / a["peak_rss_mb"])
        figures["pairs"].append(pair)
    figures["median_p95_ratio"] = {
        stage: (statistics.median(r[stage] for r in ratios) if ratios and all(r[stage] is not None for r in ratios) else None)
        for stage in ("activation/owner", "activation/restricted", "find")
    }
    slowest_second = {stage: max((stage_p95(arms[(r, second)], stage) or 0 for r in range(repeats) if (r, second) in arms), default=None)
                      for stage in ("activation/owner", "find")}
    fastest_first = {stage: min((stage_p95(arms[(r, first)], stage) for r in range(repeats)
                                 if (r, first) in arms and stage_p95(arms[(r, first)], stage)), default=None)
                     for stage in ("activation/owner", "find")}
    figures["slowest_second_beats_fastest_first"] = {
        stage: None if slowest_second[stage] is None or fastest_first[stage] is None
        else slowest_second[stage] < fastest_first[stage]
        for stage in slowest_second
    }
    shares = {}
    for stage in STAGES:
        found = [served_share(arms[(r, second)], stage) for r in range(repeats) if (r, second) in arms]
        shares[stage] = None if not found or any(share is None for share in found) else statistics.median(found)
    figures["second_served_share"] = shares
    figures["median_memory_ratio"] = statistics.median(memory) if memory else None
    figures["leaked_withheld_paths"] = sum(arm.get("leaked_withheld_paths", 0) for arm in arms.values())
    checks = {
        # A pair that did not run, or has an unmeasured figure, leaves the median to the pairs that did: unknown fails.
        "every_pair_measured": len(ratios) == repeats and all(
            pair is not None and all(pair[stage] is not None for stage in ("activation/owner", "activation/restricted", "find"))
            for pair in figures["pairs"]
        ),
        "activation_p95_within_bound": figures["median_p95_ratio"]["activation/owner"] is not None
        and figures["median_p95_ratio"]["activation/owner"] <= BOUND,
        "find_p95_within_bound": figures["median_p95_ratio"]["find"] is not None
        and figures["median_p95_ratio"]["find"] <= BOUND,
        "slowest_second_beats_fastest_first": all(v is True for v in figures["slowest_second_beats_fastest_first"].values()),
        "served_share": all(share is not None and share >= SERVED_FLOOR for share in shares.values()),
        "memory": figures["median_memory_ratio"] is not None and figures["median_memory_ratio"] <= MEMORY_CEILING,
        "no_withheld_path_released": figures["leaked_withheld_paths"] == 0,
    }
    figures["checks"] = checks
    figures["state"] = "INVALID" if problems else "MET" if all(checks.values()) else "MISSED"
    figures["met"] = figures["state"] == "MET"
    owner = figures["median_p95_ratio"]["activation/owner"]
    tape = figures["tape"]
    tape_line = "" if not tape else (
        f"; tape: record captured {tape['record_captured']}"
        + (f" ({tape['record_vector_captured']} vector-family)" if "record_vector_captured" in tape else "")
        + ", oracle hit/miss "
        + (", ".join(f"{repeat}={n['hit']}/{n['miss']}" for repeat, n in tape["oracle"].items()) or "none")
    )
    if problems:
        figures["line"] = (
            f"READ ENGINE DRILL INVALID, not judged: {'; '.join(problems)}{tape_line}"
        )
    else:
        figures["line"] = (
            f"READ ENGINE DRILL {figures['state']} the bar: {second}/{first} activation p95 "
            f"{'unknown' if owner is None else f'{owner:.2f}'}x (bound {BOUND}x), "
            + ", ".join(f"{name}={'ok' if ok else 'MISS'}" for name, ok in checks.items()) + tape_line
        )
    return figures


def tape_fixture(**outcomes):
    """An arm's tape: `outcomes` (`recorded`, `hit`, `miss`) counted on one operation of the activation stage."""
    return {"by_stage": {"activation/owner": {"carry_statistics": outcomes}}}


def arm_fixture(ms_by_stage, *, served=None, rss=100.0, leaked=0, tape=None):
    return {
        "stages": {stage: {"ms": list(values), "requests": len(values), "served": len(values) if served is None else served}
                   for stage, values in ms_by_stage.items()},
        "peak_rss_mb": rss, "leaked_withheld_paths": leaked, "tape": tape if tape is not None else tape_fixture(hit=20),
    }


RECORD = {"tape": tape_fixture(recorded=20)}


def paired(first_ms, second_ms, **second):
    stages = ("activation/owner", "activation/restricted", "find", "save")
    return {
        (repeat, name): arm_fixture({stage: ms for stage in stages}, **extra)
        for repeat in range(3)
        for name, ms, extra in (("python", first_ms, {}), ("oracle", second_ms, second))
    }


def test_the_bar_is_met_only_when_every_figure_is_known_and_inside_it():
    met = verdict(paired([100] * 20, [60] * 20), "python", "oracle", repeats=3, record=RECORD)
    assert met["met"], met["line"]
    assert "MET the bar" in met["line"]
    assert not verdict(paired([100] * 20, [90] * 20), "python", "oracle", repeats=3, record=RECORD)["met"]
    # A degraded stage is not served, so degrading cannot meet the bar.
    assert not verdict(paired([100] * 20, [10] * 20, served=1), "python", "oracle", repeats=3, record=RECORD)["checks"]["served_share"]
    assert not verdict(paired([100] * 20, [60] * 20, rss=130.0), "python", "oracle", repeats=3, record=RECORD)["checks"]["memory"]
    assert not verdict(paired([100] * 20, [60] * 20, leaked=1), "python", "oracle", repeats=3, record=RECORD)["checks"]["no_withheld_path_released"]
    # A missing pair is unknown, and unknown fails.
    missing = paired([100] * 20, [60] * 20)
    del missing[(2, "oracle")]
    assert not verdict(missing, "python", "oracle", repeats=3, record=RECORD)["met"]


def test_the_slowest_repeat_of_the_second_engine_must_beat_the_fastest_of_the_first():
    arms = paired([100] * 20, [60] * 20)
    arms[(1, "oracle")] = arm_fixture({stage: [200] * 20 for stage in STAGES})  # one slow repeat, the median holds
    figures = verdict(arms, "python", "oracle", repeats=3, record=RECORD)
    assert figures["median_p95_ratio"]["activation/owner"] == pytest.approx(0.6)
    assert not figures["checks"]["slowest_second_beats_fastest_first"]


def test_a_stage_serves_only_a_reply_that_is_neither_refused_nor_degraded():
    ready = {"abstained": False, "map": {"state": "ready"}, "turn_slice": {"state": "ready"}}
    assert activation_outcome(ready) is None
    assert activation_outcome({"abstained": True, "abstention": {"reason": "index_warming"}}) == "abstained:index_warming"
    assert activation_outcome({**ready, "turn_slice": {"state": "skipped"}}) == "turn_slice:skipped"
    assert activation_outcome({**ready, "request_budget": {"applied": True}}) == "budget_limited"
    assert find_outcome(["hit"], [], [], []) is None
    assert find_outcome([], [], [], []) == "empty"
    assert find_outcome(["hit"], ["embeddings"], [], []) == "degraded:embeddings"


def test_a_run_whose_tape_did_not_carry_the_load_is_invalid_and_never_judged():
    fast = paired([100] * 20, [60] * 20)
    # Nothing recorded: every later figure compares python with python, so even a fast ratio is not a verdict.
    empty = verdict(fast, "python", "oracle", repeats=3, record={"tape": tape_fixture()})
    assert empty["state"] == "INVALID" and not empty["met"]
    assert empty["line"].startswith("READ ENGINE DRILL INVALID") and "captured no index operation" in empty["line"]
    assert verdict(fast, "python", "oracle", repeats=3)["state"] == "INVALID"  # no recording arm at all
    # An oracle arm that answered 80% from the tape is invalid, 90% is not, and an arm that asked nothing is invalid.
    for tape, state in ((tape_fixture(hit=9, miss=1), "MET"), (tape_fixture(hit=8, miss=2), "INVALID"), (tape_fixture(), "INVALID")):
        arms = paired([100] * 20, [60] * 20)
        arms[(1, "oracle")] = arm_fixture({stage: [60] * 20 for stage in STAGES}, tape=tape)
        figures = verdict(arms, "python", "oracle", repeats=3, record=RECORD)
        assert figures["state"] == state, figures["line"]
    # The counts are in the verdict line, and an engine pair without the oracle needs no tape.
    assert "oracle hit/miss 0=20/0, 1=0/0, 2=20/0" in figures["line"] and "record captured 20" in figures["line"]
    assert verdict(paired([100] * 20, [60] * 20), "python", "python", repeats=3)["state"] != "INVALID"
    # With the models loaded, a recording of the lexical carry alone bounds no vector stage; one dense lookup does.
    lexical = verdict(fast, "python", "oracle", repeats=3, record=RECORD, models=True)
    assert lexical["state"] == "INVALID" and "no vector-family operation" in lexical["line"]
    dense = {"tape": {"by_stage": {"find": {"dense.ranked": {"recorded": 1}}, **RECORD["tape"]["by_stage"]}}}
    assert verdict(fast, "python", "oracle", repeats=3, record=dense, models=True)["state"] == "MET"


# --------------------------------------------------------------------------------------------------------------- #
# The vault
# --------------------------------------------------------------------------------------------------------------- #


def withheld_paths(pages):
    return {linked_page(index, pages=pages)[0] for index in range(0, pages, WITHHELD_EVERY)}


def prepare_seed(root, pages, links):
    """The generated vault in store mode: a hub, tombstoned pages and a policy that withholds one tag."""
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance import lifecycle
    from evermatter.vault_store import derivation, write

    stop_writer()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(root, handle)
        for rel in (CLAIM, EVIDENCE, RIVAL):
            write.commit(writer, put(rel, PAGES[rel].encode()))
        write.commit(writer, put(KEEPER, KEEPER_PAGE))
        commit_linked(writer, pages, hub_links=links, link_cycle_pages=pages)
        project(writer, root)
        derivation.drain(root, writer)
    restrict_external(root, 'tags: ["cohort-0"]')
    # A governed page that is deleted leaves a tombstone, which takes the owner off the catalogue's own ranking and
    # onto the admitted branch that an engine serves.
    for index in TOMBSTONED:
        lifecycle.begin_deletion(
            root, source_rel=linked_page(index, pages=pages)[0], trash_rel=f"Knowledge Base/_trash/drill-{index}.md",
        )
    return {index: linked_page(index, pages=pages)[0] for index in TOMBSTONED}


# --------------------------------------------------------------------------------------------------------------- #
# One arm: runs in its own interpreter, as a serving process
# --------------------------------------------------------------------------------------------------------------- #


def response_paths(value):
    """Every string under a `path` key of a reply, which is what a caller may be shown."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "path" and isinstance(item, str):
                found.append(item)
            else:
                found.extend(response_paths(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(response_paths(item))
    return found


def activation_outcome(packet):
    """None when the activation served, else the reason it did not, read from the reply's own fields.

    A served activation (D13) is neither refused (`abstained`, named by `abstention.reason`) nor degraded: each lane
    that the drill reads is `ready`, and the reply carries no `request_budget` block, which appears only when the
    request budget skipped or truncated a stage.
    """
    if not isinstance(packet, dict):
        return "no_packet"
    if packet.get("abstained") is not False:
        abstention = packet.get("abstention") if isinstance(packet.get("abstention"), dict) else {}
        reason = "abstained:" + str(abstention.get("reason"))
        # A warming answer names what it waits on, so the report says which warm state the load re-armed.
        diagnostics = abstention.get("diagnostics")
        waiting_on = diagnostics.get("waiting_on") if isinstance(diagnostics, dict) else None
        return reason if waiting_on is None else f"{reason}:{waiting_on}"
    for lane in ("map", "turn_slice"):
        state = (packet.get(lane) or {}).get("state")
        if state != "ready":
            return f"{lane}:{state}"
    if "request_budget" in packet:
        return "budget_limited"
    return None


def find_outcome(hits, degraded, failed, partial):
    """None when the find served: it found pages, and no lane was skipped, failed or cut short (D13)."""
    for name, lanes in (("degraded", degraded), ("failed", failed), ("partial", partial)):
        if lanes:
            return f"{name}:{','.join(sorted(map(str, lanes)))}"
    return None if hits else "empty"


def activation(root, restricted):
    """One activation turn through the MCP door, as the owner or as the restricted external caller.

    The MCP request context binds the request budget that the live MCP path runs under, as the save stage's does.
    Without it the dispatcher binds the REST and CLI doors' short activation budget
    (`request_budget.ACTIVATION_DOOR_BUDGET_SECONDS`), which under this load ends the turn before the slice's
    compile reaches the index stages: the drill would then time the map alone.
    """
    import contextlib
    import uuid

    from evermatter import command_surface, commands, writer_lease
    from evermatter.governance.principal import library_scope, request_scope

    command = next(command for command in commands.COMMANDS if command.name == "activate_context")
    arguments = {"turn": RECALL_TURN, "max_chars": 8000}
    with (
        library_scope(),
        request_scope(EXTERNAL) if restricted else contextlib.nullcontext(),
        command_surface.mcp_request_context(str(uuid.uuid4()), tool=command.name, arguments=arguments),
    ):
        packet = writer_lease.invoke_command(command, root, **arguments)
    # A lane that did not run is a stage that did not serve: the drill never counts an abstention as an answer.
    return activation_outcome(packet), packet


def owner_find(root):
    """The owner's find: keyword ranking without models, and with them the default hybrid mode that `search_memory`
    runs, its automatic rerank decided by the policy that `search_memory` asks."""
    from evermatter import find

    degraded, failed, partial = [], [], []
    hits = find.find(
        root, query="lantern lighthouse", mode="hybrid" if MODELS else "keyword", scope="kb-only", limit=15,
        auto_rerank=MODELS and find.auto_rerank_allowed_by_policy(),
        degraded_out=degraded, failed_out=failed, partial_coverage_out=partial,
    )
    return find_outcome(hits, degraded, failed, partial), hits


def await_served_activations(root, seconds=READY_SECONDS):
    """Retry each activation, with no load yet, until it serves, and report what it waited on.

    A managed service builds its private-identity inventory and its activation index in the background. Until
    they finish, every activation abstains with `index_warming` after a wait of about a second and reads no index,
    so a window that opens before then measures no engine. The report says whether both callers served in time.
    """
    began = time.monotonic()
    waited_on, attempts = {}, 0
    ready = True
    for restricted in (False, True):
        caller = "restricted" if restricted else "owner"
        while True:
            attempts += 1
            try:
                outcome, _packet = activation(root, restricted)
            except Exception as failure:  # noqa: BLE001 - a failing activation is a reason to wait, then to report
                outcome = "error:" + type(failure).__name__
            if outcome is None:
                break
            waited_on[caller] = outcome
            if time.monotonic() - began > seconds:
                ready = False
                break
            time.sleep(2.0)
    return {"ready": ready, "seconds": time.monotonic() - began, "attempts": attempts, "waited_on": waited_on}


class Timings:
    """Durations by name, kept per thread-safe append."""

    def __init__(self):
        self.lock = threading.Lock()
        self.values = defaultdict(list)
        #: The same durations by the stage of the thread that spent them, so a report can give a stage's share.
        self.staged = defaultdict(lambda: defaultdict(float))
        #: Tape outcomes (`recorded`, `hit`, `miss`) by stage and operation: what the replay answered, per request kind.
        self.tape = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))

    def add(self, name, milliseconds):
        with self.lock:
            self.values[name].append(milliseconds)
            self.staged[name][getattr(THREAD, "stage", "background")] += milliseconds

    def count_tape(self, operation, outcome):
        # One foreground thread serves each stage, so the calling thread's stage names whose request asked.
        with self.lock:
            self.tape[getattr(THREAD, "stage", "background")][operation][outcome] += 1

    def wrap(self, name, function):
        def timed(*args, **kwargs):
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                self.add(name, (time.perf_counter() - started) * 1000)

        return timed


#: The stage that the current thread serves; a thread that serves none is background load.
THREAD = threading.local()


class TimedEngine:
    """The engine of a vault with each index operation timed. Everything else passes through."""

    def __init__(self, engine, timings):
        self._engine, self._timings = engine, timings
        if hasattr(engine, "count") and not getattr(engine, "counted_by_drill", False):
            # A taped engine counts each operation's outcome in its own `count`; the drill keeps the stage with it.
            engine.counted_by_drill, counted = True, engine.count

            def count(operation, outcome):
                timings.count_tape(operation, outcome)
                counted(operation, outcome)

            engine.count = count

    def __getattr__(self, name):
        attribute = getattr(self._engine, name)
        return self._timings.wrap("index." + name, attribute) if name in INDEX_OPERATIONS else attribute


def rss_mb():
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return None


def memory_breakdown():
    """What this process's resident memory holds: Python objects, numpy arrays, and the native rest (models, SQLite, interpreter)."""
    import tracemalloc

    numpy_domain = 389047  # numpy reports its array buffers to tracemalloc under this domain
    rollup = {}
    with open("/proc/self/smaps_rollup") as status:
        for line in status:
            name, _, value = line.partition(":")
            if value.strip().endswith("kB"):
                rollup[name] = int(value.split()[0]) / 1024
    snapshot = tracemalloc.take_snapshot()
    arrays = snapshot.filter_traces([tracemalloc.DomainFilter(True, numpy_domain)])
    objects = snapshot.filter_traces([tracemalloc.DomainFilter(False, numpy_domain)])
    numpy_mb = sum(stat.size for stat in arrays.statistics("filename")) / 2**20
    python_mb = sum(stat.size for stat in objects.statistics("filename")) / 2**20
    tracing_mb = tracemalloc.get_tracemalloc_memory() / 2**20
    rss = rollup.get("Rss", 0.0) - tracing_mb
    return {
        "rss_mb": rss, "anonymous_mb": rollup.get("Anonymous", 0.0) - tracing_mb, "swap_mb": rollup.get("Swap", 0.0),
        "python_objects_mb": python_mb, "numpy_arrays_mb": numpy_mb, "native_rest_mb": rss - python_mb - numpy_mb,
        "tracing_overhead_mb": tracing_mb,
        "python_top_files": [
            {"file": stat.traceback[0].filename.split("site-packages/")[-1].split("/src/")[-1], "mb": stat.size / 2**20}
            for stat in objects.statistics("filename")[:15]
        ],
    }


def vector_counts(root):
    """What the vault's vector sidecars hold, read from the sidecars themselves."""
    from evermatter import embeddings

    index = embeddings.get_embedding_index(root)
    units = index.semantic_unit_parent_states()
    return {
        "pages_with_vectors": len(index.row_paths()), "chunk_rows": index.chunk_count(),
        "unit_rows": sum(len(keys) for _generations, keys in units.values()), "unit_pages": len(units),
        "clip_pictures": embeddings.get_clip_index(root).picture_count(),
    }


def model_conditions(root):
    """The model conditions this arm ran under, as the process resolved them rather than as the drill set them."""
    from evermatter import accel, embedding_backend, embeddings, find, mode, semantic_segments

    resident = embeddings.activation_fingerprint() is not None
    profile = getattr(embeddings.get_model(), "profile", None) if resident else None
    try:
        device = accel.select_device(override_env="EVERMATTER_EMBED_DEVICE")
    except Exception as error:  # noqa: BLE001 - an unresolvable device is a condition to report, not a failed arm
        device = "unresolved:" + type(error).__name__
    return {
        "encoder": embeddings.MODEL_NAME, "encoder_resident": resident, "backend": embedding_backend.resolve_backend(),
        "quantization": getattr(profile, "quantization", None),
        # A served encoder runs its ONNX artefact on the CPU whatever the device; the device moves the CLIP image
        # tower and the reranker, and only where torch is installed.
        "device_requested": os.environ.get("EVERMATTER_DEVICE"), "device_resolved": device,
        "preload_models": mode.preload_models(), "semantic_segments": semantic_segments.semantic_segments_enabled(),
        "activation_turn_slice": os.environ.get("EVERMATTER_ACTIVATION_TURN_SLICE"),
        "clip_enabled": embeddings.clip_enabled(), "find_auto_rerank": find.auto_rerank_allowed_by_policy(),
        **vector_counts(root),
    }


def write_pictures(root):
    """`PICTURES` small PNGs in the managed root, each its own block pattern, as an outside copy adds pictures."""
    import numpy as np
    from PIL import Image

    rels = []
    for number in range(PICTURES):
        rel = f"{PICTURE_FOLDER}/picture-{number:04d}.png"
        blocks = np.random.default_rng(number).integers(0, 256, size=(8, 8, 3), dtype=np.uint8)
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(blocks.repeat(8, axis=0).repeat(8, axis=1)).save(root / rel)
        rels.append(rel)
    return rels


def build_seed_models(root, output):
    """Give the seed its pictures and every chunk, unit and CLIP vector, by the paths a store-mode service takes.

    The importer records each outside picture and commits its page from the store thread, the media backfill embeds
    each picture with the CLIP image tower, and the store-mode vector drain embeds every page until the store vouches
    for all of them. It runs in a process of its own, so the drill's process never loads a model, and it fails
    unless the result is complete: an arm that copied a half-built seed would time a drain, not a read.
    """
    from evermatter import backfill, embeddings, readiness, writer_lease
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import importer, projector, read, vectors

    began = time.perf_counter()
    readiness.reset()
    readiness.manage_runtime()
    turns, embedded = 0, 0
    # The service's watcher imports as an owner-local worker; unbound, the seed is the restricted floor and is refused.
    with library_scope(), store_thread(root, startup_seconds=1800, shutdown_seconds=120):
        projections = projector.Projector(root)
        projections.start()
        try:
            _until(lambda: writer_lease.get_manager().status().get("collection_store", {}).get("status") == "admitted",
                   seconds=1800)
            _until(lambda: views_settled(root), seconds=1800)
            pictures = write_pictures(root)
            imported = importer.Importer(root).import_paths(pictures)
            assert not imported.media_failed, imported.media_failed
            # The backfill embeds a picture only once its page is on disk.
            _until(lambda: views_settled(root) and all((root / f"{rel}.md").is_file() for rel in pictures), seconds=1800)
            clip = backfill.backfill_media(root, do_ocr=False, do_clip=True, log_fn=LOG.info)
            while True:
                drained = vectors.drain(root)
                turns, embedded = turns + 1, embedded + drained.embedded
                assert drained.blocked is None, drained.blocked
                if not drained.more and not drained.progressed:
                    break
        finally:
            projections.stop()
    withheld = vectors.withheld(root, embeddings.get_embedding_index(root))
    with read.snapshot(root) as view:
        store_pages = sum(1 for _page in view.pages())
    seed = {
        "seconds": time.perf_counter() - began, "pictures": len(pictures), "pictures_derived": len(imported.media_derived),
        "pictures_failed": dict(imported.media_failed), "clip_indexed": clip.clip_indexed, "drain_turns": turns,
        "pages_embedded": embedded, "store_pages": store_pages,
        "withheld": "everything" if withheld.everything else len(withheld.paths), **vector_counts(root),
    }
    Path(output).write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")


def run_arm(root, output, kind, seconds, pages):
    """Warm as a service warms, then run the mix for `seconds` under the background load, and write the report."""
    from evermatter import (
        index_sync,
        lexstore,
        read_engine,
        readiness,
        runtime_resources,
        semantic_drain,
        warmup,
        writer_lease,
    )
    from evermatter.vault_store import projector

    timings = Timings()
    vector_drain, models = None, None
    real_engine_for = read_engine.engine_for
    withheld = withheld_paths(pages)
    tombstoned = {linked_page(number, pages=pages)[0] for number in TOMBSTONED}
    originals = {}
    stop = threading.Event()
    peak = {"mb": rss_mb() or 0.0}
    stages = {name: {"ms": [], "cpu_ms": [], "requests": 0, "served": 0, "errors": 0, "unserved": {}} for name in STAGES}
    leaked, background = [0], {"uploads": 0, "upload_refusals": 0, "drain_passes": 0, "warm_passes": 0}
    guard = threading.Lock()

    def request(stage, function):
        started, cpu = time.perf_counter(), time.thread_time()
        try:
            outcome, reply = function()
            error = False
        except Exception as failure:  # noqa: BLE001 - a failed request is a stage that did not serve; the report counts it
            LOG.exception("%s failed", stage)
            outcome, reply, error = "error:" + type(failure).__name__, None, True
        served = outcome is None
        elapsed, cpu_ms = (time.perf_counter() - started) * 1000, (time.thread_time() - cpu) * 1000
        with guard:
            row = stages[stage]
            row["requests"] += 1
            row["served"] += bool(served)
            row["errors"] += error
            if outcome is not None:
                # Why a request did not serve, by the reply's own words: the next run names its cause from this.
                row["unserved"][outcome] = row["unserved"].get(outcome, 0) + 1
            row["ms"].append(elapsed)
            row["cpu_ms"].append(cpu_ms)
            if reply is not None:
                # A tombstone binds every caller; the policy's tag binds the restricted one alone.
                banned = withheld if stage == "activation/restricted" else tombstoned
                leaked[0] += len(banned.intersection(response_paths(reply)))
        return served

    def foreground(stage, function):
        THREAD.stage = stage
        while not stop.is_set():
            request(stage, function)

    index = [0]

    def save_once():
        with guard:
            index[0] += 1
            number = index[0]
        now = time.perf_counter()
        row = save(root, Save("remember", "remember", remember(f"Engine drill {kind} {number}")), number, now, now, 0)
        return (None if row["committed"] is True else "not_committed"), None

    def upload(number):
        local = 0
        while not stop.is_set():
            local += 1
            rel = f"Reference/Engine Upload {kind} {number} {local}.md"
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(f"# Upload {number} {local}\n\nA lantern ledger page.\n", encoding="utf-8")
            try:
                commit(root, refresh=(rel,))
                with guard:
                    background["uploads"] += 1
            except Exception:  # noqa: BLE001 - a busy boundary is the load's own refusal, counted
                with guard:
                    background["upload_refusals"] += 1
            stop.wait(0.2)

    def drain():
        while not stop.is_set():
            try:
                index_sync.drain_deferred_work(root)
                with guard:
                    background["drain_passes"] += 1
            except Exception:  # noqa: BLE001 - the pass reports its own failure; the load goes on
                LOG.exception("derived drain pass failed")
            stop.wait(1.0)

    def warm_pass():
        stop.wait(seconds / 3)
        if stop.is_set():
            return
        try:
            warmup.warm_all(root)
            with guard:
                background["warm_passes"] += 1
        except Exception:  # noqa: BLE001 - the pass is background load; its failure is reported, not fatal
            LOG.exception("warm-up pass failed")

    def busy():
        # Pure Python: it holds the interpreter whenever the scheduler lets it, as a service's own threads do.
        counter = 0
        while not stop.is_set():
            for number in range(2000):
                counter += number * number % 7

    def sample_rss():
        while not stop.is_set():
            current = rss_mb()
            if current:
                peak["mb"] = max(peak["mb"], current)
            stop.wait(0.2)

    readiness.reset()
    readiness.manage_runtime()
    runtime_resources.configure_gil_switch_interval()
    with store_thread(root, startup_seconds=1800, shutdown_seconds=120):
        projections = projector.Projector(root)
        projections.start()
        # A service starts the store-mode vector drain beside the projector, and with the models loaded it embeds the
        # window's saves and uploads; without it every dense read would withhold more pages as the window goes on.
        vector_drain = semantic_drain.start(root) if MODELS else None
        try:
            # The store-mode start of the Records and served save drills: the store is admitted, the projector runs,
            # the vault's history pages are published, and a save has committed, so the writer lease is held and no
            # handoff is open when the window begins. A request before that answers COLLECTION_STORE_BUSY, and the
            # store's scope pass refuses to write without the lease.
            _until(lambda: writer_lease.get_manager().status().get("collection_store", {}).get("status") == "admitted",
                   seconds=1800)
            _until(lambda: views_settled(root), seconds=1800)
            warm_half(root, (kind,), "read-engine-drill")
            service_warm_up(root)
            # One pass of the mix before the window, so every engine reads warm caches and a recording run has
            # seen each query. The warm-up's own requests are not in the figures. The window opens only once both
            # activations serve; an arm that never gets there reports it, and the verdict refuses the run.
            readiness_report = await_served_activations(root)
            owner_find(root)
            resolved = read_engine.resolve(root).as_dict()
            admitted_build = ("_admitted_corpus_statistics", "_request_admitted_paths")
            originals = {name: getattr(lexstore.LexicalStore, name) for name in admitted_build}
            read_engine.engine_for = lambda vault: TimedEngine(real_engine_for(vault), timings)
            for name, original in originals.items():
                setattr(lexstore.LexicalStore, name, timings.wrap("admitted_build." + name, original))
            cpu_before, began = time.process_time(), time.perf_counter()
            threads = [
                threading.Thread(target=foreground, args=(stage, function), daemon=True)
                for stage, function in (
                    ("activation/owner", lambda: activation(root, False)),
                    ("activation/restricted", lambda: activation(root, True)),
                    ("find", lambda: owner_find(root)),
                    ("save", save_once),
                )
            ] + [threading.Thread(target=upload, args=(n,), daemon=True) for n in range(UPLOAD_THREADS)] + [
                threading.Thread(target=target, daemon=True) for target in (drain, warm_pass, busy, sample_rss)
            ]
            for thread in threads:
                thread.start()
            time.sleep(seconds)
            stop.set()
            for thread in threads:
                thread.join(timeout=300)
            wall = time.perf_counter() - began
            cpu = time.process_time() - cpu_before
            models = model_conditions(root) if MODELS else None
        finally:
            read_engine.engine_for = real_engine_for
            for name, original in originals.items():
                setattr(lexstore.LexicalStore, name, original)
            if vector_drain is not None:
                vector_drain.stop(timeout=120)
            projections.stop()
    requests = sum(row["requests"] for row in stages.values())
    tape_by_stage = {stage: {op: dict(outcomes) for op, outcomes in ops.items()} for stage, ops in timings.tape.items()}
    operations = {
        name.removeprefix("index."): {"calls": len(values), "p50_ms": percentile(values, 50), "p95_ms": percentile(values, 95)}
        for name, values in timings.values.items() if name.startswith("index.")
    }
    report = {
        "kind": kind, "engine": resolved, "seconds": wall, "stages": stages,
        "ready_before_window": readiness_report,
        "index_operations": operations,
        # Every taped engine of this process: the recorder reports as `python`, the replay as `oracle`.
        "tape": {"engines": read_engine.report()["engines"], "by_stage": tape_by_stage},
        # Python builds the admitted set on every engine (D5), so both arms of a pair report it, by stage.
        "admitted_set_build_ms": {
            name.removeprefix("admitted_build."): {
                "calls": len(values), "total_ms": sum(values), "p95_ms": percentile(values, 95),
                "by_stage_total_ms": dict(timings.staged[name]),
            }
            for name, values in timings.values.items() if name.startswith("admitted_build.")
        },
        "peak_rss_mb": peak["mb"],
        "python_cpu_ms_per_request": cpu * 1000 / requests if requests else None,
        "second_decision_rejections": None,
        "second_decision_note": "the count lands with the engine's second decision (task 3.3); the seam reports what a caller was shown",
        "leaked_withheld_paths": leaked[0],
        "background": background,
        "switch_interval_s": sys.getswitchinterval(),
        "embeddings": "off" if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS") else "on",
        "models": models,
        "memory": memory_breakdown() if MEMORY else None,
    }
    Path(output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------------------------------------------- #
# The drill
# --------------------------------------------------------------------------------------------------------------- #


def conditions(pages, links):
    """What every arm measures under, each choice with its reason, so a reader can tell what the figures bound."""
    from evermatter import request_budget

    return {
        "door": {
            "surface": "mcp", "request_budget_seconds": request_budget.budget_seconds(),
            "why": "the live MCP path's request budget, which the save stage already runs under; the REST and CLI "
                   "doors' activation budget ends a contended turn before its slice reaches the index stages",
        },
        "vault": {
            "pages": pages, "hub_links": links, "corpus": "generated linked notes, each matching the turn's words",
            "why": "the engines job defaults to spike 1's smaller corpus size, so that a contended arm completes "
                   "enough requests in its window for a p95; the load target stays selectable",
        },
        "background": {
            "upload_threads": UPLOAD_THREADS, "derived_drain": True, "warm_up_passes": 1, "busy_threads": 1,
            "vector_drain": MODELS,
            "why": "D13's background load, at the service's switch interval (each arm reports it); with the models "
                   "loaded, the store-mode vector drain a service starts embeds the window's writes",
        },
        "find": {
            "caller": "owner", "mode": "hybrid", "result_level": "auto", "scope": "kb-only",
            "note": "the default hybrid mode that search_memory runs, so the find reaches the vector and CLIP lanes; "
                    "its automatic rerank follows search_memory's policy (each arm reports it). A query without unit "
                    "predicates ranks pages, so the find reaches no unit search",
        } if MODELS else {
            "caller": "owner",
            "note": "an owner's keyword find ranks on the catalogue, which stays in Python (D4), so it reaches no "
                    "engine operation and its ratio bounds no core",
        },
        "models": {
            "settings": MODEL_ENV, "units_per_page": int(os.environ["EVERMATTER_ADMISSION_DRILL_UNITS"]),
            "pictures": PICTURES,
            "why": "the settings of a performance-profile service; each arm reports what its process resolved, and "
                   "the seed reports what its sidecars hold",
        } if MODELS else None,
    }


def run_subprocess_arm(root, state, arm_dir, vault_id, kind, env, seconds, pages):
    """Run one arm on a copy of the seed. The placement manifest binds the resolved vault path, so the copy takes the
    seed's path only while its process runs."""
    output = arm_dir / f"{kind}.json"
    (arm_dir / "vault").rename(root)
    (arm_dir / "state").rename(state)
    try:
        process = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), str(root), str(output), kind, str(seconds), str(pages)],
            env=drill_subprocess_env() | env | {
                "EVERMATTER_WRITER_LEASE_VAULT_ID": vault_id,
                "EVERMATTER_WRITER_LEASE_STATE_DIR": str(arm_dir / "lease"),
                "EVERMATTER_WRITER_LEASE_TTL": "30",
            },
            timeout=int(seconds) + 5400, check=False,
        )
        returncode = process.returncode
    except subprocess.TimeoutExpired:
        returncode = None
    finally:
        root.rename(arm_dir / "vault")
        state.rename(arm_dir / "state")
    return (json.loads(output.read_text(encoding="utf-8")) if output.exists() else None), returncode


def run_seed_models(root, output, pages):
    """Run `build_seed_models` on the seed in place, under the drill's own lease, and return what it reports."""
    process = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(root), str(output), "seed", "0", str(pages)],
        env=drill_subprocess_env() | {"EVERMATTER_WRITER_LEASE_TTL": "30"}, timeout=7200, check=False,
    )
    assert process.returncode == 0 and output.exists(), ("seed models", process.returncode)
    return json.loads(output.read_text(encoding="utf-8"))


@pytest.mark.skipif(not REPORT, reason="Explicit load drill")
@pytest.mark.timeout(int(os.environ.get("EVERMATTER_READ_ENGINE_DRILL_TIMEOUT_SECONDS", "19800")))
def test_read_engine_contention_drill(stored, tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    from evermatter import state_paths
    from evermatter.writer_lease import LeaseConfig, LeaseCoordinatorClient

    # As the served save and Records drills run: the suite's corpus cache is off, and each save would then build the
    # whole corpus on the store thread and outlast its wait. The arms inherit this environment.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    if MODELS:
        for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_CLIP"):
            monkeypatch.delenv(name, raising=False)
        for name, value in MODEL_ENV.items():
            monkeypatch.setenv(name, value)
        # `linked_page` reads it as it writes each page.
        monkeypatch.setenv("EVERMATTER_ADMISSION_DRILL_UNITS", os.environ.get("EVERMATTER_ADMISSION_DRILL_UNITS", str(UNITS_PER_PAGE)))
    assert len(ENGINES) == 2 and set(ENGINES) <= {"python", "oracle"}, ENGINES
    first, second = ENGINES
    pages = GENERATED
    # Half the pages link to the hub, as at the store-mode drill's load target, whatever size the run sets.
    links = min(pages, int(os.environ.get("EVERMATTER_ADMISSION_DRILL_LINKS", str(pages // 2))))
    report = {
        "schema_version": 1, "pages": pages, "hub_links": links, "host": host_identity(), "engines": list(ENGINES),
        "repeats": REPEATS, "seconds_per_arm": SECONDS, "state": "partial", "arms": {},
        "conditions": conditions(pages, links),
    }
    if os.environ.get("GITHUB_ACTIONS") == "true":
        report["runner"] = {key.lower(): os.environ.get(key) for key in (
            "RUNNER_NAME", "RUNNER_OS", "RUNNER_ARCH", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA",
        )}
    report_path = Path(REPORT)
    report["tombstoned"] = sorted(prepare_seed(stored, pages, links).values())
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if MODELS:
        # The seed process writes under this process's lease identity, which a writer still held here would refuse.
        stop_writer()
        report["seed"] = run_seed_models(stored, tmp_path / "seed-models.json", pages)
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        seed_models = report["seed"]
        assert seed_models["withheld"] == 0 and seed_models["clip_pictures"] == PICTURES, seed_models
        assert seed_models["chunk_rows"] and seed_models["unit_rows"], seed_models

    state = state_paths.state_store_root()
    seed_config = LeaseConfig.from_env()
    assert seed_config.url == coordinator_url
    seed_fence = LeaseCoordinatorClient(seed_config).collection_store_fence()
    assert seed_fence.enrolled
    seed = tmp_path / "engine-seed"
    seed.mkdir()
    stored.rename(seed / "vault")
    state.rename(seed / "state")
    tape = tmp_path / "oracle.tape"
    arms, recording = {}, None

    def arm(label, kind, env, seconds):
        arm_dir = tmp_path / label.replace("/", "-")
        shutil.copytree(seed, arm_dir)
        vault_id = f"read-engine-drill-{label.replace('/', '-')}"
        operator = LeaseCoordinatorClient(replace(seed_config, vault_id=vault_id, token=OPERATOR_SECRET))
        fence = operator.transition_collection_store_fence(expected_generation=0, store_id=seed_fence.store_id)
        assert fence.generation == seed_fence.generation
        try:
            data, returncode = run_subprocess_arm(stored, state, arm_dir, vault_id, kind, env, seconds, pages)
        finally:
            # Each arm's copy is the size of the vault: keep one on disk at a time.
            shutil.rmtree(arm_dir, ignore_errors=True)
        report["arms"][label] = {"returncode": "timed out" if returncode is None else returncode, **(data or {})}
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        assert returncode == 0 and data is not None, (label, returncode)
        return data

    try:
        if "oracle" in ENGINES:
            # The recording is a warm run of the python engine, on a copy of its own and never measured. Its window
            # is as long as a measured arm's, so the saves and uploads walk the vault through the same sizes and a
            # query whose row limit grows with the corpus asks nothing the tape lacks.
            recording = arm("record", "record", {"EVERMATTER_READ_ENGINE": "python", "EVERMATTER_READ_ORACLE_RECORD": str(tape)}, SECONDS)
        # A recording that captured nothing leaves the oracle nothing to replay: the measured arms would compare
        # python with python, so they do not run, and the verdict reports the run INVALID with its reasons.
        for repeat in range(REPEATS if "oracle" not in ENGINES or tape_totals(recording)["recorded"] else 0):
            # A/B on even repeats and B/A on odd ones, so a slow runner minute reaches both engines alike.
            for engine in (ENGINES if repeat % 2 == 0 else ENGINES[::-1]):
                env = {"EVERMATTER_READ_ENGINE": engine}
                if engine == "oracle":
                    env["EVERMATTER_READ_ORACLE_REPLAY"] = str(tape)
                arms[(repeat, engine)] = arm(f"{repeat}/{engine}", "measure", env, SECONDS)
    finally:
        (seed / "vault").rename(stored)
        (seed / "state").rename(state)
    report["verdict"] = verdict(arms, first, second, repeats=REPEATS, record=recording, models=MODELS)
    report["state"] = "measured"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(report["verdict"]["line"])  # noqa: T201 - the drill's verdict line, read in the job's log


if __name__ == "__main__":
    root_arg, output_arg, kind_arg, seconds_arg, pages_arg = sys.argv[1:]
    if kind_arg == "seed":
        build_seed_models(Path(root_arg), Path(output_arg))
    else:
        if MEMORY:
            import tracemalloc

            tracemalloc.start()
        run_arm(Path(root_arg), Path(output_arg), kind_arg, float(seconds_arg), int(pages_arg))
