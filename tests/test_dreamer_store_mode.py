"""The dreamer in store mode: its changes and signatures come from the store.

The file registry is neither seeded nor fed in store mode, so no test here touches it, except to
show that a registry that looks live is not trusted. The commits, the derivation, the projector and
the importer are the real ones, on this thread's store writer.
"""

from __future__ import annotations

import time
from contextlib import closing
from pathlib import Path

import dreamer_fixture as fx
import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_projector import commit, projecting, rows, stored, writer  # noqa: F401

from evermatter import (
    deferred_index,
    dreamer,
    dreamer_delta,
    dreamer_families,
    dreamer_store,
    foreground_activity,
    freshness,
    graph_drain,
    relation_queue,
    review_pass,
    semantic_contract,
    sensed_model,
    upkeep,
)
from evermatter.audit import AuditFinding
from evermatter.vault_store import derivation, derive, importer, read, write

NOTES = "Knowledge Base/Notes"
NEW = f"{NOTES}/Gamma.md"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    freshness.clear()
    dreamer.reset_for_tests()
    dreamer_store.clear_reader_memo()
    yield
    dreamer.reset_for_tests()
    dreamer_store.clear_reader_memo()
    freshness.clear()


@pytest.fixture
def sidecar(stored):  # noqa: F811
    store = dreamer_store.DreamerStore(stored)
    with closing(store.connect()) as conn:
        yield store, conn


def body(text: str) -> bytes:
    return f"---\ntitle: Page\ntype: note\n---\n# Page\n\n{text}\n".encode()


def save(root: Path, store_writer, rel: str, text: str) -> None:
    commit(store_writer, puts=(write.PagePut(rel, body(text)),))
    derivation.drain(root, store_writer)


def queued(sidecar, root: Path, limit: int = 1000) -> dreamer_delta.Work:
    store, conn = sidecar
    with store.write(conn):
        return dreamer_delta.next_paths(store, conn, root, limit=limit)


def process(sidecar, root: Path, work: dreamer_delta.Work) -> list[str]:
    store, conn = sidecar
    for rel in work.paths:
        with store.write(conn):
            dreamer_delta.mark_processed(store, conn, root, rel)
    with store.write(conn):
        dreamer_delta.advance_if_drained(store, conn)
    return work.paths


def drain(sidecar, root: Path) -> list[str]:
    return process(sidecar, root, queued(sidecar, root))


def log_too_long(monkeypatch) -> None:
    """More changes than one read of the audit log takes."""
    real = read.StoreSnapshot.pages_changed_since
    monkeypatch.setattr(
        read.StoreSnapshot, "pages_changed_since", lambda view, point: real(view, point, rows=0)
    )


@pytest.mark.parametrize("full_diff", [False, True], ids=["log", "diff"])
def test_a_write_a_delete_and_a_move_are_each_processed_once(
    stored, writer, sidecar, monkeypatch, full_diff  # noqa: F811
):
    first = queued(sidecar, stored)
    assert first.reseeding and {ALPHA, BETA} <= set(first.paths)
    process(sidecar, stored, first)
    assert drain(sidecar, stored) == []
    if full_diff:
        log_too_long(monkeypatch)

    commit(writer, puts=(write.PagePut(NEW, body("New.")), write.PagePut(ALPHA, body("Edited."))))
    assert drain(sidecar, stored) == [ALPHA, NEW]
    moved = f"{NOTES}/Delta.md"
    commit(writer, moves=(write.PageMove(NEW, moved),))
    work = queued(sidecar, stored)
    assert process(sidecar, stored, work) == [moved, NEW] and not work.reseeding
    commit(writer, deletes=(write.PageDelete(moved),))
    assert drain(sidecar, stored) == [moved]
    assert drain(sidecar, stored) == []
    store, conn = sidecar
    assert not dreamer_delta.has_work(store, conn, stored)
    assert not {NEW, moved} & set(store.seen_map(conn))


def test_an_outside_import_is_processed(stored, writer, sidecar):  # noqa: F811
    drain(sidecar, stored)
    (stored / ALPHA).write_bytes(body("Edited in another program."))
    importer.Importer(stored, run=lambda work: work(writer)).import_paths([ALPHA])
    assert drain(sidecar, stored) == [ALPHA]


def test_a_restart_resumes_from_the_recorded_point(stored, writer, sidecar):  # noqa: F811
    drain(sidecar, stored)
    commit(writer, puts=(write.PagePut(NEW, body("Written while the worker was away.")),))
    store = dreamer_store.DreamerStore(stored)
    with closing(store.connect()) as conn:
        work = queued((store, conn), stored)
    assert work.paths == [NEW] and not work.reseeding


def test_a_checkpoint_past_the_log_leads_to_the_diff(stored, writer, sidecar):  # noqa: F811
    """A store restored from a copy keeps its id, and its log ends before the checkpoint."""
    drain(sidecar, stored)
    store, conn = sidecar
    ahead = dreamer_delta.checkpoint(store, conn)
    with store.write(conn):
        store.set_meta(conn, "checkpoint", [ahead.instance_id, ahead.generation + 50, None])
    commit(writer, puts=(write.PagePut(NEW, body("New.")),))
    work = queued(sidecar, stored)
    assert process(sidecar, stored, work) == [NEW] and not work.reseeding
    assert dreamer_delta.checkpoint(store, conn).generation < ahead.generation + 50


@pytest.mark.parametrize("instance", ["store:other:other", "0123456789abcdef"])
def test_another_source_queues_every_page_once(stored, sidecar, instance):  # noqa: F811
    everything = drain(sidecar, stored)
    store, conn = sidecar
    with store.write(conn):
        store.set_meta(conn, "checkpoint", [instance, 1, None])
    work = queued(sidecar, stored)
    assert work.reseeding and sorted(work.paths) == sorted(everything)
    process(sidecar, stored, work)
    assert drain(sidecar, stored) == []


@pytest.mark.parametrize("checkpointed", [True, False])
def test_file_mode_signatures_drain_once_as_a_reseed(stored, sidecar, checkpointed):  # noqa: F811
    store, conn = sidecar
    with store.write(conn):
        for rel in (ALPHA, BETA, f"{NOTES}/Gone.md"):
            store.seen_set(conn, rel, (1, 2, 3))
        if checkpointed:
            store.set_meta(conn, "checkpoint", ["0123456789abcdef", 4, [1, 2, "digest"]])
    work = queued(sidecar, stored)
    assert work.reseeding and {ALPHA, BETA, f"{NOTES}/Gone.md"} <= set(work.paths)
    process(sidecar, stored, work)
    assert drain(sidecar, stored) == []
    assert all(sig.startswith("sha256:") for sig in store.seen_map(conn).values())


def test_a_queue_left_by_file_mode_is_read_again_from_the_store(stored, sidecar):  # noqa: F811
    store, conn = sidecar
    with store.write(conn):
        store.pending_add(conn, [BETA])
        store.set_meta(conn, "pending_checkpoint", ["0123456789abcdef", 4, None])
    work = queued(sidecar, stored)
    assert work.reseeding and {ALPHA, BETA} <= set(work.paths)
    process(sidecar, stored, work)
    assert drain(sidecar, stored) == []


def test_a_projector_pass_neither_requeues_a_page_nor_ages_its_evidence(
    stored, writer, sidecar, projecting  # noqa: F811
):
    save(stored, writer, ALPHA, "Edited.")
    drain(sidecar, stored)
    store, conn = sidecar
    evidence = {"evidence": [{"path": ALPHA, "sig": store.seen_get(conn, ALPHA)}]}
    before = dreamer_delta.page_states(stored, [ALPHA])[ALPHA]
    time.sleep(0.01)
    projecting.run_pass()

    after = dreamer_delta.page_states(stored, [ALPHA])[ALPHA]
    assert after.mtime_ns != before.mtime_ns, "the projector recorded the file's own time"
    assert not dreamer_delta.has_work(store, conn, stored)
    assert drain(sidecar, stored) == []
    assert upkeep._signatures_live(stored, evidence) == (True, after.mtime_ns / 1e9)
    assert sensed_model._live_sig(stored, ALPHA) == store.seen_get(conn, ALPHA)
    commit(writer, puts=(write.PagePut(ALPHA, body("Edited again.")),))
    assert upkeep._signatures_live(stored, evidence)[0] is False


def test_an_unreadable_store_gives_no_position_and_reads_no_page_as_gone(
    stored, sidecar, monkeypatch  # noqa: F811
):
    drain(sidecar, stored)

    def unreadable(*_args, **_kwargs):
        raise OSError("the store cannot be read")

    monkeypatch.setattr(read, "snapshot", unreadable)
    assert dreamer_delta.position(stored) is None
    assert queued(sidecar, stored).waiting == "freshness_unavailable"
    assert dreamer.gather_signals(stored).freshness_live is False
    with pytest.raises(OSError):
        dreamer_delta.live_signature(stored, ALPHA)


@pytest.fixture
def seen_pages(monkeypatch):
    """The pages that the one test family is given, in order."""
    pages: list[str] = []
    family = dreamer_families.Family(
        name="recorder",
        kinds=(),
        on_page=lambda _ctx, rel: pages.append(rel),
        on_delete=lambda _ctx, rel: pages.append(rel),
        revalidate=lambda _ctx, _row: None,
    )
    monkeypatch.setattr(dreamer_families, "REGISTRY", [family])
    return pages


def run(root: Path) -> list[dreamer.TickResult]:
    results = []
    while not results or results[-1].stop_reason in {"pages", "cpu", "wall"}:
        results.append(dreamer.run_once(root))
    return results


def test_a_pending_derivation_holds_its_page(
    stored, writer, seen_pages, monkeypatch  # noqa: F811
):
    run(stored)
    seen_pages.clear()
    with monkeypatch.context() as busy:
        # The commit's own derivation slice reached nothing, as beside a backlog.
        busy.setattr(derivation, "drain", lambda *_args, **_kwargs: derivation.Drained(cut=True))
        commit(writer, puts=(write.PagePut(NEW, body("New.")),))
    with read.snapshot(stored) as view:
        assert derivation.pending_paths(view.connection, [NEW]) == {NEW}
    assert graph_drain.debt_pending(stored) is True
    held = dreamer.run_once(stored)
    assert (held.processed, held.waiting) == ((), "derivation_pending")
    assert dreamer.status()["waiting_reason"] == "derivation_pending"

    derivation.drain(stored, writer)
    assert graph_drain.debt_pending(stored) is False
    assert dreamer.run_once(stored).processed == (NEW,)
    assert seen_pages == [NEW]


def test_a_change_during_a_reseed_goes_first_also_when_it_waited_for_its_derivation(
    stored, writer, seen_pages, monkeypatch  # noqa: F811
):
    """Fails when a changed page is processed only after the backlog, or falls behind it while its rows are due."""
    one = dreamer.Budget(pages=1, cpu=600.0, wall=600.0)
    assert len(dreamer.run_once(stored, budget=one).processed) == 1
    store = dreamer_store.DreamerStore(stored)
    with closing(store.connect()) as conn:
        assert store.pending_count(conn) > 1 and store.get_meta(conn, "reseeding")
    with monkeypatch.context() as busy:
        busy.setattr(derivation, "drain", lambda *_args, **_kwargs: derivation.Drained(cut=True))
        commit(writer, puts=(write.PagePut(NEW, body("New.")),))
    held = dreamer.run_once(stored, budget=one)
    assert (held.processed, held.waiting) == ((), "derivation_pending")
    derivation.drain(stored, writer)
    assert dreamer.run_once(stored, budget=one).processed == (NEW,)


def test_a_failed_derivation_holds_only_its_own_page(
    stored, writer, seen_pages, monkeypatch  # noqa: F811
):
    # A retry that comes due while the test runs would derive the page and end its hold.
    monkeypatch.setattr(derivation, "RETRY_SECONDS", 300.0)
    run(stored)
    seen_pages.clear()
    with monkeypatch.context() as broken:

        def fails(*_args, **_kwargs):
            raise RuntimeError("this page cannot be derived")

        broken.setattr(derive, "derive_paths", fails)
        save(stored, writer, NEW, "New.")
    assert [code for (code,) in rows(stored, "SELECT failed_code FROM store_derivation_queue")] == [
        derivation.FAILED
    ]
    assert graph_drain.debt_pending(stored) is False
    assert dreamer.run_once(stored).waiting == "derivation_pending"

    # The held page stays in the queue, and a later change is still found.
    save(stored, writer, ALPHA, "Edited.")
    assert dreamer.run_once(stored).processed == (ALPHA,)
    assert seen_pages == [ALPHA]
    store = dreamer_store.DreamerStore(stored)
    with closing(store.connect()) as conn:
        assert store.pending_next(conn, 10) == [NEW]
        committed = dreamer_delta.checkpoint(store, conn)
        assert committed.generation < dreamer_delta.position(stored).generation


def test_a_page_whose_derivation_keeps_failing_is_no_standstill(
    stored, writer, monkeypatch  # noqa: F811
):
    """Fails when one damaged page makes every later upkeep review say that upkeep stands still, or when a hold
    of every page beside it no longer does."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(foreground_activity, "idle_seconds", lambda _vault: 3600.0)
    monkeypatch.setattr(dreamer, "_run", lambda _vault, stop: stop.wait(60))
    hours, clock = [0.0], dreamer.Clock
    monkeypatch.setattr(dreamer, "Clock", lambda: clock(
        time=lambda: time.time() + hours[0] * 3600.0, monotonic=lambda: time.monotonic() + hours[0] * 3600.0,
    ))
    graph_missing = [False]

    def reads_the_graph(_ctx, _rel) -> None:
        if graph_missing[0]:
            raise dreamer_families.Deferred("graph_unavailable")

    monkeypatch.setattr(dreamer_families, "REGISTRY", [dreamer_families.Family(
        name="recorder", kinds=(), on_page=reads_the_graph, on_delete=reads_the_graph, revalidate=lambda *_args: None,
    )])
    ample = dreamer.Budget(wall=600.0, cpu=600.0)  # a loaded machine ends no tick early here
    dreamer.start(stored)
    while dreamer.run_once(stored, budget=ample).stop_reason == "pages":
        pass
    with monkeypatch.context() as broken:

        def fails(*_args, **_kwargs):
            raise RuntimeError("this page cannot be derived")

        broken.setattr(derive, "derive_paths", fails)
        save(stored, writer, NEW, "New.")

    for hour in (1.0, 2.0, 3.0):
        hours[0] = hour
        tick = dreamer.run_once(stored, budget=ample)
        assert (tick.stop_reason, tick.waiting) == ("deferred", "derivation_pending")
        assert dreamer.failure() is None
    assert "waiting" not in upkeep.review(stored)
    # The page stays visible where a held page is reported.
    assert dreamer.status(stored)["sidecar"]["waiting_reason"] == "derivation_pending"

    graph_missing[0] = True
    save(stored, writer, ALPHA, "Edited.")
    for hour in (4.0, 5.0):
        hours[0] = hour
        assert dreamer.run_once(stored, budget=ample).processed == ()
    assert dreamer.failure() is not None
    assert "Background upkeep has made no progress since" in upkeep.review(stored)["waiting"]["message"]


def test_a_derivation_that_reaches_no_page_is_a_standstill(stored, writer, monkeypatch):  # noqa: F811
    """Fails when upkeep reports itself well while every edited page waits for a derivation that never comes."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(foreground_activity, "idle_seconds", lambda _vault: 3600.0)
    monkeypatch.setattr(dreamer, "_run", lambda _vault, stop: stop.wait(60))
    hours, clock = [0.0], dreamer.Clock
    monkeypatch.setattr(dreamer, "Clock", lambda: clock(
        time=lambda: time.time() + hours[0] * 3600.0, monotonic=lambda: time.monotonic() + hours[0] * 3600.0,
    ))
    ample = dreamer.Budget(wall=600.0, cpu=600.0)
    dreamer.start(stored)
    while dreamer.run_once(stored, budget=ample).stop_reason == "pages":
        pass
    monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: derivation.Drained(cut=True))
    commit(writer, puts=(write.PagePut(NEW, body("New.")),))

    for hour in (1.0, 2.0, 3.0):
        hours[0] = hour
        assert dreamer.run_once(stored, budget=ample).waiting == "derivation_pending"
    assert dreamer.failure() is not None
    # A search reads the rows that these pages wait for, so the notice must not call recall unaffected.
    assert "recall may miss recent changes" in upkeep.review(stored)["waiting"]["message"]


def test_file_modes_graph_receipt_is_no_debt_in_store_mode(stored):  # noqa: F811
    deferred_index.add_graph(stored, [ALPHA])
    assert deferred_index.graph_queue_pending(stored)
    assert graph_drain.debt_pending(stored) is False


def test_a_stale_review_pass_drops_a_deleted_page_and_names_an_edited_one(
    stored, writer, monkeypatch  # noqa: F811
):
    from types import SimpleNamespace

    from evermatter import activation

    findings = [
        AuditFinding(category="broken_wikilink", severity="warn", path=rel, detail="planted")
        for rel in (ALPHA, BETA)
    ]
    monkeypatch.setattr(
        activation, "scan", lambda _root: SimpleNamespace(findings=findings, coverage=None)
    )
    key = (review_pass._canonical(stored), review_pass.ACTIVATION)
    held = review_pass._compute(review_pass._Worker(stored), key, review_pass._generation(stored))
    commit(writer, puts=(write.PagePut(ALPHA, body("Edited.")),))
    commit(writer, deletes=(write.PageDelete(BETA),))

    view = review_pass._view(stored, key, held, None, review_pass._generation(stored))
    assert [finding.path for finding in view.findings] == [ALPHA]
    assert view.changed == {ALPHA}


def test_a_page_with_an_id_gets_its_link_proposal(stored, writer, monkeypatch):  # noqa: F811
    """Such a page needs the resident corpus, which names its id: it waits for the warm-up, and then gets its link."""
    # The suite turns this cache off; a service runs with it.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    semantic_contract.reset_corpus_context_cache()
    pages = {
        fx.SOURCE_ONE: fx.source("Field report one"),
        fx.ENTITY: fx.with_id(fx.entity(), fx.ENTITY),
        **{
            rel: fx.with_id(
                fx.insight(
                    title,
                    sources=["field-report-one"],
                    updated="2026-05-01",
                    links="See [[Notes/Entities/orbit-pump]].",
                ),
                rel,
            )
            for rel, title in (
                (fx.CAVITATION, "Pump cavitation"),
                (fx.INLET, "Pump inlet pressure"),
            )
        },
    }
    for rel, text in pages.items():
        commit(writer, puts=(write.PagePut(rel, text.encode()),))
    derivation.drain(stored, writer)

    assert run(stored)[-1].stop_reason == "deferred"
    semantic_contract.warm_corpus_context(stored)
    assert run(stored)[-1].stop_reason in {"drained", "idle"}

    store = dreamer_store.DreamerStore(stored)
    with closing(store.connect()) as conn:
        links = [row for row in store.open_candidates(conn) if row["kind"] == dreamer_families.LINK_KIND]
    assert {row["subject_path"] for row in links} == {fx.CAVITATION, fx.INLET}
    # The review of the item finds the same proposal, so the agent can act on it.
    resolved = relation_queue.resolve_candidate(
        stored, links[0]["ref"], source_path=links[0]["subject_path"]
    )
    assert resolved.fingerprint == links[0]["fingerprint"]


def test_the_link_resolver_is_kept_until_a_name_or_a_title_changes(stored, writer, sidecar):  # noqa: F811
    """Fails when each page builds the maps of the whole vault again, or when a new title is not found."""
    store, conn = sidecar
    shared: dict = {}

    def resolver():
        ctx = dreamer_families.Context(vault_root=stored, store=store, conn=conn, now=time.time(), shared=shared)
        try:
            return ctx.resolver()
        finally:
            ctx.close()

    def titled(title: str) -> bytes:
        return body("Text.").replace(b"title: Page", f"title: {title}".encode())

    commit(writer, puts=(write.PagePut(NEW, titled("First name")),))
    derivation.drain(stored, writer)
    first = resolver()
    first.folder_memo["a read of the vault"] = object()
    commit(writer, puts=(write.PagePut(NEW, titled("First name") + b"\nMore text.\n"),))
    derivation.drain(stored, writer)
    assert resolver() is first, "a page's text changes no name"
    assert first.folder_memo == {}, "what it read beside the names is read again"

    commit(writer, puts=(write.PagePut(NEW, titled("Second name")),))
    derivation.drain(stored, writer)
    second = resolver()
    assert second is not first
    assert "second name" in second.titles and "first name" not in second.titles



def test_ticks_share_the_link_resolver_and_an_idle_worker_drops_it(
    stored, writer, monkeypatch  # noqa: F811
):
    """Fails when a tick does not hand the resolver to the next one, or when it is kept with nothing left to do."""
    used = []

    def on_page(ctx, _rel) -> None:
        used.append(ctx.resolver())

    monkeypatch.setattr(dreamer_families, "REGISTRY", [dreamer_families.Family(
        name="recorder", kinds=(), on_page=on_page, on_delete=on_page, revalidate=lambda *_args: None,
    )])
    one = dreamer.Budget(pages=1, cpu=600.0, wall=600.0)
    while dreamer.run_once(stored, budget=one).processed:
        pass
    assert len(used) > 1 and all(item is used[0] for item in used)
    assert dreamer._RESOLVER == {}


def test_one_page_is_processed_at_one_revision(stored, writer, monkeypatch):  # noqa: F811
    """Each family read opened a reader of its own, so a page cost dozens of them."""
    run(stored)
    save(stored, writer, NEW, "New.")
    real = dreamer_families.process_page
    seen = []

    def process(ctx, rel, **kwargs):
        with read.snapshot(stored) as first, read.snapshot(stored) as second:
            seen.append((rel, first is second))
        return real(ctx, rel, **kwargs)

    monkeypatch.setattr(dreamer_families, "process_page", process)
    run(stored)
    assert (NEW, True) in seen and all(joined for _rel, joined in seen)
