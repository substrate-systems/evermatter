"""Store-mode bookkeeping in a served process (OpenSpec make-vault-store-canonical 4.1, 4.2, 6.4).

The service starts as a service starts (``writer_lease.start_server_lifecycle``), so the store
thread binds its own production writer (``preview.preview_store`` over the runtime's checkout) and
each write meets the store's real lease check, which requires the writing thread to hold the vault
boundary. The projector, the importer and the media writers reach the store thread through
``projector.store_thread_runner``, which takes that boundary on the store thread.
"""

from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import hashlib
import json
import logging
import os
import shutil
import signal
import sqlite3
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_media_store as media_store_suite
import test_vault_store_read_write as read_write
from test_evidence_custody_default import LABEL, _send, upload_env  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_media_store import _offload, _volume
from test_scene_frames import _FakeImg, _scene
from test_vault_store_binary_writers import VIDEO, frame_rows
from test_vault_store_bypass_writers import RAW_SOURCE, govern
from test_vault_store_derivation_queue import HOLD_GROWTH_LIMIT_MS, SLOW_DERIVATION_SECONDS, holds
from test_vault_store_governed_writers import tombstones
from test_vault_store_media import PICTURE, PICTURE_BYTES
from test_vault_store_migration import ALPHA, BETA, DIAGRAM, DIAGRAM_BYTES, vault  # noqa: F401
from test_vault_store_write_path import bm25_paths, store_rows

from evermatter import (
    commands,
    deferred_index,
    dreamer,
    dreamer_policy,
    dreamer_store,
    epistemic_graph,
    extract,
    extraction_parts,
    freshness,
    graph_drain,
    lexstore,
    media_bindings,
    media_jobs,
    media_replicas,
    media_store,
    media_worker,
    mutation_lock,
    readiness,
    relation_review,
    reserved_paths,
    scene_frames,
    schema,
    semantic_contract,
    semantic_drain,
    server_runtime,
    service_standby,
    warmup,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, runtime
from evermatter.governance import lifecycle
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.records import _due_state_carrier as record_due_state_carrier
from evermatter.vault_store import derivation, derive, importer, projector, read, rederive, write
from evermatter.vault_store import media as store_media
from evermatter.vault_store import mode as store_mode
from evermatter.writer_lease import get_manager

pytestmark = pytest.mark.timeout(300)

stored = read_write.stored
selected_store = media_store_suite.selected_store

SCHEMA = "Knowledge Base/_Schema"
NOTES = "Knowledge Base/Notes"


def worker_writes(monkeypatch, enabled=True):
    """Run the rest of the test as a process on one arm of the S1 switch, which a service pins at
    its start (``runtime.worker_writes_enabled``). A process that starts holds no corpus."""
    monkeypatch.setattr(runtime, "_WORKER_WRITES", enabled)
    semantic_contract.reset_corpus_context_cache()


def records_due_state(monkeypatch):
    """Give Records writes their due-state carrier, which the ``vault`` fixture turns off."""
    from evermatter import records

    monkeypatch.setattr(records, "_due_state_carrier", record_due_state_carrier)


@pytest.fixture
def service(stored, monkeypatch):
    """The service's own store thread over the store-mode vault, started as a service starts it.

    It records when each registry tick starts and how it ends: ``ended`` when a request ended its
    wait for the vault boundary (``StoreServer._maintaining``), ``returned`` otherwise.
    """
    ticks = SimpleNamespace(entered=[], ended=[], returned=[])
    real = runtime.StoreServer._registry_tick

    def recording(self):
        ticks.entered.append(time.monotonic())
        try:
            outcome = real(self)
        except mutation_lock.WaitEnded:
            ticks.ended.append(time.monotonic())
            raise
        ticks.returned.append(time.monotonic())
        return outcome

    monkeypatch.setattr(runtime.StoreServer, "_registry_tick", recording)
    with store_thread(stored):
        yield ticks


@contextmanager
def store_thread(root, *, startup_seconds=60, shutdown_seconds=None):
    """The service's store thread on ``root``, as a service starts it, but with no projector."""
    manager = writer_lease.start_server_lifecycle()
    server = None
    try:
        deadline = time.monotonic() + startup_seconds
        while (server := runtime._SERVERS.get(root.resolve())) is None or server.runtime is None:
            assert time.monotonic() < deadline, "the store thread did not open the store"
            time.sleep(0.05)
        yield
    finally:
        if shutdown_seconds is None:
            manager.close()
        else:
            manager.close(deadline=time.monotonic() + shutdown_seconds)
        if server is not None:
            server.thread.join(10)
        writer_lease._MANAGERS.pop(manager.config, None)


def call(root, tool, **arguments):
    """One MCP command as the owner, through the dispatcher that routes a write to the store.

    It injects what the server injects: the vault, and its source schema for a command that needs
    it.
    """
    command = next(c for c in commands.product_commands_for("mcp") if c.name == tool)
    injected = (root, schema.load_source_schema(root)) if command.needs_schema else (root,)
    with request_scope(owner_principal(surface="mcp")):
        return writer_lease.invoke_command(command, *injected, **arguments)


def commit(root, **change):
    """A governed store commit through the store thread's door, as a background writer sends one."""
    projector.store_thread_runner(root)(
        lambda writer: write.commit(
            writer, write.StoreChange(write.Origin.GOVERNED, "served test", **change)
        )
    )


@pytest.mark.parametrize("vault", [{"work_item_name": "Observations.v1.md"}], indirect=True)
def test_recall_does_not_count_a_retired_alias_as_an_ordinary_relation(stored, service):
    from test_collection_store_migration import WORK

    from evermatter import vault as paths
    from evermatter.collection_store import conversion, preview
    from evermatter.governance.principal import library_scope

    with library_scope():
        (retired,) = store_rows(stored, (
            "SELECT i.view_path FROM items i JOIN collections c USING(collection_id) "
            "WHERE c.manifest_path = ? LIMIT 1"
        ), WORK)[0]
        assert retired.endswith("/Observations.v1.md")
        assert conversion.convert(stored, WORK, why="Retire the item view")["phase"] == "complete"
        title = retired.removesuffix(".md")
        origin = "Knowledge Base/Notes/Retired origin.md"
        commit(stored, puts=(
            write.PagePut("Knowledge Base/Notes/Retired title.md", f"---\ntitle: {title}\n---\n\n# Former item\n".encode()),
            write.PagePut(origin, (
                f"# Retired origin\n\n## Claim\n- relations: derived_from: [[{retired}]]\n\n"
                "The archived signal has no ordinary page endpoint.\n"
            ).encode()),
        ))
        assert preview.bound_writer(stored) is None
        assert paths.normalize_wikilink(retired, stored)[0] == title
        with pytest.raises(paths.UnresolvedWikilinkError):
            paths.normalize_wikilink(retired, stored, strict=True)
        arguments = dict(query="archived signal", mode="keyword", scope="kb-only", result_level="unit", limit=2, graph=False)
        assert origin in {hit["parent_path"] for hit in commands.op_ask_memory(stored, **arguments)["hits"]}
        filtered = commands.op_ask_memory(stored, filters={"unit.dimension": {"$eq": "provenance"}}, **arguments)
        assert filtered["hits"] == []


def test_a_collection_snapshot_and_its_page_reads_share_the_same_commit(stored, service):
    server = runtime._server(stored)
    earlier = b"# Earlier page\n"
    later = b"# Later page\n"
    commit(stored, puts=(write.PagePut(ALPHA, earlier),))

    def read_page_after_commit():
        commit(stored, puts=(write.PagePut(ALPHA, later),))
        with read.request_snapshot(stored, catch_up=True), read.snapshot(stored) as view:
            return view.page(ALPHA).body

    with request_scope(owner_principal(surface="mcp")):
        assert server.read_beside(read_page_after_commit, initial=None, borrow=False, progress=False) == earlier
    with read.snapshot(stored) as latest:
        assert latest.page(ALPHA).body == later


def test_store_occupancy_times_served_work_from_the_take(stored, service, caplog):  # noqa: F811
    import logging

    from evermatter import command_surface, metrics

    server = runtime._SERVERS[stored.resolve()]
    occupied, finish = threading.Event(), threading.Event()
    releasing = {}
    request_id = "af1500ff-95be-4c48-b035-879ef526c423"

    def occupy():
        occupied.set()
        assert finish.wait(10)

    def read_at_take():
        releasing["taken"] = time.perf_counter()

    def read():
        with command_surface.mcp_request_correlation(request_id):
            server.call(read_at_take, read_only=True, wake_maintenance=False)

    holder = threading.Thread(target=lambda: server.call(occupy))
    caller = threading.Thread(target=read)
    with caplog.at_level(logging.DEBUG, logger=runtime.__name__):
        holder.start()
        try:
            assert occupied.wait(10)
            caller.start()
            deadline = time.monotonic() + 10
            while not server.has_queued_requests():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            queued_at = time.perf_counter()
            time.sleep(0.2)
        finally:
            finish.set()
            holder.join(10)
            if caller.ident is not None:
                caller.join(10)
        # A following take cannot start before the preceding occupancy record.
        server.call(lambda: None, read_only=True, wake_maintenance=False)

    occupancy = [record.fields for record in caplog.records
                 if getattr(record, "event", None) == "store_thread_occupancy"]
    [entry] = [fields for fields in occupancy if fields["request_id"] == request_id]
    assert any(fields["execution"] == entry["execution"] and fields["request_id"] is None
               for fields in occupancy)
    assert 0 <= entry["cpu_ms"] <= entry["elapsed_ms"] + 1
    assert entry["elapsed_ms"] < (releasing["taken"] - queued_at) * 1000
    assert any(histogram["name"] == "evermatter_store_thread_occupancy_ms"
               and histogram["labels"] == {"execution": entry["execution"], "site": entry["site"]}
               for histogram in metrics.snapshot()["histograms"])


@pytest.mark.parametrize(("visible_name", "fragment", "hidden_body", "outcome"), [
    ("Beacon", "^signal", "- [rule] West signal. ^signal", "ambiguous"),
    ("Beacon Ledger", "signal", "## Signal\n\nWest signal.", "not_unit"),
])
def test_link_pages_resolve_the_visible_namesake_before_counting(
    stored, service, visible_name, fragment, hidden_body, outcome,
):
    source = f"{NOTES}/Dispatch.md"
    visible = f"{NOTES}/East/{visible_name}.md"
    hidden = f"{NOTES}/West/Beacon.md"
    commit(stored, puts=(
        write.PagePut(source, (f"# Dispatch\n\nFollow [[Beacon#{fragment}|the signal]].\n"
                               f"\n![[Beacon#{fragment}]]\n\n`[[Beacon#{fragment}]]`\n").encode()),
        write.PagePut(visible, b"---\ntitle: Beacon\n---\n# Beacon\n\n- [rule] East signal. ^signal\n"),
        write.PagePut(hidden, f"---\ntitle: Beacon\n---\n# Beacon\n\n{hidden_body}\n".encode()),
    ))
    derived(stored)
    assert store_rows(
        stored, "SELECT resolution FROM graph_unit_links WHERE source_path = ? ORDER BY occurrence", source,
    ) == [(outcome,), (outcome,)]

    graph = epistemic_graph.EpistemicGraphIndex(stored)
    assert graph.unit_links(visible, incoming=True).total == 0
    def allowed(path):
        return path != hidden

    first = graph.unit_links(visible, incoming=True, keep=allowed, limit=1)
    assert first.state == "ready" and first.total == 2
    assert [(path, link.embed) for path, link in first.links] == [(source, False)]
    second = graph.unit_links(visible, incoming=True, keep=allowed, limit=1, after=first.next_after)
    assert second.total == 2 and second.next_after is None
    assert [(path, link.embed) for path, link in second.links] == [(source, True)]
    assert graph.unit_links(hidden, incoming=True, keep=allowed).total == 0


def test_fragment_landing_follows_committed_bytes_while_the_projection_lags(stored, service, monkeypatch):
    source = f"{NOTES}/Watch.md"
    graph = epistemic_graph.EpistemicGraphIndex(stored)
    (stored / BETA).write_text("# Beta\n\n- [rule] Obsolete signal. ^removed\n")
    commit(stored, puts=(
        write.PagePut(BETA, b"---\ntitle: Beta\n---\n# Beta\n\n## Overview\n\n- [rule] Current signal. ^signal\n"),
        write.PagePut(source, b"# Watch\n\n[[Notes/Beta#^signal]] [[Notes/Beta#^removed]] [[Notes/Beta#Overview]]\n"),
    ))
    derived(stored)
    sql = "SELECT fragment, resolution FROM graph_unit_links WHERE source_path = ? ORDER BY occurrence"
    assert store_rows(stored, sql, source) == [
        ("^signal", "unit"), ("^removed", "missing"), ("Overview", "not_unit"),
    ]
    assert graph.unit_links(source).total == 1

    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: derivation.Drained())
        commit(stored, deletes=(write.PageDelete(BETA),))
        assert store_rows(stored, "SELECT path FROM store_derivation_queue WHERE path = ?", BETA) == [(BETA,)]
        page = graph.unit_links(source)
        assert page.state == "lag" and page.total is None
    derived(stored)
    assert graph.unit_links(source).total == 0
    assert store_rows(stored, sql, source) == [
        ("^signal", "missing"), ("^removed", "missing"), ("Overview", "missing"),
    ]
    assert (stored / BETA).exists()


def test_link_pages_find_a_moved_claim_after_filtering_the_live_namesake(stored, service):
    source = f"{NOTES}/Dispatch.md"
    visible = f"{NOTES}/Moved Claim.md"
    hidden = f"{NOTES}/Current/Beacon.md"
    prior = f"{NOTES}/Prior/Beacon.md"
    moved_text = (
        "---\ntitle: Moved Claim\nexomem_id: 11111111-1111-4111-8111-111111111111\n"
        f"moved_from:\n- path: {prior}\n---\n# Moved Claim\n\n- [rule] East signal. ^signal\n"
    )
    commit(stored, puts=(
        write.PagePut(source, b"# Dispatch\n\n[[Beacon#^signal]] ![[Notes/Prior/Beacon#^signal]]\n"),
        write.PagePut(visible, moved_text.encode()),
        write.PagePut(hidden, b"# Beacon\n\n- [rule] West signal. ^signal\n"),
    ))
    derived(stored)
    graph = epistemic_graph.EpistemicGraphIndex(stored)

    def allowed(path):
        return path != hidden

    page = graph.unit_links(visible, incoming=True, keep=allowed)
    assert page.total == 2
    assert [path for path, _ in page.links] == [source, source]
    commit(stored, puts=(write.PagePut(visible, moved_text.replace("^signal", "^new").encode()),))
    derived(stored)
    assert store_rows(
        stored, "SELECT resolution FROM graph_unit_links WHERE target_path = ?", visible,
    ) == [("missing",)]
    assert graph.unit_links(visible, incoming=True, keep=allowed).total == 0


def test_a_served_assessment_commits_page_bytes_before_the_verdict_projection(stored, service, monkeypatch):
    path = f"{NOTES}/Insights/Signal Assessment.md"
    commit(stored, puts=(write.PagePut(
        path,
        b"---\ntitle: Signal Assessment\ntype: insight\nstatus: active\n---\n# Signal Assessment\n\n"
        b"See the [[Beacon Design]].\n\n"
        b"## Claim\n- id: signal\n- verdict: confirmed\n\nThe signal is visible.\n\n"
        b"## Claim\n- id: lamp\n- verdict: confirmed\n\nThe lamp is lit.\n",
    ), write.PagePut(
        f"{NOTES}/Insights/Beacon Design.md",
        b"---\ntitle: Beacon Design\ntype: insight\nstatus: active\n---\n# Beacon Design\n\n"
        b"## Observations\n\n- [rule] Keep the beacon lit.\n",
    )))
    derived(stored)
    projected = "SELECT anchor, verdict FROM semantic_units WHERE parent_path = ? AND anchor IS NOT NULL ORDER BY anchor"
    assert store_rows(stored, projected, path) == [("lamp", "confirmed"), ("signal", "confirmed")]
    assessment = dict(path=path, operation="assess", unit="signal", verdict="refuted", reason="Checked at the pier.")
    preview = call(stored, "observe_memory", **assessment, validate_only=True)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: derivation.Drained())
        result = call(
            stored, "observe_memory", **assessment, response_detail="full",
            transition_token=preview["semantic"]["transition_token"],
        )
        assert result["diagnostics"]["operational"]["state"] == "committed"
        assert b"verdict: refuted" in read_write.stored_body(stored, path)
        assert store_rows(stored, projected, path) == [("lamp", "confirmed"), ("signal", "confirmed")]
        assert epistemic_graph.EpistemicGraphIndex(stored).unit_links(path).state == "lag"
    derived(stored)
    assert store_rows(stored, projected, path) == [("lamp", "confirmed"), ("signal", "refuted")]


@contextmanager
def held_elsewhere(root):
    """Another thread of this process holds the vault boundary, as a background holder does, until
    the block ends or the yielded event is set."""
    taken, release = threading.Event(), threading.Event()

    def hold():
        guard = get_manager().mutation_guard
        with guard(root, operation="another_holder", holder_kind="background"):
            taken.set()
            release.wait(60)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert taken.wait(30), "the other holder took the boundary"
    try:
        yield release
    finally:
        release.set()
        thread.join(30)


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def manifest(root, rel):
    return store_rows(root, "SELECT sha256, revision FROM store_manifest WHERE path = ?", rel)


def queued(root):
    return {path for (path,) in store_rows(root, "SELECT path FROM store_projection_queue")}


def test_a_note_trashed_through_the_served_door_comes_back_through_it(stored, service):
    """A person's note, created, trashed and recovered through the served door, as an agent does.

    The note has a stable identity and a reviewed-none decision, so its recovery binds the trash
    proof and needs the decision in force. A recovery that refuses the proof because the page lives
    in the store, or that looks for the decision in the projection, which has no file of it yet
    (this fixture runs no projector), leaves the note in the trash.
    """
    created = call(
        stored, "remember", title="Kept after all",
        content="# Kept after all\n\n## Claim\n\nA note that a person trashed by mistake.\n",
        relation_disposition="reviewed_none", relation_review_reason="a note that stands alone",
    )
    path = created["path"]
    body = read.owned_bytes(stored, path)
    trashed = call(
        stored, "manage_memory_file", operation="delete", path=path, confirm=True,
        response_detail="full",
    )
    # The reply acknowledges the page's derived rows, so the delete's own result is its leaf.
    trash_path = trashed["diagnostics"]["leaf_result"]["trash_path"]

    recovered = call(stored, "manage_memory_file", operation="recover", trash_path=trash_path)

    assert recovered["path"] == path
    assert read.owned_bytes(stored, path) == body
    assert not read.page_exists(stored, trash_path)


def test_a_governed_trash_through_the_served_door_settles_its_receipt_in_the_request(stored, service):
    """A governed page trashed as an agent trashes it. Settled before its request derived the rows,
    the trash found them deferred, warned that its state was not exact and left its receipt and
    tombstone pending until a reconcile; a recovery in that state keeps the page hidden."""
    govern(stored, BETA)

    reply = call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True,
                 force_orphan=True)

    assert not any("not exact" in warning for warning in reply.get("warnings", ()))
    assert [marker["state"] for marker in tombstones(stored)] == ["committed"]


def test_a_governed_trash_holds_the_boundary_no_longer_when_its_derivation_is_slow(
    stored, service, monkeypatch
):
    """A governed page trashed, recovered and trashed again through the served door, the second
    time with rows that take seconds to derive. Settled under the boundary, the trash held it for
    those seconds; it holds it no longer, and its request still settles its receipt."""
    govern(stored, BETA)
    held = holds(monkeypatch)
    delay = [0.0]
    real = derive.derive_paths

    def derive_paths(*arguments, **keywords):
        time.sleep(delay[0])
        return real(*arguments, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    quick = max(held)
    # A governed reply withholds the trashed path; its tombstone names it.
    [trashed] = tombstones(stored)[0]["manifest"]
    call(stored, "manage_memory_file", operation="recover", trash_path=trashed["trash_path"])
    held.clear()
    delay[0] = SLOW_DERIVATION_SECONDS

    reply = call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True,
                 force_orphan=True)

    slow = max(held)
    assert slow - quick < HOLD_GROWTH_LIMIT_MS, (
        f"the trash held the boundary {slow:.0f} ms with a {SLOW_DERIVATION_SECONDS:.0f} s "
        f"derivation, against {quick:.0f} ms with an instant one"
    )
    assert not any("not exact" in warning for warning in reply.get("warnings", ()))
    assert [marker["state"] for marker in tombstones(stored)][-1:] == ["committed"]


def test_a_governed_trash_whose_rows_cannot_be_derived_says_so_in_its_reply(
    stored, service, monkeypatch
):
    """A governed page trashed while its rows fail to derive. The trash settles after its terminal,
    so a warning that the settling adds then must still reach the reply, which otherwise says
    nothing while the content stays tombstoned."""
    govern(stored, BETA)

    def derive_paths(*arguments, **keywords):
        raise RuntimeError("the derivation fails")

    monkeypatch.setattr(derive, "derive_paths", derive_paths)

    reply = call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True,
                 force_orphan=True, response_detail="full")

    assert lifecycle.TRASH_NOT_EXACT in reply["warnings"]
    assert reply["diagnostics"]["operational"]["warnings_count"] == len(reply["warnings"])
    assert [marker["state"] for marker in tombstones(stored)] == ["pending"]


def test_a_full_reply_names_each_derived_component_as_its_acknowledgement_does(stored, service):
    """A move's and a delete's full replies, as an agent reads them: the writer's index report, made
    before the request derived the rows, named them deferred beside an acknowledgement that names
    them completed."""
    moved = f"{NOTES}/Beta Moved.md"
    replies = [
        call(stored, "manage_memory_file", operation="move", old_path=BETA, new_path=moved,
             response_detail="full"),
        call(stored, "manage_memory_file", operation="delete", path=moved, confirm=True,
             force_orphan=True, response_detail="full"),
    ]

    for reply in replies:
        acknowledged = {(item["component"], item["state"])
                        for item in reply["diagnostics"]["derived_components"]}
        index = reply["diagnostics"]["leaf_result"]["index"]
        # A delete's index is one report; a move's holds one per side of the move.
        reports = [index] if "components" in index else [*index["upsert_reports"], index["delete_report"]]
        reported = {(item["component"], item["outcome"]) for report in reports
                    for item in report["components"]
                    if item["component"] in {component for component, _state in acknowledged}}
        assert reported and reported <= acknowledged, (reported, acknowledged)


def derived(root, seconds=60):
    """Wait until the store thread has derived every intent that has not failed.

    A served write acknowledges at its commit, and the store thread derives its rows after that,
    so a raw read of derived rows right after a served call would race that drain. A request waits
    for it on its own (``read.request_snapshot``); a raw read does not.
    """
    deadline = time.monotonic() + seconds
    while store_rows(root, "SELECT 1 FROM store_derivation_queue WHERE failed_code IS NULL LIMIT 1"):
        assert time.monotonic() < deadline, "the store thread derived the rows of the served writes"
        time.sleep(0.02)


@contextmanager
def derivation_held(monkeypatch):
    """Every derivation on the store thread waits until the yielded event is set (or 30 s pass)."""
    release = threading.Event()
    real = derive.derive_paths

    def derive_paths(*arguments, **keywords):
        release.wait(30)
        return real(*arguments, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    try:
        yield release
    finally:
        release.set()


QUOKKA = {
    "title": "Quokka census", "status": "draft", "summary": "A census finding.",
    "content": "## Observations\n\n- [finding] The quokka population grew near [[Alpha]].\n",
}


def test_a_cold_keyed_and_unkeyed_save_leave_the_corpus_build_to_startup(stored, monkeypatch):
    from test_collection_store_s1_gate import _until

    from evermatter import semantic_contract

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    semantic_contract.evict_corpus_context(stored)
    build = semantic_contract.collect_store_corpus
    entered, finish = threading.Event(), threading.Event()
    writer_threads = []

    def held(root):
        writer_threads.append(runtime.on_store_thread(root))
        entered.set()
        assert finish.wait(30)
        return build(root)

    monkeypatch.setattr(semantic_contract, "collect_store_corpus", held)
    with store_thread(stored):
        try:
            assert entered.wait(10)
            for arguments in (QUOKKA, {**QUOKKA, "idempotency_key": "quokka-corpus-cold"}):
                with pytest.raises(OpError) as refused:
                    call(stored, "remember", **arguments)
                assert refused.value.code == "MUTATION_WARMING"
                assert refused.value.details["committed"] is False
            assert semantic_contract.cached_corpus_census(stored) is None
        finally:
            finish.set()
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        saved = call(stored, "remember", **QUOKKA, idempotency_key="quokka-corpus-cold")
        assert saved["path"]
        assert writer_threads == [False]


@pytest.mark.parametrize(("release_route", "detail"), [
    ("snapshot", "compact"), ("open_timeout", "compact"),
    ("started_filter_busy", "compact"), ("started_filter_busy", "legacy"),
    ("fallback_filter_busy", "compact"),
])
def test_a_served_save_filters_only_once_after_the_store_leaf(
    stored, monkeypatch, release_route, detail
):
    from test_collection_store_s1_gate import _until

    from evermatter import find, request_budget, semantic_contract
    from evermatter.collection_store.preview import bound_writer
    from evermatter.governance import egress

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    real_invoke = writer_lease.LeaseManager.invoke
    postfilter = egress.postfilter
    invocations = []
    filters = []
    # The snapshot open fails in these routes, so the reply is filtered on the store thread.
    fallback = release_route in ("open_timeout", "fallback_filter_busy")
    filter_busy = release_route in ("started_filter_busy", "fallback_filter_busy")
    replay_cut = release_route == "started_filter_busy" and detail == "compact"
    # This test checks where the reply is filtered, not how fast the snapshot opens: a slow open or
    # a replica publication landing on the save would send it to the store thread by design.
    monkeypatch.setattr(runtime, "_TERMINAL_SNAPSHOT_OPEN_SECONDS", 1.0)
    monkeypatch.setattr(runtime, "PUBLISH_SETTLE_SECONDS", 3600)
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 3600)

    def invoke(manager, command, injected, *args, **kwargs):
        if command.name == "remember":
            invocations.append(runtime.on_store_thread(stored))
        return real_invoke(manager, command, injected, *args, **kwargs)

    def filter_reply(name, result, root, **kwargs):
        if name == "remember":
            writer = bound_writer(root)
            assert writer is not None
            assert request_budget.current_checkpoint() is None
            assert read.page_exists(root, result["path"])
            filters.append(runtime.on_store_thread(root))
            if release_route == "snapshot":
                time.sleep(runtime._TERMINAL_SNAPSHOT_OPEN_SECONDS + 0.02)
                # The connection's progress handler still has a reference to the open checkpoint.
                assert writer.connection.execute(
                    "WITH RECURSIVE ticks(step) AS (VALUES(0) UNION ALL "
                    "SELECT step + 1 FROM ticks WHERE step < 1000) SELECT max(step) FROM ticks"
                ).fetchone() == (1000,)
            if filter_busy:
                raise connection.busy(f"private contents of {result['path']}")
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(writer_lease.LeaseManager, "invoke", invoke)
    monkeypatch.setattr(egress, "postfilter", filter_reply)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        # The corpus warm starts the enrichment warm. A save that meets it is handed back and tried again.
        assert find.await_recall_resolver_warm(15)
        if fallback:
            server = runtime._SERVERS[stored.resolve()]

            def refuse_snapshot(*_args, **_kwargs):
                assert request_budget.store_read_checkpoint() is not None
                raise request_budget.ReadBudgetExhausted()

            monkeypatch.setattr(server, "read_beside", refuse_snapshot)
        key = {"idempotency_key": "quokka-cut-replay"} if replay_cut else {}
        reply = call(stored, "remember", **QUOKKA, **key, response_detail=detail)
        if filter_busy:
            with get_manager().idempotency._connect(read_only=True) as db:
                assert db.execute("SELECT reason FROM terminal_withheld WHERE request_id = ?",
                                  (reply["request_id"],)).fetchone() == ("terminal_filter_failed",)
        if replay_cut:
            filter_busy = False
            replay = call(stored, "remember", **QUOKKA, **key, response_detail=detail)
            assert replay["replayed"] is True and read.page_exists(stored, replay["path"])
            assert "withheld" not in replay
            assert "sync" not in replay, "the leaf stored this save's advice; the replay marked it"

    assert invocations == ([True, True] if replay_cut else [True])
    assert filters == ([False, False] if replay_cut else [fallback])
    if release_route in ("started_filter_busy", "fallback_filter_busy"):
        assert reply["committed"] is True
        assert reply["request_id"]
        assert reply["withheld"] == {"state": "unavailable", "reason": "terminal_filter_failed"}
        assert "path" not in reply
    else:
        assert "withheld" not in reply
        assert reply["path"]


def test_a_restricted_keyed_save_replays_through_the_worker_filter(stored, tmp_path, monkeypatch):
    from granted_writer import grant_writer

    from evermatter.collection_store.preview import bound_writer
    from evermatter.governance import egress
    from evermatter.governance.principal import effective_principal

    worker_writes(monkeypatch, False)
    govern(stored, ALPHA)
    writer = grant_writer(
        stored,
        tmp_path,
        monkeypatch,
        protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"],
        writable_paths=["Notes/**"],
        capture_paths=["Knowledge Base/Notes"],
        config_dir=tmp_path.parent,
    )("external")
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "remember")
    arguments = {**QUOKKA, "content": QUOKKA["content"].replace("[[Alpha]]", "[[Beta]]")}
    arguments.update(
        idempotency_key="quokka-restricted-replay", idempotency_principal_scope="external"
    )
    filters = []
    postfilter = egress.postfilter

    def filter_reply(name, result, root, **kwargs):
        if name == "remember" and result.get("replayed") is True:
            assert bound_writer(root) is not None
            assert effective_principal() == writer
            keep = egress.restricted_release_filter(root)
            assert not keep(ALPHA)
            assert keep(result["path"])
            filters.append(runtime.on_store_thread(root))
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    with store_thread(stored), request_scope(writer):
        saved = writer_lease.invoke_command(command, stored, **arguments)
        former_replay = writer_lease.invoke_command(command, stored, **arguments)
        worker_writes(monkeypatch)
        worker_replay = writer_lease.invoke_command(command, stored, **arguments)

    assert filters == [True, False]
    assert former_replay["replayed"] is True
    assert former_replay["path"] == saved["path"]
    assert worker_replay == former_replay


@pytest.mark.parametrize("taken", [False, True])
def test_a_committed_save_keeps_its_outcome_at_the_terminal_queue_deadline(
    stored, monkeypatch, taken
):
    from test_collection_store_s1_gate import _until

    from evermatter import semantic_contract
    from evermatter.governance import egress

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_FAST_DURABLE_ACK", raising=False)
    hold_entered, release_hold = threading.Event(), threading.Event()
    filter_entered, release_filter = threading.Event(), threading.Event()
    attempted_advice = {}
    postfilter = egress.postfilter
    slug = "queue-cut-proof"
    arguments = {**QUOKKA, "status": "active", "slug": slug, "idempotency_key": "queue-cut-proof"}

    def hold_store():
        hold_entered.set()
        assert release_hold.wait(10)

    def filter_reply(name, result, root, **kwargs):
        if name == "remember" and not result.get("replayed"):
            attempted_advice.update(result)
            filter_entered.set()
            assert release_filter.wait(10)
        return postfilter(name, result, root, **kwargs)

    def open_refused(*_args, **_kwargs):
        raise connection.busy("snapshot admission is temporarily unavailable")

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        claimed_work(stored)
        server = runtime._SERVERS[stored.resolve()]
        terminal = server.read_write_terminal

        # A taken read must first reach its filter, which a busy host can need seconds for; the filter then holds it.
        wait = 5.0 if taken else 0.5

        def after_leaf(work):
            blocker = None
            try:
                if not taken:
                    blocker = threading.Thread(
                        target=lambda: server.call(
                            hold_store, read_only=True, wake_maintenance=False
                        ),
                    )
                    blocker.start()
                    assert hold_entered.wait(5)
                with monkeypatch.context() as queue:
                    queue.setattr(server, "read_beside", open_refused)
                    queue.setattr(
                        server,
                        "_deadlines",
                        lambda entry, *_a, **_k: (False, entry + wait, entry + wait),
                    )
                    return terminal(work)
            finally:
                release_hold.set()
                release_filter.set()
                if blocker is not None:
                    blocker.join(5)

        with monkeypatch.context() as queued_terminal:
            queued_terminal.setattr(server, "read_write_terminal", after_leaf)
            cut = call(stored, "remember", **arguments)
        assert filter_entered.is_set() is taken
        reason = "terminal_read_not_finished" if taken else "terminal_read_not_taken"
        # The live reply's diagnostics name why the snapshot open fell back; the mark and the stored outcome
        # below keep the reason alone.
        assert cut == {"committed": True, "request_id": cut["request_id"],
                       "withheld": {"state": "unavailable", "reason": reason},
                       "diagnostics": {"terminal_fallback": "snapshot_busy"}}
        with server.manager.idempotency._connect(read_only=True) as db:
            assert db.execute("SELECT request_id, reason FROM terminal_withheld").fetchall() == [
                (cut["request_id"], reason),
            ]
        replay = call(stored, "remember", **arguments)

    assert replay["replayed"] is True
    if taken:
        assert replay["records_routing"] == attempted_advice["records_routing"]
        assert "sync" not in replay
    else:
        assert replay["sync"] == {"state": "unavailable", "reason": reason}
    rows = store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE ?", f"%/{slug}.md")
    assert rows == [(replay["path"],)]


def test_a_committed_save_releases_its_reply_beside_a_store_unit_that_keeps_the_interpreter_busy(
    stored, monkeypatch
):
    """A store-thread unit that keeps the interpreter lock busy stretches the snapshot open behind
    it, and the fallback would queue behind that same unit: the reply still opens beside it."""
    from test_collection_store_s1_gate import _until

    from evermatter import call_spans, request_budget, semantic_contract
    from evermatter.governance import egress

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_FAST_DURABLE_ACK", raising=False)
    entered, release = threading.Event(), threading.Event()
    worker = threading.current_thread()
    filtered, spans = [], []
    coordinator_reads = []
    postfilter = egress.postfilter
    real_read_json = writer_lease.LeaseCoordinatorClient._read_json
    slug = "busy-store-reply"

    def status_read(client, request):
        if isinstance(request_budget.store_read_checkpoint(), runtime._TerminalSnapshotOpen):
            coordinator_reads.append(request)
        return real_read_json(client, request)

    def busy_unit():
        # Pure Python work, as a long derivation slice is: it gives up the interpreter lock only
        # when the switch interval forces it.
        entered.set()
        give_up = time.monotonic() + 60  # a safety net; the reply's return ends the unit
        while not release.is_set() and time.monotonic() < give_up:
            sum(i * i for i in range(2000))

    def filter_reply(name, result, root, **kwargs):
        if name == "remember" and not result.get("replayed"):
            filtered.append(
                (threading.current_thread(), result["path"], read.page_exists(root, result["path"]))
            )
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "_read_json", status_read)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        server = runtime._SERVERS[stored.resolve()]
        terminal = server.read_write_terminal

        def after_leaf(work):
            unit = threading.Thread(
                target=lambda: server.call(busy_unit, read_only=True, wake_maintenance=False)
            )
            unit.start()
            try:
                assert entered.wait(10)
                trace = call_spans.MCP_CALL_TOKEN.set(slug)
                try:
                    return terminal(work)
                finally:
                    spans.extend(call_spans.pop_call_spans(slug))
                    call_spans.MCP_CALL_TOKEN.reset(trace)
            finally:
                release.set()
                unit.join(10)

        with monkeypatch.context() as busy:
            busy.setattr(server, "read_write_terminal", after_leaf)
            reply = call(stored, "remember", **{**QUOKKA, "slug": slug})

    assert "withheld" not in reply and "sync" not in reply, reply
    assert reply["path"].endswith(f"/{slug}.md")
    # The filter ran beside the busy unit, on the caller's thread, over a snapshot holding the save.
    assert filtered == [(worker, reply["path"], True)]
    assert [span for span in spans if span["name"] == "store.terminal_fallback"] == []
    assert coordinator_reads == []
    rows = store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE ?", f"%/{slug}.md")
    assert rows == [(reply["path"],)]


def test_a_committed_save_releases_its_reply_when_its_leaf_returns_inside_the_delivery_reserve(
    stored, monkeypatch
):
    """A leaf that returns inside the delivery reserve leaves the reply's acceptance deadline passed, so the
    reply cannot queue: its open works to the request's deadline, and a reply whose open outlasts the 100 ms
    allowance still releases."""
    from test_collection_store_s1_gate import _until

    from evermatter import call_spans, request_budget, semantic_contract

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_FAST_DURABLE_ACK", raising=False)
    spans = []
    slug = "delivery-reserve-reply"
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        server = runtime._SERVERS[stored.resolve()]
        real_open = server._read_beside
        held = []

        def slow_open(*args, **kwargs):
            if not held and isinstance(request_budget.current_checkpoint(), runtime._TerminalSnapshotOpen):
                # The open's own work outlasts its 100 ms allowance; only the request's deadline may end it.
                held.append(entered := time.monotonic())
                _until(lambda: time.monotonic() >= entered + 3 * runtime._TERMINAL_SNAPSHOT_OPEN_SECONDS, seconds=5)
            return real_open(*args, **kwargs)

        terminal = server.read_write_terminal

        def after_leaf(work):
            budget = request_budget.set_current(request_budget.RequestBudget(seconds=4.0))
            trace = call_spans.MCP_CALL_TOKEN.set(slug)
            try:
                return terminal(work)
            finally:
                spans.extend(call_spans.pop_call_spans(slug))
                call_spans.MCP_CALL_TOKEN.reset(trace)
                request_budget.reset_current(budget)

        with monkeypatch.context() as reserve:
            reserve.setattr(server, "read_write_terminal", after_leaf)
            reserve.setattr(server, "_read_beside", slow_open)
            reply = call(stored, "remember", **{**QUOKKA, "slug": slug})

    assert len(held) == 1
    assert "withheld" not in reply and "sync" not in reply, reply
    assert reply["path"].endswith(f"/{slug}.md")
    assert [span for span in spans if span["name"] == "store.terminal_fallback"] == []
    rows = store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE ?", f"%/{slug}.md")
    assert rows == [(reply["path"],)]


def test_a_committed_save_queues_its_reply_when_the_coordinator_status_read_outlasts_the_open(
    stored, monkeypatch
):
    """A coordinator status read that outlasts the open's allowance answers WRITER_COORDINATOR_UNAVAILABLE;
    the grant is not fresh, and before the snapshot opens, the reply queues for the store thread like any busy open."""
    from test_collection_store_s1_gate import _until

    from evermatter import call_spans, request_budget, semantic_contract
    from evermatter.governance import egress

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_FAST_DURABLE_ACK", raising=False)
    gate = threading.Event()
    gated = []
    filtered, spans = [], []
    postfilter = egress.postfilter
    slug = "coordinator-outlasts-open"
    real_read_json = writer_lease.LeaseCoordinatorClient._read_json

    def held_read(client, request):
        # The passive read runs on bounded_blocking_call's helper thread, inside checking(check),
        # so the open's checkpoint is visible here.
        if isinstance(request_budget.store_read_checkpoint(), runtime._TerminalSnapshotOpen):
            gated.append(True)
            assert gate.wait(30)
        return real_read_json(client, request)

    def filter_reply(name, result, root, **kwargs):
        if name == "remember" and not result.get("replayed"):
            filtered.append(threading.current_thread())
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "_read_json", held_read)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        server = runtime._SERVERS[stored.resolve()]
        assert server.runtime.manager is server.manager
        terminal = server.read_write_terminal

        def after_leaf(work):
            try:
                trace = call_spans.MCP_CALL_TOKEN.set(slug)
                try:
                    with monkeypatch.context() as stale:
                        stale.setattr(server.manager, "_grant_fresh", lambda: False)
                        return terminal(work)
                finally:
                    spans.extend(call_spans.pop_call_spans(slug))
                    call_spans.MCP_CALL_TOKEN.reset(trace)
            finally:
                gate.set()

        with monkeypatch.context() as held:
            held.setattr(server, "read_write_terminal", after_leaf)
            reply = call(stored, "remember", **{**QUOKKA, "slug": slug})

    assert gated, "the coordinator status read never ran under the open's checkpoint"
    assert "withheld" not in reply and "sync" not in reply, reply
    assert reply["path"].endswith(f"/{slug}.md")
    # The fallback ran the advice with the filter on the store thread.
    assert filtered == [server.thread]
    fallbacks = [span for span in spans if span["name"] == "store.terminal_fallback"]
    assert len(fallbacks) == 1 and fallbacks[0]["count"] == 1
    assert fallbacks[0]["fields"]["coordinator_unavailable"] == 1
    rows = store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE ?", f"%/{slug}.md")
    assert rows == [(reply["path"],)]


@pytest.mark.parametrize(
    "cause", ["store_handoff", "store_publication", "store_bootstrap", "store_idle_release"]
)
def test_a_served_save_queues_its_filter_when_the_writer_cannot_lend_a_snapshot(
    stored, monkeypatch, cause
):
    from concurrent.futures import ThreadPoolExecutor

    from test_collection_store_s1_gate import _until
    from test_collection_store_service import held_handoff

    from evermatter import call_spans, semantic_contract
    from evermatter.collection_store.preview import bound_writer
    from evermatter.governance import egress

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    if cause in {"store_bootstrap", "store_idle_release"}:
        # A preferred replica can reclaim the grant in its renewal thread as soon as it releases it.
        monkeypatch.setenv("EVERMATTER_WRITER_LEASE_PREFERRED", "0")
    postfilter = egress.postfilter
    calls = []
    spans = []
    worker = threading.current_thread()

    def filter_reply(name, result, root, **kwargs):
        if name == "remember":
            assert bound_writer(root) is not None
            assert read.page_exists(root, result["path"])
            calls.append(threading.current_thread())
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        server = runtime._SERVERS[stored.resolve()]
        manager = server.manager
        release_reply, open_snapshot = server.read_write_terminal, server.read_beside

        def after_leaf(work):
            assert threading.current_thread() is worker
            with ExitStack() as held, ExitStack() as lease, monkeypatch.context() as observed:
                resume = None
                if cause == "store_handoff":
                    resume = held.enter_context(held_handoff(SimpleNamespace(manager=manager)))
                elif cause == "store_publication":
                    publishing, resume = threading.Event(), threading.Event()

                    def publish():
                        with manager._store_publication_window(manager._fencing_token, patience=5):
                            publishing.set()
                            assert resume.wait(10)

                    publisher = held.enter_context(ThreadPoolExecutor(max_workers=1))
                    pending = publisher.submit(publish)
                    held.callback(pending.result, 10)
                    held.callback(resume.set)
                    assert publishing.wait(10)
                else:
                    old_token = manager._fencing_token
                    assert manager._release_collection_store(
                        old_token, deadline=time.monotonic() + 15, drain_views=False
                    )
                    assert server._idle_released()
                    if cause == "store_bootstrap":
                        # The coordinator has granted the new token and takeover has yet to
                        # admit it.
                        lease.enter_context(manager._store_condition)
                        token = manager.ensure_writer(cause="startup").fencing_token
                        assert token != old_token and not server.runtime.reporting_ready(token)

                def release_after_open(*args, **kwargs):
                    if threading.current_thread() is not worker:
                        return open_snapshot(*args, **kwargs)
                    try:
                        return open_snapshot(*args, **kwargs)
                    finally:
                        if resume is not None:
                            resume.set()
                        lease.close()

                observed.setattr(server, "read_beside", release_after_open)
                trace = call_spans.MCP_CALL_TOKEN.set(cause)
                try:
                    return release_reply(work)
                finally:
                    spans.extend(call_spans.pop_call_spans(cause))
                    call_spans.MCP_CALL_TOKEN.reset(trace)

        monkeypatch.setattr(server, "read_write_terminal", after_leaf)
        reply = call(stored, "remember", **QUOKKA)

    # The fallback runs the advice with the filter, so the reply carries it with no mark.
    assert reply["path"] and "withheld" not in reply and "sync" not in reply, reply
    assert calls == [server.thread]
    fallbacks = [span for span in spans if span["name"] == "store.terminal_fallback"]
    assert len(fallbacks) == 1 and fallbacks[0]["count"] == 1
    assert fallbacks[0]["fields"][cause] == 1


def test_the_reply_of_a_save_reads_the_store_on_readers_that_are_open(stored, monkeypatch):
    """Defect: each question that a reply's release asked the store opened a connection and parsed the schema again."""
    from evermatter.collection_store import connection

    worker_writes(monkeypatch)
    opens, in_reply = [], []
    worker, real_open = threading.current_thread(), connection._open_read_only

    def open_read_only(*args, **kwargs):
        if in_reply and threading.current_thread() is worker:
            opens.append(kwargs.get("governed"))
        return real_open(*args, **kwargs)

    with store_thread(stored, shutdown_seconds=60):
        server = runtime._SERVERS[stored.resolve()]
        release_reply = server.read_write_terminal

        def counted(work):
            in_reply.append(True)
            try:
                return release_reply(work)
            finally:
                in_reply.clear()

        monkeypatch.setattr(connection, "_open_read_only", open_read_only)
        monkeypatch.setattr(server, "read_write_terminal", counted)
        call(stored, "remember", **QUOKKA)
        opens.clear()
        reply = call(stored, "remember", **{**QUOKKA, "title": "Numbat census"})
    assert reply["path"] and "withheld" not in reply, reply
    assert opens == []


def test_the_log_of_a_saved_row_proves_no_ownership_again(stored, monkeypatch):
    """Defect: the log line of a saved row read and proved each collection of the vault again after the commit."""
    from evermatter import query_log
    from evermatter.collection_store import ownership

    worker_writes(monkeypatch)
    proofs, logged = [], []
    log_row, prove = commands._log_record_write, ownership._indexed_declarations

    def counted(*arguments):
        with monkeypatch.context() as patch:
            patch.setattr(ownership, "_indexed_declarations", lambda *a, **k: proofs.append(True) or prove(*a, **k))
            log_row(*arguments)

    monkeypatch.setattr(commands, "_log_record_write", counted)
    monkeypatch.setattr(query_log, "log_write_call", lambda **line: logged.append((line["tool"], line["written_path"])))
    with store_thread(stored, shutdown_seconds=60):
        work = claimed_work(stored)
        logged.clear()
        proofs.clear()
        for number in range(2):
            receipt = call(stored, "record_memory", action="append", collection=work,
                           item={"title": f"Numbat {number}"}, why="record a finding")
            assert receipt["outcome"] == "committed"
    assert logged == [("record_memory", work)] * 2
    assert proofs == []


@pytest.mark.parametrize("cause", ["store_closed", "store_disabled"])
def test_a_committed_save_keeps_a_content_free_outcome_when_its_store_stops_serving(
    stored, monkeypatch, cause
):
    from test_collection_store_s1_gate import _until

    from evermatter import semantic_contract
    from evermatter.collection_store import capability
    from evermatter.governance import egress

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_FAST_DURABLE_ACK", raising=False)
    filters = []
    postfilter = egress.postfilter
    slug = "terminal-cut-proof"

    def filter_reply(name, result, root, **kwargs):
        if name == "remember":
            filters.append(result)
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        server = runtime._SERVERS[stored.resolve()]
        terminal = server.read_write_terminal

        def after_leaf(work):
            if cause == "store_closed":
                server.manager.close(drain_views=False)
                server.thread.join(10)
                assert not server.thread.is_alive()
                return terminal(work)
            # Keep the service open to test the rollback marker independently of shutdown.
            with closing(sqlite3.connect(connection.store_path(stored))) as db:
                with db:
                    db.execute(
                        "INSERT INTO store_meta(key, value) VALUES(?, '1')",
                        (capability.DISABLED_KEY,),
                    )
                try:
                    assert capability.records_summary_disabled(stored)
                    return terminal(work)
                finally:
                    # Let the fixture close and publish normally after this read.
                    with db:
                        db.execute(
                            "DELETE FROM store_meta WHERE key = ?", (capability.DISABLED_KEY,)
                        )

        # An unkeyed save as the MCP surface sends it: its retry scope makes a repeat a replay.
        unkeyed = {**QUOKKA, "slug": slug, "implicit_idempotency_scope": "terminal-cut-session"}
        with monkeypatch.context() as cut_terminal:
            cut_terminal.setattr(server, "read_write_terminal", after_leaf)
            reply = call(stored, "remember", **unkeyed)
        retried = call(stored, "remember", **unkeyed) if cause == "store_disabled" else None

    assert reply == {
        "committed": True,
        "request_id": reply["request_id"],
        "withheld": {"state": "unavailable", "reason": cause},
    }
    # The cut save's own result never reached the filter; only the replay of the retry did.
    assert reply["request_id"]
    assert [result.get("replayed") for result in filters] == [True] * (retried is not None)
    ((path,),) = store_rows(
        stored, "SELECT path FROM store_pages WHERE path LIKE ?", f"%/{slug}.md"
    )
    assert path not in json.dumps(reply)
    with server.manager.idempotency._connect(read_only=True) as db:
        rows = db.execute("SELECT request_id, reason FROM terminal_withheld").fetchall()
    assert rows == [(reply["request_id"], cause)]
    if retried is not None:
        # The retry of a cut save replays it: one page, and advice marked as withheld.
        assert retried["replayed"] is True and retried["path"] == path
        assert retried["sync"] == {"state": "unavailable", "reason": cause}


def declare_work(root, **declared):
    """Revise the store's Work collection so that its manifest also holds `declared`, and return its path."""
    import yaml
    from test_collection_store_writer import manifest_path

    from evermatter import vault as vault_module

    path = manifest_path()
    front, body, _ = vault_module.parse_frontmatter((root / path).read_text(), strict=True)
    guards = call(root, "record_memory", action="inspect", collection=path)["lifecycle_guards"]
    manifest = "---\n" + yaml.safe_dump({**front, **declared}, sort_keys=False) + "---\n" + body
    call(root, "record_memory", action="revise", collection=path, why="declared routing",
         manifest_text=manifest, **guards)
    return path


def lineage_is_current(root):
    """Whether the lineage tick has nothing left to derive. Until then a restricted caller gets the retry outcome."""
    from evermatter.vault_store import sensitivity_lineage

    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return sensitivity_lineage.pending(reader, root) == rederive.IDLE


def claimed_work(root, match=None, method=None):
    """The store's Work collection, revised to declare the pages that hold a finding, so the
    QUOKKA save routes to it, and `method` as its capture method. The due-state projection is
    reconciled after the revise."""
    from evermatter import due_state, semantic_contract

    server = runtime._SERVERS[root.resolve()]
    with request_scope(owner_principal(surface="mcp")):
        if due_state.load(root) is None:
            server.call(lambda: due_state.reconcile(root))
    path = declare_work(
        root, claims={"terms": ["quokka", "census"], "match": match or {"category": ["finding"]}},
        **({"capture": {"method": method}} if method else {}),
    )
    with request_scope(owner_principal(surface="mcp")):
        server.call(lambda: due_state.reconcile(root))
    semantic_contract.warm_corpus_context(root)
    return path


def test_a_store_vault_route_and_inspection_name_a_capture_method_the_store_holds(stored, monkeypatch):
    """A method page the store holds has no file. Each reader of the declaration must still find it.

    Defect: the lookup asked the disk, and the route asked the store's writer outside its
    authorization scope, so the route dropped the method and inspection reported it unavailable.
    """
    from evermatter import capture_method, memory_refs
    from evermatter import vault as vault_module

    worker_writes(monkeypatch)
    with store_thread(stored):
        page = call(stored, "remember", title="Quokka census method", status="active",
                    summary="How a census is logged.", idempotency_key="census-method",
                    content="## Observations\n\n- [technique] Count at dawn, then name the nearest site.\n")
        assert not (stored / page["path"]).exists()
        frontmatter, _, _ = vault_module.parse_frontmatter(
            read.owned_bytes(stored, page["path"]).decode(), strict=True)
        ref = memory_refs.memory_ref(memory_refs.read_identity(frontmatter).id)
        work = claimed_work(stored, method=ref)
        saved = call(stored, "remember", **QUOKKA, idempotency_key="census-routed")
        inspected = call(stored, "record_memory", action="inspect", collection=work)
        located = capture_method.locate(stored, ref)

    assert saved["records_routing"]["collection"] == work
    assert saved["records_routing"]["method"] == {"title": "Quokka census method", "read_ref": ref}
    assert "CAPTURE_METHOD_UNAVAILABLE" not in json.dumps(inspected)
    # The turn finds a declared method through this lookup.
    assert located == page["path"]


@pytest.mark.parametrize("caller", ["owner", "restricted"])
def test_a_worker_save_gives_its_caller_the_advice_the_store_thread_gives(
    stored, tmp_path, monkeypatch, caller
):
    """The worker runs a save's advice after the leaf, in a snapshot bound as the writer.

    Defect: advice computed off the store thread, outside the writer's views or under another
    principal, routes to a Records collection that the caller may not see, or never reaches the
    stored outcome, so a replay loses it. The observation that the save stores routes as the
    owner's would, so the owner's coverage owes it, and a caller who cannot read that collection
    never learns of it.
    """
    from granted_writer import grant_writer
    from test_collection_store_s1_gate import _until

    from evermatter import (
        due_state,
        memory_refs,
        records_disposition,
        semantic_contract,
        write_advice,
    )
    from evermatter import vault as vault_module
    from evermatter.collection_store.preview import bound_writer
    from evermatter.governance.principal import effective_principal
    from evermatter.vocabulary import instances

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    # The Work collection is withheld from the external audience.
    govern(stored, "Knowledge Base/Records/Work/**")
    owner = principal = owner_principal(surface="mcp")
    arguments = {**QUOKKA, "status": "active", "idempotency_key": f"advice-{caller}"}
    if caller == "restricted":
        principal = grant_writer(
            stored, tmp_path, monkeypatch, protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"],
            writable_paths=["Notes/**"], capture_paths=["Knowledge Base/Notes"],
            config_dir=tmp_path.parent,
        )("external")
        # The grant arms a boundary that assigns no registry instance, where the relation
        # registry that the due-state read uses refuses. The shipped registries stand in.
        monkeypatch.setattr(instances, "configuration", lambda _root: None)
        arguments.update(
            content=QUOKKA["content"].replace("[[Alpha]]", "[[Beta]]"),
            idempotency_principal_scope="external",
        )
    runs, outcomes = [], []
    inside, merged = write_advice.Run.inside, write_advice.Run.merged

    def observed_inside(run):
        runs.append((run, runtime.on_store_thread(stored), bound_writer(stored) is not None,
                     effective_principal()))
        return inside(run)

    def observed_merged(run, **kwargs):
        outcome = merged(run, **kwargs)
        outcomes.append(outcome)
        return outcome

    monkeypatch.setattr(write_advice.Run, "inside", observed_inside)
    monkeypatch.setattr(write_advice.Run, "merged", observed_merged)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "remember")
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        work = claimed_work(stored)
        server = runtime._SERVERS[stored.resolve()]
        # The collection's revise also runs advice. Only the save's run is checked.
        runs.clear()
        outcomes.clear()
        with request_scope(principal):
            reply = writer_lease.invoke_command(command, stored, **arguments)
            replay = writer_lease.invoke_command(command, stored, **arguments)
            ((run, on_store, bound, seen),) = runs
            # The save asked its one question about the page; the second run must be free to ask it.
            records_disposition._asked_path(stored).unlink(missing_ok=True)
            expected = server.call(
                lambda: {slot: advice.inside() for slot, advice in run.collector.entries.items()},
                read_only=True, wake_maintenance=False,
            )
        frontmatter, _, _ = vault_module.parse_frontmatter(
            read.owned_bytes(stored, reply["path"]).decode(), strict=True,
        )
        ref = memory_refs.memory_ref(memory_refs.read_identity(frontmatter).id)

        def coverage():
            writer = bound_writer(stored)
            with writer.read_snapshot():
                return due_state.collection_observation_coverage(
                    stored, work, authorize_path=writer._operation.allows_file,
                )

        def owed_paths():
            writer = bound_writer(stored)
            with writer.read_snapshot():
                after_grace = dt.datetime.now(dt.UTC) + dt.timedelta(
                    hours=due_state.OBSERVATION_GRACE_HOURS + 1
                )
                return {
                    row["path"] for row in due_state.served_entries(stored, now=after_grace)
                    if row["category"] == "unreflected_observations"
                }

        with request_scope(owner):
            owner_coverage = server.read_beside(coverage, initial=None, progress=False, queue=False)
            owner_owes = server.read_beside(owed_paths, initial=None, progress=False, queue=False)
        with request_scope(principal):
            caller_owes = server.read_beside(owed_paths, initial=None, progress=False, queue=False)

    # The advice runs bound as the writer under the caller's principal, in the reply's snapshot or,
    # where none opens in its allowance, on the store thread (``read_write_terminal``).
    assert (bound, seen) == (True, principal), on_store
    assert "withheld" not in reply and "sync" not in reply, reply
    blocks = {
        slot: {name: value for name, value in advice.items() if value is not None}
        for slot, advice in expected.items()
    }
    (stored_outcome,) = outcomes
    assert stored_outcome["leaf_result"] == write_advice.fill(run.canonical["leaf_result"], blocks)
    assert write_advice.SLOT_KEY not in json.dumps(stored_outcome, default=str)
    assert "_worker_advice_unavailable" not in stored_outcome
    # The stored route is the owner's, whoever saved the page.
    assert owner_coverage["complete"] is True and ref in owner_coverage["pending"]
    assert reply["path"] in owner_owes
    if caller == "owner":
        assert reply["records_routing"]["collection"] == work
    else:
        assert "records_routing" not in reply
        assert work not in json.dumps(stored_outcome, default=str)
        assert "Records/Work" not in json.dumps(reply)
        # The caller's own observation routes to a collection it cannot read: it is left out.
        assert reply["path"] not in caller_owes
    assert replay["replayed"] is True and "sync" not in replay
    advice_keys = {key for block in blocks.values() for key in block}
    assert {key: replay.get(key) for key in advice_keys} == {
        key: reply.get(key) for key in advice_keys
    }


@pytest.mark.parametrize("restricted,neutral_scope", [(False, False), (True, False), (True, True)],
                         ids=["owner", "restricted", "restricted-with-class-scope"])
def test_store_thread_advice_and_replay_follow_the_callers_records_scope(
    stored, tmp_path, monkeypatch, restricted, neutral_scope,
):
    from granted_writer import grant_writer
    from test_collection_store_s1_gate import _until
    from test_governance_egress import write_neutral_class_scope

    from evermatter.vocabulary import instances

    worker_writes(monkeypatch, False)
    govern(stored, "Knowledge Base/Records/Work/**")
    if neutral_scope:
        write_neutral_class_scope(stored)
    principal = owner_principal(surface="mcp")
    arguments = {**QUOKKA, "status": "active", "idempotency_key": "store-thread-advice", "sensitivity": ["health"]}
    if restricted:
        principal = grant_writer(
            stored, tmp_path, monkeypatch, protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"],
            writable_paths=["Notes/**"], capture_paths=["Knowledge Base/Notes"],
            config_dir=tmp_path.parent,
        )("external")
        monkeypatch.setattr(instances, "configuration", lambda _root: None)
        arguments.update(
            content=QUOKKA["content"].replace("[[Alpha]]", "[[Beta]]"),
            idempotency_principal_scope="external",
        )
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "remember")
    read_command = next(c for c in commands.product_commands_for("mcp") if c.name == "read_memory")
    with store_thread(stored):
        work = claimed_work(stored)
        _until(lambda: lineage_is_current(stored), seconds=20)
        with request_scope(principal):
            saved = writer_lease.invoke_command(command, stored, **arguments)
            replay = writer_lease.invoke_command(command, stored, **arguments)
            released = writer_lease.invoke_command(read_command, stored, path=saved["path"], frontmatter_only=True)

    assert replay["replayed"] is True and replay["path"] == saved["path"]
    assert released["path"] == saved["path"]
    if restricted:
        assert work not in json.dumps(saved) and work not in json.dumps(replay)
    else:
        assert saved["records_routing"]["collection"] == work
        assert replay["records_routing"] == saved["records_routing"]


def test_write_reply_and_replay_withhold_records_advice_after_revocation(stored, tmp_path, monkeypatch):
    from granted_writer import grant_writer

    from evermatter.governance import policy
    from evermatter.vocabulary import instances

    worker_writes(monkeypatch)
    govern(stored, "Knowledge Base/Records/Work/**")
    rule = stored / "Knowledge Base/_Governance/rules/lifecycle.yaml"
    hidden = rule.read_text().replace("ceiling: 4", "ceiling: 0")
    rule.write_text(hidden.replace("ceiling: 0", "ceiling: 6"))
    principal = grant_writer(
        stored, tmp_path, monkeypatch, writable_paths=["Notes/**"],
        capture_paths=["Knowledge Base/Notes"], config_dir=tmp_path.parent,
    )("external")
    monkeypatch.setattr(instances, "configuration", lambda _root: None)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "remember")
    arguments = {**QUOKKA, "status": "active", "response_detail": "full",
                 "content": QUOKKA["content"].replace("[[Alpha]]", "[[Beta]]"),
                 "idempotency_principal_scope": "external"}

    with store_thread(stored):
        work = claimed_work(stored)
        server = runtime._SERVERS[stored.resolve()]
        read_terminal = server.read_write_terminal

        def revoke_before_release(project):
            rule.write_text(hidden)
            policy._CACHE.clear()
            return read_terminal(project)

        first = {**arguments, "slug": "quokka-first", "idempotency_key": "quokka-first"}
        with request_scope(principal):
            saved = writer_lease.invoke_command(command, stored, **first)
            assert saved["records_routing"]["collection"] == work
            title = saved["records_routing"]["title"]
            second = {**arguments, "slug": "quokka-second", "idempotency_key": "quokka-second",
                      "content": f"## Observations\n\n- [finding] The census extends [[{saved['path']}]].\n"}
            with monkeypatch.context() as revoked:
                revoked.setattr(server, "read_write_terminal", revoke_before_release)
                released = writer_lease.invoke_command(command, stored, **second)

    assert released["path"].endswith("/quokka-second.md")
    assert "records_routing" not in released
    assert work not in json.dumps(released)
    assert f"not filed in {title}" not in released["user_summary"]


def test_each_saves_route_follows_what_its_caller_may_read_at_that_moment(stored, tmp_path, monkeypatch):
    """Defect: a route computed for an earlier save names a collection, or counts the value of a row, that the
    release plane has withheld since, or that it withholds from the caller of the next save."""
    from granted_writer import grant_writer
    from test_save_advice_scale import append, reconcile

    from evermatter.governance import lifecycle
    from evermatter.vocabulary import instances

    worker_writes(monkeypatch)
    govern(stored, "Knowledge Base/Records/Elsewhere/**")
    folder = stored / "Knowledge Base/_Governance"
    scope, rule = folder / "scopes/lifecycle.yaml", folder / "rules/lifecycle.yaml"
    unscoped, shown = scope.read_text(), rule.read_text()
    access = stored / "Knowledge Base/_access.yaml"
    external = grant_writer(
        stored, tmp_path, monkeypatch, writable_paths=["Notes/**"],
        capture_paths=["Knowledge Base/Notes"], config_dir=tmp_path.parent,
    )("external")
    owner = owner_principal(surface="mcp")
    monkeypatch.setattr(instances, "configuration", lambda _root: None)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "remember")

    def withhold(path):
        scope.write_text(unscoped.replace("Records/Elsewhere/**", path))
        rule.write_text(shown.replace("ceiling: 4", "ceiling: 0"))

    def release():
        scope.write_text(unscoped)
        rule.write_text(shown)
        access.write_text("excluded: []\n")

    def save(slug, principal=external):
        with request_scope(principal):
            reply = writer_lease.invoke_command(
                command, stored, **{**QUOKKA, "status": "active", "title": f"Quokka census meadow {slug}",
                                    "content": "## Observations\n\n- [finding] The quokka population grew.\n",
                                    "relation_disposition": "reviewed_none",
                                    "relation_review_reason": "The census stands on its own."},
                idempotency_key=slug, idempotency_principal_scope=principal.audience_id)
        assert "sync" not in reply, (slug, reply["sync"])
        assert "records_routing" in reply or work not in json.dumps(reply), slug
        return reply.get("records_routing", {}).get("matched_terms")

    with store_thread(stored):
        work = claimed_work(stored)
        # "meadow" is a claim of the collection only while two of its rows have the same words.
        (_, _), (_, row) = rows = append(stored, work, [{"title": "Meadow walk"}, {"title": "Walk, meadow"}]).items()
        reconcile(stored, work, [key for key, _path in rows])
        everything = ["census", "meadow", "quokka"]
        assert save("first") == everything

        withhold(row.removeprefix("Knowledge Base/"))
        assert save("row-withheld") == ["census", "quokka"]
        assert save("row-withheld-owner", owner) == everything
        release()
        assert save("row-released") == everything

        withhold(work.removeprefix("Knowledge Base/"))
        assert save("manifest-withheld-owner", owner) == everything
        assert save("manifest-withheld") is None
        release()
        assert save("manifest-released") == everything

        access.write_text(f"excluded: [{work.removeprefix('Knowledge Base/')}]\n")
        assert save("manifest-excluded") is None
        release()
        assert save("manifest-readmitted") == everything

        with monkeypatch.context() as forgotten:
            tombstones = lifecycle.tombstoned_paths
            forgotten.setattr(lifecycle, "tombstoned_paths", lambda root: tombstones(root) | {work})
            assert save("manifest-tombstoned") is None


def test_a_routing_fault_costs_a_save_only_its_routing_advice(stored, monkeypatch):
    """Defect: a routing fault discarded every advice block of the save, such as the names it
    links that no page declares, and marked the whole advice failed."""
    from evermatter import structured_collections

    worker_writes(monkeypatch)
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "remember")
    arguments = {
        **QUOKKA, "status": "active", "idempotency_key": "routing-fault",
        "content": "## Observations\n\n- [finding] The quokka population grew near [[Zebra Finch Colony]].\n",
    }
    with store_thread(stored):
        work = claimed_work(stored)
        load_manifest = structured_collections.load_manifest

        def unreadable_work(root, path, *rest, **keywords):
            if Path(path).as_posix().endswith(work):
                raise OSError("the collection's manifest could not be read")
            return load_manifest(root, path, *rest, **keywords)

        with monkeypatch.context() as faulty, request_scope(owner_principal(surface="mcp")):
            faulty.setattr(structured_collections, "load_manifest", unreadable_work)
            reply = writer_lease.invoke_command(command, stored, **arguments)
        replay = call(stored, "remember", **arguments)

    unverified = {"state": "unavailable", "reason": "records_routing_unverified"}
    assert reply["path"] and reply["sync"] == unverified
    assert "records_routing" not in reply
    assert [item["name"] for item in reply["undeclared_referents"]["names"]] == ["Zebra Finch Colony"]
    assert replay["replayed"] is True and replay["sync"] == unverified
    assert replay["undeclared_referents"] == reply["undeclared_referents"]


@pytest.mark.parametrize("slow", ["structure", "routing", "sweep"])
def test_a_save_whose_advice_outruns_its_allowance_replies_with_what_it_finished_and_marks_the_rest(
    stored, monkeypatch, slow,
):
    """Defect: a save ran every advice step whatever it cost, so one slow read held the reply, and on the
    fallback the store thread, for as long as the read ran. The routing step read every collection before it
    looked at the time, and a stop after it lost the route that it had found. Past the allowance the rest is
    left out, the finished blocks stay, and the reply and its replay say that the advice is unavailable."""
    from evermatter import (
        capture_sweep,
        due_state,
        semantic_writes,
        structured_collections,
        topic_carrier_considerations,
        write_advice,
    )

    worker_writes(monkeypatch)
    arguments = {**QUOKKA, "status": "active", "idempotency_key": "advice-allowance"}
    routing, targets = semantic_writes._records_routing, due_state.routing_targets
    ran: list[str] = []
    advising = threading.local()

    def outrun(real, name):
        def slowly(*args, **keywords):
            # A read that works, as an aggregate walk on a large memory does: the allowance counts CPU time.
            if name != "manifest" or getattr(advising, "routes", False):
                ran.append(name)
                spent = time.thread_time() + write_advice.ADVICE_SECONDS + 0.1
                while time.thread_time() < spent:
                    pass
            return real(*args, **keywords)

        return slowly

    def advice_routing(*args, require_visible_claims=False, **keywords):
        # The leaf routes the stored observation too; only the reply's advice asks for visible claims.
        if require_visible_claims:
            ran.append("routing")
        return routing(*args, require_visible_claims=require_visible_claims, **keywords)

    def advice_targets(*args, require_visible_claims=False, **keywords):
        advising.routes = require_visible_claims
        try:
            return targets(*args, require_visible_claims=require_visible_claims, **keywords)
        finally:
            advising.routes = False

    with store_thread(stored):
        work = claimed_work(stored)
        assert len(due_state._load_shared(stored)["claims"]) > 1
        monkeypatch.setattr(semantic_writes, "_records_routing", advice_routing)
        monkeypatch.setattr(due_state, "routing_targets", advice_targets)
        monkeypatch.setattr(topic_carrier_considerations, "after_write", lambda *_a, **_k: ran.append("carrier"))
        module, name, label = {
            "structure": (semantic_writes, "_structure_suggestion", "structure"),
            "routing": (structured_collections, "load_manifest", "manifest"),
            "sweep": (capture_sweep, "advisory", "sweep"),
        }[slow]
        monkeypatch.setattr(module, name, outrun(getattr(module, name), label))
        reply = call(stored, "remember", **arguments)
        replay = call(stored, "remember", **arguments)

    unavailable = {"state": "unavailable", "reason": "advice_skipped"}
    assert reply["path"] and reply["sync"] == unavailable
    # Routing stops after the first of several manifests, and no step starts after the one that ran out.
    assert ran == {"structure": ["structure"], "routing": ["routing", "manifest"], "sweep": ["routing", "sweep"]}[slow]
    if slow == "sweep":
        assert reply["records_routing"]["collection"] == work
    else:
        assert "records_routing" not in reply
    assert replay["replayed"] is True and replay["sync"] == unavailable
    assert replay.get("records_routing") == reply.get("records_routing")


INLINE_SAVES = {
    "creation": ("remember", lambda: {
        **QUOKKA, "status": "active",
        "content": "## Observations\n\n- [finding] The quokka population grew near [[Zebra Finch Colony]].\n",
    }),
    "edit": ("edit_memory", lambda: {
        "path": ALPHA, "why": "name the evening tide",
        "operation": {"kind": "replace_string", "old_string": "logs the tide", "new_string": "logs the evening tide"},
    }),
    "evidence": ("preserve_evidence", lambda: {
        "scope": "fauna", "category": "counts", "filename": "census.txt",
        "content": "Quokkas counted: 41.\n", "description": "Quokka census tally",
    }),
}


@pytest.mark.parametrize("save", INLINE_SAVES)
def test_an_inline_save_keeps_its_quiet_routing_fault_with_the_switch_off(stored, monkeypatch, save):
    """Defect: the rollback arm (the worker switch off) answers a routing fault in a way that the
    save did not before the change. Before it, the fault cost the route without a mark."""
    from evermatter import structured_collections

    worker_writes(monkeypatch, False)
    tool, build = INLINE_SAVES[save]
    command = next(c for c in commands.product_commands_for("mcp") if c.name == tool)
    with store_thread(stored):
        work = claimed_work(stored)
        load_manifest = structured_collections.load_manifest

        def unreadable_work(root, path, *rest, **keywords):
            if Path(path).as_posix().endswith(work):
                raise OSError("the collection's manifest could not be read")
            return load_manifest(root, path, *rest, **keywords)

        with monkeypatch.context() as faulty, request_scope(owner_principal(surface="mcp")):
            faulty.setattr(structured_collections, "load_manifest", unreadable_work)
            reply = writer_lease.invoke_command(command, stored, **build(), idempotency_key="inline-routing-fault")
        replay = call(stored, tool, **build(), idempotency_key="inline-routing-fault")

    assert "sync" not in reply and "records_routing" not in reply
    assert replay["replayed"] is True
    assert "sync" not in replay and "records_routing" not in replay


def test_a_worker_evidence_save_routes_after_the_commit_in_the_writers_snapshot(
    stored, monkeypatch
):
    """An Evidence save defers its records routing (`TermsRoutingAdvice`) to the worker.

    Defect: the worker routes an Evidence save outside the writer's snapshot, or drops the route
    it computed, so the reply and its replay lose the collection that claims the evidence. Or the
    observation delta runs on the store thread, or never stores the owner's route.
    """
    from test_collection_store_s1_gate import _until

    from evermatter import due_state, semantic_contract, semantic_writes, write_advice
    from evermatter.collection_store.preview import bound_writer

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    runs, deltas = [], []
    inside, delta = write_advice.Run.inside, due_state.apply_observation_write_delta

    def observed_inside(run):
        runs.append((run, runtime.on_store_thread(stored), bound_writer(stored) is not None))
        return inside(run)

    def observed_delta(vault_root, **kwargs):
        route = kwargs["routing"] or {}
        deltas.append((runtime.on_store_thread(stored), route.get("collection")))
        return delta(vault_root, **kwargs)

    monkeypatch.setattr(write_advice.Run, "inside", observed_inside)
    monkeypatch.setattr(due_state, "apply_observation_write_delta", observed_delta)
    # This test checks where advice runs, not how fast the snapshot opens: a slow open or a replica
    # publication after the collection's revise would send the save to the store thread by design.
    monkeypatch.setattr(runtime, "_TERMINAL_SNAPSHOT_OPEN_SECONDS", 1.0)
    monkeypatch.setattr(runtime, "PUBLISH_SETTLE_SECONDS", 3600)
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 3600)
    # The scope is the tag that the Work collection declares.
    arguments = {
        "scope": "fauna", "category": "counts", "filename": "census.txt",
        "content": "Quokkas counted: 41.\n", "description": "Quokka census tally",
        "idempotency_key": "evidence-advice",
    }
    command = next(
        c for c in commands.product_commands_for("mcp") if c.name == "preserve_evidence"
    )
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        work = claimed_work(stored, {"tags": ["fauna"]})
        # The collection's revise also runs advice. Only the save's run is checked.
        runs.clear()
        deltas.clear()
        with request_scope(owner_principal(surface="mcp")):
            reply = writer_lease.invoke_command(command, stored, **arguments)
            replay = writer_lease.invoke_command(command, stored, **arguments)

    ((run, on_store, bound),) = runs
    (advice,) = run.collector.entries.values()
    assert isinstance(advice, semantic_writes.TermsRoutingAdvice)
    assert (on_store, bound) == (False, True)
    assert deltas == [(False, work)]
    assert reply["records_routing"]["collection"] == work
    assert replay["replayed"] is True
    assert replay["records_routing"] == reply["records_routing"]


def test_a_worker_edit_warms_the_resolver_off_the_store_thread(stored, monkeypatch):
    """Defect: the resolver warm after an edit's commit holds the store thread.

    A store-mode preflight reads no freshness registry, whose triple names no store revision, so it
    queues no warm today. The test holds a live registry triple anyway, and fails any warm that runs
    on the store thread.
    """
    from test_collection_store_s1_gate import _until

    from evermatter import find, freshness, semantic_contract, semantic_writes

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    live = (2, 1, "steady")
    monkeypatch.setattr(semantic_writes, "freshness", SimpleNamespace(
        **{**vars(freshness), "triple": lambda _root, scope: live if scope == "vault" else None}
    ))
    primes, prime = [], find.prime_resolver_from_entries

    def observed(*args, **kwargs):
        primes.append((runtime.on_store_thread(stored), kwargs.get("expected_freshness")))
        return prime(*args, **kwargs)

    monkeypatch.setattr(find, "prime_resolver_from_entries", observed)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        edit = {"kind": "replace_string", "old_string": "logs the tide",
                "new_string": "logs the evening tide"}
        reply = call(stored, "edit_memory", path=ALPHA, why="name the evening tide", operation=edit)

    assert reply["path"] == ALPHA
    assert b"logs the evening tide" in read.owned_bytes(stored, ALPHA)
    assert not [key for on_store_thread, key in primes if on_store_thread]


def test_a_worker_save_whose_advice_cannot_run_says_so_and_keeps_its_review_state(
    stored, monkeypatch
):
    """Defect: when no snapshot and no store-thread turn is left for the advice, the stored outcome
    drops it without a word, so a replay presents the omission as the whole advice. Or the
    review-state writes that need no snapshot are skipped with it, or run on the store thread."""
    from test_collection_store_s1_gate import _until

    from evermatter import capture_sweep, promotions, semantic_contract

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    writes = {}

    def on_thread(name, real):
        def observed(*args, **kwargs):
            writes.setdefault(name, []).append(runtime.on_store_thread(stored))
            return real(*args, **kwargs)

        return observed

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    arguments = {**QUOKKA, "idempotency_key": "advice-unavailable"}
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        claimed_work(stored)
        for module, name in ((promotions, "record_page_write"), (capture_sweep, "check_and_record")):
            monkeypatch.setattr(module, name, on_thread(name, getattr(module, name)))
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            reply = call(stored, "remember", **arguments)
        replay = call(stored, "remember", **arguments)

    unavailable = {"state": "unavailable", "reason": "terminal_read_not_taken"}
    assert reply["committed"] is True and reply["withheld"] == unavailable
    assert "path" not in reply
    assert replay["replayed"] is True and replay["sync"] == unavailable
    assert writes == {"record_page_write": [False], "check_and_record": [False]}


def test_a_started_maintenance_job_answers_with_its_handle_when_the_terminal_read_is_cut(
    stored, monkeypatch
):
    """Defect: a job start has no store commit for the worker reply to prove, so a cut terminal
    read drops its handle as an unknown outcome even though the start only claims the job row."""
    from evermatter import capabilities, maintenance_jobs

    worker_writes(monkeypatch)
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=True, product_commands=("maintain_memory",)
    )

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    def finished(run_id):
        deadline = time.monotonic() + 30
        while (job := call(stored, "maintain_memory", mode=maintenance_jobs.MODE_STATUS, run_id=run_id))[
            "state"
        ] == maintenance_jobs.RUNNING:
            assert time.monotonic() < deadline, f"the job did not end: {job}"
            time.sleep(0.05)
        return job

    with store_thread(stored), capabilities.active_surface(descriptor):
        try:
            preview = call(stored, "maintain_memory", mode="reconcile", dry_run=True)
            planned = finished(preview["run_id"])
            assert planned["state"] == maintenance_jobs.COMPLETED, planned
            plan_id = planned["receipt"]["result"]["plan_id"]
            server = runtime._SERVERS[stored.resolve()]
            with monkeypatch.context() as cut:
                cut.setattr(server, "read_write_terminal", no_turn_left)
                started = call(
                    stored,
                    "maintain_memory",
                    mode="reconcile",
                    dry_run=False,
                    plan_id=plan_id,
                    why="heal drift",
                )
            with request_scope(owner_principal(surface="mcp")):
                jobs = maintenance_jobs.job_list(stored)["jobs"]
        finally:
            maintenance_jobs.stop_all(stored, wait=10)

    assert started["run_id"]
    assert started["state"] == maintenance_jobs.RUNNING
    assert started["next"] == {
        "tool": "maintain_memory",
        "args": {"mode": maintenance_jobs.MODE_STATUS, "run_id": started["run_id"]},
    }
    assert [job["run_id"] for job in jobs if not job["preview"]] == [started["run_id"]]


@pytest.mark.parametrize("failure", ["not_released", "not_released_in_budget", "filter_fault"])
def test_a_save_that_wrote_nothing_answers_retry_when_its_reply_cannot_be_released(stored, monkeypatch, failure):
    """Defect: a save whose leaf wrote nothing (the same evidence kept again) answered
    MUTATION_ACKNOWLEDGEMENT_PENDING "uncertain" when the store could not release its reply, as if
    it might have committed. Nothing committed, so the caller is told a retry is safe. A filter
    that fails on such a reply may carry page text in its error, so that reply stays content-free."""
    from evermatter import save_answer
    from evermatter.cli_ops import OpError, error_dict
    from evermatter.governance import egress

    worker_writes(monkeypatch)
    evidence = {"scope": "northwind-hp7", "category": "notes", "filename": "visit.txt",
                "content": "The technician replaced the fan on the second visit.\n"}
    postfilter = egress.postfilter

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    def failing_filter(name, result, root, **kwargs):
        if name == "preserve_evidence":
            raise RuntimeError(f"private contents of {result['path']}")
        return postfilter(name, result, root, **kwargs)

    with store_thread(stored):
        kept = call(stored, "preserve_evidence", **evidence)
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut, pytest.raises(OpError) as refused:
            if failure == "not_released_in_budget":
                # Exercise the injected cutoff even if a loaded host delays ordinary processing.
                cut.setenv(save_answer.SWITCH, "1")
                cut.setenv(save_answer.BUDGET_ENV, "15000")
            if failure != "filter_fault":
                cut.setattr(server, "read_write_terminal", no_turn_left)
            else:
                cut.setattr(egress, "postfilter", failing_filter)
            call(stored, "preserve_evidence", **evidence)
        again = call(stored, "preserve_evidence", **evidence)

    assert "duplicate_of" not in kept
    assert again["duplicate_of"]["path"] == kept["path"]
    if failure != "filter_fault":
        assert refused.value.code == "COLLECTION_STORE_BUSY"
        assert refused.value.details["committed"] is False
        assert refused.value.details["status"] == "retryable"
        assert refused.value.details["withheld"] == {"state": "unavailable", "reason": "terminal_read_not_taken"}
        # Nothing is left to save, so the answer keeps no input that a resend could never settle.
        assert "kept" not in error_dict(refused.value)
        # The file was kept by the first call, so the answer must not say that nothing was saved.
        assert "nothing new was saved" in str(refused.value) and "nothing was saved" not in str(refused.value)
    else:
        assert refused.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
        assert refused.value.details["withheld"] == {"state": "unavailable", "reason": "terminal_filter_failed"}
        assert "private contents" not in json.dumps(error_dict(refused.value))


def test_an_unreflected_observation_stays_pending_in_a_large_collection_after_rebuilds(stored, monkeypatch):
    """Defect: a second full rebuild leaves a recent observation as an unrouted signal. Once a
    Record write makes the rebuild's reflection proof stale, a reader settles that signal with a
    census capped near 42 rows, so a larger collection drops the row and reads incomplete."""
    from evermatter import due_state, memory_refs
    from evermatter import vault as vault_module
    from evermatter.collection_store.preview import bound_writer

    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    with store_thread(stored), request_scope(owner_principal(surface="mcp")):
        server = runtime._SERVERS[stored.resolve()]
        work = claimed_work(stored)
        # More rows than one reader's reflection census admits (128 visits // 3).
        for number in range(50):
            receipt = call(stored, "record_memory", action="append", collection=work,
                           item={"title": f"Earlier finding {number}"}, why="record an earlier finding")
            assert receipt["outcome"] == "committed"
        saved = call(stored, "remember", **{**QUOKKA, "status": "active"})
        frontmatter, _, _ = vault_module.parse_frontmatter(
            read.owned_bytes(stored, saved["path"]).decode(), strict=True,
        )
        ref = memory_refs.memory_ref(memory_refs.read_identity(frontmatter).id)

        def coverage():
            # What inspect reports as coverage, without the held rows that this fixture carries.
            def read_coverage():
                writer = bound_writer(stored)
                with writer.read_snapshot():
                    return due_state.collection_observation_coverage(
                        stored, work, authorize_path=writer._operation.allows_file,
                    )

            return server.read_beside(read_coverage, initial=None, progress=False, queue=False)

        readings = {"after the save": coverage()}
        server.call(lambda: due_state.reconcile(stored))
        server.call(lambda: due_state.reconcile(stored))
        readings["after two full rebuilds"] = coverage()
        receipt = call(stored, "record_memory", action="append", collection=work,
                       item={"title": "Unrelated finding"}, why="record an unrelated finding")
        assert receipt["outcome"] == "committed"
        readings["after an unrelated Record"] = coverage()
        readings["on the next read"] = coverage()
    # No Record reflects the quokka note, so every reading owes it and knows it does.
    assert readings == {
        moment: {"complete": True, "unreflected": [], "pending": [ref]} for moment in readings
    }


@pytest.mark.parametrize("enabled", [False, True], ids=["switch-off", "switch-on"])
def test_a_missing_projection_publishes_while_pages_keep_landing(stored, monkeypatch, enabled):
    """Defect: a reader's rebuild of a missing projection discards its result when any commit
    lands during the recompute, so while commits keep landing the projection never publishes."""
    from queue import Queue

    from test_collection_store_s1_gate import _until
    from test_collection_store_writer import manifest_path

    from evermatter import due_state
    from evermatter.collection_store.preview import bound_writer

    worker_writes(monkeypatch, enabled)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    # The rebuild runs in the background, as in a service.
    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    rebuilding = Queue()
    rebuild = due_state.recompute

    def rebuild_while_a_page_lands(*args, **kwargs):
        payload = rebuild(*args, **kwargs)
        landed = threading.Event()
        rebuilding.put(landed)
        if not landed.wait(60):
            raise TimeoutError("no page landed during the rebuild")
        return payload

    # The S1 arm reads the file once, when its store opens.
    due_state.state_path(stored).unlink(missing_ok=True)
    with store_thread(stored):
        server = runtime._SERVERS[stored.resolve()]
        collection = manifest_path()

        def coverage():
            writer = bound_writer(stored)
            with writer.read_snapshot():
                return due_state.collection_observation_coverage(
                    stored, collection, authorize_path=writer._operation.allows_file,
                )

        def read_coverage():
            with request_scope(owner_principal(surface="mcp")):
                # A foreground read: it waits for the writer's admission, which a fresh store lacks.
                return server.read_beside(coverage, initial=None, progress=False)

        def read_due_state():
            with bound_writer(stored).read_snapshot():
                return due_state.served_entries(stored)

        due_state.state_path(stored).unlink(missing_ok=True)
        monkeypatch.setattr(due_state, "recompute", rebuild_while_a_page_lands)
        body = read.owned_bytes(stored, ALPHA)
        rebuilds = 0
        while rebuilds < 3 and due_state.load(stored) is None:
            # The reader finds the projection missing and starts its rebuild in the background.
            with request_scope(owner_principal(surface="mcp")):
                server.read_beside(read_due_state, initial=None, progress=False)
            landed = rebuilding.get(timeout=60)
            rebuilds += 1
            # Another client's save commits while that rebuild is still running.
            commit(stored, puts=(write.PagePut(ALPHA, body + f"\nEdit {rebuilds}.\n".encode()),))
            landed.set()
            _until(lambda: str(stored) not in due_state._WARMING, seconds=60)
        published = due_state.load(stored) is not None
        assert rebuilds and published, (
            f"the projection stayed missing through {rebuilds} rebuilds that each raced one commit"
        )
        if enabled:
            # The S1 rebuild reads the store's collections in a served snapshot. The off arm builds
            # outside it, as before the change, and leaves the store's collections out.
            _until(lambda: read_coverage()["complete"] is True, seconds=60)


def owner_coverage(root, collection):
    """What the owner's inspection reports as a collection's observation coverage."""
    from evermatter import due_state
    from evermatter.collection_store.preview import bound_writer

    def read_coverage():
        writer = bound_writer(root)
        with writer.read_snapshot():
            return due_state.collection_observation_coverage(
                root, collection, authorize_path=writer._operation.allows_file,
            )

    server = runtime._SERVERS[root.resolve()]
    with request_scope(owner_principal(surface="mcp")):
        # A store that has just opened has no writer yet, so the read queues for one.
        return server.read_beside(read_coverage, initial=None, progress=False)


def page_ref(root, path):
    """The memory ref that a saved page's observation is tracked by."""
    from evermatter import memory_refs
    from evermatter import vault as vault_module

    frontmatter, _, _ = vault_module.parse_frontmatter(
        read.owned_bytes(root, path).decode(), strict=True
    )
    return memory_refs.memory_ref(memory_refs.read_identity(frontmatter).id)


def test_a_record_committed_after_a_saves_observation_logs_it(stored, monkeypatch):
    """Defect: on the S1 arm the drainer applies a Record's delta out of commit order, or onto a
    payload without the observation, so coverage still owes an observation that a Record logs."""
    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    with store_thread(stored):
        work = claimed_work(stored)
        saved = call(stored, "remember", **{**QUOKKA, "status": "active"})
        before = owner_coverage(stored, work)
        # The Record's natural key is a term that the observation matched, so the Record logs it.
        receipt = call(stored, "record_memory", action="append", collection=work,
                       item={"title": "quokka"}, why="log the census")
        after = owner_coverage(stored, work)

    assert before == {"complete": True, "unreflected": [], "pending": [page_ref(stored, saved["path"])]}
    assert receipt["outcome"] == "committed"
    assert after == {"complete": True, "unreflected": [], "pending": []}


@pytest.mark.parametrize("arm", ["the store worker", "the leaf"])
def test_a_replaced_page_owes_its_collection_no_record(stored, monkeypatch, arm):
    """Defect: a replacement sent the observation delta of the new page alone, so the collection
    still owed a record for the page that was replaced."""
    worker_writes(monkeypatch, enabled=arm == "the store worker")
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    with store_thread(stored):
        work = claimed_work(stored)
        old = call(stored, "remember", **{**QUOKKA, "status": "active"})["path"]
        before = owner_coverage(stored, work)
        paths = call(stored, "replace_memory", old_path=old, title="Quokka census, second count",
                     content=QUOKKA["content"], note_type="insight")["paths"]
        after = owner_coverage(stored, work)

    [new] = [path for path in paths if path != old]
    assert before == {"complete": True, "unreflected": [], "pending": [page_ref(stored, old)]}
    assert after == {"complete": True, "unreflected": [], "pending": [page_ref(stored, new)]}


def test_a_due_item_stands_where_its_page_stands_after_a_move_and_after_the_bin(stored, monkeypatch):
    """Defect: a move and a recovery sent no due-state delta. The item of a moved page kept the path that the page had
    left, and a page that came back from the bin had none, until the next rebuild."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state

    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    forecast = "\n\n## Prediction\n\n- id: p1\n- check_by: 2026-08-01\n\nThe quokka population doubles.\n"

    def due():
        return set(due_state.load(stored)["categories"].get("prediction_window", {}))

    with store_thread(stored):
        # A draft waits for its author, so nothing on it is due.
        # A page that leads to no other page cannot move, so this one leads to the page of the river.
        call(stored, "remember", title="River bank", status="active", summary="Where the census is taken.",
             content="## Observations\n\n- [finding] The bank is sandy.\n")
        seen = "\n\nThe count is from the [[River bank]].\n"
        page = call(stored, "remember", **{**QUOKKA, "status": "active", "content": QUOKKA["content"] + seen + forecast})["path"]
        with request_scope(owner_principal(surface="mcp")):
            runtime._SERVERS[stored.resolve()].call(lambda: due_state.reconcile(stored))
        _until(lambda: due_state.load(stored) is not None and due() == {page})
        counted = due_state.emission_ledger(stored)["writes"]
        moved = page.removesuffix(".md") + " by the water.md"
        call(stored, "manage_memory_file", operation="move", old_path=page, new_path=moved)
        _until(lambda: due() == {moved})
        assert due_state.emission_ledger(stored)["writes"] == counted, "a move is no governed write"
        binned = call(stored, "manage_memory_file", operation="delete", path=moved, confirm=True, response_detail="full")
        _until(lambda: due() == set())
        call(stored, "manage_memory_file", operation="recover",
             trash_path=binned["diagnostics"]["leaf_result"]["trash_path"])
        _until(lambda: due() == {moved})


@pytest.mark.parametrize("arm", ["the store worker", "the leaf"])
def test_a_retracted_record_leaves_the_due_state_with_its_own_commit(stored, monkeypatch, arm):
    """Defect: a retraction sent no due-state delta, so an item that was due only because of the retracted row stayed
    listed until the next rebuild."""
    from test_collection_store_s1_gate import _until
    from test_recurring_outcomes import FAMILY, INCIDENTS_PATH, incident_manifest

    from evermatter import due_state, due_state_queue
    from evermatter.collection_store import capability

    worker_writes(monkeypatch, enabled=arm == "the store worker")
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1}
    )
    manifest = incident_manifest().replace(
        "strategy: markdown-items\n  source: Incidents\n", "strategy: sqlite\n  source: Summary\n"
    ).replace("target: {type: [failure]}", "target: {type: [insight]}")
    recompute, rebuilds = due_state.recompute, []

    def counted(*args, **kwargs):
        rebuilds.append(True)
        return recompute(*args, **kwargs)

    def held():
        projection = due_state.load(stored)
        return (projection["categories"].get(FAMILY, {}), projection["claims"][INCIDENTS_PATH]["items"],
                projection["recurrence"][INCIDENTS_PATH]["rows"])

    with store_thread(stored):
        server = runtime._SERVERS[stored.resolve()]
        call(stored, "record_memory", action="create", why="log incidents",
             manifest_path=INCIDENTS_PATH, manifest_text=manifest)
        page = call(stored, "remember", **{**QUOKKA, "status": "active"})["path"]
        # No projector runs here, and the group reads its page's file.
        (stored / page).parent.mkdir(parents=True, exist_ok=True)
        (stored / page).write_bytes(read.owned_bytes(stored, page))
        rows = [call(stored, "record_memory", action="append", collection=INCIDENTS_PATH, why="record an incident",
                     item={"occurred_on": f"2026-09-0{day}", "summary": f"incident {day}", "status": "open",
                           "related_notes": [page]}) for day in (1, 2, 3)]
        with request_scope(owner_principal(surface="mcp")):
            server.call(lambda: due_state.reconcile(stored))
        _until(lambda: INCIDENTS_PATH in (due_state.load(stored) or {}).get("recurrence", {}))
        due_before = set(held()[0])
        monkeypatch.setattr(due_state, "recompute", counted)
        shown = call(stored, "record_memory", action="query", collection=INCIDENTS_PATH, columns=["summary"])
        gone = next(row["id"] for row in shown["rows"] if row["summary"] == "incident 3")
        retracted = call(stored, "record_memory", action="retract", collection=INCIDENTS_PATH, item_id=gone,
                         why="entered in error")
        after = held()
        if arm == "the store worker":
            assert due_state_queue._held(stored).covered == due_state_queue._snapshot_points(stored.resolve())
            published = due_state_queue._held(stored).publishes
        assert rebuilds == []
        with request_scope(owner_principal(surface="mcp")):
            server.call(lambda: due_state.reconcile(stored))
        _until(lambda: arm == "the leaf" or due_state_queue._held(stored).publishes > published)
        whole = held()

    assert retracted["outcome"] == "committed"
    assert due_before == {page} and after[0] == {}
    assert {item["key"] for item in after[1]} == {row["item_key"] for row in rows[:2]}
    assert after == whole


@pytest.mark.parametrize("arm", ["the store worker", "the leaf"])
def test_a_log_row_that_came_in_bulk_leaves_the_due_state_with_its_retraction(stored, monkeypatch, arm):
    """Defect: a bulk write named a log's row by another path than its retraction, so the row stayed due until the
    next rebuild."""
    from test_collection_store_s1_gate import _until
    from test_recurring_outcomes import FAMILY, INCIDENTS_PATH, incident_manifest

    from evermatter import due_state

    worker_writes(monkeypatch, enabled=arm == "the store worker")
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    manifest = incident_manifest().replace(
        "  strategy: markdown-items\n  source: Incidents\n  format_version: 1\n",
        "  strategy: markdown-log\n  source: Log.md\n  format_version: 1\n"
        "  section: {title: Entries, level: 2}\n"
        "  item_heading: {level: 3, fields: [{name: occurred_on, type: date, format: '%Y-%m-%d'}, {name: summary, type: string}],"
        " separator: ' · '}\n  insertion: newest-first\n"
        "  child_rows: {prefix: '- ', delimiter: '|', fields: [field, value], container_field: details}\n"
        "  fields:\n    status: {kind: bullet, label: Status}\n    related_notes: {kind: bullet, label: Notes}\n",
    ).replace("target: {type: [failure]}", "target: {type: [insight]}").replace(
        "        type: link\n", "        type: link\n    details: {type: array, items: {type: object}}\n")
    log = INCIDENTS_PATH.rpartition("/")[0] + "/Log.md"

    def held():
        projection = due_state.load(stored)
        return (projection["categories"].get(FAMILY, {}), projection["claims"][INCIDENTS_PATH]["items"],
                projection["recurrence"][INCIDENTS_PATH]["rows"])

    with store_thread(stored):
        server = runtime._SERVERS[stored.resolve()]
        # A log comes in by migration alone, so the writer creates it.
        projector.store_thread_runner(stored)(
            lambda writer: writer.create_collection(INCIDENTS_PATH, manifest, why="log incidents"))
        page = call(stored, "remember", **{**QUOKKA, "status": "active"})["path"]
        # No projector runs here, and the group reads its page's file.
        (stored / page).parent.mkdir(parents=True, exist_ok=True)
        (stored / page).write_bytes(read.owned_bytes(stored, page))
        with request_scope(owner_principal(surface="mcp")):
            server.call(lambda: due_state.reconcile(stored))
        _until(lambda: INCIDENTS_PATH in (due_state.load(stored) or {}).get("recurrence", {}))
        source = "Knowledge Base/Sources/Articles/incident-week.md"
        commit(stored, puts=(write.PagePut(source, b"---\ntitle: Incident week\ntype: source\n---\n\nThe week.\n"),))
        guards = call(stored, "record_memory", action="inspect", collection=INCIDENTS_PATH)["lifecycle_guards"]
        call(stored, "record_memory", action="bulk_upsert", collection=INCIDENTS_PATH, why="log the week",
             source=source, expected_container_hash=guards["expected_container_hash"],
             rows=[{"item": {"occurred_on": f"2026-09-0{day}", "summary": f"incident {day}", "status": "open",
                             "related_notes": [page]}} for day in (1, 2, 3)])
        before = held()
        shown = call(stored, "record_memory", action="query", collection=INCIDENTS_PATH, columns=["summary"])
        gone = next(row["id"] for row in shown["rows"] if row["summary"] == "incident 3")
        call(stored, "record_memory", action="retract", collection=INCIDENTS_PATH, item_id=gone,
             why="entered in error")
        after = held()

    assert len(before[1]) == 3 and set(before[0]) == {page}
    assert after[0] == {}, "the retracted row left the due state"
    assert len(after[1]) == len(after[2]) == 2
    assert {item["path"] for rows in (before[1], before[2], after[1], after[2]) for item in rows} == {log}


@pytest.mark.parametrize("projection", ["applied", "behind", "failed", "missing", "unserved"])
def test_a_records_write_carries_recurrence_only_from_a_projection_that_holds_it(
    stored, monkeypatch, projection
):
    """Defect: on the S1 arm a Records write's recurrence advisory is read from a projection that
    does not hold the write, so it names a wrong group, or it is dropped without a mark, also by a
    command that runs on the store thread with no request worker. Or the write waits for the
    projection, or fails with it."""
    from test_collection_store_s1_gate import _until
    from test_recurring_outcomes import INCIDENTS_PATH, incident_manifest

    from evermatter import due_state, due_state_queue
    from evermatter.collection_store import capability

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1}
    )
    manifest = incident_manifest().replace(
        "strategy: markdown-items\n  source: Incidents\n", "strategy: sqlite\n  source: Summary\n"
    )
    released, values = threading.Event(), due_state._claim_values
    fail = [True] if projection == "failed" else []

    def drainer_apply(manifest, row):
        if due_state_queue.draining(stored) is not None:
            if fail:
                fail.clear()
                raise OSError("the delta could not be applied")
            assert released.wait(30)
        return values(manifest, row)

    def no_build(*_args, **_kwargs):
        raise OSError("the projection could not be rebuilt")

    if projection == "missing":
        # The S1 arm reads the file once, when its store opens.
        due_state.state_path(stored).unlink(missing_ok=True)
        monkeypatch.setattr(due_state, "recompute", no_build)
    incident = {
        "collection": INCIDENTS_PATH, "why": "record an incident",
        "item": {"occurred_on": "2026-09-30", "summary": "orphan", "status": "open"},
        "idempotency_key": f"incident-{projection}",
    }
    try:
        with store_thread(stored):
            call(stored, "record_memory", action="create", why="log incidents",
                 manifest_path=INCIDENTS_PATH, manifest_text=manifest)
            if projection != "missing":
                server = runtime._SERVERS[stored.resolve()]
                with request_scope(owner_principal(surface="mcp")):
                    server.call(lambda: due_state.reconcile(stored))
                _until(lambda: INCIDENTS_PATH in (due_state.load(stored) or {}).get("recurrence", {}))
            if projection == "behind":
                # A reply waits for its items only up to its allowance, as in a service.
                monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
            if projection in {"behind", "failed"}:
                monkeypatch.setattr(due_state, "_claim_values", drainer_apply)

            def append():
                if projection != "unserved":
                    return call(stored, "record_memory", action="append", **incident)
                # A command that another command's leaf runs on the store thread has no request worker.
                server = runtime._SERVERS[stored.resolve()]
                return server.call(lambda: call(stored, "record_memory", action="append", **incident))

            receipt = append()
            released.set()
            replay = append()
    finally:
        released.set()

    assert receipt["outcome"] == "committed"
    assert replay["replayed"] is True
    if projection == "applied":
        assert receipt["recurrence"]["kind"] == "no_group" and "sync" not in receipt
    else:
        reason = "projection_behind" if projection in {"behind", "unserved"} else "projection_unavailable"
        assert "recurrence" not in receipt
        assert receipt["sync"] == {"state": "unavailable", "reason": reason}
    assert replay.get("recurrence") == receipt.get("recurrence")
    assert replay.get("sync") == receipt.get("sync")


@pytest.mark.parametrize("stop", ["clean", "save_lost", "rebuild_lost"])
def test_a_restart_holds_every_update_that_the_last_process_applied(stored, monkeypatch, stop):
    """Defect: on the S1 arm a restart loses an update that the last process applied but never
    saved, or one whose apply failed and whose rebuild never published. Or a clean restart rebuilds
    the whole projection although its file holds every update."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state, due_state_queue

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    replace_json, recompute, values = due_state._replace_json, due_state.recompute, due_state._claim_values
    rebuilds = []

    def process_stopped(path, payload):
        if Path(path).name == due_state.state_path(stored).name:
            raise OSError("the process stopped before this save")
        return replace_json(path, payload)

    def fails_on_the_drainer(manifest, row):
        if due_state_queue.draining(stored) is not None:
            raise OSError("the delta could not be applied")
        return values(manifest, row)

    def no_build(*_args, **_kwargs):
        raise OSError("the process stopped before the rebuild published")

    def counted(*args, **kwargs):
        rebuilds.append(threading.current_thread().name)
        return recompute(*args, **kwargs)

    with store_thread(stored):
        work = claimed_work(stored)
        if stop == "save_lost":
            # No save lands after this point, as when the process ends before its saver runs.
            monkeypatch.setattr(due_state, "_replace_json", process_stopped)
            monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
        saved = call(stored, "remember", **{**QUOKKA, "status": "active"})
        if stop == "rebuild_lost":
            monkeypatch.setattr(due_state, "_claim_values", fails_on_the_drainer)
            monkeypatch.setattr(due_state, "recompute", no_build)
            # The Record logs the observation, but its update is lost and no rebuild publishes it.
            receipt = call(stored, "record_memory", action="append", collection=work,
                           item={"title": "quokka"}, why="log the census")
            assert receipt["outcome"] == "committed"
    monkeypatch.setattr(due_state, "_replace_json", replace_json)
    monkeypatch.setattr(due_state, "_claim_values", values)
    monkeypatch.setenv("EVERMATTER_SYNC_DUE_STATE_WARM", "1")
    monkeypatch.setattr(due_state, "recompute", counted)
    owed = [] if stop == "rebuild_lost" else [page_ref(stored, saved["path"])]
    expected = {"complete": True, "unreflected": [], "pending": owed}
    with store_thread(stored):
        _until(lambda: owner_coverage(stored, work) == expected, seconds=30)

    assert bool(rebuilds) is (stop != "clean")


def test_a_restored_vault_rebuilds_its_projection_once(stored, monkeypatch):
    """Defect: on the S1 arm, after the vault is restored from a backup and the service state is
    kept, the covered points are ahead of the store. Every later commit then reads as out of order,
    is left out of the projection, and starts another rebuild of the whole projection."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state, due_state_queue

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    recompute = due_state.recompute
    rebuilds = []

    def counted(*args, **kwargs):
        rebuilds.append(threading.current_thread().name)
        return recompute(*args, **kwargs)

    with store_thread(stored):
        work = claimed_work(stored)
        call(stored, "remember", **{**QUOKKA, "status": "active"})
    # The restored store ends before the points that the kept stamp names.
    covered = due_state_queue._covered_path(stored)
    stamp = json.loads(covered.read_text())
    covered.write_text(json.dumps({**stamp, "audit": stamp["audit"] + 1000, "txn": stamp["txn"] + 1000}))
    monkeypatch.setattr(due_state, "recompute", counted)
    with store_thread(stored):
        _until(lambda: rebuilds and not due_state_queue.lost(stored), seconds=30)
        # The Record logs the observation, in a commit after the restore.
        receipt = call(stored, "record_memory", action="append", collection=work,
                       item={"title": "quokka"}, why="log the census")
        expected = {"complete": True, "unreflected": [], "pending": []}
        _until(lambda: owner_coverage(stored, work) == expected, seconds=30)

    assert receipt["outcome"] == "committed"
    assert len(rebuilds) == 1, f"{len(rebuilds)} rebuilds after one commit that followed the restore"


def test_a_background_rebuild_of_the_projection_gives_way_to_a_request(stored, monkeypatch):
    """Defect: the rebuild audits the whole vault in Python on its own thread. Outside a bulk pass the audit never
    waits for requests, so each request that ran beside it, as after an upgrade, was slowed throughout."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state, due_state_queue, foreground_priority

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    recompute, units = due_state.recompute, []

    def audited(*args, **kwargs):
        for _page in foreground_priority.yielding_in_bulk([None]):  # as each of the audit's loops does
            units.append((threading.current_thread().name, time.monotonic()))
        return recompute(*args, **kwargs)

    with store_thread(stored):
        # `lost` is also false before the store thread opens the queue, so wait for the queue itself.
        _until(lambda: due_state_queue.serves(stored) and not due_state_queue.lost(stored), seconds=30)
        monkeypatch.setattr(due_state, "recompute", audited)
        monkeypatch.setattr(due_state_queue, "_sync", lambda: False)  # on its own thread, as the service runs it
        with foreground_priority.foreground():
            due_state_queue._held(stored).request_rebuild()
            time.sleep(0.5)
            request_ended = time.monotonic()
        _until(lambda: units, seconds=30)

    assert units[0][0] == "exomem-due-state-rebuild"
    assert units[0][1] >= request_ended


def test_a_read_door_gets_the_list_of_what_is_due_that_its_vault_never_had(stored, monkeypatch):
    """Defect: a new vault has no list until a sweep builds one, and its recalls asked for none. Until then the read
    door handed each recall back to the worker."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state_queue

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    with store_thread(stored):
        _until(lambda: due_state_queue.serves(stored) and not due_state_queue.lost(stored), seconds=30)
        projection = due_state_queue._held(stored)
        with projection.lock:
            projection.published = None
        assert due_state_queue.published(stored) is None, "the first recall does not wait for the list"
        _until(lambda: due_state_queue.published(stored) is not None, seconds=30)


def test_a_save_keeps_the_projection_update_that_another_process_saved(stored, monkeypatch):
    """Defect: on the S1 arm the service's next save overwrites a due-state update that another
    process committed and saved to the projection file while the service held the projection in
    memory, as a command-line write does after an idle release of the lease. The covered points
    then move past that commit, so the next start does not find the loss either."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state_queue

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    offer = due_state_queue.offer
    recount = {
        **QUOKKA, "title": "Quokka census recount", "status": "active", "slug": "quokka-census-recount",
        "content": "## Observations\n\n- [finding] The quokka census counted young.\n",
        "relation_disposition": "reviewed_none", "relation_review_reason": "a census tally",
    }

    with store_thread(stored):
        work = claimed_work(stored)
        # The other process commits a page and saves its own update to the projection file.
        monkeypatch.setattr(due_state_queue, "offer", lambda *_args, **_kwargs: False)
        theirs = call(stored, "remember", **{**QUOKKA, "status": "active"})
        monkeypatch.setattr(due_state_queue, "offer", offer)
        ours = call(stored, "remember", **recount)
        owed = sorted(page_ref(stored, saved["path"]) for saved in (theirs, ours))

        def holds_both():
            coverage = owner_coverage(stored, work)
            return coverage["complete"] is True and sorted(coverage["pending"]) == owed

        _until(holds_both, seconds=30)
    # The file and its covered points hold both updates after a restart too.
    with store_thread(stored):
        _until(holds_both, seconds=30)


def test_a_records_save_leaves_the_unchanged_candidates_file_alone(stored, monkeypatch):
    """Defect: on the S1 arm each projection save also rewrote the collection candidates file,
    most of a large vault's projection, although a Records save does not change it."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    main, candidates = due_state.state_path(stored), due_state.side_path(stored)

    def identity(path):
        info = path.stat()
        return info.st_ino, info.st_mtime_ns

    with store_thread(stored), request_scope(owner_principal(surface="mcp")):
        work = claimed_work(stored)
        call(stored, "record_memory", action="append", collection=work,
             item={"title": "First finding"}, why="record a finding")
        _until(candidates.exists, seconds=30)
        main_before, candidates_before = identity(main), identity(candidates)
        for number in range(3):
            receipt = call(stored, "record_memory", action="append", collection=work,
                           item={"title": f"Later finding {number}"}, why="record a finding")
            assert receipt["outcome"] == "committed"
        _until(lambda: identity(main) != main_before, seconds=30)

    assert identity(candidates) == candidates_before


@pytest.mark.parametrize("start", ["cold", "lost_update"])
def test_a_rebuild_publishes_every_write_that_lands_while_it_builds(stored, monkeypatch, start):
    """Defect: on the S1 arm a due-state rebuild that commits overtake never publishes, or
    publishes without them, or counts them twice. While a lost update waits for its rebuild,
    due-state reads say that they are complete.

    The cold rebuild holds after it has read the vault, so the writes that land during it reach the
    payload only through the replay. The rebuild after a lost update holds before it reads, so it
    holds those writes, and the replay applies them a second time."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state, due_state_queue
    from evermatter.collection_store.preview import bound_writer
    from evermatter.foreground_activity import background_scope
    from evermatter.governance.principal import library_scope

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    recompute, values = due_state.recompute, due_state._claim_values
    building, release, attempts = threading.Event(), threading.Event(), []

    def held_build(*args, **kwargs):
        attempts.append(threading.current_thread().name)
        if start == "lost_update" and len(attempts) == 1:
            raise OSError("the first build fails")
        payload = recompute(*args, **kwargs) if start == "cold" else None
        building.set()
        assert release.wait(60)
        return payload if payload is not None else recompute(*args, **kwargs)

    def fails_once_on_the_drainer(manifest, row):
        if due_state_queue.draining(stored) is not None and not attempts:
            raise OSError("the delta could not be applied")
        return values(manifest, row)

    def writes(number):
        """A Record and a page save, which each owe the projection an update."""
        receipt = call(stored, "record_memory", action="append", collection=work,
                       item={"title": f"Finding {number}"}, why="record a finding")
        saved = call(stored, "remember", **{
            **QUOKKA, "status": "active", "title": f"Quokka census {number}",
            "slug": f"quokka-census-{number}",
            "content": "## Observations\n\n- [finding] The quokka population grew.\n",
            "relation_disposition": "reviewed_none", "relation_review_reason": "a census tally",
        })
        assert receipt["outcome"] == "committed"
        return receipt["item_key"], saved["path"]

    def read_due_state():
        with bound_writer(stored).read_snapshot():
            return due_state.served(stored)

    def owner_read(work_):
        # Queued: before the store admits its writer, the read runs on the store thread.
        with request_scope(owner_principal(surface="mcp")):
            return runtime._SERVERS[stored.resolve()].read_beside(work_, initial=None, progress=False)

    def logged(payload):
        return {item["key"] for item in payload["claims"][work]["items"]}

    def owed(payload):
        return set(payload["categories"].get("unreflected_observations") or {})

    with store_thread(stored):
        work = claimed_work(stored)
        ledger = due_state.emission_ledger(stored)["writes"]
        writes(0)
        per_pair = due_state.emission_ledger(stored)["writes"] - ledger
    if start == "cold":
        due_state.state_path(stored).unlink()
    # The rebuild runs in the background, as in a service.
    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    monkeypatch.setattr(due_state, "recompute", held_build)
    with store_thread(stored):
        if start == "cold":
            # The reader finds the projection missing and starts the rebuild.
            owner_read(read_due_state)
        else:
            monkeypatch.setattr(due_state, "_claim_values", fails_once_on_the_drainer)
            lost = call(stored, "record_memory", action="append", collection=work,
                        item={"title": "Lost finding"}, why="record a finding")
            assert lost["outcome"] == "committed"
        assert building.wait(30)
        if start == "lost_update":
            waiting = owner_coverage(stored, work)
            marked = owner_read(read_due_state)
        ledger = due_state.emission_ledger(stored)["writes"]
        key, path = writes(1)
        release.set()
        _until(lambda: str(stored.resolve()) not in due_state._WARMING, seconds=60)

        def holds_the_writes():
            payload = due_state.load(stored)
            return payload is not None and key in logged(payload) and path in owed(payload)

        _until(holds_the_writes)
        published = due_state.load(stored)
        counted = due_state.emission_ledger(stored)["writes"] - ledger
        coverage = owner_coverage(stored, work)
        served = owner_read(read_due_state)
        with background_scope(stored), library_scope():
            # Outside a served snapshot a build leaves the store's collections out.
            fresh = runtime.read_served(stored, lambda: recompute(stored))
        still_lost = due_state_queue.lost(stored)

    assert page_ref(stored, path) in coverage["pending"] and coverage["complete"] is True
    # Each write applied once, whether the build held it or not.
    assert (logged(published), owed(published)) == (logged(fresh), owed(fresh))
    assert counted == per_pair
    assert not still_lost and "incomplete" not in (served or {})
    if start == "lost_update":
        assert lost["item_key"] in logged(published)
        assert len(attempts) == 2, "the failed build started again"
        assert waiting["complete"] is False
        assert marked["incomplete"] == "projection_rebuilding"


def test_a_delta_that_always_fails_costs_one_rebuild_for_several_saves(stored, monkeypatch):
    """Defect: on the S1 arm a delta that fails on every apply rebuilt the whole projection after
    each save, so a vault of any size spent its work on rebuilds while saves kept landing."""
    from test_collection_store_s1_gate import _until

    from evermatter import due_state, due_state_queue

    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    # Long enough that no second rebuild starts while the saves land, however slow the machine.
    monkeypatch.setattr(due_state_queue, "FAILED_APPLY_REBUILD_SECONDS", 3600.0)
    recompute, observe = due_state.recompute, due_state.apply_observation_write_delta
    rebuilds = []

    def counted(*args, **kwargs):
        rebuilds.append(threading.current_thread().name)
        return recompute(*args, **kwargs)

    def fails_on_the_drainer(*args, **kwargs):
        if due_state_queue.draining(stored) is not None:
            raise OSError("the delta could not be applied")
        return observe(*args, **kwargs)

    def save(number):
        saved = call(stored, "remember", **{
            **QUOKKA, "status": "active", "title": f"Quokka census {number}",
            "slug": f"quokka-census-{number}",
            "content": "## Observations\n\n- [finding] The quokka population grew.\n",
            "relation_disposition": "reviewed_none", "relation_review_reason": "a census tally",
        })
        return page_ref(stored, saved["path"])

    with store_thread(stored):
        work = claimed_work(stored)
        monkeypatch.setattr(due_state, "recompute", counted)
        monkeypatch.setattr(due_state, "apply_observation_write_delta", fails_on_the_drainer)
        owed = [save(0)]
        # The first failure rebuilds at once.
        _until(lambda: len(rebuilds) == 1 and not due_state_queue.lost(stored), seconds=30)
        owed += [save(number) for number in range(1, 4)]
        # A rebuild that the later failures started would have finished by now.
        time.sleep(1)
        held = (len(rebuilds), due_state_queue.lost(stored))
        # The wait ends: the one rebuild then reads every save.
        monkeypatch.setattr(due_state_queue, "FAILED_APPLY_REBUILD_SECONDS", 0.0)

        def holds_every_save():
            coverage = owner_coverage(stored, work)
            return coverage["complete"] is True and sorted(coverage["pending"]) == sorted(owed)

        _until(holds_every_save, seconds=60)
        recovered = (len(rebuilds), due_state_queue.lost(stored))

    # The lost updates stay marked while the rebuild waits, so reads say that they may be stale.
    assert held == (1, True)
    assert recovered == (2, False)


def test_a_worker_save_reserves_its_carrier_notice_while_the_store_thread_is_busy(
    stored, monkeypatch
):
    """Defect: the carrier's notice, which writes review state, waits for a busy store thread or
    is reserved there, or is left out of the stored outcome that a replay reads."""
    from test_collection_store_s1_gate import _until

    from evermatter import (
        semantic_contract,
        topic_carrier_considerations,
        vocabulary_notifications,
        vocabulary_projection,
        write_advice,
    )

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    work, notice = object(), {"kind": "carrier", "path": "a page the carrier names"}
    taken, outcomes, blockers = [], [], []
    merged, before = write_advice.Run.merged, write_advice.Run.before
    hold_entered, release_hold = threading.Event(), threading.Event()

    def take(_root, items):
        taken.append((list(items), runtime.on_store_thread(stored)))
        release_hold.set()
        return notice

    def hold_store():
        hold_entered.set()
        assert release_hold.wait(10)

    def observed_merged(run, **kwargs):
        outcomes.append(merged(run, **kwargs))
        return outcomes[-1]

    monkeypatch.setattr(vocabulary_projection, "proven_empty_for_write", lambda *a, **k: True)
    monkeypatch.setattr(topic_carrier_considerations, "after_write", lambda *a, **k: work)
    monkeypatch.setattr(vocabulary_notifications, "take_advisory", take)
    monkeypatch.setattr(write_advice.Run, "merged", observed_merged)
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        server = runtime._SERVERS[stored.resolve()]

        def busy_store(run):
            # After the leaf, another request holds the store thread until the notice is taken.
            blockers.append(threading.Thread(
                target=lambda: server.call(hold_store, read_only=True, wake_maintenance=False)
            ))
            blockers[0].start()
            assert hold_entered.wait(5)
            return before(run)

        monkeypatch.setattr(write_advice.Run, "before", busy_store)
        try:
            reply = call(stored, "remember", **QUOKKA, idempotency_key="carrier-notice")
        finally:
            release_hold.set()
            for blocker in blockers:
                blocker.join(10)

    assert reply["path"] and "sync" not in reply
    assert taken == [([work], False)]
    (stored_outcome,) = outcomes
    assert stored_outcome["vocabulary_advisory"] == notice
    assert stored_outcome["vocabulary_sync"]["state"] == "current"


def test_a_replay_with_the_worker_switch_off_never_reads_the_withheld_record(stored, monkeypatch):
    """Defect that this guards: a process with the switch off reads the record of replies that
    the worker path withheld, so a failed read turns a committed replay into advice that is
    unavailable, which that process never produced."""
    worker_writes(monkeypatch, False)
    keyed = {**QUOKKA, "slug": "switch-off-replay", "idempotency_key": "switch-off-replay"}
    with store_thread(stored):
        saved = call(stored, "remember", **keyed)
        replay = call(stored, "remember", **keyed)
        server = runtime._SERVERS[stored.resolve()]
        with server.manager.idempotency._connect() as db:
            db.execute("DROP TABLE terminal_withheld")
        unreadable = call(stored, "remember", **keyed)

    assert replay["replayed"] is True and replay["path"] == saved["path"]
    assert unreadable == replay


@pytest.mark.parametrize("replay_with_worker", [True, False], ids=["worker", "rollback"])
def test_a_cut_save_replays_the_withheld_reason_when_advice_never_attached(
    stored, monkeypatch, replay_with_worker,
):
    """The recorded reason survives a cut reply and an interrupted advice attachment."""
    from test_collection_store_s1_gate import _until

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    keyed = {**QUOKKA, "slug": "cut-before-advice", "idempotency_key": "cut-before-advice"}
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        server = runtime._SERVERS[stored.resolve()]

        def terminal_unavailable(_reply):
            raise runtime.TerminalReadUnavailable("snapshot_open_timeout")

        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", terminal_unavailable)
            cut.setattr(
                server.manager.idempotency, "_advance_completed_terminal", lambda *_args: None,
            )
            result = call(stored, "remember", **keyed)
        assert result["committed"] is True
        assert result["withheld"]["reason"] == "snapshot_open_timeout"

        worker_writes(monkeypatch, replay_with_worker)
        replay = call(stored, "remember", **keyed)

    assert replay["replayed"] is True
    assert replay["sync"] == {"state": "unavailable", "reason": "snapshot_open_timeout"}
    assert store_rows(
        stored, "SELECT path FROM store_pages WHERE path LIKE ?", "%/cut-before-advice.md",
    ) == [(replay["path"],)]


@pytest.mark.parametrize("worker", ["answers", "stops"])
def test_a_saves_outcome_is_refreshed_once_by_the_worker_that_attaches_its_advice(stored, monkeypatch, worker):
    """Defect: the leaf stored the outcome again after its derived work, and the worker stored it once more with the
    advice in it, before the same reply. A worker that stops before that runs the leaf's refresh instead."""
    from test_collection_store_s1_gate import _until

    from evermatter import write_advice

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    keyed = {**QUOKKA, "slug": "one-refresh", "idempotency_key": "one-refresh"}
    with store_thread(stored, shutdown_seconds=60):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        store = runtime._SERVERS[stored.resolve()].manager.idempotency
        refreshed, real = [], store._replace_completed

        def refresh(key, digest, result):
            real(key, digest, result)
            refreshed.append(result.get("_worker_advice_unavailable"))

        def stop(_run):
            raise KeyboardInterrupt

        with monkeypatch.context() as watched:
            watched.setattr(store, "_replace_completed", refresh)
            if worker == "stops":
                watched.setattr(write_advice.Run, "before", stop)
            with pytest.raises(KeyboardInterrupt) if worker == "stops" else nullcontext():
                call(stored, "remember", **keyed)
        replay = call(stored, "remember", **keyed)

    assert refreshed == [write_advice.NOT_ATTACHED if worker == "stops" else None]
    assert replay["replayed"] is True
    assert ("sync" in replay) is (worker == "stops")


DIES_BEFORE_THE_REPLY = """
import os, sys
from pathlib import Path

from test_collection_store_s1_gate import _until
from test_vault_store_served import QUOKKA, call, store_thread
from evermatter import semantic_contract, write_advice
from evermatter.collection_store import runtime

root = Path(sys.argv[1])
runtime._WORKER_WRITES = True
write_advice.Run.before = lambda _run: os._exit(17)
with store_thread(root):
    _until(lambda: semantic_contract.cached_corpus_census(root) is not None, seconds=60)
    call(root, "remember", **QUOKKA, slug="died-before-reply", idempotency_key="died-before-reply")
"""


def test_a_save_whose_process_died_between_its_commit_and_its_reply_replays(stored, monkeypatch):
    """The leaf leaves the last refresh of the outcome to the worker, so a process that dies before the reply leaves
    the outcome as the commit stored it. The same save sent again must return the page and save nothing twice."""
    import subprocess

    from evermatter import write_advice

    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    died = subprocess.run(
        [sys.executable, "-c", DIES_BEFORE_THE_REPLY, str(stored)], capture_output=True, text=True, timeout=300,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)},
    )
    assert died.returncode == 17, died.stderr[-3000:]

    worker_writes(monkeypatch)
    with store_thread(stored, shutdown_seconds=60):
        replay = call(stored, "remember", **QUOKKA, slug="died-before-reply", idempotency_key="died-before-reply",
                      response_detail="full")

    assert replay["replayed"] is True and replay["diagnostics"]["operational"]["derived_sync"] == "pending"
    assert replay["sync"] == {"state": "unavailable", "reason": write_advice.NOT_ATTACHED}
    assert store_rows(
        stored, "SELECT path FROM store_pages WHERE path LIKE ?", "%/died-before-reply.md",
    ) == [(replay["path"],)]


@pytest.mark.parametrize("closes", ["before", "after"])
def test_a_save_whose_advice_found_its_collector_closed_replays_the_not_attached_mark(
    stored, monkeypatch, closes,
):
    """Defect: a worker that stopped waiting for its leaf closes the collector. A commit that then
    registers its advice, or one that registered it just before, has no worker to attach it. Its
    stored outcome carried no mark, so a keyed replay presented the omission as the whole advice."""
    from test_collection_store_s1_gate import _until

    from evermatter import write_advice

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    real_defer = write_advice.Collector.defer

    def defer_beside_a_close(collector, advice):
        if closes == "before":
            collector.close()
        slot = real_defer(collector, advice)
        collector.close()
        return slot

    keyed = {**QUOKKA, "slug": "closed-collector", "idempotency_key": "closed-collector"}
    with store_thread(stored):
        _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        with monkeypatch.context() as raced:
            raced.setattr(write_advice.Collector, "defer", defer_beside_a_close)
            saved = call(stored, "remember", **keyed)
        replay = call(stored, "remember", **keyed)

    not_attached = {"state": "unavailable", "reason": write_advice.NOT_ATTACHED}
    assert saved["path"] and saved["sync"] == not_attached
    assert replay["replayed"] is True and replay["sync"] == not_attached


@pytest.mark.parametrize("enabled", [False, True], ids=["switch-off", "switch-on"])
def test_a_served_save_marks_where_its_leaf_returned(stored, monkeypatch, enabled):
    """Defect that this guards: the worker path never marks the leaf's return, so the drill reads
    every committed save on the S1 arm as missing its worker-side time (task 1.6)."""
    from test_collection_store_s1_gate import _until

    from evermatter import call_spans, command_surface

    worker_writes(monkeypatch, enabled)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    with store_thread(stored):
        if enabled:
            _until(lambda: semantic_contract.cached_corpus_census(stored) is not None, seconds=15)
        request = command_surface.mcp_request_context("leaf-return", tool="remember")
        with request as token:
            try:
                reply = call(stored, "remember", **QUOKKA)
            finally:
                call_spans.record_span_since(
                    "command.write_after_leaf", "command.write_leaf_returned"
                )
                names = {span["name"] for span in call_spans.pop_call_spans(token)}

    assert reply["path"]
    assert "command.write_after_leaf" in names


def test_a_save_on_the_s1_arm_with_the_corpus_cache_off_builds_as_before(stored, monkeypatch):
    """Defect that this guards: with the corpus cache off no builder runs and no corpus is ever
    resident, so the store thread's refusal answered every save `MUTATION_WARMING`."""
    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    with store_thread(stored):
        first = call(stored, "remember", **QUOKKA, slug="cache-off-first")
        second = call(stored, "remember", **QUOKKA, slug="cache-off-second")

    assert first["path"] and second["path"]


def test_a_refusal_that_the_store_cannot_release_answers_a_retryable_busy(stored, monkeypatch):
    """Defect that this guards: a save that did not commit, and whose refusal the store could not
    release, answered a code with no retry status and no remediation, so a client could not tell
    that the same save is safe to send again."""
    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    real_invoke = writer_lease.LeaseManager.invoke

    def refuse(manager, command, injected, *args, **kwargs):
        if command.name == "remember":
            raise OpError("SAVE_REFUSED", "the private title is taken",
                          details={"committed": False})
        return real_invoke(manager, command, injected, *args, **kwargs)

    def store_closed(_work):
        raise runtime.TerminalReadUnavailable("store_closed")

    monkeypatch.setattr(writer_lease.LeaseManager, "invoke", refuse)
    with store_thread(stored):
        monkeypatch.setattr(runtime._SERVERS[stored.resolve()], "read_write_terminal", store_closed)
        with pytest.raises(OpError) as refused:
            call(stored, "remember", **QUOKKA)

    public = refused.value.as_public_dict()
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert refused.value.details["status"] == "retryable"
    assert refused.value.details["committed"] is False
    assert refused.value.remediation
    assert "private title" not in json.dumps(public, default=str)


def test_a_refusal_whose_filter_fails_answers_as_the_store_thread_path_does(stored, monkeypatch):
    """Defect that this guards: a filter fault, which fails every retry the same way, answered a
    retryable busy on the S1 arm, so a client kept retrying a save that no retry could answer."""
    from evermatter.governance import egress

    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    real_invoke = writer_lease.LeaseManager.invoke

    def refuse(manager, command, injected, *args, **kwargs):
        if command.name == "remember":
            raise OpError("SAVE_REFUSED", "the private title is taken",
                          details={"committed": False})
        return real_invoke(manager, command, injected, *args, **kwargs)

    def filter_fails(*_args, **_kwargs):
        raise RuntimeError("the terminal filter failed")

    monkeypatch.setattr(writer_lease.LeaseManager, "invoke", refuse)
    monkeypatch.setattr(egress, "postfilter_error", filter_fails)

    def answer(enabled):
        worker_writes(monkeypatch, enabled)
        with store_thread(stored), pytest.raises(Exception) as failed:
            call(stored, "remember", **QUOKKA)
        return type(failed.value), getattr(failed.value, "code", None), str(failed.value)

    assert answer(True) == answer(False)

def test_a_keyed_store_records_replay_keeps_the_row_label_through_the_worker_filter(
    stored, monkeypatch
):
    from test_collection_store_s1_gate import LATER
    from test_collection_store_writer import CID

    from evermatter import capabilities
    from evermatter.collection_store.preview import bound_writer
    from evermatter.governance import egress

    worker_writes(monkeypatch, False)
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=True, product_commands=("record_memory",),
    )
    label = "Panel shipment"
    arguments = dict(action="append", collection=CID, item={"title": label}, item_key=LATER,
                     why="track dispatch", idempotency_key="panel-shipment", response_detail="full")
    filters = []
    postfilter = egress.postfilter

    def filter_reply(name, result, root, **kwargs):
        if name == "record_memory":
            assert bound_writer(root) is not None
            filters.append(runtime.on_store_thread(root))
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    with store_thread(stored), capabilities.active_surface(descriptor):
        saved = call(stored, "record_memory", **arguments)
        store_replay = call(stored, "record_memory", **arguments)
        worker_writes(monkeypatch)
        worker_replay = call(stored, "record_memory", **arguments)

    assert saved["outcome"] == "committed" and saved["item_key"] == LATER
    assert store_replay["user_summary"].startswith(f"Saved {label} in Work (")
    replay_receipt = store_replay["diagnostics"]["operational"]
    assert replay_receipt["request_id"] == saved["diagnostics"]["operational"]["request_id"]
    assert worker_replay == store_replay
    assert filters == [True, True, False]
    assert store_rows(
        stored, "SELECT item_key FROM items WHERE collection_id = ? AND item_key = ?", CID, LATER
    ) == [(LATER,)]


@pytest.mark.parametrize("neutral_scope", [False, True], ids=["path-scope", "with-class-scope"])
def test_a_restricted_store_records_replay_withholds_the_same_row_through_both_filters(
    stored, tmp_path, monkeypatch, neutral_scope,
):
    from granted_writer import grant_writer
    from test_collection_store_s1_gate import LATER, _until
    from test_collection_store_writer import CID, manifest_text
    from test_governance_egress import SCOPE_ID, write_neutral_class_scope, write_rule, write_scope

    from evermatter import capabilities
    from evermatter.collection_store.preview import bound_writer
    from evermatter.governance import egress
    from evermatter.governance.principal import effective_principal

    worker_writes(monkeypatch, False)
    write_scope(stored, paths=f"Records/Work/Items/{LATER}.md", name="Dispatch")
    write_rule(stored, ceiling=egress.LEVEL_FULL)
    if neutral_scope:
        write_neutral_class_scope(stored)
    writer = grant_writer(
        stored, tmp_path, monkeypatch, writable_paths=["Records/**"], writable_scopes=[SCOPE_ID],
        capture_paths=["Knowledge Base/Records"], config_dir=tmp_path.parent, assign_public_vocabulary=True,
    )("external")
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=True, product_commands=("record_memory",),
    )
    command = next(c for c in commands.product_commands_for("mcp") if c.name == "record_memory")
    label = "Panel dispatch"
    arguments = dict(
        action="append",
        collection=CID,
        item={"title": label},
        item_key=LATER,
        why="track dispatch",
        idempotency_key="restricted-dispatch",
        idempotency_principal_scope="external",
    )
    filters = []
    postfilter = egress.postfilter

    def filter_reply(name, result, root, **kwargs):
        if name == "record_memory" and kwargs["request_kwargs"]["action"] == "append":
            assert bound_writer(root) is not None
            assert effective_principal() == writer
            filters.append(runtime.on_store_thread(root))
        return postfilter(name, result, root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", filter_reply)
    with store_thread(stored), capabilities.active_surface(descriptor):
        _until(lambda: lineage_is_current(stored), seconds=20)
        guards = call(stored, "record_memory", action="inspect", collection=CID)["lifecycle_guards"]
        call(stored, "record_memory", action="revise", collection=CID, why="declare the dispatch class",
             manifest_text=manifest_text().replace("title: Work", "title: Work\nsensitivity: [health]"), **guards)
        _until(lambda: lineage_is_current(stored), seconds=20)
        with request_scope(writer):
            saved = writer_lease.invoke_command(command, stored, **arguments)
            assert saved["outcome"] == "committed"
            assert saved["sensitivity"]["classes"] == ["health"]
            assert saved["user_summary"].startswith(f"Saved {label} in Work (")
            write_rule(stored, ceiling=egress.LEVEL_NONE)
            store_replay = writer_lease.invoke_command(command, stored, **arguments)
            worker_writes(monkeypatch)
            worker_replay = writer_lease.invoke_command(command, stored, **arguments)
            visible = writer_lease.invoke_command(command, stored, action="query", collection=CID)

    assert worker_replay == store_replay
    assert label not in json.dumps(worker_replay)
    assert label not in [row.get("title") for row in visible["rows"]]
    assert filters == [True, True, False]
    assert store_rows(
        stored, "SELECT item_key FROM items WHERE collection_id = ? AND item_key = ?", CID, LATER
    ) == [(LATER,)]


def test_a_search_right_after_a_save_finds_the_page_and_the_graph_its_link(
    stored, service, monkeypatch
):
    """A save that acknowledges once its page is stored, and a search that starts right after it,
    before the store thread derived the page's rows. A search that read the rows as they stood would
    miss the page that the person just saved, and the graph would lack its link."""
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 10.0)  # a loaded host derives slowly
    reader_waits = threading.Event()
    real_caught_up = derivation.caught_up

    def caught_up(still_held_back, seconds, **keywords):
        reader_waits.set()
        return real_caught_up(still_held_back, seconds, **keywords)

    monkeypatch.setattr(derivation, "caught_up", caught_up)
    real = derive.derive_paths

    def derive_paths(*arguments, **keywords):
        # The rows follow only once a reader waits for them: no reader can start after them.
        reader_waits.wait(10)
        return real(*arguments, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)

    saved = call(stored, "remember", **QUOKKA, response_detail="full")
    found = call(stored, "ask_memory", query="quokka population")
    context = call(stored, "connect_memory", operation="context", path=saved["path"])

    assert saved["diagnostics"]["operational"]["derived_sync"] == "pending"
    assert saved["path"] in [hit["path"] for hit in found["hits"]]
    assert "notice" not in found
    assert f"file:{ALPHA}" in {edge["dst_key"] for edge in context["graph"]["edges"]}


def test_a_search_that_outwaits_its_bound_says_the_rows_lag_and_a_lookup_refuses(
    stored, service, monkeypatch
):
    """A save and a move whose rows the store thread derives only after a later search's wait ran
    out. The search serves the rows it has and says that recent pages lag; a read of the saved
    page's reference still finds it from its stored bytes, and a read of the moved page's old path
    refuses rather than answer that no such page exists."""
    archived = f"{NOTES}/Archive/Alpha.md"
    with derivation_held(monkeypatch) as release:
        saved = call(stored, "remember", **QUOKKA, response_detail="full")["diagnostics"]["leaf_result"]
        # An explanation keeps the search's internals, the lag figures among them.
        found = call(stored, "ask_memory", query="quokka population", explain=True)
        by_reference = call(stored, "read_memory", path=saved["ref"])
        release.set()
    derived(stored)
    with derivation_held(monkeypatch):
        call(stored, "manage_memory_file", operation="move", old_path=ALPHA, new_path=archived)
        with pytest.raises(Exception) as refused:  # noqa: PT011 - the dispatcher's error type varies
            call(stored, "read_memory", path=ALPHA)

    assert saved["path"] not in [hit["path"] for hit in found["hits"]]
    assert "not yet in the search" in found["notice"]
    assert found["lag"]["derived_pending"] >= 1
    assert isinstance(found["lag"]["oldest_derivation_age_seconds"], int)
    assert saved["path"] not in json.dumps(found["lag"]) and "Quokka" not in found["notice"]
    assert by_reference["path"] == saved["path"]
    assert read.DERIVED_BEHIND in str(refused.value), refused.value
    assert read.page_exists(stored, archived)


def test_a_read_beside_a_unit_on_the_store_thread_answers_at_once_and_says_the_rows_lag(
    stored, service, monkeypatch
):
    """Only the store thread derives, at the start of a turn, so a reader that waited for rows while it ran a unit
    would wait for nothing: its search says the rows lag, and a lookup that finds nothing refuses retryably."""
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 10.0)  # a wait that began would outlast the assertion
    archived = f"{NOTES}/Archive/Alpha.md"
    server = runtime._SERVERS[stored.resolve()]
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        release.wait(30)

    with monkeypatch.context() as stalled:
        stalled.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
        saved = call(stored, "remember", **QUOKKA, response_detail="full")["diagnostics"]["leaf_result"]
        call(stored, "manage_memory_file", operation="move", old_path=ALPHA, new_path=archived)
        unit = threading.Thread(
            target=lambda: server.call_store_unit(occupy, wake_maintenance=False))
        unit.start()
        try:
            assert entered.wait(5)
            started = time.monotonic()
            found = call(stored, "ask_memory", query="quokka population", explain=True)
            with pytest.raises(Exception) as refused:  # noqa: PT011 - the dispatcher's error type varies
                call(stored, "read_memory", path=ALPHA)
            elapsed = time.monotonic() - started
        finally:
            release.set()
            unit.join(10)
    derived(stored)

    assert elapsed < 5, "a read waited for rows that only the occupied store thread could derive"
    assert saved["path"] not in [hit["path"] for hit in found["hits"]]
    assert "not yet in the search" in found["notice"]
    assert read.DERIVED_BEHIND in str(refused.value), refused.value


def test_a_search_right_after_a_save_finds_the_page_once_another_request_ends(
    stored, service, monkeypatch
):
    """Defect: a search right after a save answered at once without the saved page while another
    request held the store thread, though the thread derives the page as soon as that request
    ends. The bounded wait for an acknowledged save's rows holds while a request runs (design
    D10)."""
    # The wait, not its length, is under test: a busy machine can need more than the production second.
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 30.0)
    server = runtime._SERVERS[stored.resolve()]
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        release.wait(30)

    with monkeypatch.context() as stalled:
        stalled.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
        saved = call(stored, "remember", **QUOKKA, response_detail="full")
        saved = saved["diagnostics"]["leaf_result"]
        request = threading.Thread(target=lambda: server.call(occupy, wake_maintenance=False))
        request.start()
        assert entered.wait(5)
    derivation.owe(stored.resolve())  # only the store thread's next turn derives the saved page
    ending = threading.Timer(0.3, release.set)
    ending.start()
    try:
        found = call(stored, "ask_memory", query="quokka population")
    finally:
        release.set()
        ending.join()
        request.join(10)

    assert saved["path"] in [hit["path"] for hit in found["hits"]]


@contextmanager
def backlog_past_the_cap(root):
    """More pages wait to derive than one check reads, and the store thread derives none of them
    until the block ends, when it derives them all."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
        commit(root, puts=tuple(
            write.PagePut(f"{NOTES}/Backlog {number}.md", f"# Backlog {number}\n".encode())
            for number in range(derivation.UNDERIVED_CAP + 1)
        ))
        yield
    derivation.owe(root.resolve())
    derived(root)


def test_a_delete_served_beside_a_backlog_past_the_cap_refuses_retryably_and_commits_nothing(
    stored, service
):
    """A person's note, deleted through the served door while more pages wait to derive than one
    link check reads. The check runs on the store thread, which cannot wait for the drain, so the
    delete refuses with the retryable derived-behind error and the note stays. Once the store
    thread has derived the backlog, the same delete runs."""
    saved = call(stored, "remember", **QUOKKA)
    derived(stored)
    with backlog_past_the_cap(stored):
        revision = store_rows(stored, "SELECT revision FROM store_mode")
        with pytest.raises(OpError) as refused:
            call(stored, "manage_memory_file", operation="delete", path=saved["path"], confirm=True)
        unchanged = store_rows(stored, "SELECT revision FROM store_mode")
    deleted = call(stored, "manage_memory_file", operation="delete", path=saved["path"], confirm=True)

    assert refused.value.code == read.DERIVED_BEHIND
    assert "still being indexed" in str(refused.value) and "Nothing was saved" in str(refused.value)
    assert unchanged == revision
    assert deleted["path"] == saved["path"]
    assert not read.page_exists(stored, saved["path"])


def test_a_read_by_reference_beside_a_backlog_past_the_cap_returns_the_page(stored, service):
    """A page read by its reference while more pages wait to derive than one check reads. Each
    waiting page's commit recorded the id that its bytes claim, so the read finds every possible
    owner of the id through that index, without parsing the backlog, and returns the page."""
    saved = call(stored, "remember", **QUOKKA, response_detail="full")["diagnostics"]["leaf_result"]
    derived(stored)
    with backlog_past_the_cap(stored):
        page = call(stored, "read_memory", path=saved["ref"])

    assert page["path"] == saved["path"]


def test_a_page_saved_beside_a_backlog_past_the_cap_reads_by_each_name_the_save_gives_in_the_next_call(
    stored, service
):
    """An agent saves a note while more pages wait to derive than one check reads, and reads it back
    in its next call by the ref that the save returned, by the short id that a read names and by
    its title, as a compact reply names it. The note's own rows wait behind the backlog, so only
    the id that its commit recorded finds it by ref or id."""
    with backlog_past_the_cap(stored):
        saved = call(stored, "remember", **QUOKKA, response_detail="full")["diagnostics"]["leaf_result"]
        by_ref = call(stored, "read_memory", path=saved["ref"])
        by_id = call(stored, "read_memory", path=by_ref["id"])
        by_title = call(stored, "read_memory", path=QUOKKA["title"])

    assert by_ref["path"] == by_id["path"] == by_title["path"] == saved["path"]


def test_two_waiting_pages_that_claim_one_id_beside_a_backlog_past_the_cap_refuse_as_ambiguous(
    stored, service
):
    """Two pages that state the same id, as a copied note does, wait to derive beside a backlog past
    the cap. A read by that id finds both claims and refuses as ambiguous, so it never serves one of
    them as the page that the id names."""
    shared = "3f6c1a2e-8b4d-4c5e-9f60-7a1b2c3d4e5f"
    body = f"---\nexomem_id: {shared}\ntitle: Tide table\n---\n# Tide table\n".encode()
    with backlog_past_the_cap(stored):
        commit(stored, puts=(
            write.PagePut(f"{NOTES}/Tide table.md", body), write.PagePut(f"{NOTES}/Tide table copy.md", body),
        ))
        with pytest.raises(ValueError, match="AMBIGUOUS_REFERENCE"):
            call(stored, "read_memory", path=f"exomem://memory/{shared}")


def test_a_review_by_reference_beside_a_backlog_of_unknown_claims_refuses_and_does_not_speak_of_a_save(
    stored, service
):
    """A provenance review names its page by reference while more pages wait to derive than one
    check reads, and their intents record no claimed id, as an intent that a path queues without
    its claim leaves them: any of those pages could hold the id, so the review refuses instead of
    answering past them. `review_memory` can also write, but this call only reads, so its refusal
    says what it could not answer and nothing about a save."""
    saved = call(stored, "remember", **QUOKKA, response_detail="full")["diagnostics"]["leaf_result"]
    derived(stored)
    with backlog_past_the_cap(stored):
        with closing(sqlite3.connect(connection.store_path(stored))) as db, db:
            db.execute("UPDATE store_derivation_queue SET claim = NULL")
        with pytest.raises(OpError) as refused:
            call(stored, "review_memory", mode="provenance", path=saved["ref"])

    assert refused.value.code == read.DERIVED_BEHIND
    assert "still being indexed" in str(refused.value)
    assert "Nothing was saved" not in str(refused.value), "a read must not speak of a save"


def test_a_read_with_links_beside_a_backlog_past_the_cap_returns_the_page_without_inbound_links(
    stored, service
):
    """A page read by its path with its links while more pages wait to derive than one link check
    reads: the inbound links are unknown, so they come back null, as for a cold index, and the page
    that was found is not withheld for them. The same read after the drain lists the links."""
    saved = call(stored, "remember", **QUOKKA)
    derived(stored)
    with backlog_past_the_cap(stored):
        page = call(stored, "read_memory", path=saved["path"], links=True)
    drained = call(stored, "read_memory", path=saved["path"], links=True)

    assert page["path"] == saved["path"] and "quokka population" in page["body"]
    assert page["links"]["inbound"] is None
    assert page["links"]["outbound"] == [ALPHA.removesuffix(".md")]
    assert drained["links"]["inbound"] is not None


def test_a_recall_that_outwaits_its_bound_says_the_rows_lag(stored, service, monkeypatch):
    """A save whose rows the store thread derives only after the next recall's wait ran out. The
    recall cannot rank the page yet, and without the notice that a search carries it missed the
    page in silence."""
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 0.2)
    with derivation_held(monkeypatch):
        call(stored, "remember", **QUOKKA)
        packet = call(stored, "activate_context", turn="How did the quokka population change?")

    assert "not yet in the search" in packet["notice"]
    assert packet["lag"]["derived_pending"] >= 1


def test_a_recall_during_the_lag_answers_whatever_its_refs_name(stored, service, monkeypatch):
    """A recall whose conversation cites the short id of a page saved a moment ago, and a ref that
    names no page, while the save's rows lag. A refusal for the lag inside the shared name lookup
    made one such ref fail the whole recall."""
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 0.2)
    with derivation_held(monkeypatch):
        saved = call(stored, "remember", **QUOKKA)
        short = call(stored, "read_memory", path=saved["path"])["id"]
        cited = call(
            stored, "activate_context", turn="Summarise the census.", conversation={"refs": [short]}
        )
        unnamed = call(
            stored, "activate_context", turn="Summarise the census.",
            conversation={"refs": ["A page that nobody wrote"]},
        )

    assert "not yet in the search" in cited["notice"]
    assert "not yet in the search" in unnamed["notice"]


def test_a_read_during_the_lag_gives_the_pages_own_id_and_that_id_names_it(
    stored, service, monkeypatch
):
    """A save, a read of its page while its rows lag, and reads by the id that the read gave,
    before and after the rows arrive. The compact save reply carries no id, so a read is how an
    agent learns it. Taken from the rows, the read's id was one that named nothing once they
    arrived, and the id lookup missed a page that only the store holds."""
    with derivation_held(monkeypatch) as release:
        saved = call(stored, "remember", **QUOKKA)
        read_back = call(stored, "read_memory", path=saved["path"])
        before = call(stored, "read_memory", path=read_back["id"])
        release.set()
    derived(stored)
    after = call(stored, "read_memory", path=read_back["id"])

    assert before["path"] == after["path"] == saved["path"]
    assert read_back["ref"] == after["ref"]


def test_a_write_and_a_drain_never_wait_for_rows(stored, service, monkeypatch):
    """Two saves and a move while the rows of earlier saves are pending, then the drain of them all.
    A write that waited for those rows would add up to the wait bound to every save in a burst, and
    a drain that waited would wait for the rows it derives itself."""
    waits = []
    real_caught_up = derivation.caught_up

    def caught_up(still_held_back, seconds, **keywords):
        waits.append(threading.current_thread().name)
        return real_caught_up(still_held_back, seconds, **keywords)

    monkeypatch.setattr(derivation, "caught_up", caught_up)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        call(stored, "remember", **QUOKKA)
        call(stored, "remember", **{**QUOKKA, "title": "Second census"})
        call(stored, "manage_memory_file", operation="move", old_path=ALPHA,
             new_path=f"{NOTES}/Archive/Alpha.md")
        assert store_rows(stored, "SELECT 1 FROM store_derivation_queue LIMIT 1"), (
            "the rows must be pending for this check to mean anything"
        )
    derived(stored)

    assert waits == []


def test_a_reader_holds_no_store_connection_while_it_waits_for_the_rows(
    stored, service, monkeypatch
):
    """A search that waits for a save's rows. Waiting inside its snapshot, it would hold a store
    connection, and the WAL that the store thread writes behind it, for as long as it waits."""
    open_readers: dict[int, int] = {}
    real_reader = connection.store_reader

    @contextmanager
    def store_reader(*arguments, **keywords):
        thread = threading.get_ident()
        with real_reader(*arguments, **keywords) as reader:
            open_readers[thread] = open_readers.get(thread, 0) + 1
            try:
                yield reader
            finally:
                open_readers[thread] -= 1

    held_while_waiting = []
    real_caught_up = derivation.caught_up

    def caught_up(still_held_back, seconds, **keywords):
        def look():
            held_while_waiting.append(open_readers.get(threading.get_ident(), 0))
            return still_held_back()

        return real_caught_up(look, seconds, **keywords)

    monkeypatch.setattr(connection, "store_reader", store_reader)
    monkeypatch.setattr(derivation, "caught_up", caught_up)
    with derivation_held(monkeypatch) as release:
        call(stored, "remember", **QUOKKA)
        threading.Timer(0.3, release.set).start()
        call(stored, "ask_memory", query="quokka population")

    assert held_while_waiting, "the search must wait for this check to mean anything"
    assert set(held_while_waiting) == {0}, held_while_waiting


def test_a_save_replies_before_the_store_thread_derives_its_rows(stored, service, monkeypatch):
    """Two saves, the second with rows that take seconds to derive. Its reply came only after its
    own derivation, so every save waited out the cost of its search and graph rows."""
    delay = [0.0]
    real = derive.derive_paths

    def derive_paths(*arguments, **keywords):
        time.sleep(delay[0])
        return real(*arguments, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)

    def reply_seconds(title):
        began = time.monotonic()
        call(stored, "remember", **{**QUOKKA, "title": title})
        return time.monotonic() - began

    reply_seconds("Warm census")  # the first save after a start pays for warm caches
    derived(stored)
    quick = reply_seconds("Quick census")
    derived(stored)
    delay[0] = SLOW_DERIVATION_SECONDS
    slow = reply_seconds("Slow census")
    print(json.dumps({"quick_reply_s": round(quick, 3), "slow_derivation_reply_s": round(slow, 3)}))

    assert (slow - quick) * 1000 < HOLD_GROWTH_LIMIT_MS, (
        f"the save replied in {slow:.2f} s with a {SLOW_DERIVATION_SECONDS:.0f} s derivation, "
        f"against {quick:.2f} s with an instant one"
    )


#: One derivation batch this slow, one page per batch, makes a dozen pages cost several slices.
BATCH_SECONDS = 0.5
BACKLOG_PAGES = 12


@contextmanager
def slow_batches(monkeypatch):
    """Each derivation batch takes ``BATCH_SECONDS`` and holds one page; the yielded list's first
    item sets the seconds, so a test ends its backlog fast by setting it to zero."""
    seconds = [BATCH_SECONDS]
    real = derive.derive_paths

    def derive_paths(*arguments, **keywords):
        time.sleep(seconds[0])
        return real(*arguments, **keywords)

    monkeypatch.setattr(derivation, "BATCH_PAGES", 1)
    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    yield seconds


def backlog_page(number):
    return f"{NOTES}/Backlog {number}.md", f"# Backlog {number}\n\nThe ferry calls at dusk.\n".encode()


def commit_backlog(root, monkeypatch, pages, first=0):
    """``pages`` one-page commits that nothing derives, as a crash leaves them."""
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
        patch.setattr(derivation, "owe", lambda *_arguments, **_keywords: None)
        for number in range(first, first + pages):
            rel, body = backlog_page(number)
            commit(root, puts=(write.PagePut(rel, body),))


def test_requests_queued_together_behind_a_derivation_backlog_are_all_served_before_the_backlog_drains(
    stored, monkeypatch
):
    """A start that finds forty intents due, each batch slow, and eight requests that reach the store
    thread together while it derives them. Derived whole before the thread took anything else, the
    backlog outlasted the mutation timeout and every request was refused as busy; with one request
    served per slice, the sixth and later waited out the timeout."""
    with store_thread(stored):
        server = runtime._server(stored.resolve())
        derived(stored)
        commit_backlog(stored, monkeypatch, 40)
        with slow_batches(monkeypatch) as seconds:
            derivation.owe(stored.resolve())
            server.call(lambda: None)  # wakes the idle thread, which then derives what is owed
            time.sleep(BATCH_SECONDS / 2)  # the thread is inside its first batch
            waits = {}

            def send(number):
                began = time.monotonic()
                try:
                    server.call(lambda: None, read_only=True)
                    waits[number] = ("served", time.monotonic() - began)
                except OpError as refusal:
                    waits[number] = (refusal.code, time.monotonic() - began)

            senders = [threading.Thread(target=send, args=(number,)) for number in range(8)]
            for sender in senders:
                sender.start()
            for sender in senders:
                sender.join()
            left = len(store_rows(stored, "SELECT path FROM store_derivation_queue"))
            seconds[0] = 0.0
            derived(stored)
        undrained = store_rows(stored, "SELECT path FROM store_derivation_queue")

    print(json.dumps({"outcomes": sorted((round(wait, 2), outcome) for outcome, wait in waits.values()),
                      "intents_left_when_all_served": left}))
    assert {outcome for outcome, _wait in waits.values()} == {"served"}, waits
    assert max(wait for _outcome, wait in waits.values()) < server.manager._mutation_timeout_seconds / 2
    assert left > 0, "the requests must be served while the backlog stands for this check to mean anything"
    assert undrained == [], "the thread derived the whole backlog after the requests"


def test_derivation_finishes_beneath_a_steady_stream_of_requests(stored, monkeypatch):
    """Four clients that each send the next request as the last one returns, so a request is always
    waiting, over a backlog of eight slow batches. Serving every queued request before any slice
    would never derive; the thread must still finish the backlog, and serve every request."""
    with store_thread(stored):
        server = runtime._server(stored.resolve())
        derived(stored)
        commit_backlog(stored, monkeypatch, 8)
        stop, refusals = threading.Event(), []

        def stream():
            while not stop.is_set():
                try:
                    server.call(lambda: time.sleep(0.05), read_only=True)
                except OpError as refusal:
                    refusals.append(refusal.code)

        clients = [threading.Thread(target=stream, daemon=True) for _ in range(4)]
        with slow_batches(monkeypatch):
            began = time.monotonic()
            derivation.owe(stored.resolve())
            for client in clients:
                client.start()
            try:
                while store_rows(stored, "SELECT path FROM store_derivation_queue"):
                    assert time.monotonic() - began < 60, "the backlog finished beneath the stream"
                    time.sleep(0.05)
                drained_after = time.monotonic() - began
            finally:
                stop.set()
                for client in clients:
                    client.join(30)

    print(json.dumps({"backlog_s_of_work": 8 * BATCH_SECONDS, "drained_after_s": round(drained_after, 2)}))
    assert refusals == []


def test_a_request_that_commits_many_pages_acknowledges_after_one_slice_of_their_rows(
    stored, service, monkeypatch
):
    """A request that commits a dozen pages and derives its own rows, each batch slow. It spent its
    whole own-derivation budget on them before it acknowledged; it now acknowledges after one slice
    with the rest pending, and the store thread derives that rest."""
    derived(stored)
    pages = [backlog_page(number) for number in range(BACKLOG_PAGES)]

    def commit_pages(writer):
        with derivation.own_rows():
            for rel, body in pages:
                write.commit(
                    writer, write.StoreChange(write.Origin.GOVERNED, "served test", puts=(write.PagePut(rel, body),))
                )

    with slow_batches(monkeypatch) as seconds:
        began = time.monotonic()
        projector.store_thread_runner(stored)(commit_pages)
        acknowledged = time.monotonic() - began
        pending = len(store_rows(stored, "SELECT path FROM store_derivation_queue"))
        seconds[0] = 0.0
        derived(stored)

    print(json.dumps({"acknowledged_after_s": round(acknowledged, 3), "pages_pending_at_ack": pending}))
    assert acknowledged < derivation.SLICE_SECONDS + 2 * BATCH_SECONDS + 1.0, acknowledged
    assert 0 < pending < BACKLOG_PAGES, "the request must leave some rows pending, and derive some"
    assert {rel for rel, _body in pages} <= set(bm25_paths(stored, "ferry")), "the thread derived the rest"


def test_a_save_is_derived_before_the_next_queued_request_when_its_slice_was_small(stored, service):
    """Two clients whose slow requests queue behind a save, one slice of nothing having just ended.
    The thread served both before it derived the save, whatever its slice had cost, so a read that
    began after the save waited out its whole bound for rows that a few milliseconds of work give."""
    server = runtime._server(stored.resolve())
    running, release = threading.Event(), threading.Event()

    def occupy():
        derivation.owe(stored.resolve())  # a turn of derivation, empty, runs as the thread is freed
        running.set()
        release.wait(30)

    def queued():
        # The replica's own step may wait here too, and is no client.
        return sum(request.execution != "publication" for request in list(server._requests))

    threads = [threading.Thread(target=server.call, args=(occupy,))]
    threads[0].start()
    assert running.wait(30)
    threads.append(threading.Thread(
        target=call, args=(stored, "remember"), kwargs={**QUOKKA, "title": "Late census"}
    ))
    threads[1].start()
    while queued() < 1:
        time.sleep(0.01)
    for _client in range(2):
        threads.append(threading.Thread(target=server.call, args=(lambda: time.sleep(0.6),),
                                        kwargs={"read_only": True}))
        threads[-1].start()
    while queued() < 3:
        time.sleep(0.01)
    release.set()
    threads[1].join(30)

    began = time.monotonic()
    with read.request_snapshot(stored, catch_up=True):
        held_back = read._REQUEST.get().held_back
    waited = time.monotonic() - began
    for thread in threads:
        thread.join(30)

    print(json.dumps({"read_waited_s": round(waited, 3), "held_back": held_back}))
    assert not held_back
    assert waited < derivation.READ_WAIT_SECONDS / 2, waited


def test_a_read_does_not_wait_for_rows_that_a_cut_slice_derives_only_after_the_queue(stored, service, monkeypatch):
    """A slice that its deadline cut leaves the queued requests to be served before the next slice derives.
    A read that began then waited its whole bound for rows that come only after the queue, and marked the lag anyway.

    The test holds the queue's lock, with a request queued and a slice just cut, so the state that a read meets
    between two turns holds still while the read looks at it. A tick that starts at that instant makes the thread
    busy and the read answer at once, so each look is repeated until it shows what its state calls for."""
    from test_collection_store_s1_gate import _until

    server = runtime._server(stored.resolve())
    derived(stored)

    def read_once():
        began = time.monotonic()
        with read.request_snapshot(stored, catch_up=True):
            held_back = read._REQUEST.get().held_back
        return time.monotonic() - began, held_back

    with monkeypatch.context() as nothing_derives:
        nothing_derives.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
        # Not the drain alone: it is what forgets the owed work, so a turn that owes it would find it again at once
        # and the thread would look busy without end.
        nothing_derives.setattr(server, "_derive_owed", lambda: None)
        commit_backlog(stored, monkeypatch, 1)  # one acknowledged save that nothing derives while the test looks
        queued = object()

        def look(cut, shows):
            # Each look takes the lock anew: a tick that waits for a held lock would keep every look busy.
            for _look in range(5):
                _until(lambda: not server._maintenance_running)
                with server._condition:
                    server._requests.append(queued)
                    server._slice_cut, server._slice_ended = cut, time.monotonic()
                    try:
                        waited, held_back = read_once()
                    finally:
                        server._requests.remove(queued)
                        server._slice_cut = False
                if shows(waited):
                    break
            return waited, held_back

        uncut_wait, uncut_held_back = look(False, lambda waited: waited >= derivation.READ_WAIT_SECONDS * 0.9)
        cut_wait, cut_held_back = look(True, lambda waited: waited < derivation.READ_WAIT_SECONDS / 2)
    derivation.owe(stored.resolve())
    derived(stored)

    print(json.dumps({"uncut_wait_s": round(uncut_wait, 3), "cut_wait_s": round(cut_wait, 3)}))
    assert uncut_wait >= derivation.READ_WAIT_SECONDS * 0.9, "a thread that derives first is waited for its whole bound"
    assert cut_wait < derivation.READ_WAIT_SECONDS / 2, "a read waited for rows that come after the queue"
    assert uncut_held_back and cut_held_back, "a read that did not wait still marks the rows that lag"


def test_a_read_already_waiting_for_rows_returns_when_the_cut_slice_yields(stored, service, monkeypatch):
    from test_collection_store_s1_gate import _until

    root = stored.resolve()
    server = runtime._server(root)
    derived(stored)
    commit_backlog(stored, monkeypatch, 1)
    deriving, waiting, cut, serving, release = (threading.Event() for _ in range(5))
    drain, caught_up = derivation.drain, derivation.caught_up

    def cut_slice(*args, **kwargs):
        if cut.is_set():
            return drain(*args, **kwargs)
        deriving.set()
        assert cut.wait(10)
        return derivation.Drained(cut=True)

    def watch_wait(still_held_back, seconds, **kwargs):
        def look():
            behind = still_held_back()
            if behind:
                waiting.set()
            return behind

        return caught_up(look, seconds, **kwargs)

    def occupy():
        serving.set()
        assert release.wait(10)

    def answer():
        with read.request_snapshot(stored, catch_up=True):
            return read._REQUEST.get().held_back

    with monkeypatch.context() as nothing_derives, ThreadPoolExecutor(max_workers=2) as workers:
        nothing_derives.setattr(derivation, "drain", cut_slice)
        nothing_derives.setattr(derivation, "caught_up", watch_wait)
        nothing_derives.setattr(derivation, "READ_WAIT_SECONDS", 6.0)
        try:
            derivation.owe(root)
            assert deriving.wait(5)
            holder = workers.submit(server.call_store_unit, occupy, wake_maintenance=False)
            _until(server.has_queued_requests)
            reading = workers.submit(answer)
            assert waiting.wait(5)
            cut.set()
            assert serving.wait(5), "the cut slice must yield to the queued unit"
            assert reading.result(timeout=2), "the reply must mark the rows still owed"
            assert not holder.done(), "the read must answer while the queued unit still holds the store thread"
        finally:
            cut.set()
            release.set()


def test_a_governed_trash_and_its_recovery_settle_exactly_behind_a_derivation_backlog(
    stored, service, monkeypatch
):
    """A governed page trashed through the served door, then recovered, each time with three seconds
    of earlier derivation due ahead of its own rows. The request derived the due rows in order for
    one slice, never reached its own, and settled not exact for good: the trash left its tombstone
    pending and the recovery left the page hidden, until a reconcile."""
    govern(stored, BETA)
    derived(stored)
    with slow_batches(monkeypatch) as seconds:
        commit_backlog(stored, monkeypatch, 6)
        trash = call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True,
                     force_orphan=True)
        trash_left = len(store_rows(stored, "SELECT path FROM store_derivation_queue"))
        trash_states = [marker["state"] for marker in tombstones(stored)]
        [trashed] = tombstones(stored)[0]["manifest"]
        seconds[0] = 0.0
        derived(stored)
        seconds[0] = BATCH_SECONDS
        commit_backlog(stored, monkeypatch, 6, first=100)
        recovery = call(stored, "manage_memory_file", operation="recover",
                        trash_path=trashed["trash_path"])
        recovery_left = len(store_rows(stored, "SELECT path FROM store_derivation_queue"))
        seconds[0] = 0.0
        derived(stored)

    print(json.dumps({"backlog_left_after_trash": trash_left, "backlog_left_after_recovery": recovery_left}))
    assert trash_left > 0 and recovery_left > 0, "each must settle while its backlog stands"
    assert lifecycle.TRASH_NOT_EXACT not in trash.get("warnings", ())
    assert lifecycle.RECOVERY_NOT_EXACT not in recovery.get("warnings", ())
    assert trash_states == ["committed"]
    assert "pending" not in [marker["state"] for marker in tombstones(stored)]
    assert call(stored, "read_memory", path=BETA)["path"] == BETA


def test_a_recovery_before_its_deletion_settles_is_refused_and_a_retry_returns_the_page(stored, service, monkeypatch):
    """A recovery staged over a deletion that had not settled named the deletion's pending marker as its guard.
    The vector drain accepts only a settled guard, so the recovered page stayed hidden for good."""
    from test_vault_store_embeddings import catch_up, install_encoder

    install_encoder(monkeypatch)
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(lifecycle, "finish_deletion", lambda *args, **kwargs: False)
        call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    [deletion] = tombstones(stored)
    assert deletion["state"] == "pending"
    [item] = deletion["manifest"]
    with monkeypatch.context() as lagging:
        # The deletion's derived rows still wait in the batch when the owner recovers.
        lagging.setattr(lifecycle, "classify_deletion", lambda operation: None)
        with pytest.raises(ValueError, match="GOVERNED_DELETION_PENDING"):
            call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    assert not list(lifecycle._recovery_root(stored).glob("*.json"))
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    catch_up(stored)
    worker = semantic_drain.StoreVectorDrain(stored).start()
    try:
        deadline = time.monotonic() + 30
        while lifecycle.is_tombstoned(stored, BETA):
            assert time.monotonic() < deadline, "the recovered page stayed hidden"
            time.sleep(0.05)
    finally:
        worker.stop()
    assert call(stored, "read_memory", path=BETA)["path"] == BETA
    assert lifecycle.reconcile(stored, dry_run=True)["repairs"] == []


@pytest.mark.parametrize("retry", ["another_path", "same_path_after_its_intent_ended"])
@pytest.mark.parametrize("governed_trash", [False, True], ids=["ungoverned_trash", "governed_trash"])
def test_a_retry_after_a_killed_recovery_returns_the_page_and_leaves_nothing_hidden(
    stored, service, monkeypatch, governed_trash, retry,
):
    """A retry stood on the killed recovery's guard, and nothing closed the killed recovery, so its paths stayed
    hidden. Reconcile also looked for an earlier recovery's own guard under a deletion marker's name."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.governance import membership, policy, receipts

    install_encoder(monkeypatch)
    other = BETA.replace("Beta.md", "Beta restored.md")

    def cover_both():
        scope = stored / "Knowledge Base/_Governance/scopes/lifecycle.yaml"
        scope.write_text(scope.read_text().replace('"]', f'", "{other.removeprefix("Knowledge Base/")}"]'),
                         encoding="utf-8")
        policy._CACHE.clear()
        membership.clear_memo()

    if governed_trash:
        govern(stored, BETA)
        cover_both()
    derived(stored)
    catch_up(stored)
    trashed = call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True,
                   force_orphan=True, response_detail="full")
    if governed_trash:
        [item] = tombstones(stored)[0]["manifest"]
        trash_path = item["trash_path"]
    else:
        trash_path = trashed["diagnostics"]["leaf_result"]["trash_path"]
    if not governed_trash:
        # Trashed while no policy covers the page: the first recovery writes its own guard.
        assert tombstones(stored) == []
        govern(stored, BETA)
        cover_both()
    catch_up(stored)

    def killed(point):
        if point == "recovery_marker":
            raise KeyboardInterrupt  # the process dies after staging, before the store commit

    with monkeypatch.context() as dying, pytest.raises(KeyboardInterrupt):
        dying.setattr(lifecycle, "_checkpoint", killed)
        call(stored, "manage_memory_file", operation="recover", trash_path=trash_path)
    [interrupted] = lifecycle._recovery_root(stored).glob("*.json")
    if retry == "another_path":
        call(stored, "manage_memory_file", operation="recover", trash_path=trash_path, restore_path=other)
        restored = other
    else:
        # A stop between closing the intent and removing its marker: the next retry cannot reuse that intent.
        receipts.abort_event(stored, interrupted.stem, outcome="not_restored")
        call(stored, "manage_memory_file", operation="recover", trash_path=trash_path)
        restored = BETA
    catch_up(stored)
    worker = semantic_drain.StoreVectorDrain(stored).start()
    try:
        deadline = time.monotonic() + 30
        while lifecycle.is_tombstoned(stored, restored):
            assert time.monotonic() < deadline, "the recovered page stayed hidden"
            time.sleep(0.05)
    finally:
        worker.stop()
    assert call(stored, "read_memory", path=restored)["path"] == restored
    assert not list(lifecycle._recovery_root(stored).glob("*.json"))
    assert not lifecycle.is_tombstoned(stored, BETA)
    report = receipts.reconcile(stored, dry_run=True)
    assert report["repairs"] == [] and report["unresolved"] == []


def test_a_recovered_page_whose_own_check_outlasts_the_hold_still_returns(stored, service, monkeypatch):
    """The page's own exactness check ran before the bounded receipt check, so a page whose check outlasted the
    hold failed that check at every sweep and stayed hidden until the owner ran reconcile."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.vault_store import projector

    install_encoder(monkeypatch)
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    [item] = tombstones(stored)[0]["manifest"]
    catch_up(stored)
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    catch_up(stored)
    exact = lifecycle._restored_derivatives_exact

    def a_large_page(operation):
        time.sleep(projector.HOLD_BUDGET_SECONDS + 0.05)
        return exact(operation)

    monkeypatch.setattr(lifecycle, "_restored_derivatives_exact", a_large_page)
    worker = semantic_drain.StoreVectorDrain(stored).start()
    try:
        deadline = time.monotonic() + 30
        while lifecycle.is_tombstoned(stored, BETA):
            assert time.monotonic() < deadline, "the recovered page stayed hidden"
            time.sleep(0.05)
    finally:
        worker.stop()
    assert call(stored, "read_memory", path=BETA)["path"] == BETA
    assert not list(lifecycle._recovery_root(stored).glob("*.json"))


@pytest.mark.parametrize("pending", [False, True], ids=["committed_deletion", "pending_deletion"])
def test_a_recovered_page_returns_when_the_vector_drain_catches_up(stored, service, monkeypatch, pending):
    """The vectors came back but the recovery stayed staged until the owner ran reconcile."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.governance import receipts

    encoder = install_encoder(monkeypatch)
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    if pending:
        # Interrupt settlement after placement, before the deletion record.
        monkeypatch.setattr(lifecycle, "finish_deletion", lambda *args, **kwargs: False)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    assert tombstones(stored)[0]["state"] == ("pending" if pending else "committed")
    [item] = tombstones(stored)[0]["manifest"]
    catch_up(stored)
    if not pending:
        # Only the vault syncs. A second machine restores the page with a fresh receipt sidecar.
        from evermatter.governance import store as governance_store

        with closing(governance_store.open_connection(stored)) as sidecar:
            sidecar.execute("DELETE FROM receipt_instance")
            sidecar.execute("DELETE FROM receipts_head")
            sidecar.commit()
        receipts.append_event(
            stored, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:00Z",
        )
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    assert lifecycle.is_tombstoned(stored, BETA)

    encoder.refuse = "tide table"
    assert catch_up(stored).owed
    assert lifecycle.is_tombstoned(stored, BETA)
    encoder.refuse = None
    if pending:
        # A disclosure can land after the drain reads the intent but before it acquires the writer.
        finish = lifecycle.finish_recovery

        def concurrent_read(*args, **kwargs):
            monkeypatch.setattr(lifecycle, "finish_recovery", finish)
            receipts.append_event(stored, event_type="disclosure", payload={"outcomes": []})
            return finish(*args, **kwargs)

        monkeypatch.setattr(lifecycle, "finish_recovery", concurrent_read)
    else:
        from evermatter.vault_store import governed

        catch_up(stored)
        [closed] = receipts._events_root(stored).glob("*/2000-01.jsonl")
        original, stamp = closed.read_bytes(), closed.stat()
        finish = lifecycle.finish_recovery

        def edit_closed_part(*args, **kwargs):
            # Neither the active head nor the directory entry changes during this edit.
            closed.write_bytes(original.replace(b'"durable":false', b'"durable":true ', 1))
            os.utime(closed, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return finish(*args, **kwargs)

        with monkeypatch.context() as changes:
            changes.setattr(lifecycle, "finish_recovery", edit_closed_part)
            turns = governed.recovery_turns(stored, threading.Event(), limit=8)
            with pytest.raises(receipts.RecoveryChanged):
                while next(turns):
                    pass
        closed.write_bytes(original)
        assert lifecycle.is_tombstoned(stored, BETA)
        assert not any(row["event_type"] == "recovery" for row in receipts.event_records(stored))
        # Fill the current part so the successful retry must rotate before recording the recovery.
        active = max(closed.parent.glob("*.jsonl"), key=lambda path: path.name)
        while active.stat().st_size < 4096:
            receipts.append_event(stored, event_type="disclosure", payload={"outcomes": []})
        monkeypatch.setattr(receipts, "_RECEIPT_PART_BYTES", active.stat().st_size)
    worker = semantic_drain.StoreVectorDrain(stored).start()
    try:
        deadline = time.monotonic() + 30
        while lifecycle.is_tombstoned(stored, BETA):
            assert time.monotonic() < deadline, "the page stayed hidden after embedding"
            time.sleep(0.05)
    finally:
        worker.stop()
    assert call(stored, "read_memory", path=BETA)["path"] == BETA
    records = receipts.event_records(stored)
    [restored] = [r for r in records if r["event_type"] == "recovery"]
    if not pending:
        [deleted] = [r for r in records if r["event_type"] == "deletion"]
        assert deleted["instance_id"] != restored["instance_id"]


def test_a_receipt_part_changed_after_the_recovery_record_keeps_the_page_staged(stored, service, monkeypatch):
    """Defect: the terminal committed and removed both markers although a closed part changed after the first check."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.governance import receipts
    from evermatter.vault_store import governed

    install_encoder(monkeypatch)
    receipts.append_event(stored, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:00Z")
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    [item] = tombstones(stored)[0]["manifest"]
    catch_up(stored)
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    catch_up(stored)
    [closed] = receipts._events_root(stored).glob("*/2000-01.jsonl")
    original = closed.read_bytes()

    def damage(point: str) -> None:
        if point == "recovery_record":
            closed.write_bytes(original.replace(b'"durable":false', b'"durable":true ', 1))

    monkeypatch.setattr(lifecycle, "_checkpoint", damage)
    turns = governed.recovery_turns(stored, threading.Event(), limit=8)
    with pytest.raises(receipts.RecoveryChanged):
        while next(turns):
            pass
    assert lifecycle.is_tombstoned(stored, BETA)
    closed.write_bytes(original)
    assert not any(
        row.get("phase") == "committed" and row.get("outcome") == "recovered"
        for row in receipts.event_records(stored)
    )


def test_a_recovery_only_reconcile_can_settle_is_not_proven_again_at_every_sweep(stored, service, monkeypatch):
    """Defect: an interrupted recovery pair passed the cheap ready filter at every sweep, and each sweep
    re-read and re-verified the whole receipt history before skipping the page it can never settle."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.governance import receipts
    from evermatter.vault_store import governed

    install_encoder(monkeypatch)
    receipts.append_event(stored, event_type="disclosure", payload={"outcomes": []}, timestamp="2000-01-01T00:00:00Z")
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    [item] = tombstones(stored)[0]["manifest"]
    catch_up(stored)
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    catch_up(stored)
    [closed] = receipts._events_root(stored).glob("*/2000-01.jsonl")
    original = closed.read_bytes()
    parked: dict = {}

    def damage(point: str) -> None:
        if point == "recovery_record":
            closed.write_bytes(original.replace(b'"durable":false', b'"durable":true ', 1))

    with monkeypatch.context() as interrupted:
        interrupted.setattr(lifecycle, "_checkpoint", damage)
        with pytest.raises(receipts.RecoveryChanged):
            for _ in governed.recovery_turns(stored, threading.Event(), 8, parked):
                pass
    closed.write_bytes(original)
    proofs = []
    prove = receipts.RecoveryEvidence.__init__

    def counted(self, *args, **kwargs):
        proofs.append(1)
        prove(self, *args, **kwargs)

    monkeypatch.setattr(receipts.RecoveryEvidence, "__init__", counted)
    turns = governed.recovery_turns(stored, threading.Event(), 8, parked)
    for _ in range(5):
        while next(turns):
            pass
    assert len(proofs) == 1, "the record without its terminal is reconcile's: one proof parks it"
    assert lifecycle.is_tombstoned(stored, BETA)
    [marker] = parked
    marker.write_text(marker.read_text() + " ")  # any change to the marker earns a new proof
    while next(turns):
        pass
    assert len(proofs) == 2


def test_an_error_that_ends_the_recovery_proof_is_not_retried_at_every_sweep(stored, service, monkeypatch):
    """Defect: an error that ended the proof itself, as a conflict copy of the receipts does, parked no page, so
    every idle poll read and verified the whole receipt history again for the same staged recovery."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.governance import receipts
    from evermatter.vault_store import governed

    install_encoder(monkeypatch)
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    [item] = tombstones(stored)[0]["manifest"]
    catch_up(stored)
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    catch_up(stored)
    proofs = []
    prove = receipts.RecoveryEvidence.__init__

    def counted(self, *args, **kwargs):
        proofs.append(1)
        prove(self, *args, **kwargs)

    monkeypatch.setattr(receipts.RecoveryEvidence, "__init__", counted)
    monkeypatch.setattr(receipts, "_conflicted_evidence", lambda _directory: True)
    parked: dict = {}
    sweeps, failures = 5, 0
    for _ in range(sweeps):
        try:
            for more in governed.recovery_turns(stored, threading.Event(), 8, parked):
                if not more:
                    break  # a whole sweep finished
        except receipts.ReceiptError:
            failures += 1
    assert (len(proofs), failures) == (1, 1), f"{sweeps} sweeps built {len(proofs)} proofs"
    assert lifecycle.is_tombstoned(stored, BETA)


def test_a_busy_store_leaves_a_ready_recovery_for_the_next_sweep_without_backing_it_off(
    stored, service, monkeypatch
):
    """Defect: a busy store parked the ready pages as a failed proof does, so under contention a recovered page
    stayed hidden for up to the park cap after its indexes were ready."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.vault_store import governed, projector

    install_encoder(monkeypatch)
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    [item] = tombstones(stored)[0]["manifest"]
    catch_up(stored)
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    catch_up(stored)

    def busy(_root, *, operation="vault_store_bookkeeping"):
        def runner(_work):
            raise projector.BoundaryBusy(f"{operation}: the store thread did not take it in time")
        return runner

    monkeypatch.setattr(projector, "store_thread_runner", busy)
    parked: dict = {}
    for more in governed.recovery_turns(stored, threading.Event(), 8, parked):
        if not more:
            break  # a whole sweep finished
    assert parked == {}
    assert lifecycle.is_tombstoned(stored, BETA)


def test_a_hold_that_lapses_between_the_recovery_record_and_its_terminal_still_serves_the_page(
    stored, service, monkeypatch
):
    """Defect: the second stamp check enforced the hold deadline, so a record appended as the hold ran out
    stopped before its terminal and kept both markers. The drain skips a marker that holds its record,
    so the page stayed hidden until the owner ran reconcile."""
    from test_vault_store_embeddings import catch_up, install_encoder

    from evermatter.governance import receipts
    from evermatter.vault_store import governed

    install_encoder(monkeypatch)
    govern(stored, BETA)
    derived(stored)
    catch_up(stored)
    call(stored, "manage_memory_file", operation="delete", path=BETA, confirm=True, force_orphan=True)
    [item] = tombstones(stored)[0]["manifest"]
    catch_up(stored)
    call(stored, "manage_memory_file", operation="recover", trash_path=item["trash_path"])
    catch_up(stored)
    holds_until = []
    hold = receipts.RecoveryEvidence.hold

    def remember(self, deadline):
        holds_until.append(deadline)
        return hold(self, deadline)

    def lapse(point: str) -> None:
        if point == "recovery_record":
            time.sleep(max(0.0, holds_until[-1] - time.monotonic()) + 0.01)

    monkeypatch.setattr(receipts.RecoveryEvidence, "hold", remember)
    monkeypatch.setattr(lifecycle, "_checkpoint", lapse)
    turns = governed.recovery_turns(stored, threading.Event(), limit=8)
    deadline = time.monotonic() + 30
    while lifecycle.is_tombstoned(stored, BETA):
        assert time.monotonic() < deadline, "the recovered page stayed hidden"
        next(turns)
    records = receipts.event_records(stored)
    assert len([row for row in records if row["event_type"] == "recovery"]) == 1
    assert any(row.get("phase") == "committed" and row.get("outcome") == "recovered" for row in records)
    assert call(stored, "read_memory", path=BETA)["path"] == BETA


def test_a_drain_that_keeps_failing_is_retried_no_sooner_than_its_retry_delay(
    stored, monkeypatch, caplog
):
    """A store whose derivation step raises each time, as a diverged store refuses it: the store
    thread retries once per retry delay and warns once. Kept at its first owed time, the drain ran
    again at once, hundreds of times a second, with a traceback each time."""
    monkeypatch.setattr(runtime, "DERIVED_RETRY_SECONDS", 0.5)
    attempts = []

    def failing(*_arguments, **_keywords):
        attempts.append(time.monotonic())
        raise RuntimeError("the derivation step failed")

    caplog.set_level(logging.DEBUG, logger=runtime.logger.name)
    with store_thread(stored):
        with monkeypatch.context() as patch:
            patch.setattr(derivation, "drain", failing)
            derivation.owe(stored.resolve())
            deadline = time.monotonic() + 30
            while len(attempts) < 3:
                assert time.monotonic() < deadline, "the store thread retried the failed drain"
                time.sleep(0.05)
    warned = [
        record for record in caplog.records
        if record.levelno >= logging.WARNING and "the vault store could not advance" in record.getMessage()
    ]

    gaps = [later - earlier for earlier, later in zip(attempts[:2], attempts[1:3], strict=True)]
    assert min(gaps) >= 0.45, gaps
    assert len(warned) == 1


def test_a_clean_stop_derives_the_rows_that_committed_pages_still_owe(stored, monkeypatch):
    """A clean stop with committed pages whose rows neither their own drain nor the store thread
    derived: the stop derives them within its bound, so none is due at the next start. The store
    thread's own stop drain ran after the lease's handoff began, which refused it."""
    created = [f"{NOTES}/Owed {number}.md" for number in range(3)]
    with store_thread(stored):
        # The thread first drains what the vault's earlier commits owe; it must be idle before these.
        deadline = time.monotonic() + 30
        while derivation.owed_in(stored.resolve()) is not None:
            assert time.monotonic() < deadline, "the store thread drained what its start owed"
            time.sleep(0.05)
        with monkeypatch.context() as patch:
            patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
            patch.setattr(derivation, "owe", lambda *_arguments, **_keywords: None)
            commit(stored, puts=tuple(write.PagePut(rel, f"# {rel}\n".encode()) for rel in created))
        assert sorted(store_rows(stored, "SELECT path FROM store_derivation_queue")) == [
            (rel,) for rel in sorted(created)
        ]

    assert store_rows(stored, "SELECT path FROM store_derivation_queue") == []


def test_a_stored_creation_receipt_over_the_size_limit_is_refused_as_file_mode_refuses_it(
    stored, service
):
    """A store-mode loader that parses a stored review receipt of any size, where file mode refuses
    one over the artifact limit: governance then judges the same receipt differently by mode."""
    reviews = "Knowledge Base/_Schema/relation-reviews/"
    listed = "SELECT path FROM store_pages WHERE path LIKE ?"
    before = set(store_rows(stored, listed, reviews + "%"))
    call(
        stored, "remember", title="A long receipt",
        content="# A long receipt\n\n## Claim\n\nA note whose receipt grows past its limit.\n",
        relation_disposition="reviewed_none", relation_review_reason="a note that stands alone",
    )
    after = set(store_rows(stored, listed, reviews + "%"))
    ((receipt,),) = after - before
    body = read.owned_bytes(stored, receipt)
    # Trailing spaces keep the JSON valid, so only the size can refuse it.
    oversized = body.ljust(relation_review._MAX_ARTIFACT_BYTES + 1)
    commit(stored, puts=(write.PagePut(receipt, oversized),))

    with request_scope(owner_principal(surface="mcp")), pytest.raises(
        relation_review.RelationReviewError
    ) as refused:
        relation_review.load_creation_receipt(stored, Path(receipt).stem)

    assert refused.value.code == "RELATION_REVIEW_TOO_LARGE"


def test_a_projector_pass_records_a_governed_writes_files_in_a_served_process(stored, service):
    """A served projector whose manifest records the store refuses: it writes or renames the file
    and records nothing, so every pass redoes it and the importer cannot tell its bytes apart."""
    created = f"{NOTES}/Served.md"
    moved = f"{NOTES}/Beta Served.md"
    call(stored, "manage_memory_file", operation="create", path=created, content="Served text.\n")
    call(stored, "manage_memory_file", operation="move", old_path=BETA, new_path=moved)

    report = projector.Projector(stored).run_pass()

    assert not report.busy and report.deferred == {}
    for rel in (created, moved):
        body = read.owned_bytes(stored, rel)
        assert (stored / rel).read_bytes() == body
        assert [row[0] for row in manifest(stored, rel)] == [sha(body)]
    assert not (stored / BETA).exists() and manifest(stored, BETA) == []
    assert queued(stored) & {created, moved, BETA} == set()


def test_the_importer_settles_outside_edits_renames_and_media_in_a_served_process(
    stored, service
):
    """A served importer whose commits the store refuses: an outside edit of a page and a rename
    of a binary stay unimported, an outside picture gains no sidecar page, and the sweep fails on
    every pass."""
    edited = b"---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nA person edited this line.\n"
    renamed = f"{NOTES}/diagram-renamed.bin"
    (stored / ALPHA).write_bytes(edited)
    (stored / DIAGRAM).rename(stored / renamed)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)

    report = importer.Importer(stored).import_paths(
        [ALPHA, DIAGRAM, renamed, PICTURE], moves={renamed: DIAGRAM}
    )

    assert report.unjudged == {} and report.held == []
    assert sorted(report.imported) == sorted([ALPHA, PICTURE])
    assert report.moved == {renamed: DIAGRAM}
    assert report.media_derived == [PICTURE] and report.media_failed == {}
    assert sha(PICTURE_BYTES).encode() in read.owned_bytes(stored, f"{PICTURE}.md")
    assert read.owned_bytes(stored, ALPHA) == edited
    assert store_rows(stored, "SELECT sha256 FROM store_binaries WHERE path = ?", renamed) == [
        (sha(DIAGRAM_BYTES),)
    ]
    assert store_rows(stored, "SELECT 1 FROM store_binaries WHERE path = ?", DIAGRAM) == []


def test_a_hop_from_a_thread_that_holds_the_boundary_fails_at_once_by_name(stored):
    """A caller that hops while it holds the vault boundary: the store thread would wait for it,
    and it for the store thread, until the mutation timeout."""
    began = time.monotonic()
    with get_manager().mutation_guard(stored, operation="a_holder", holder_kind="background"):
        with pytest.raises(projector.HopUnderBoundary):
            projector.store_thread_runner(stored)(lambda _writer: None)
    assert time.monotonic() - began < 5.0


def test_a_busy_boundary_leaves_bookkeeping_for_the_next_pass_and_logs_no_error(
    stored, service, caplog, monkeypatch
):
    """A served projector or importer that fails its pass, logs an error, or loses the intent when
    another holder keeps the vault boundary."""
    created = f"{NOTES}/Waiting.md"
    call(stored, "manage_memory_file", operation="create", path=created, content="Waiting.\n")
    edited = b"---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nEdited while the boundary was held.\n"
    caplog.set_level("WARNING")
    monkeypatch.setattr(projector, "BUSY_WAIT_SECONDS", 0.2)

    with held_elsewhere(stored):
        (stored / ALPHA).write_bytes(edited)
        passed = projector.Projector(stored).run_pass()
        imported = importer.Importer(stored).import_paths([ALPHA])

    assert passed.busy and passed.settled == 0 and passed.deferred == {}
    assert created in queued(stored), "the intent stays queued"
    assert imported.unjudged == {ALPHA: importer.BOUNDARY_BUSY} and imported.imported == []
    assert [r for r in caplog.records if r.name.startswith("evermatter.vault_store")] == []

    assert projector.Projector(stored).run_pass().projected >= 1
    assert importer.Importer(stored).import_paths([ALPHA]).imported == [ALPHA]
    assert created not in queued(stored) and read.owned_bytes(stored, ALPHA) == edited


def test_the_media_writers_commit_in_a_served_process_beside_a_registry_tick(
    stored, service, monkeypatch
):
    """A media writer that a served process refuses, or whose hop waits out the mutation timeout
    behind a registry tick while another thread holds the boundary (tasks.md 2.5)."""
    # A holder takes the boundary between the tick's start and its batch. ``pending`` opens that
    # gap. The batch takes no boundary, so the writer waits only for the holder.
    started, go = threading.Event(), threading.Event()
    pending = rederive.pending

    def gapped(*arguments):
        if not go.is_set():
            started.set()
            assert go.wait(30), "the test opened the gap"
        return pending(*arguments)

    monkeypatch.setattr(rederive, "pending", gapped)
    video = stored / VIDEO
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00video")
    parts = [extraction_parts.part_path(Path(RAW_SOURCE), n).as_posix() for n in (2, 3)]
    source = "---\ntitle: Minutes\ntype: source\nextraction_parts: 2\n---\n# Minutes\n"
    pages = {RAW_SOURCE: source, **{rel: f"---\npart: {rel[-5]}\n---\n# Part\n" for rel in parts}}
    go.set()
    commit(stored, puts=tuple(write.PagePut(rel, body.encode()) for rel, body in pages.items()))
    hold_seconds = 1.0
    stalls: dict[str, float] = {}

    def behind_a_parked_tick(name, round_number, writer_call):
        """An overlay change on disk makes the registry tick write. Another thread takes the
        boundary just before that write and keeps it ``hold_seconds`` once the tick waits for it.
        The writer hops meanwhile."""
        commit(stored, puts=(write.PagePut(f"{SCHEMA}/served-{round_number}.md", b"# Served\n"),))
        projector.Projector(stored).run_pass()
        started.clear()
        go.clear()
        assert started.wait(30), "a registry tick started"
        with held_elsewhere(stored) as release:
            go.set()
            threading.Timer(hold_seconds, release.set).start()
            began = time.monotonic()
            outcome = writer_call()
            stalls[name] = round(time.monotonic() - began, 3)
        return outcome

    frames = [(_scene(10.0), _FakeImg())]
    pairs = behind_a_parked_tick(
        "write", 1, lambda: scene_frames.write_scene_frames(stored, video, frames)
    )
    assert len(pairs) == 1 and frame_rows(stored) != ([], [])
    removed = behind_a_parked_tick(
        "clear", 2, lambda: scene_frames.clear_scene_frames(stored, video)
    )
    kept = behind_a_parked_tick(
        "retire", 3, lambda: extraction_parts.retire(stored, (stored / parts[1],))
    )

    waits = {"ended_by_a_request": len(service.ended), "returned": len(service.returned)}
    print(json.dumps({"hold_seconds": hold_seconds, "stalls": stalls, "tick_waits": waits}))
    assert removed == 2 and frame_rows(stored) == ([], [])
    assert kept == ()
    assert not read.page_exists(stored, parts[1]) and read.page_exists(stored, parts[0])
    # Each waited for the other holder's release and one poll, not for the mutation timeout. The
    # bound is halfway between the two, so a loaded host does not fail it.
    waited_out = get_manager()._mutation_timeout_seconds
    assert max(stalls.values()) < hold_seconds + (waited_out - hold_seconds) / 2
    deadline = time.monotonic() + 30
    while store_mode.status(stored)["registry"] != rederive.CURRENT:
        assert time.monotonic() < deadline, "the tick that stepped aside runs once it is free"
        time.sleep(0.05)


def test_a_media_job_result_commits_through_the_served_door(stored, service, monkeypatch):
    """A media worker whose result a served process refuses, so the extracted text never reaches
    the sidecar page and the result stays pending (tasks.md 6.4)."""
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    importer.Importer(stored).import_paths([PICTURE])
    jobs = media_jobs.MediaJobStore(stored)
    job = jobs.claim_next()
    assert job is not None and job.binary_path == stored / PICTURE
    words = "Words read from the picture."
    monkeypatch.setattr(
        extract,
        "extract_text",
        lambda *_args, **_kwargs: extract.ExtractResult(
            text=words, media_type="image", engine="test"
        ),
    )
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    worker._process(job)
    assert jobs.pending_result_count() == 1

    worker._drain_parent_results()

    assert jobs.pending_result_count() == 0
    assert words.encode() in read.owned_bytes(stored, f"{PICTURE}.md")


def test_a_served_start_gives_a_media_file_dropped_on_disk_its_companion_page(
    stored, service, monkeypatch, caplog
):
    """A served start whose media pass hops from under its own boundary
    (``HopUnderBoundary``), so a media file that arrived on disk with no companion page gets
    none, and its content stays out of search and recall."""
    dropped = f"{NOTES}/dropped.png"
    (stored / dropped).write_bytes(PICTURE_BYTES)
    monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
    caplog.set_level("WARNING")

    assert server_runtime._start_media_worker(stored) is None

    assert sha(PICTURE_BYTES).encode() in read.owned_bytes(stored, f"{dropped}.md")
    assert [r for r in caplog.records if "HopUnderBoundary" in r.getMessage()] == []
    assert [r for r in caplog.records if "media reconciliation failed" in r.getMessage()] == []


def test_a_served_start_runs_no_whole_vault_graph_rebuild_over_file_modes_graph_debt(
    stored, service, monkeypatch, caplog
):
    """A served start whose graph drain pays file mode's graph debt with whole-vault rebuilds of
    the sidecar. No store-mode reader opens the sidecar (D9). When such a rebuild could not
    publish, it left its marker and retried for the life of the process."""
    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    caplog.set_level(logging.INFO)
    # File mode's debt: graph repair queued in the deferred index, as a file-mode write leaves it
    # when migration has not drained it, and the barrier that a stopped rebuild leaves on the sidecar.
    deferred_index.add_graph(stored, [ALPHA])
    assert deferred_index.snapshot_graph(stored, limit=8)
    epistemic_graph.EpistemicGraphIndex(stored).withdraw_availability()
    activation = server_runtime.LocalRuntimeActivation(stored, fallback_seconds=600.0)

    async def serve():
        async with activation.lifespan()(SimpleNamespace()):
            activation.start()
            await asyncio.to_thread(activation._thread.join, 120)
            # Long enough for a drain's first whole-vault pass: its debounce, then its quiet window.
            await asyncio.sleep(graph_drain.DEBOUNCE_SECONDS + graph_drain.WHOLE_VAULT_SETTLE_SECONDS + 4)

    asyncio.run(serve())

    assert [r.getMessage() for r in caplog.records if "graph rebuild" in r.getMessage()] == []
    assert deferred_index.graph_full_rebuild_pending(stored) is None
    assert epistemic_graph.EpistemicGraphIndex(stored).available()


@contextmanager
def upkeep_on(monkeypatch):
    """Switch the upkeep worker on, with waits short enough for a test."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(dreamer_policy, "IDLE_SECONDS", 0.1)
    monkeypatch.setattr(dreamer_policy, "POLL_SECONDS", 0.1)
    monkeypatch.setattr(dreamer_policy, "MIN_SLEEP_SECONDS", 0.1)
    monkeypatch.setattr(dreamer_policy, "settle_seconds", lambda _last_pass: 0.1)
    dreamer.reset_for_tests()
    dreamer_store.clear_reader_memo()
    try:
        yield
    finally:
        dreamer.reset_for_tests()
        dreamer_store.clear_reader_memo()


def recorded_by_upkeep(root, rel, seconds=60):
    """Wait until the worker has processed the bytes that the store holds at ``rel`` now."""
    want = f"sha256:{sha(read.owned_bytes(root, rel))}"
    deadline = time.monotonic() + seconds
    while True:
        side = dreamer_store.open_readonly(root)
        if side is not None:
            with closing(side):
                if dreamer_store.DreamerStore.seen_get(side, rel) == want:
                    return
        assert time.monotonic() < deadline, dreamer.status()
        time.sleep(0.1)


def test_a_served_start_processes_upkeep_over_a_graph_receipt_that_file_mode_left(
    stored, service, monkeypatch
):
    """Upkeep read its changes from the registry of file events, which store mode never fills, and
    waited for a graph receipt of file mode that store mode never drains: it processed no page."""
    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    deferred_index.add_graph(stored, [ALPHA])
    later = f"{NOTES}/Later.md"
    activation = server_runtime.LocalRuntimeActivation(stored, fallback_seconds=600.0)

    async def serve():
        async with activation.lifespan()(SimpleNamespace()):
            activation.start()
            await asyncio.to_thread(activation._thread.join, 120)
            await asyncio.to_thread(recorded_by_upkeep, stored, ALPHA)
            commit(stored, puts=(write.PagePut(later, b"# Later\n\nA later page.\n"),))
            await asyncio.to_thread(recorded_by_upkeep, stored, later)
            return call(stored, "review_memory", mode="upkeep")

    with upkeep_on(monkeypatch):
        answer = asyncio.run(serve())

    assert answer["status"] == "available"
    assert deferred_index.graph_queue_pending(stored), "the receipt still stands"


def test_a_promoted_standby_processes_a_commit_in_upkeep(stored, monkeypatch):
    """A standby seeds the registry of file events while it warms. After the promotion that registry
    looks live and nothing feeds it, so a worker that trusted it saw no commit."""
    monkeypatch.setenv("EVERMATTER_DISABLE_WARMUP", "1")
    service_standby.reset_for_tests()
    readiness.reset()
    service_standby.enter_standby()
    activation = server_runtime.LocalRuntimeActivation(stored, deferred=True, fallback_seconds=600.0)
    service_standby.register_activation(activation)
    promoted_page = f"{NOTES}/Promoted.md"

    async def serve():
        async with activation.lifespan()(SimpleNamespace()):
            await asyncio.to_thread(service_standby.warm, stored)
            assert freshness.is_live(stored, "vault") and not dreamer.hosting()
            assert (await asyncio.to_thread(service_standby.promote, stored, migrated=False))["ok"]
            activation.start()
            await asyncio.to_thread(activation._thread.join, 120)
            await asyncio.to_thread(recorded_by_upkeep, stored, ALPHA)
            commit(stored, puts=(write.PagePut(promoted_page, b"# Promoted\n\nA new page.\n"),))
            await asyncio.to_thread(recorded_by_upkeep, stored, promoted_page)

    try:
        with upkeep_on(monkeypatch), store_thread(stored):
            asyncio.run(serve())
    finally:
        service_standby.reset_for_tests()
        readiness.reset()


def test_store_mode_restart_admits_retrieval_without_a_file_catalogue(stored, monkeypatch):
    """The canonical store can serve even if its former Markdown catalogue never warms."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")

    def file_catalogue_is_stale(*_args, **_kwargs):
        pytest.fail("store-mode startup tried to rebuild the file catalogue")

    monkeypatch.setattr(freshness, "rebaseline", file_catalogue_is_stale)
    monkeypatch.setattr(lexstore, "request_lag_repair", file_catalogue_is_stale)
    readiness.reset()
    readiness.manage_runtime()
    readiness.begin_warm()
    try:
        assert warmup.warm_retrieval_catalog(stored)
        assert readiness.retrieval_admission(stored) == {"state": "ready", "admitted": True}
        assert service_standby.prove_retrieval_catalog(stored)
    finally:
        readiness.reset()


def test_store_mode_standby_reads_the_graph_without_the_retired_file_proof(stored):
    # A file outside the canonical graph can change the legacy resolver's topology.
    outside = stored / "Outside" / "file-only.md"
    outside.parent.mkdir()
    outside.write_text("---\ntitle: A file-only note\n---\n\nThis page has no store row.\n", encoding="utf-8")
    assert epistemic_graph.EpistemicGraphIndex(stored).available()
    service_standby.reset_for_tests()
    readiness.reset()
    readiness.begin_warm()
    try:
        assert service_standby.prove_retrieval_catalog(stored)
        service_standby.prove_graph_snapshot(stored)
        assert service_standby.cutover_components()["graph_snapshot"] == "ready"
        assert service_standby.proved_checkpoint() is None
        assert service_standby.adoption_record()["residue"] == 0
    finally:
        readiness.reset()
        service_standby.reset_for_tests()


def test_store_mode_standby_retries_an_unreadable_graph_without_a_file_change(stored, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("store unavailable")

    service_standby.reset_for_tests()
    service_standby.enter_standby()
    monkeypatch.setattr(service_standby, "REPROVE_INTERVAL_SECONDS", 0.0)
    try:
        with monkeypatch.context() as broken:
            broken.setattr(read, "snapshot", unavailable)
            service_standby.prove_graph_snapshot(stored)
        assert service_standby.cutover_components()["graph_snapshot"] == "waiting"

        assert service_standby.reprove_graph_snapshot_if_due(stored)
        assert service_standby.cutover_components()["graph_snapshot"] == "ready"
    finally:
        service_standby.reset_for_tests()


def test_store_mode_standby_waits_when_the_graph_table_is_missing(stored):
    service_standby.reset_for_tests()
    with closing(sqlite3.connect(connection.store_path(stored))) as db:
        db.execute("ALTER TABLE graph_nodes RENAME TO unavailable_graph_nodes")
        try:
            assert service_standby.prove_retrieval_catalog(stored)
            assert not service_standby.prove_graph_snapshot(stored)
            assert service_standby.cutover_components()["graph_snapshot"] == "waiting"
        finally:
            db.execute("ALTER TABLE unavailable_graph_nodes RENAME TO graph_nodes")
            service_standby.reset_for_tests()


def test_store_mode_startup_retries_a_temporary_read_failure(stored, monkeypatch):
    """A quiet worker can recover without a health probe or the file event indexes."""
    monkeypatch.setenv("EVERMATTER_DISABLE_EVENT_INDEXES", "1")
    monkeypatch.setattr(server_runtime, "CATALOGUE_RECOVERY_FIRST_BACKOFF_SECONDS", 0.01)
    snapshot = read.snapshot
    failed = False

    def first_read_fails(root, **kwargs):
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("store read temporarily unavailable")
        return snapshot(root, **kwargs)

    monkeypatch.setattr(read, "snapshot", first_read_fails)
    activation = server_runtime.LocalRuntimeActivation(stored)
    readiness.reset()
    readiness.manage_runtime()
    readiness.begin_warm()
    try:
        with pytest.raises(OSError, match="temporarily unavailable"):
            warmup.warm_retrieval_catalog(stored)
        readiness.finish_warm()
        activation._start_catalogue_recovery(stored)
        assert readiness.wait("retrieval_catalog", timeout=3)
        assert readiness.retrieval_admission(stored)["admitted"]
    finally:
        activation._catalogue_stop.set()
        if activation.catalogue_recovery is not None:
            activation.catalogue_recovery.join(timeout=3)
        readiness.reset()


def test_a_save_after_a_restart_is_not_held_behind_a_graph_snapshot_proof(
    stored, service, monkeypatch
):
    """A restart whose graph snapshot proof takes minutes, as it took 100 s over 17,000 pages.
    Store mode keeps its graph rows in the store, yet every save was refused as warming until the
    proof of file mode's sidecar ended."""
    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    release = threading.Event()
    real = epistemic_graph.EpistemicGraphIndex.adopt_published_snapshot

    def slow_proof(self, *arguments, **keywords):
        release.wait(120)
        return real(self, *arguments, **keywords)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "adopt_published_snapshot", slow_proof)
    readiness.reset()
    readiness.begin_warm()
    warm = threading.Thread(target=warmup.warm_all, args=(stored,), daemon=True)
    warm.start()
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                call(stored, "remember", **QUOKKA)
                break
            except Exception as error:  # noqa: BLE001 - the dispatcher's error type varies
                if getattr(error, "code", None) != "MUTATION_WARMING" or time.monotonic() > deadline:
                    raise
                assert error.details.get("warming_component") != "graph_handoff", str(error)
                time.sleep(0.25)
    finally:
        release.set()
        warm.join(120)
        readiness.reset()


def test_a_store_mode_recall_seed_reads_the_store_once_per_scope_not_once_per_page(stored, service):
    """The seed that a store-mode start pays before it admits a write read each stored page from
    the store on its own: 110 s of a restart over 17,000 pages."""
    opened = []
    real = read.snapshot

    @contextmanager
    def counted(root, *arguments, **keywords):
        opened.append(root)
        with real(root, *arguments, **keywords) as view:
            yield view

    pages = len(store_rows(stored, "SELECT path FROM store_pages"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(read, "snapshot", counted)
        assert all(freshness.rebaseline(stored).values())
    assert len(opened) < pages, f"{len(opened)} store reads for {pages} stored pages"


def test_the_media_workers_own_frame_write_commits_through_the_served_door(stored, service):
    """A worker whose scene-frame unit hops from under its own boundary, or that a served process
    refuses, so a video keeps no viewable frames and its frames get no OCR jobs."""
    video = stored / VIDEO
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"\x00video")
    importer.Importer(stored).import_paths([VIDEO])  # the video gets its companion page
    job = media_jobs.MediaJob(
        binary_path=video, sidecar_path=stored / f"{VIDEO}.md", media_type="video"
    )
    worker = media_worker.MediaWorker(stored, execution_mode="process")

    # No CLIP pass ran, so there are no parent samples to bind, as the direct write takes it.
    worker._persist_scene_frames(job, [(_scene(10.0), _FakeImg())], parent_clip_samples=None)

    pages, records = frame_rows(stored)
    assert len(pages) == 1 and len(records) == 1
    queued_frames = media_jobs.MediaJobStore(stored).get_by_binary(stored / records[0][0])
    assert queued_frames is not None and queued_frames.do_ocr


def test_a_media_store_offload_publishes_its_reference_through_the_served_door(
    stored, service, selected_store
):
    """An offload whose reference unit a served process refuses, or that hops from under its own
    boundary, so the original never records its stored copy and can never be evicted."""
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    importer.Importer(stored).import_paths([PICTURE])
    # The watcher's reconcile thread makes the allowance's projection current; this test runs no watcher.
    assert media_bindings.recover(stored)

    reference = _offload(stored, stored / PICTURE)

    assert reference is not None
    assert reference.object.encode() in read.owned_bytes(stored, f"{PICTURE}.md")
    assert media_store.original_state(stored, PICTURE).state == "cached"


def test_a_quarantined_eviction_pointer_waits_for_a_busy_boundary_before_repair(
    stored, service, selected_store, monkeypatch, caplog
):
    """Preserve the pointer and bytes while the served boundary is busy, then publish a verified replacement."""
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    importer.Importer(stored).import_paths([PICTURE])
    # The watcher's reconcile thread makes the allowance's projection current; this test runs no watcher.
    assert media_bindings.recover(stored)
    reference = _offload(stored, stored / PICTURE)
    # The stored copy is gone. Eviction leaves its pointer for the repair worker.
    (Path(selected_store[0]["root"]) / reference.object / reference.version).unlink()
    monkeypatch.setattr(shutil, "disk_usage", _volume(10_000, 9_000, stored / PICTURE))
    monkeypatch.setattr(store_media, "BUSY_WAIT_SECONDS", 0.5)
    caplog.set_level("WARNING")

    with held_elsewhere(stored):
        assert media_store.evict_to_target(stored) == 0
        media_worker._evict(stored)
        assert media_replicas.has_quarantined(stored, (reference,))
        assert media_replicas.drain(stored) == 0

    assert reference.object.encode() in read.owned_bytes(stored, f"{PICTURE}.md")
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []

    assert media_replicas.drain(stored) == 1

    repaired = media_store.original_state(stored, PICTURE).reference
    assert repaired is not None and repaired != reference
    assert media_store.check_replica(stored, repaired) is None
    assert (stored / PICTURE).read_bytes() == PICTURE_BYTES


def idle_service_projector(root, poll_seconds=60.0):
    """The service's projector loop, started as the service starts it and then idle in its poll."""
    loop = projector.Projector(root, poll_seconds=poll_seconds)
    loop.start()
    deadline = time.monotonic() + 30
    while queued(root):
        assert time.monotonic() < deadline, "the start drained the queue"
        time.sleep(0.05)
    time.sleep(0.5)  # its pass has ended; it now waits out the poll
    return loop


def test_a_clean_stop_projects_what_is_queued_so_the_files_match_the_store(stored, service):
    """A clean service stop that leaves committed pages queued, so their files lag the store and an
    offline rollback refuses until the next start."""
    activation = server_runtime.LocalRuntimeActivation(stored, deferred=True)
    activation.vault_projector = idle_service_projector(stored)
    created = [f"{NOTES}/Stopping {n}.md" for n in range(5)]
    commit(stored, puts=tuple(write.PagePut(rel, f"# {rel}\n".encode()) for rel in created))

    activation._stop_background_workers()

    assert queued(stored) == set()
    assert all((stored / rel).read_bytes() == f"# {rel}\n".encode() for rel in created)


def test_a_stop_drains_no_longer_than_its_bound_and_the_next_start_projects_the_rest(
    stored, service, monkeypatch
):
    """A stop whose drain outlasts its bound and holds up the service's shutdown, or that loses
    the intents it did not reach."""
    monkeypatch.setattr(projector, "DRAIN_ON_STOP_SECONDS", 0.3)
    activation = server_runtime.LocalRuntimeActivation(stored, deferred=True)
    activation.vault_projector = idle_service_projector(stored)
    created = [f"{NOTES}/Bounded {n:03d}.md" for n in range(150)]  # about 12 s of drain
    commit(stored, puts=tuple(write.PagePut(rel, f"# {rel}\n".encode()) for rel in created))
    # A commit this large leaves part of its rows to the store thread's derivation slices, between
    # which each projection waits its turn; this stop measures the projector's own bound.
    derived(stored)

    began = time.monotonic()
    activation._stop_background_workers()
    stopped_in = time.monotonic() - began

    left = queued(stored)
    assert stopped_in < 4.0 and left and left <= set(created)
    projector.Projector(stored).run_pass()  # the next start
    assert queued(stored) == set()


def test_a_stop_that_meets_a_revision_the_store_thread_has_begun_derives_only_what_fits_its_bound(
    stored, monkeypatch
):
    """A save of more pages than one slice derives, all in one revision, that the store thread has
    begun in pieces when the service stops. The stop derived the rest of that revision in one
    transaction, whatever its size, so a large save held the stop past its bound. Every page here
    costs at least ``page_cost``, so the pages that a stop derives count the time that it took."""
    page_cost = 0.02
    monkeypatch.setattr(runtime, "STOP_DERIVATION_SECONDS", 25 * page_cost)
    bulk = [f"{NOTES}/Stop bulk {number:03d}.md" for number in range(300)]
    stopping, stop_pages, real = threading.Event(), [], derive.derive_paths

    def derive_paths(tx, vault_root, *, written, **keywords):
        time.sleep(page_cost * len(written))
        if stopping.is_set() and threading.current_thread() is not server.thread:
            stop_pages.append(len(written))
        return real(tx, vault_root, written=written, **keywords)

    def due():
        return {rel for (rel,) in store_rows(stored, "SELECT path FROM store_derivation_queue")} & set(bulk)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    # A shutdown long enough to publish under any load: the stop's derivation keeps its own bound.
    with store_thread(stored, shutdown_seconds=120):
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as patch:
            # A save acknowledged at its commit, its rows left to the store thread's turns.
            patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
            commit(stored, puts=tuple(write.PagePut(rel, f"# {rel}\n".encode()) for rel in bulk))
        deadline = time.monotonic() + 60
        while len(due()) == len(bulk):
            assert time.monotonic() < deadline, "the store thread began the save's revision"
            time.sleep(0.02)
        served_beside = []
        projector.store_thread_runner(stored)(lambda _writer: served_beside.append(len(due())))
        stopping.set()
    left = due()

    assert served_beside and served_beside[0] > 0, "a request queued meanwhile was served before the revision was derived"
    assert sum(stop_pages) <= runtime.STOP_DERIVATION_SECONDS / page_cost + derivation.BATCH_PAGES, (
        f"the stop derived {sum(stop_pages)} pages in batches of {stop_pages}, past its bound"
    )
    assert left, "the stop left the rest of the revision to the next start"


REST_KEY = "replica-rest-key"


@contextmanager
def http_replica(root, tmp_path, name, *, activation_after=None):
    """One installed-shape HTTP service process on ``root``, with its own lease replica id.

    No request here calls the liveness route, so the service activates its background workers,
    the vault projector among them, on its fallback timer: after ``activation_after`` seconds
    when given, else the service's own default.
    """
    import socket
    import subprocess
    import urllib.request

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    env = {
        **os.environ,
        "EVERMATTER_REST_API_KEY": REST_KEY,
        "EVERMATTER_WRITER_LEASE_REPLICA_ID": name,
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / f"lease-{name}"),
        "EVERMATTER_WRITER_LEASE_PREFERRED": "0",
        "EVERMATTER_LOG_DIR": str(tmp_path / f"logs-{name}"),
        "EVERMATTER_DISABLE_EMBEDDINGS": "1",
        "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
        "EVERMATTER_DISABLE_FILE_WATCHER": "1",
        "EVERMATTER_DISABLE_WARMUP": "1",
    }
    log_path = tmp_path / f"{name}.log"
    script = Path(__file__).resolve().parents[1] / "scripts" / "e2e_http_server.py"
    command = [sys.executable, str(script)]
    if activation_after is not None:
        # This case controls the fallback timer while exercising real startup admission.
        command = [
            sys.executable, "-c", """
import runpy
import sys
from evermatter.server_runtime import LocalRuntimeActivation

delay = float(sys.argv.pop(1))
script = sys.argv.pop(1)
LocalRuntimeActivation.__init__.__kwdefaults__["fallback_seconds"] = delay
runpy.run_path(script, run_name="__main__")
""", str(activation_after), str(script),
        ]
    with log_path.open("w", encoding="utf-8") as console:
        process = subprocess.Popen(
            [*command, "--host", "127.0.0.1", "--port", str(port)],
            env=env, stdout=console, stderr=subprocess.STDOUT,
        )
        url = f"http://127.0.0.1:{port}"
        replica = SimpleNamespace(process=process, url=url, log=log_path)

        def post(route, body):
            request = urllib.request.Request(
                f"{url}/api/{route}", data=json.dumps(body).encode(), method="POST",
                headers={"Authorization": f"Bearer {REST_KEY}", "Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as answer:
                    return json.loads(answer.read())
            except urllib.error.HTTPError as refused:
                return json.loads(refused.read())

        replica.post = post
        try:
            deadline = time.monotonic() + 120
            while True:
                assert process.poll() is None, log_path.read_text(encoding="utf-8")[-3000:]
                try:
                    urllib.request.urlopen(f"{url}/api/openapi.json", timeout=1).close()
                    break
                except OSError:
                    assert time.monotonic() < deadline, "the replica did not start"
                    time.sleep(0.1)
            yield replica
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(60)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(10)


@pytest.fixture
def sigterm_delivered():
    """Skips a test that stops a process by SIGTERM where none is delivered: on Windows
    ``Popen.terminate()`` is TerminateProcess, which ends the process with no handler and no teardown."""
    if sys.platform == "win32":
        pytest.skip("Windows has no SIGTERM delivery")


def remember(replica, title, slug=None):
    return replica.post(
        "remember",
        {"content": f"# {title}\n\n## Claim\n\nWriter-lease serialization.\n", "title": title,
         "note_type": "insight", "status": "draft", **({"slug": slug} if slug else {})},
    )


def committed_page(root, written, slug):
    """The stored path of the page that a successful save named by ``slug``.

    A loaded host can answer a save "Not confirmed yet", with a receipt and no path, and commit it
    a moment later. So the page is found in the store, after its commit.
    """
    deadline = time.monotonic() + 60
    while not (rows := store_rows(root, "SELECT path FROM store_pages WHERE path LIKE ?", f"%/{slug}.md")):
        assert time.monotonic() < deadline, written
        time.sleep(0.25)
    [(path,)] = rows
    return path


@pytest.mark.timeout(600)
def test_a_service_stopped_before_it_activated_still_projects_the_write_it_accepted(
    sigterm_delivered, stored, tmp_path
):
    """A service that accepts a write before its activation starts the vault projector, then
    stops: a stop that drains only a started projector leaves the write's projections queued, so
    the person's page has no file until a service starts again."""
    with http_replica(stored, tmp_path, "unactivated", activation_after=600) as service:
        written = remember(service, "Accepted before activation", slug="accepted-before-activation")
        assert written["success"] is True, written
        page = committed_page(stored, written, "accepted-before-activation")
        service.process.terminate()
        service.process.wait(60)
    left = store_rows(stored, "SELECT path, revision, queued_at FROM store_projection_queue")
    assert left == [], (left, service.log.read_text(encoding="utf-8")[-6000:])
    assert (stored / page).read_bytes() == read.owned_bytes(stored, page)
    assert service.process.returncode == -signal.SIGTERM


@pytest.mark.timeout(600)
def test_a_second_replica_that_takes_the_lease_and_stops_at_once_leaves_nothing_queued(
    sigterm_delivered, stored, tmp_path
):
    """Two services on one vault: the first writes and stops, the second takes the lease over with
    its own write and stops right after it. A stop that leaves that write's projections queued
    leaves files behind the store until a service starts again, and an offline rollback refuses."""
    with http_replica(stored, tmp_path, "replica-a") as first:
        with http_replica(stored, tmp_path, "replica-b") as second:
            assert remember(first, "Lease writer A")["success"] is True
            refused = remember(second, "Lease follower B")
            assert refused["error"]["code"] == "WRITER_LEASE_REQUIRED", refused
            first.process.terminate()
            first.process.wait(60)
            deadline = time.monotonic() + 30
            while not (taken := remember(second, "Lease takeover B")).get("success"):
                assert time.monotonic() < deadline, taken
                time.sleep(0.25)
            second.process.terminate()
            second.process.wait(60)
    left = store_rows(stored, "SELECT path, revision, queued_at FROM store_projection_queue")
    assert left == [], (left, second.log.read_text(encoding="utf-8")[-6000:])
    # Each ends by the signal, as a supervisor that stops it expects.
    assert first.process.returncode == second.process.returncode == -signal.SIGTERM


@pytest.mark.timeout(600)
def test_a_follower_writes_no_projection_until_it_takes_the_lease(stored, tmp_path):
    """A replica without the writer lease runs a projector but may not record what it projects.

    The leader here is this process's store thread, which runs no projector, so the follower's
    projector is the only one that could write the leader's new page. A follower that writes the
    file first and is then refused its bookkeeping leaves a file that no record vouches for, and a
    second writer of the projection.
    """
    page = f"{NOTES}/Leader page.md"
    with ExitStack() as leader:
        leader.enter_context(store_thread(stored))
        commit(stored, puts=(write.PagePut(page, b"# Leader page\n\nThe leader holds it.\n"),))
        with http_replica(stored, tmp_path, "follower") as follower:
            # Long enough for several of the follower's passes, each a poll interval apart.
            watched_until = time.monotonic() + 8 * projector.POLL_SECONDS
            while time.monotonic() < watched_until:
                assert not (stored / page).exists(), "the follower projected the leader's page"
                time.sleep(0.1)
            leader.close()
            deadline = time.monotonic() + 60
            while not (own := remember(follower, "Follower note", slug="follower-note")).get("success"):
                assert time.monotonic() < deadline, own
                time.sleep(0.25)
            projected = (page, committed_page(stored, own, "follower-note"))
            deadline = time.monotonic() + 60
            # Each file comes to hold what the store holds, once the follower leads.
            while any(
                not (stored / rel).exists()
                or (stored / rel).read_bytes() != read.owned_bytes(stored, rel)
                for rel in projected
            ):
                assert time.monotonic() < deadline, follower.log.read_text(encoding="utf-8")[-4000:]
                time.sleep(0.25)


def idle(service_state):
    """Wait until no process of the replica holds a command claim on its grant, as when a service
    has finished its last request and the background work that request started."""
    from filelock import ReadWriteLock, Timeout

    (claim,) = service_state.glob("writer-grant-*.db")
    deadline = time.monotonic() + 90
    while True:
        lock = ReadWriteLock(claim, is_singleton=False)
        try:
            lock.acquire_write(blocking=False)
            lock.release()
            return
        except Timeout:
            assert time.monotonic() < deadline, "the service never became idle"
            time.sleep(0.25)
        finally:
            lock.close()


@pytest.mark.timeout(600)
def test_an_idle_service_writes_after_a_cli_command_of_its_replica_hands_back_their_grant(
    vault, tmp_path  # noqa: F811
):
    """A service and a one-shot CLI command with one replica id share one grant. The command hands
    it back as it exits while the service is idle: a service that keeps trusting the grant refuses
    its next page or record write with a lease error, or stops serving its collection store."""
    import subprocess

    from test_collection_store_writer import CID

    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    with http_replica(vault, tmp_path, "shared") as service:
        assert remember(service, "Before the command")["success"] is True
        # A command that exits while one of the service's background steps holds a claim keeps the
        # grant, as designed; the case needs an exit that lands while the service is idle.
        for attempt in range(5):
            idle(tmp_path / "lease-shared")
            command = subprocess.run(
                [sys.executable, "-m", "evermatter", "remember", "--title", f"From command {attempt}",
                 "--content", "# From the command\n\n## Claim\n\nA one-shot write.\n",
                 "--field", "note_type=insight", "--field", "status=draft", "--json"],
                env={**os.environ, "EVERMATTER_WRITER_LEASE_REPLICA_ID": "shared",
                     "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "lease-shared"),
                     "EVERMATTER_WRITER_LEASE_PREFERRED": "0", "EVERMATTER_DISABLE_EMBEDDINGS": "1"},
                capture_output=True, text=True, timeout=300,
            )
            assert command.returncode == 0, command.stdout[-2000:] + command.stderr[-2000:]
            if client.status().holder is None:  # the command handed the shared grant back
                break
        else:
            pytest.fail("no command exited while the service was idle")

        assert remember(service, "After the command")["success"] is True
        appended = service.post("record_memory", {
            "action": "append", "collection": CID, "item": {"title": "After the command"},
            "why": "a record write after the command",
        })
        assert appended["success"] is True, appended
        rows = service.post("record_memory", {"action": "query", "collection": CID})
        assert "After the command" in [row["title"] for row in rows["data"]["rows"]], rows


STARTS_AND_WAITS = """
import asyncio, sys
from contextlib import asynccontextmanager
from pathlib import Path
from evermatter.server import EvermatterFastMCP

started = Path(sys.argv[1])

@asynccontextmanager
async def lifespan(_server):
    started.write_text("starting")
    while started.exists():  # a startup that awaits, as the schema publication can
        await asyncio.sleep(0.05)
    yield
    started.with_suffix(".torn-down").touch()

EvermatterFastMCP("startup", lifespan=lifespan).run(
    transport="http", host="127.0.0.1", port=0, show_banner=False
)
"""


def test_a_sigterm_while_the_http_service_starts_ends_it_by_the_signal(sigterm_delivered, tmp_path):
    """A SIGTERM that lands while the lifespan's startup awaits: met at once, it ends the process
    without the teardown of what the startup began, or, raised as an exception that lands in the
    event loop, with 1, which a supervisor reads as a crash."""
    import subprocess

    started = tmp_path / "started"
    process = subprocess.Popen(
        [sys.executable, "-c", STARTS_AND_WAITS, str(started)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 120
        while not started.exists():
            assert process.poll() is None, process.stdout.read().decode()[-3000:]
            assert time.monotonic() < deadline, "the service did not start its lifespan"
            time.sleep(0.05)
        process.terminate()
        started.unlink()  # the startup finishes
        output, _ = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(10)
    torn_down = started.with_suffix(".torn-down").exists()
    assert (torn_down, process.returncode) == (True, -signal.SIGTERM), output.decode()[-3000:]


SERVES_UNDER_AN_EARLIER_ACTION = """
import asyncio, signal, sys, threading
from contextlib import asynccontextmanager
from pathlib import Path

marks, port, action, startup = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
starting, raised = marks.with_suffix(".starting"), marks.with_suffix(".raised")
blocked = startup in ("masked", "all blocked")
if blocked:  # the main thread blocks SIGTERM, as an embedding caller can, and so every later thread
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
from evermatter.server import EvermatterFastMCP

def mark(word):
    with marks.open("a", encoding="utf-8") as out:
        out.write(word + "\\n")

joining = threading.Event()

def raise_on_a_worker():
    if startup == "all blocked":
        joining.wait()
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    signal.raise_signal(signal.SIGTERM)
    if startup == "all blocked":
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    raised.touch()
    if startup == "masked":
        threading.Event().wait()  # it stays, a thread that takes the process's SIGTERM

def replacing(_signum, _frame):
    mark("handler")
    signal.signal(signal.SIGTERM, signal.SIG_DFL)

@asynccontextmanager
async def lifespan(_server):
    if startup != "free":  # the startup awaits until the test removes the file
        starting.touch()
        if blocked:
            worker = threading.Thread(target=raise_on_a_worker, daemon=True)
            switching = sys.getswitchinterval()
            if startup == "all blocked":
                # No forced thread switch: the worker raises only once the main thread waits in
                # the join, so the main thread meets the signal once every thread blocks it.
                sys.setswitchinterval(1e6)
            worker.start()
            if startup == "all blocked":
                joining.set()
                worker.join()
                sys.setswitchinterval(switching)
        while starting.exists():
            await asyncio.sleep(0.05)
        if blocked:
            if signal.SIGTERM in signal.sigpending():
                mark("pending")
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    mark("started")
    yield
    mark("torn down")

earlier = {"handler": lambda _signum, _frame: mark("handler"), "replacing": replacing,
           "ignore": signal.SIG_IGN, "default": signal.SIG_DFL}[action]
signal.signal(signal.SIGTERM, earlier)
EvermatterFastMCP("earlier", lifespan=lifespan).run(
    transport="http", host="127.0.0.1", port=port, show_banner=False
)
mark("returned")
"""


@pytest.mark.parametrize(
    ("action", "startup", "marks", "status"),
    [
        # The handler runs once and the runner returns, as on main; main ran it before the outer
        # teardown, and here it runs after the teardown.
        ("handler", "free", ["started", "torn down", "handler", "returned"], 0),
        # As on main: the ignored signal is ignored, and the runner returns.
        ("ignore", "free", ["started", "torn down", "returned"], 0),
        # Main ends here without the teardown; this change runs it, then ends by the signal.
        ("default", "free", ["started", "torn down"], -signal.SIGTERM),
        # A SIGTERM while the startup awaits stops the service once the startup has finished: the
        # teardown runs, then the handler, once.
        ("handler", "held", ["started", "torn down", "handler", "returned"], 0),
        # Also when the handler replaces the action as it runs.
        ("replacing", "held", ["started", "torn down", "handler", "returned"], 0),
        # So does a worker's SIGTERM while the main thread blocks it.
        ("handler", "masked", ["started", "torn down", "handler", "returned"], 0),
        ("default", "masked", ["started", "torn down"], -signal.SIGTERM),
        # And one that a worker raised before every thread blocked it.
        ("default", "all blocked", ["started", "torn down"], -signal.SIGTERM),
    ],
)
def test_a_sigterm_meets_the_action_installed_before_the_http_service_ran(
    sigterm_delivered, tmp_path, action, startup, marks, status
):
    """A service that stops on SIGTERM without its teardown, or whose stop drops the action that
    its caller installed: the handler never runs or runs before the teardown, or an ignored signal
    ends the process. A SIGTERM while the startup awaits is the same stop once the startup has
    finished, also when a worker raised it while the main thread or every thread blocks it. Met at
    once, it skips the teardown, waits pending, or leaves a service that serves on and whose
    handler may have replaced the action that the stop meets."""
    import socket
    import subprocess

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    written = tmp_path / "marks"
    process = subprocess.Popen(
        [sys.executable, "-c", SERVES_UNDER_AN_EARLIER_ACTION, str(written), str(port), action,
         startup],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )

    def marked():
        return written.read_text(encoding="utf-8").splitlines() if written.exists() else []

    def listens():
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            return False

    def until(condition, failure):
        """Whether ``condition`` came true; False once the process ended, as the final assertion
        then shows."""
        deadline = time.monotonic() + 120
        while not condition():
            if process.poll() is not None:
                return False
            assert time.monotonic() < deadline, failure
            time.sleep(0.05)
        return True

    try:
        starting = written.with_suffix(".starting")
        if startup == "held":
            until(starting.exists, "the startup did not begin")
            process.terminate()
        elif startup != "free":
            until(written.with_suffix(".raised").exists, "the worker raised no SIGTERM")
        starting.unlink(missing_ok=True)
        serves = until(listens, "the service did not start")  # it listens once it took the signals
        if serves and (startup == "free" or marked()[:1] == ["handler"]):
            process.terminate()  # a runner that met the startup's SIGTERM at once serves on
        output, _ = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(10)
    assert (marked(), process.returncode) == (marks, status), output.decode()[-3000:]


ENDS_WITHOUT_UVICORNS_SHUTDOWN = """
import asyncio, sys
from contextlib import asynccontextmanager
import uvicorn
from evermatter.server import EvermatterFastMCP

ending, teardown, marks = sys.argv[1], sys.argv[2], []
tearing = asyncio.Event()

@asynccontextmanager
async def lifespan(_server):
    marks.append("started")
    yield
    marks.append("tearing down")
    tearing.set()
    await asyncio.sleep(0.2)  # a teardown that awaits, as the stop drain does
    if teardown == "fails":  # as a worker that does not stop
        raise RuntimeError("the teardown failed")
    marks.append("torn down")

async def main():
    serving, serve = asyncio.Event(), uvicorn.Server.main_loop

    async def main_loop(server):
        serving.set()
        if ending == "the server loop raises":
            raise ValueError("the server loop failed")
        if ending == "the exit is forced":  # as a second SIGINT does
            server.force_exit = True
            return
        await serve(server)

    uvicorn.Server.main_loop = main_loop
    runner = asyncio.create_task(EvermatterFastMCP("embedded", lifespan=lifespan).run_http_async(
        transport="http", host="127.0.0.1", port=0, show_banner=False))
    if ending.startswith("the caller cancels"):
        await serving.wait()
        runner.cancel()
    if ending == "the caller cancels twice":
        await tearing.wait()
        runner.cancel()
    try:
        await runner
    except BaseException as error:
        marks.append(type(error).__name__)
        if teardown == "fails":
            marks.append(f"context {type(error.__context__).__name__}")
    await asyncio.sleep(0.5)  # the caller's event loop lives on

asyncio.run(main())
print(marks)  # after the loop closed, so a teardown left to that close shows last
"""


@pytest.mark.parametrize(
    ("ending", "teardown", "raised"),
    [
        ("the caller cancels", "returns", ["torn down", "CancelledError"]),
        ("the server loop raises", "returns", ["torn down", "ValueError"]),
        # The runner stays until the teardown has ended, and then raises the cancellation.
        ("the caller cancels twice", "returns", ["torn down", "CancelledError"]),
        # A failed teardown reaches the caller, with how the runner ended as its context.
        ("the caller cancels", "fails", ["RuntimeError", "context CancelledError"]),
        ("the server loop raises", "fails", ["RuntimeError", "context ValueError"]),
        ("the exit is forced", "fails", ["RuntimeError", "context NoneType"]),
    ],
)
def test_an_http_runner_that_ends_without_uvicorns_shutdown_tears_down_before_it_raises(
    ending, teardown, raised
):
    """An embedding caller whose awaited runner was cancelled or failed while the teardown has not
    run: the workers and the writer lease outlive the runner until the event loop closes, the
    teardown runs twice, a second cancellation returns before the teardown has ended, or the
    caller sees no failure of the teardown and takes the workers as stopped."""
    import subprocess

    finished = subprocess.run(
        [sys.executable, "-c", ENDS_WITHOUT_UVICORNS_SHUTDOWN, ending, teardown],
        capture_output=True, text=True, timeout=120,
    )
    lines = finished.stdout.splitlines()
    expected = ["started", "tearing down", *raised]
    assert lines[-1:] == [repr(expected)], finished.stderr[-3000:]


def trashed_once(root, rel, body):
    """Where a trashed binary's bytes are now: every file under the trash that holds them."""
    return [
        path.relative_to(root).as_posix()
        for path in (root / "Knowledge Base/_trash").rglob("*")
        if path.is_file() and path.read_bytes() == body
    ]


def test_a_writer_that_renames_a_trashed_binary_while_the_projector_is_about_to_converges(
    stored, service, monkeypatch, caplog
):
    """The served projector judging a queued binary move, then finding that the writer moved the
    file between its look and its rename: it defers the move, logs it, or renames something.

    The projector's rename takes the writer's hold, so it cannot run while the writer renames; the
    writer can only move the file after the projector has looked at both paths.
    """
    picture = f"{NOTES}/raced.png"
    (stored / picture).write_bytes(PICTURE_BYTES)
    importer.Importer(stored).import_paths([picture])
    at_look, writer_moved = threading.Event(), threading.Event()
    real_observe, real_move = projector.observe, reserved_paths.move_generic_path
    looked_at_the_source, moved_after_the_look = [], []

    def looking_early(filesystem, rel, **options):
        seen = real_observe(filesystem, rel, **options)
        if rel == picture:
            looked_at_the_source.append(rel)
        elif looked_at_the_source and not at_look.is_set():
            # The projector has judged both paths of the move; the writer now moves the file.
            at_look.set()
            writer_moved.wait(10)
        return seen

    def renaming_first(root, source, destination, **options):
        if source == picture:
            moved_after_the_look.append(at_look.wait(10))
            try:
                return real_move(root, source, destination, **options)
            finally:
                writer_moved.set()
        return real_move(root, source, destination, **options)

    monkeypatch.setattr(projector, "observe", looking_early)
    monkeypatch.setattr(reserved_paths, "move_generic_path", renaming_first)
    caplog.set_level("WARNING", logger="evermatter.vault_store")
    loop = idle_service_projector(stored, poll_seconds=0.02)
    try:
        result = call(
            stored, "manage_memory_file", operation="delete", path=picture, confirm=True,
            force_orphan=True,
        )
        deadline = time.monotonic() + 30
        while queued(stored):
            assert time.monotonic() < deadline, "the projector drained the queue"
            time.sleep(0.05)
    finally:
        loop.stop()

    assert moved_after_the_look == [True], "the writer moved the file after the projector looked"
    (trashed,) = trashed_once(stored, picture, PICTURE_BYTES)
    assert result.get("ok") is not False and not (stored / picture).exists()
    assert store_rows(stored, "SELECT sha256 FROM store_binaries WHERE path = ?", trashed) == [
        (sha(PICTURE_BYTES),)
    ]
    assert store_rows(stored, "SELECT path FROM store_binaries WHERE path = ?", picture) == []
    assert store_rows(stored, "SELECT path FROM store_held") == []
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


@pytest.mark.timeout(900)
def test_a_projector_drain_holds_the_boundary_per_record_and_a_foreground_write_waits_little(
    stored, service, monkeypatch, caplog
):
    """A drain that holds the vault boundary for its whole queue, so a foreground write waits for
    all of it and fails at the mutation timeout, or a drain that logs or fails on a busy boundary.
    Sized by ``EVERMATTER_SERVED_DRILL_INTENTS``; ``EVERMATTER_SERVED_DRILL_REPORT`` names a file for the
    measurements."""
    intents = int(os.environ.get("EVERMATTER_SERVED_DRILL_INTENTS", "40"))
    holds: dict[str, list[float]] = {}
    hold_cpu: list[float] = []
    releases = [0]
    real = projector._holding_boundary

    @contextmanager
    def timed(root, operation):
        """From the take to the release of one hold; a busy miss is no hold."""
        began, cpu, held = time.monotonic(), time.thread_time(), False
        try:
            with real(root, operation):
                held = True
                yield
        finally:
            if held:
                holds.setdefault(operation, []).append(time.monotonic() - began)
                hold_cpu.append(time.thread_time() - cpu)
                releases[0] += 1

    monkeypatch.setattr(projector, "_holding_boundary", timed)

    def foreground(label):
        """One governed write as a person makes it, and how long it took."""
        began = time.monotonic()
        call(
            stored,
            "manage_memory_file",
            operation="create",
            path=f"{NOTES}/Foreground {label}.md",
            content="A foreground write.\n",
        )
        return time.monotonic() - began

    server = runtime._server(stored.resolve())

    def waits():
        """What a foreground write waits for that the drain can hold: the vault boundary, taken as
        a command takes it, and a store request's turn on the store thread, and how many drain holds
        ended during each wait."""
        began, before = time.monotonic(), releases[0]
        with get_manager().mutation_guard(stored, operation="a_foreground_write"):
            boundary, spanned = time.monotonic() - began, releases[0] - before
        began, before = time.monotonic(), releases[0]
        server.call(lambda: None, wake_maintenance=False)
        return boundary, time.monotonic() - began, (spanned, releases[0] - before)

    drained_pages = [f"{NOTES}/Drained/Page {n:04d}.md" for n in range(intents)]
    commit(stored, puts=tuple(write.PagePut(rel, f"# {rel}\n".encode()) for rel in drained_pages))
    # The same waits and writes on the same pages, with the intents queued and no projector.
    baseline_waits = []
    for _ in range(20):
        baseline_waits.append(waits())
        time.sleep(0.2)
    baseline = [foreground(f"before {n}") for n in range(2)]
    holds.clear()
    caplog.set_level("WARNING", logger="evermatter.vault_store")
    # The service's own projector loop, which a busy pass sends to its next poll.
    loop = projector.Projector(stored)
    began = time.monotonic()
    loop.start()
    during, during_waits = [], []
    try:
        # The waits are sampled back to back, so their count follows the drain's length in samples
        # of a few milliseconds, not in fixed sleeps. The two writes come after the first three
        # samples: a write that ran first, or beside the samples, could outlast a fast drain.
        while set(drained_pages) & queued(stored):
            assert time.monotonic() - began < 780, "the drain finished"
            if len(during_waits) >= 3 and len(during) < 2:
                during.append(foreground(f"during {len(during)}"))
            during_waits.append(waits())
        drain_seconds = time.monotonic() - began
    finally:
        loop.stop()
    projection = holds.get("vault_store_projection", [])
    assert len(projection) >= intents, "one hold for each record, none for the whole drain"
    assert len(during_waits) >= 3, "foreground waits were measured while the projector drained"

    # One importer batch: an outside edit of as many pages as one store-thread job settles.
    batch = drained_pages[: importer.APPLY_BATCH]
    for rel in batch:
        (stored / rel).write_bytes(f"# {rel}\n\nEdited outside.\n".encode())
    imported = importer.Importer(stored).import_paths(batch)

    def ms(values, how):
        return round(how(values) * 1000, 1)

    b_idle, q_idle, _ = zip(*baseline_waits, strict=True)
    b_busy, q_busy, spans = zip(*during_waits, strict=True)
    figures = {
        "intents": intents,
        "drain_seconds": round(drain_seconds, 1),
        "projection_holds": len(projection),
        "projection_hold_ms": {"median": ms(projection, statistics.median),
                               "max": ms(projection, max)},
        "import_batch_paths": len(batch),
        "import_hold_ms": [ms([t], max) for t in holds.get("vault_store_import", [])],
        "boundary_wait_ms_without_drain": {"median": ms(b_idle, statistics.median),
                                           "max": ms(b_idle, max), "samples": len(b_idle)},
        "boundary_wait_ms_during_drain": {"median": ms(b_busy, statistics.median),
                                          "max": ms(b_busy, max), "samples": len(b_busy)},
        "store_turn_ms_without_drain": {"median": ms(q_idle, statistics.median),
                                        "max": ms(q_idle, max)},
        "store_turn_ms_during_drain": {"median": ms(q_busy, statistics.median),
                                       "max": ms(q_busy, max)},
        "create_ms_without_drain": [ms([t], max) for t in baseline],
        "create_ms_during_drain": [ms([t], max) for t in during],
        # Windows has no load average: the figure is unknown there, not zero.
        "load_average": [round(x, 1) for x in os.getloadavg()] if hasattr(os, "getloadavg") else None,
    }
    print(json.dumps(figures))
    if report := os.environ.get("EVERMATTER_SERVED_DRILL_REPORT"):
        Path(report).write_text(json.dumps(figures, indent=1), encoding="utf-8")
    # By level: a line at INFO from before `set_level` is kept when an earlier test lowered the logger's level.
    assert [
        r.getMessage() for r in caplog.records
        if r.name.startswith("evermatter.vault_store") and r.levelno >= logging.WARNING
    ] == []
    assert sorted(imported.imported) == sorted(batch)
    # The wall figures above are a report: on a loaded host one fsync can stall a single hold or
    # wait for a second, which says nothing about the drain. The checks use what load does not
    # stretch. Holds are per record (asserted above); each one's own CPU stays far inside the
    # timeout that a foreground writer waits; and each foreground wait, for the boundary and for
    # the store thread's turn, outlasts the hold in progress and at most one that the drain took
    # again before the waiter woke, never a run of the queue.
    timeout = get_manager()._mutation_timeout_seconds
    assert max(hold_cpu) < timeout / 4, max(hold_cpu)
    assert max(max(span) for span in spans) <= 2, spans


def test_an_http_upload_commits_on_the_store_thread(stored, upload_env, monkeypatch):  # noqa: F811
    """A request worker that took the vault boundary itself was refused VAULT_STORE_OFF_THREAD.

    The refusal reached both doors: a ticket that saves on arrival answered `held` with a failed save, and
    the plain upload answered 400. MCP's save_evidence stored the same file, because it commits through the
    dispatcher that hops to the store thread.
    """
    import httpx
    from fastmcp import FastMCP

    from evermatter import server_transfer
    from evermatter.governance import principal

    root, who, app = upload_env
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "sekret")
    plain = FastMCP("plain-upload")
    server_transfer.register_transfer_routes(plain, vault_root=root, media_worker=None)

    async def post_plain():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=plain.http_app()), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer sekret"},
                files={"file": ("receipt.png", LABEL + b" receipt", "image/png")},
                data={"scope": "northwind-hp7", "category": "receipts"},
            )

    with store_thread(stored):
        with principal.request_scope(who):
            ticket = commands.op_transfer_artifact(
                root, operation="upload", lane="evidence", scope="northwind-hp7", category="warranty",
            )
        arrived = _send(app, ticket["token"])
        posted = asyncio.run(post_plain())

    assert arrived.status_code == 201, arrived.text
    assert arrived.json()["state"] == "stored", arrived.json()
    assert arrived.json()["hash"] == hashlib.sha256(LABEL).hexdigest()
    assert posted.status_code == 201, posted.text
    assert posted.json()["hash"] == hashlib.sha256(LABEL + b" receipt").hexdigest()


def test_an_arrival_save_whose_reply_is_withheld_after_its_commit_reports_it_stored(stored, upload_env, monkeypatch):  # noqa: F811
    """Defect: a destination ticket's save committed on the store thread, but releasing its reply
    could not take a terminal read, so the worker answered `{request_id, withheld, committed: true}`.
    The arrival save indexed `result["files"]` on it, the KeyError escaped as HTTP 500 and the
    ticket's status record read `unknown` — while the file and its page were filed. The save must
    read the outcome at its destination instead of indexing the reply."""
    from evermatter import upload_handoff
    from evermatter.governance import principal

    root, who, app = upload_env
    worker_writes(monkeypatch)

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    with store_thread(stored):
        with principal.request_scope(who):
            ticket = commands.op_transfer_artifact(
                root, operation="upload", lane="evidence", scope="northwind-hp7", category="warranty",
            )
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            arrived = _send(app, ticket["token"])
        with principal.request_scope(who):
            status = upload_handoff.read_status(root, ticket["status"])

    assert arrived.status_code == 201, arrived.text
    receipt = arrived.json()
    assert receipt["state"] == "stored", receipt
    assert receipt["stored_path"].endswith("Evidence/northwind-hp7/warranty/label.png")
    assert receipt["hash"] == hashlib.sha256(LABEL).hexdigest()
    assert receipt["derived_sync"] == "pending"
    assert status["state"] == "saved", status
    assert hashlib.sha256((root / receipt["stored_path"]).read_bytes()).hexdigest() == receipt["hash"]


def _bound_ticket(reply: dict) -> str:
    """The save-bound ticket of a one-step reply: its `send` values carry it."""
    return reply["send"]["ticket"]


def test_a_source_bound_arrival_save_with_a_withheld_reply_answers_saved_and_reads_its_receipt(
        stored, upload_env, monkeypatch):  # noqa: F811
    """Defect, as for the Evidence ticket above: a save-bound ticket's `capture_source` committed on
    the store thread and its reply came back `{request_id, withheld, committed: true}`. The reply
    carries no `files` row, so an empty lookup read the committed save as `failed` and the person
    heard "Not saved". The commit is the outcome: the send answers saved, and both it and the status
    read the page from the save's own replay record, never from a lookup that could name another page."""
    from exomem.governance import principal

    from evermatter import schema as schema_module
    from evermatter import upload_handoff

    root, who, app = upload_env
    worker_writes(monkeypatch)

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    with store_thread(stored):
        with principal.request_scope(who):
            reply = commands.op_capture_source(
                root, source_schema=schema_module.load_source_schema(root),
                title="Withheld reply recording", source_kind="session",
                upload={"path": "/data/label.png"},
            )
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            arrived = _send(app, _bound_ticket(reply), lane="source")
        with principal.request_scope(who):
            status = upload_handoff.read_status(root, reply["diagnostics"]["status"])

    assert arrived.status_code == 201, arrived.text
    assert status["state"] == "saved", status
    assert status["receipt"]["hash"] == hashlib.sha256(LABEL).hexdigest(), status
    # The saved answer names the page of the save's own replay record, as the status does. The committed save
    # spent its hold, so the answer carries no file handle to redeem.
    answer = arrived.json()
    (step,) = answer.pop("next")  # the step for a kept picture, which links that same page
    assert step["step"] == "meaning" and f"[[{status['receipt']['path']}]]" in step["text"], step
    assert answer == {
        "outcome": "Saved Withheld reply recording.",
        "diagnostics": {
            "status": reply["diagnostics"]["status"], "page": status["receipt"]["path"] + ".md", "ref": status["receipt"]["ref"]},
    }, answer


@pytest.mark.parametrize(
    "fault",
    [
        # The store would not release the reply of a leaf that wrote nothing.
        runtime.TerminalReadUnavailable("terminal_read_not_taken"),
        # A fault while reading the reply leaves the save's outcome unknown to the send.
        RuntimeError("terminal filter fault"),
    ],
    ids=["reply-not-released", "reply-read-fault"],
)
def test_a_reused_source_capture_whose_reply_is_withheld_answers_already_saved_with_the_kept_page(
        stored, upload_env, monkeypatch, fault):  # noqa: F811
    """Defect: a second Source capture of the same bytes reuses the first capture's page, writes nothing and spends
    its hold. With its reply withheld, the send answered that the file was held and named a redeem that could only
    fail, and the status read held, then failed; after a read fault it read unknown for good. The save's own replay
    record names the page that keeps the file, so the send answers already saved with that page by its own title,
    and the status reads saved with it."""
    from exomem.governance import principal

    from evermatter import schema as schema_module
    from evermatter import upload_handoff

    root, who, app = upload_env
    worker_writes(monkeypatch)

    def no_turn_left(_work):
        raise fault

    with store_thread(stored):
        with principal.request_scope(who):
            first = commands.op_capture_source(
                root, source_schema=schema_module.load_source_schema(root),
                title="First kept recording", source_kind="session",
                upload={"path": "/data/label.png"},
            )
            second = commands.op_capture_source(
                root, source_schema=schema_module.load_source_schema(root),
                title="Second kept recording", source_kind="session",
                upload={"path": "/data/label.png"},
            )
        arrived_first = _send(app, _bound_ticket(first), lane="source")
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            arrived = _send(app, _bound_ticket(second), lane="source")
        with principal.request_scope(who):
            status = upload_handoff.read_status(root, second["diagnostics"]["status"])

    assert arrived_first.status_code == 201, arrived_first.text
    kept = arrived_first.json()["diagnostics"]
    assert arrived.status_code == 201, arrived.text
    answer = arrived.json()
    # The step about the picture's meaning names no page but the one that this answer names itself.
    (step,) = answer.pop("next")
    assert step["step"] == "meaning" and f"[[{kept['page'].removesuffix('.md')}]]" in step["text"], step
    assert answer == {
        "outcome": "Already saved as First kept recording; this save's title and details were not added.",
        "diagnostics": {"status": second["diagnostics"]["status"], "page": kept["page"], "ref": kept["ref"],
                        "state": "already_stored"},
    }, answer
    assert status["state"] == "saved", status
    assert status["receipt"]["page"] == kept["page"], status
    # A spent hold has nothing to redeem: the status names neither the held file nor a save step.
    assert "file" not in status and "next" not in status, status


def test_a_reused_evidence_save_whose_reply_is_withheld_names_the_file_it_kept(stored, upload_env, monkeypatch):  # noqa: F811
    """Defect: an Evidence reuse answered "Already saved; this save's details were not added." with no place, so the
    person could not tell which file kept it. The arrival names the earlier Evidence page by its own title, as a
    Source reuse does, even when the reply of the reusing save is withheld."""
    from evermatter import upload_handoff
    from evermatter.governance import principal

    root, who, app = upload_env
    worker_writes(monkeypatch)

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    with store_thread(stored):
        with principal.request_scope(who):
            arguments = {"scope": "northwind-hp7", "category": "warranty", "upload": {"path": "/data/label.png"}}
            first = commands.op_preserve_artifacts(root, **arguments)
            second = commands.op_preserve_artifacts(root, **arguments)
        arrived_first = _send(app, _bound_ticket(first), lane="evidence")
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            arrived = _send(app, _bound_ticket(second), lane="evidence")
        with principal.request_scope(who):
            status = upload_handoff.read_status(root, second["diagnostics"]["status"])

    assert arrived_first.status_code == 201, arrived_first.text
    kept = arrived_first.json()["diagnostics"]
    assert arrived.status_code == 201, arrived.text
    assert arrived.json() == {
        "outcome": "Already saved as Evidence: label.png; this save's details were not added.",
        "diagnostics": {"status": second["diagnostics"]["status"], "ref": kept["ref"], "cite": kept["cite"],
                        "state": "already_stored"},
    }, arrived.json()
    assert status["state"] == "saved" and status["receipt"]["state"] == "already_stored", status


@pytest.mark.parametrize("lane", ["evidence", "source", "archive"])
def test_a_protected_upload_answers_its_own_receipt(stored, upload_env, monkeypatch, lane):  # noqa: F811
    """An upload token names no reader, so the release of a protected save's reply gave the `/upload` door nothing.
    The door answered 500 for a file that it had stored, and a client that sent it again as a Source stored it twice.
    An archive always got its receipt, so its lane only guards that."""
    import io
    import zipfile

    import httpx
    from fastmcp import FastMCP

    from evermatter import server_transfer, upload_tokens

    root, _who, _app = upload_env
    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "sekret")
    bearer = upload_tokens.mint("sekret", scope="upload:source") if lane == "source" else "sekret"
    data = b"day,sum\n1,2\n"
    fields = {"scope": "northwind-hp7", "category": "receipts", "title": "Receipt", "raw_protection": "1"}
    if lane == "archive":
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("receipt.csv", data)
        data, fields = packed.getvalue(), {**fields, "archive": "members"}
    plain = FastMCP("plain-upload-protected")
    server_transfer.register_transfer_routes(plain, vault_root=root, media_worker=None)

    # Two spellings of the folder make the save warn, and that warning names the other folder.
    for spelling in ("northwind-hp7", "northwind_hp7"):
        (root / "Knowledge Base" / "Evidence" / spelling).mkdir(parents=True, exist_ok=True)

    async def post():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=plain.http_app(), raise_app_exceptions=False),
            base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": f"Bearer {bearer}"},
                files={"file": ("receipt.zip" if lane == "archive" else "receipt.csv", data)}, data=fields)

    with store_thread(stored):
        # A request to the running service carries no caller. The fixtures leave the owner bound in this context.
        first = contextvars.Context().run(asyncio.run, post())
        held = sorted(path for path in root.rglob("*") if path.is_file() and "receipt" in path.name)
        again = contextvars.Context().run(asyncio.run, post())

    assert first.status_code == 201, first.text
    receipt = first.json()
    kept = root / (receipt.get("artifact_path") or receipt["path"])
    assert receipt["path"].startswith("Knowledge Base/") and receipt["ref"].startswith("evermatter://memory/")
    assert hashlib.sha256(kept.read_bytes()).hexdigest() == receipt["hash"]
    after = sorted(path for path in root.rglob("*") if path.is_file() and "receipt" in path.name)
    if lane == "source":  # Each Source upload is a capture of its own, and its receipt names its own copy.
        assert again.status_code == 201 and again.json()["path"] != receipt["path"]
    else:
        assert after == held
        assert (lane == "archive") or (receipt["warnings"] == [] and {"sensitivity", "tables"} <= receipt.keys())
        assert (again.status_code, again.json().get("code") or again.json()["state"]) == (
            (409, "ARTIFACT_EXISTS") if lane == "evidence" else (200, "already_stored"))


def test_a_plain_upload_whose_reply_is_withheld_after_its_commit_reports_it_stored(stored, upload_env, monkeypatch):  # noqa: F811
    """The `/upload` door takes the same receipt recovery as the arrival save: its save committed on
    the store thread, the reply was withheld, and indexing `result["path"]` on it answered 500 while
    the file was filed. The door must answer the outcome it recovers at the destination."""
    import httpx
    from fastmcp import FastMCP

    from evermatter import server_transfer

    root, _who, _app = upload_env
    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "sekret")
    plain = FastMCP("plain-upload-withheld")
    server_transfer.register_transfer_routes(plain, vault_root=root, media_worker=None)

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    async def post_plain():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=plain.http_app()), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer sekret"},
                files={"file": ("receipt.png", LABEL, "image/png")},
                data={"scope": "northwind-hp7", "category": "receipts"},
            )

    with store_thread(stored):
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            posted = asyncio.run(post_plain())

    assert posted.status_code == 201, posted.text
    receipt = posted.json()
    assert receipt["state"] == "stored", receipt
    assert receipt["stored_path"].endswith("Evidence/northwind-hp7/receipts/receipt.png")
    assert receipt["hash"] == hashlib.sha256(LABEL).hexdigest()
    assert hashlib.sha256((root / receipt["stored_path"]).read_bytes()).hexdigest() == receipt["hash"]


def test_an_upload_session_commit_whose_reply_is_withheld_reports_it_stored(stored, monkeypatch):
    """A resumable evidence session's commit takes the same receipt: its save committed on the
    store thread and its reply was withheld, so the commit reports the stored outcome it
    recovers at the destination."""
    from evermatter import server_transfer, upload_sessions

    worker_writes(monkeypatch)
    digest = hashlib.sha256(LABEL).hexdigest()
    target = {"lane": "evidence", "filename": "label.png", "scope": "northwind-hp7",
              "category": "warranty", "description": None, "raw_protection": False,
              "archive": None, "diarize": None}

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    with store_thread(stored):
        session, _secret = upload_sessions.create(
            stored, binding="withheld-commit", length=len(LABEL), sha256=digest, target=target,
            max_bytes=upload_sessions.DEFAULT_MAX_BYTES,
        )
        patch = upload_sessions.Patch(session, 0, len(LABEL))
        patch.write(LABEL)
        patch.close()
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            receipt = server_transfer.commit_session(stored, session.part, session.record)

    assert receipt["state"] == "stored", receipt
    assert receipt["hash"] == digest
    assert (stored / receipt["stored_path"]).read_bytes() == LABEL


def test_an_upload_session_commit_whose_recovery_misses_retries_to_the_true_receipt(stored, monkeypatch):
    """A resumable evidence session whose save raised after its commit, and whose file nothing finds, must not
    record the honest-unknown receipt as final: the commit ends retryable, and a retry without the fault
    finishes the session with the true receipt."""
    from evermatter import preserve, server_transfer, upload_sessions
    from evermatter.cli_ops import OpError

    worker_writes(monkeypatch)
    digest = hashlib.sha256(LABEL).hexdigest()
    target = {"lane": "evidence", "filename": "label.png", "scope": "northwind-hp7",
              "category": "warranty", "description": None, "raw_protection": False,
              "archive": None, "diarize": None}

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    store = preserve.preserve_stream

    def stored_then_raised(*args, **kwargs):
        store(*args, **kwargs)
        raise OpError("INVENTED_FAULT", "an invented fault after the commit", details={"committed": True})

    with store_thread(stored):
        session, _secret = upload_sessions.create(
            stored, binding="withheld-commit-miss", length=len(LABEL), sha256=digest, target=target,
            max_bytes=upload_sessions.DEFAULT_MAX_BYTES,
        )
        patch = upload_sessions.Patch(session, 0, len(LABEL))
        patch.write(LABEL)
        patch.close()
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            cut.setattr(preserve, "preserve_stream", stored_then_raised)
            cut.setattr(server_transfer, "_recovered_evidence_receipt", lambda *a, **k: None)
            with pytest.raises(upload_sessions.CommitFailed) as outcome:
                server_transfer.commit_session(stored, session.part, session.record)
        assert outcome.value.code == "EVIDENCE_OUTCOME_UNKNOWN" and outcome.value.retryable
        receipt = server_transfer.commit_session(stored, session.part, session.record)

    assert receipt["state"] in ("stored", "already_stored"), receipt
    assert receipt["hash"] == digest
    assert (stored / (receipt.get("stored_path") or receipt["path"])).read_bytes() == LABEL


def test_a_source_upload_whose_reply_is_withheld_after_its_commit_names_its_own_page(stored, upload_env, monkeypatch):  # noqa: F811
    """A committed Source capture whose reply is withheld answers the page that this capture wrote. A digest
    lookup cannot give it: every Source upload writes its own page even for bytes already stored, so a digest
    hit names another capture's page, not this outcome."""
    import httpx
    from fastmcp import FastMCP

    from evermatter import server_transfer, upload_tokens

    root, _who, _app = upload_env
    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "sekret")
    plain = FastMCP("plain-upload-source-withheld")
    server_transfer.register_transfer_routes(plain, vault_root=root, media_worker=None)
    handoff = upload_tokens.mint_for_endpoint("sekret", "https://capture.example", lane="source")
    data = b"Raw material kept for a later note."

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    async def post_source(title):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=plain.http_app()), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer " + handoff["token"]},
                files={"file": ("material.bin", data, "application/octet-stream")},
                data={"source_kind": "session", "title": title},
            )

    with store_thread(stored):
        first = asyncio.run(post_source("First capture"))
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            second = asyncio.run(post_source("Second capture"))

    assert first.status_code == 201, first.text
    assert "first-capture" in first.json()["path"], first.json()
    assert second.status_code == 201, second.text
    receipt = second.json()
    assert "first-capture" not in second.text
    assert receipt["hash"] == hashlib.sha256(data).hexdigest() and "code" not in receipt, receipt
    # The withheld reply's capture committed its own page beside the first capture's.
    assert store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE ?", "%second-capture%") == [(receipt["path"],)]


def test_a_committed_arrival_save_the_name_lookup_misses_reports_already_stored(stored, upload_env, monkeypatch):  # noqa: F811
    """A save whose commit only added its family to an earlier page left no artifact at its own
    name, so the name lookup alone read the committed outcome as unknown and the reply named a
    spent hold for a redeem that cannot work. The digest lookup finds the outcome."""
    from evermatter import upload_handoff
    from evermatter.governance import principal

    root, who, app = upload_env
    worker_writes(monkeypatch)

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    with store_thread(stored):
        with principal.request_scope(who):
            first = commands.op_transfer_artifact(
                root, operation="upload", lane="evidence", scope="northwind-hp7", category="warranty",
            )
            second = commands.op_transfer_artifact(
                root, operation="upload", lane="evidence", scope="northwind-hp7", category="manuals",
            )
        stored_reply = _send(app, first["token"])
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            arrived = _send(app, second["token"])
        with principal.request_scope(who):
            status = upload_handoff.read_status(root, second["status"])

    assert stored_reply.status_code == 201, stored_reply.text
    assert stored_reply.json()["state"] == "stored", stored_reply.json()
    assert arrived.status_code == 201, arrived.text
    receipt = arrived.json()
    assert receipt["state"] == "already_stored", receipt
    assert receipt["family_added"] is True, receipt
    assert receipt["families"] == [
        {"scope": "northwind-hp7", "category": "warranty"},
        {"scope": "northwind-hp7", "category": "manuals"},
    ]
    assert receipt["hash"] == hashlib.sha256(LABEL).hexdigest()
    assert "next" not in receipt and "file" not in receipt
    assert status["state"] == "saved", status


def test_a_committed_arrival_save_that_nothing_finds_answers_unknown_and_reads_saved_later(stored, upload_env, monkeypatch):  # noqa: F811
    """When no destination read finds a committed save, the reply's top-level state is `unknown`,
    its save reads `committed` with `REPLY_WITHHELD`, the worker's internal reason stays in
    diagnostics, and the reply carries no spent hold or redeem step."""
    from evermatter import server_transfer, upload_handoff
    from evermatter.governance import principal

    root, who, app = upload_env
    worker_writes(monkeypatch)
    monkeypatch.setattr(server_transfer, "_recovered_evidence_receipt", lambda *a, **k: None)

    def no_turn_left(_work):
        raise runtime.TerminalReadUnavailable("terminal_read_not_taken")

    with store_thread(stored):
        with principal.request_scope(who):
            ticket = commands.op_transfer_artifact(
                root, operation="upload", lane="evidence", scope="northwind-hp7", category="warranty",
            )
        server = runtime._SERVERS[stored.resolve()]
        with monkeypatch.context() as cut:
            cut.setattr(server, "read_write_terminal", no_turn_left)
            arrived = _send(app, ticket["token"])
        with principal.request_scope(who):
            status = upload_handoff.read_status(root, ticket["status"])

    assert arrived.status_code == 201, arrived.text
    receipt = arrived.json()
    assert receipt["state"] == "unknown", receipt
    assert receipt["save"] == {
        "state": "committed",
        "code": "REPLY_WITHHELD",
        "reason": "the save committed but where it was filed is not known yet",
        "diagnostics": {"withheld": {"state": "unavailable", "reason": "terminal_read_not_taken"}},
    }
    assert "next" not in receipt and "file" not in receipt
    # The status reads the commit from the save's own replay record.
    assert status["state"] == "saved", status
    assert status["receipt"]["hash"] == hashlib.sha256(LABEL).hexdigest(), status


def test_a_stored_artifact_is_read_from_the_store_right_after_its_commit(stored, monkeypatch):
    """`stored_artifact` must find a save's page before the projector writes it.

    In store mode the committed sidecar is a stored page with no file yet, so the disk alone
    reads it as missing and a committed save recovers as `unknown` instead of `stored`."""
    from evermatter import preserve as preserve_module

    worker_writes(monkeypatch)
    content = "Invented label NW7-2611-0042.\n"
    sha256 = hashlib.sha256(content.encode()).hexdigest()
    with store_thread(stored):
        saved = call(
            stored, "preserve_evidence", scope="northwind-hp7", category="warranty",
            filename="label.txt", content=content,
        )
        saved_path = saved.get("path") or saved.get("stored_path")
        sidecar_rel = f"{saved_path}.md"
        sidecar = stored / sidecar_rel
        found = preserve_module.stored_artifact(
            stored, scope="northwind-hp7", category="warranty", filename="label.txt", sha256=sha256,
        )

    assert saved_path, saved
    assert not sidecar.exists(), "the committed page was projected to a file; the test proves nothing"
    assert found is not None
    assert found.hash == sha256
    assert found.path == saved_path
    assert found.sidecar_path == sidecar_rel
    assert isinstance(found.ref, str) and found.ref


def test_a_stored_artifact_absent_from_the_store_is_not_found_on_disk(stored, monkeypatch):
    """When the store serves the page's path but holds no page for it, the artifact is absent:
    a divergent file on disk must not stand in for a page the store never committed."""
    from evermatter import preserve as preserve_module

    worker_writes(monkeypatch)
    content = b"Invented label NW7-2611-0042 bytes.\n"
    sha256 = hashlib.sha256(content).hexdigest()
    with store_thread(stored):
        artifact, protected = preserve_module.evidence_artifact(
            stored, scope="northwind-hp7", category="warranty", filename="diverged.bin",
        )
        sidecar = preserve_module._sidecar_path(artifact, protected=protected)
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(content)
        sidecar.write_text(
            "---\nevermatter_id: 11111111-2222-3333-4444-555555555555\n"
            "title: Diverged\n---\n# Diverged\n",
            encoding="utf-8",
        )
        found = preserve_module.stored_artifact(
            stored, scope="northwind-hp7", category="warranty", filename="diverged.bin", sha256=sha256,
        )

    assert found is None


def test_a_restricted_save_succeeds_beside_a_summary_collection_it_cannot_see(
    stored, tmp_path, monkeypatch
):
    """Defect: a restricted writer's save on a store vault failed with COLLECTION_NOT_FOUND once a
    summary collection hidden from that writer existed. The save's corpus admission asked the
    store for the summary page's subjects, and the store's refusal escaped instead of withholding
    the page.
    """
    from granted_writer import grant_writer
    from test_collection_store_writer import CID, manifest_path, manifest_text

    from evermatter import structured_collections as collections
    from evermatter.collection_store import capability
    from evermatter.collection_store.connection import CollectionStoreError
    from evermatter.vocabulary import instances

    hidden = "55555555-5555-4555-8555-555555555555"
    # The `vault` fixture releases only the migration; this release serves summary collections too.
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1}
    )
    # The Fauna collection is withheld from the external audience.
    govern(stored, "Knowledge Base/Records/Fauna/**")
    principal = grant_writer(
        stored, tmp_path, monkeypatch, protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"],
        writable_paths=["Notes/**"], capture_paths=["Knowledge Base/Notes"],
        config_dir=tmp_path.parent,
    )("external")
    # The grant arms a boundary that assigns no registry instance, where the relation registry
    # that a save reads refuses. The shipped registries stand in.
    monkeypatch.setattr(instances, "configuration", lambda _root: None)
    # A store vault keeps a new collection's rows in the store, as a summary.
    text = (
        manifest_text().replace(CID, hidden).replace("title: Work", "title: Fauna")
        .replace(
            "strategy: markdown-items\n  source: Items\n", "strategy: sqlite\n  source: Summary\n"
        )
    )
    commands_by_name = {c.name: c for c in commands.product_commands_for("mcp")}
    with store_thread(stored):
        call(stored, "record_memory", action="create", why="a census",
             manifest_path=manifest_path().replace("Work", "Fauna"), manifest_text=text)
        with request_scope(principal):
            reply = writer_lease.invoke_command(
                commands_by_name["remember"], stored, title="Quokka census", status="draft",
                summary="A census finding.",
                content="## Observations\n\n- [finding] The quokka population grew.\n",
            )
            # The save withholds the summary from its writer; it does not release it.
            refusals = (OpError, collections.CollectionError, CollectionStoreError)
            with pytest.raises(refusals) as error:
                writer_lease.invoke_command(
                    commands_by_name["record_memory"], stored, action="query", collection=hidden
                )

    assert reply["path"].startswith(f"{NOTES}/")
    assert read.owned_bytes(stored, reply["path"]) is not None
    assert "Fauna" not in json.dumps(reply) and hidden not in json.dumps(reply)
    assert error.value.code == "COLLECTION_NOT_FOUND"


@pytest.fixture
def restricted_summary(stored, tmp_path, monkeypatch):
    from granted_writer import grant_writer
    from test_collection_store_writer import CID, manifest_path, manifest_text

    from evermatter.collection_store import capability
    from evermatter.vocabulary import instances

    hidden = "55555555-5555-4555-8555-555555555555"
    manifest = manifest_path().replace("Work", "Fauna")
    overview = f"{Path(manifest).parent.as_posix()}/Summary/_summary.md"
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1},
    )
    # A summary's own path passes the connector floor, but the canonical manifest is withheld.
    govern(stored, manifest)
    principal = grant_writer(
        stored, tmp_path, monkeypatch, protected=["01ARZ3NDEKTSV4RRFFQ69G5FAV"],
        writable_paths=["Notes/**"], capture_paths=["Knowledge Base/Notes"],
        config_dir=tmp_path.parent,
    )("external")
    monkeypatch.setattr(instances, "configuration", lambda _root: None)
    text = (
        manifest_text().replace(CID, hidden).replace("title: Work", "title: Fauna")
        .replace(
            "strategy: markdown-items\n  source: Items\n", "strategy: sqlite\n  source: Summary\n",
        )
    )
    with store_thread(stored):
        call(stored, "record_memory", action="create", why="declare a census",
             manifest_path=manifest, manifest_text=text)
        call(stored, "record_memory", action="append", collection=hidden, why="complete a census",
             item={"title": "Quokka census", "count": 1})
        publish = projector.store_thread_runner(stored)
        publish(lambda writer: writer.reconcile_views(pending_only=True))
        assert read.page_exists(stored, overview)
        yield principal, overview, hidden


def test_restricted_history_drops_events_that_name_a_withheld_summary(
    stored, restricted_summary, monkeypatch,
):
    from test_collection_store_writer import manifest_path

    from evermatter.collection_store import history, preview
    from evermatter.governance import connector_boundary

    principal, _overview, hidden = restricted_summary
    server = runtime._SERVERS[stored.resolve()]

    def collect():
        writer = preview.bound_writer(stored)
        with writer.read_snapshot():
            operation = writer._operation
            manifest = operation.field_manifest(hidden)
            return history.agent_history(writer, manifest), operation.allows_history_path(ALPHA)

    with request_scope(principal):
        events, note_allowed = server.call(collect, read_only=True, wake_maintenance=False)

    assert events == {
        "status": "history_incomplete", "complete": False, "truncated": False, "events": [],
    }
    assert note_allowed
    folder = (Path(manifest_path()).parent / "Items").as_posix()
    former_path = f"{folder}/Former item.md"

    def owner_topology():
        writer = preview.bound_writer(stored)
        with writer.read_snapshot():
            operation = writer._operation
            return (
                operation.allows_history_path(folder), operation.allows_history_path(former_path),
                operation.allows_file(former_path),
            )

    with request_scope(owner_principal(surface="mcp")):
        topology = server.call(owner_topology, read_only=True, wake_maintenance=False)
        assert topology == (True, True, False)

    permits = connector_boundary.permits
    with monkeypatch.context() as connector:
        connector.setattr(
            connector_boundary, "permits",
            lambda root, path, who, **kwargs: path != folder and permits(root, path, who, **kwargs),
        )
        with request_scope(owner_principal(surface="mcp")):
            topology = server.call(owner_topology, read_only=True, wake_maintenance=False)
            assert topology == (False, True, False)


def test_restricted_summary_egress_withholds_the_owner_snapshot(stored, restricted_summary):
    from evermatter import get_page
    from evermatter.governance import egress

    principal, overview, _hidden = restricted_summary
    server = runtime._SERVERS[stored.resolve()]
    summary = get_page.get_page(stored, path=overview)
    note = get_page.get_page(stored, path=ALPHA)
    assert "Fauna: summary" in summary.content

    def release(page):
        assert egress.content_permits(stored, page.path, principal, snapshot=page.content.encode())
        return egress.annotate_page(
            stored, page.as_dict(), snapshot_content=page.content, include_raw=True,
        )

    with request_scope(principal):
        assert server.call(lambda: release(summary), read_only=True, wake_maintenance=False) is None
        ordinary = server.call(lambda: release(note), read_only=True, wake_maintenance=False)

    assert "The lighthouse keeper logs the tide" in ordinary["content"]


def test_restricted_current_state_skips_a_withheld_profile(stored, restricted_summary):
    from evermatter import working_set_state

    principal, overview, _hidden = restricted_summary
    server = runtime._SERVERS[stored.resolve()]
    # The summary has a metric and the ordinary profile has a title.
    anchors = (
        SimpleNamespace(kind="resource", path=overview),
        SimpleNamespace(kind="resource", path=ALPHA),
    )
    with request_scope(principal):
        entries = server.call(
            lambda: working_set_state.current_state_for(
                stored, anchors=anchors, state_fields=("metric", "title"),
            ),
            read_only=True, wake_maintenance=False,
        )

    assert [(entry["path"], entry["source"], entry["statement"]) for entry in entries] == [
        (ALPHA, "profile", "title: Alpha"),
    ]


@pytest.fixture
def inline_arm(monkeypatch):
    """Pin the switch's off arm before a later fixture starts the service."""
    worker_writes(monkeypatch, False)


def test_restricted_record_delta_keeps_a_withheld_projection_join(
    inline_arm, stored, restricted_summary
):
    """The off arm applies a Record write's delta inline, under its restricted caller. The S1
    drainer applies it as the owner (``due_state_queue``)."""
    from test_collection_store_writer import CID

    from evermatter import due_state

    principal, overview, _hidden = restricted_summary
    # A stale saved join still names the projection. A separate join has a readable ordinary page.
    family = "unreflected_outcomes"
    visible = {"due_since": "2026-03-01", "component": {"joined": [[ALPHA, "note"]]}}
    withheld = {"due_since": "2026-03-01", "component": {"joined": [[overview, "projection"]]}}
    due_state.save(stored, {
        "version": due_state.SCHEMA_VERSION,
        "categories": {family: {ALPHA: {"open": [visible]}, BETA: {"open": [withheld]}}},
    })

    def update(writer):
        with writer.read_snapshot():
            manifest = writer._operation.field_manifest(CID)
            due_state.apply_record_write_delta(
                stored, manifest, path=f"{Path(manifest.path).parent.as_posix()}/Items/Current.md",
                key="current", values={"title": "Current"},
            )

    with request_scope(principal):
        projector.store_thread_runner(stored)(update)

    assert due_state.load(stored)["categories"][family] == {
        ALPHA: {"open": [visible]}, BETA: {"open": [withheld]},
    }


def test_a_stored_note_named_with_fullwidth_brackets_takes_an_observation(stored: Path) -> None:
    rel = f"{NOTES}/Insights/検索の気づき（RRF）.md"
    body = (
        "---\ntitle: 検索の気づき（RRF）\ntype: insight\nstatus: active\n---\n# 検索の気づき（RRF）\n\n"
        "## Observations\n\n- [finding] The fused rank held.\n"
    ).encode()
    with store_thread(stored):
        commit(stored, puts=(write.PagePut(rel, body),))
        assert call(stored, "read_memory", path=rel)
        preview = call(
            stored, "observe_memory", path=rel, operation="validate", category="finding",
            content="The fused rank held on a second corpus.",
        )
    assert preview


def test_a_save_that_outlasts_its_caller_settles_its_receipt_with_the_save_outcome(stored, monkeypatch):
    """Defect: the receipt of a saved observation read as the text of an internal object instead of the saved page
    and its hash, because the store's request returned its leaf's result where only the caller's worker projects it."""
    from test_collection_store_s1_gate import _until

    from evermatter import request_budget, write_intake

    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "300")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "1000")
    with store_thread(stored):
        page = call(stored, "remember", **QUOKKA)["path"]
        release, commit = threading.Event(), write.commit

        def held(*arguments, **keywords):
            assert release.wait(30)
            return commit(*arguments, **keywords)

        monkeypatch.setattr(write, "commit", held)
        write_intake.start(stored)
        try:
            token = request_budget.set_current(
                request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + 4.0))
            try:
                receipt = call(stored, "observe_memory", path=page, operation="add", category="rule",
                               content="Count them yearly.", idempotency_key="observe-after-the-caller-left")
            finally:
                request_budget.reset_current(token)
            assert receipt["user_summary"].startswith("Not confirmed yet:")
            release.set()
            ref = receipt["queued_write"]["ref"]
            _until(lambda: write_intake.read(stored, ref=ref)["queued_write"]["state"] == "applied", seconds=30)
            outcome = write_intake.read(stored, ref=ref)["queued_write"]["outcome"]
        finally:
            release.set()
            write_intake.stop(stored)
    assert outcome["path"] == page
    assert outcome["after_hash"] and outcome["unit_ref"].startswith("evermatter://")
    assert "_WorkerTerminal" not in json.dumps(outcome)


@pytest.fixture
def queued_fern(stored, monkeypatch):
    """A served store that holds one fern page, whose saves queue behind a busy boundary until `resume` is set."""
    from test_write_intake import _Hold
    from test_write_intake_page_identity import _FIRST_ID, _PAGE, _TITLE, _note

    from evermatter import write_intake

    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.3")

    def draft(title, identity):
        return _note(title, identity).replace("type: insight\n", "type: insight\nstatus: draft\n").encode()

    @contextmanager
    def busy():
        with monkeypatch.context() as held:
            held.setattr(get_manager(), "_mutation_timeout_seconds", 0.15)
            with _Hold(get_manager(), stored):
                yield

    claim = write_intake._claim_head
    resume = threading.Event()
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: claim(root) if resume.is_set() else 0.05)
    with store_thread(stored):
        commit(stored, puts=(write.PagePut(_PAGE, draft(_TITLE, _FIRST_ID)),))
        write_intake.start(stored)
        try:
            assert semantic_contract.publish_store_corpus(stored)  # as a start does
            yield SimpleNamespace(root=stored, draft=draft, busy=busy, resume=resume)
        finally:
            resume.set()
            write_intake.stop(stored)


@pytest.mark.parametrize("saved_since", [False, True], ids=["", "after-another-save"])
@pytest.mark.parametrize("by_title", [False, True], ids=["path", "title"])
def test_a_queued_edit_whose_name_moved_is_refused_in_store_mode(queued_fern, by_title, saved_since):
    from test_write_intake_page_identity import (
        _EDIT,
        _FIRST_ID,
        _MOVED,
        _PAGE,
        _SECOND_ID,
        _TITLE,
        _terminal,
    )

    from evermatter.write_intake_bound_target import MOVED_CODE

    root, draft = queued_fern.root, queued_fern.draft
    if saved_since:
        call(root, "remember", **QUOKKA)
    with queued_fern.busy():
        arguments = {**_EDIT, "path": _TITLE if by_title else _PAGE}
        queued = call(root, "edit_memory", **arguments, idempotency_key="queued-fern")["queued_write"]
    replacement, moved = draft(_TITLE, _SECOND_ID), draft("Fern watering", _FIRST_ID)
    commit(root, puts=(write.PagePut(_PAGE, replacement), write.PagePut(_MOVED, moved)))
    queued_fern.resume.set()
    row = _terminal(root, queued["ref"])
    assert (row["state"], row["error"]["code"]) == ("failed", MOVED_CODE), row
    with read.snapshot(root) as view:
        assert (view.page(_PAGE).body, view.page(_MOVED).body) == (replacement, moved)


@pytest.mark.parametrize("by_title", [False, True], ids=["path", "title"])
def test_a_queued_supersede_whose_name_moved_is_refused_in_store_mode(queued_fern, by_title):
    from test_write_intake_page_identity import (
        _FIRST_ID,
        _MOVED,
        _PAGE,
        _SECOND_ID,
        _SUPERSEDE,
        _TITLE,
        _terminal,
    )

    from evermatter.write_intake_bound_target import MOVED_CODE

    root, draft = queued_fern.root, queued_fern.draft
    with queued_fern.busy():
        arguments = {**_SUPERSEDE, "old_path": _TITLE if by_title else _PAGE}
        queued = call(root, "replace_memory", **arguments, idempotency_key="queued-supersede")["queued_write"]
    other, older = draft(_TITLE, _SECOND_ID), draft("Fern watering", _FIRST_ID)
    commit(root, puts=(write.PagePut(_PAGE, other), write.PagePut(_MOVED, older)))
    queued_fern.resume.set()
    row = _terminal(root, queued["ref"])
    assert (row["state"], row["error"]["code"]) == ("failed", MOVED_CODE), row
    with read.snapshot(root) as view:
        assert (view.page(_PAGE).body, view.page(_MOVED).body) == (other, older)


def test_a_queued_supersede_by_title_never_replaces_a_second_page_in_store_mode(queued_fern):
    from test_write_intake_page_identity import (
        _MOVED,
        _PAGE,
        _SECOND_ID,
        _SUPERSEDE,
        _TITLE,
        _terminal,
    )

    root, draft = queued_fern.root, queued_fern.draft
    second = draft(_TITLE, _SECOND_ID)
    with queued_fern.busy():
        queued = call(root, "replace_memory", **_SUPERSEDE, idempotency_key="queued-supersede")["queued_write"]
    commit(root, puts=(write.PagePut(_MOVED, second),))
    queued_fern.resume.set()
    row = _terminal(root, queued["ref"])
    assert (row["state"], row["error"]["code"]) == ("failed", "AMBIGUOUS_REFERENCE"), row
    with read.snapshot(root) as view:
        assert view.page(_MOVED).body == second
        assert b"status: superseded" not in view.page(_PAGE).body


def test_saves_that_queue_together_are_all_bound_in_store_mode(queued_fern, monkeypatch):
    from test_write_intake_page_identity import _EDIT, _FIRST_ID, bound_pages, send_together

    from evermatter import memory_refs, write_intake_bound_target

    root = queued_fern.root
    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 30.0)
    monkeypatch.setattr(write_intake_bound_target, "_READ_SECONDS", 30.0)
    with queued_fern.busy():
        send_together(12, lambda number: call(
            root, "edit_memory", **{**_EDIT, "why": f"Mark rule {number}"}, idempotency_key=f"queued-fern-{number}"))
    assert bound_pages(root) == [{"path": memory_refs.memory_ref(_FIRST_ID)}] * 12


def test_an_edit_behind_a_queued_page_of_the_same_title_is_refused_as_ambiguous_in_store_mode(queued_fern):
    from test_write_intake_page_identity import _EDIT, _TAG, _TITLE, _terminal

    root = queued_fern.root
    with queued_fern.busy():
        ahead = call(root, "remember", **{**QUOKKA, "title": _TITLE, "slug": "fern-care-new"}, idempotency_key="ahead")
        edited = call(root, "edit_memory", **_EDIT, idempotency_key="queued-fern")
    queued_fern.resume.set()
    row = _terminal(root, ahead["queued_write"]["ref"])
    assert row["state"] == "applied", row
    row = _terminal(root, edited["queued_write"]["ref"])
    rows = store_rows(root, "SELECT path, body FROM store_pages WHERE path LIKE '%/Insights/%'")
    tagged = [path for path, body in rows if _TAG.encode() in bytes(body)]
    assert (row["state"], row["error"]["code"], tagged) == ("failed", "AMBIGUOUS_REFERENCE", []), row


def test_an_edit_queued_behind_a_replace_lands_on_the_successor_in_store_mode(queued_fern):
    from test_write_intake_page_identity import _EDIT, _PAGE, _TAG, _TITLE, _terminal

    root = queued_fern.root
    with queued_fern.busy():
        replaced = call(
            root, "replace_memory", old_path=_TITLE, title=_TITLE, idempotency_key="queued-replace",
            content="# Fern care\n\n## Observations\n\n- [operating constraint] Keep the soil moist.\n",
        )["queued_write"]
        edited = call(root, "edit_memory", **_EDIT, idempotency_key="queued-fern")["queued_write"]
    queued_fern.resume.set()
    row = _terminal(root, replaced["ref"])
    assert row["state"] == "applied", row
    row = _terminal(root, edited["ref"])
    assert row["state"] == "applied", row
    rows = store_rows(root, "SELECT path, body FROM store_pages WHERE path LIKE '%/Insights/%'")
    tagged = [path for path, body in rows if _TAG.encode() in bytes(body)]
    assert len(tagged) == 1 and tagged[0] != _PAGE, tagged


#: A page of a live type and status, so its save takes the full review of a new page.
REVIEWED_CENSUS = {
    "title": "Quokka recount", "status": "active", "note_type": "insight",
    "content": "# Quokka recount\n\n## Claim\n\nThe quokka population grew.\n",
    "relation_disposition": "reviewed_none", "relation_review_reason": "a finding that stands alone",
}


@contextmanager
def unknown_commit_of_the_new_page(monkeypatch, before=lambda: None):
    """The commit of the next page saves its rows and then says that nobody can tell, as after a failed sync whose
    rows the next start can find. It yields the refusals that leave the full review of the page."""
    from evermatter import relation_review

    commit, review, left = write.commit, relation_review.commit_prepared_creation_draft, []

    def unknown(writer, change, **options):
        before()
        commit(writer, change, **{**options, "committed": None})
        raise writer_lease.CommitUnconfirmed()

    def reviewed(*args, **options):
        try:
            return review(*args, **options)
        except Exception as error:
            left.append(type(error).__name__)
            raise

    with monkeypatch.context() as patched:
        patched.setattr(write, "commit", unknown)
        patched.setattr(relation_review, "commit_prepared_creation_draft", reviewed)
        yield left


def recounts(root):
    return [path for path, in store_rows(root, "SELECT path FROM store_pages WHERE path LIKE ?", "%Quokka recount%")]


def test_a_resend_of_a_new_page_with_an_unknown_commit_names_the_possible_second_copy(stored, monkeypatch):
    """Defect: the review of a new page turned the unknown outcome of its commit into an ordinary refusal. That freed
    the save's claim, so the same call sent again made a second page and said nothing of the first."""
    from evermatter.write_intake_settle import second_copy

    worker_writes(monkeypatch)

    def save():
        return call(stored, "remember", **REVIEWED_CENSUS, idempotency_key="one-recount")

    with store_thread(stored):
        with unknown_commit_of_the_new_page(monkeypatch) as left, pytest.raises(OpError) as refused:
            save()
        first = recounts(stored)
        again = save()
    assert left == ["CommitUnconfirmed"]
    assert (refused.value.code, refused.value.details["committed"]) == ("MUTATION_OUTCOME_UNKNOWN", None)
    assert len(first) == 1, "the page is there although nobody could tell"
    # A person who sends it again accepts the risk of a second copy, and the reply has to name that risk.
    assert second_copy(REVIEWED_CENSUS["title"]) in again["user_summary"], again


def test_a_queued_new_page_with_an_unknown_commit_is_never_called_unsaved(stored, monkeypatch):
    """Defect: the queue stored the same outcome as a refusal that wrote nothing, for a page that can be there."""
    from test_collection_store_s1_gate import _until

    from evermatter import request_budget, write_intake

    worker_writes(monkeypatch)
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "300")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "1000")
    release = threading.Event()

    def held():
        assert release.wait(30)

    with store_thread(stored), unknown_commit_of_the_new_page(monkeypatch, held) as left:
        write_intake.start(stored)
        try:
            token = request_budget.set_current(
                request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + 4.0))
            try:
                receipt = call(stored, "remember", **REVIEWED_CENSUS, idempotency_key="queued-recount")
            finally:
                request_budget.reset_current(token)
            release.set()
            ref = receipt["queued_write"]["ref"]

            def settled():
                return write_intake.read(stored, ref=ref)["queued_write"]

            _until(lambda: settled()["state"] in ("applied", "failed"), seconds=60)
            queued = settled()
        finally:
            release.set()
            write_intake.stop(stored)
    assert left[:1] == ["CommitUnconfirmed"]
    assert len(recounts(stored)) == 1
    assert '"committed": false' not in json.dumps(queued), queued
    assert queued["state"] == "applied" or "UNKNOWN" in json.dumps(queued), queued
