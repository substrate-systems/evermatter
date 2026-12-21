"""Writer resolver snapshots can borrow a proven warm semantic corpus."""

from __future__ import annotations

import dataclasses
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

from evermatter import (
    call_spans,
    find,
    foreground_priority,
    freshness,
    page_names,
    request_budget,
    semantic_contract,
    vault,
)
from evermatter.vault import WikilinkResolver


def _page(title: str, body: str = "") -> str:
    return (
        "---\n"
        f"title: {title}\n"
        "type: insight\n"
        "status: active\n"
        "project: atlas\n"
        "---\n\n"
        f"{body}\n"
    )


@pytest.fixture(autouse=True)
def _clean_process_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    find.clear_cache()
    freshness.clear()
    semantic_contract.reset_corpus_context_cache()
    yield
    find.clear_cache()
    freshness.clear()
    semantic_contract.reset_corpus_context_cache()


@pytest.fixture()
def warm_corpus(tmp_path: Path) -> Path:
    notes = tmp_path / "Knowledge Base" / "Notes" / "Insights"
    notes.mkdir(parents=True)
    (notes / "alpha.md").write_text(_page("Alpha", "[[Beta]]"), encoding="utf-8")
    (notes / "beta.md").write_text(_page("Beta"), encoding="utf-8")
    records = tmp_path / "Knowledge Base" / "Records"
    records.mkdir()
    (records / "record.md").write_text(_page("Record page"), encoding="utf-8")
    freshness.seed(
        tmp_path,
        "vault",
        ((str(path), freshness.stat_signature(path)) for path in vault.walk_vault_md(tmp_path)),
    )
    semantic_contract.build_corpus_context(tmp_path)
    return tmp_path


@pytest.mark.parametrize("watched", [True, False])
def test_title_reads_leave_file_membership_checks_to_the_worker(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch, watched: bool,
) -> None:
    """A warm corpus used to make each title read walk every path and rebuild the maps."""
    if not watched:
        freshness.clear()
    walks = []
    walk = vault.walk_vault_md

    def observe(*args, **kwargs):
        walks.append(threading.current_thread())
        return walk(*args, **kwargs)

    monkeypatch.setattr(vault, "walk_vault_md", observe)
    path = "Knowledge Base/Notes/Insights/alpha.md"
    with request_budget.bound_to(None):
        assert page_names.resolve_page(warm_corpus, "Alpha") == path
    if not watched:
        # A previous build alone cannot certify a later request when no watcher sees the edit.
        (warm_corpus / path).write_text(_page("Revised"), encoding="utf-8")
    with request_budget.bound_to(None):
        assert page_names.resolve_page(warm_corpus, "Alpha" if watched else "Revised") == path
    assert threading.current_thread() not in walks


def test_title_reads_recover_when_the_watcher_starts_after_a_disk_build(warm_corpus: Path) -> None:
    """The same digest without a watcher checkpoint used to leave every retry warming."""
    freshness.clear()
    find.shared_resolver(warm_corpus)
    freshness.seed(
        warm_corpus, "vault",
        ((str(path), freshness.stat_signature(path)) for path in vault.walk_vault_md(warm_corpus)),
    )
    with request_budget.bound_to(None):
        assert page_names.resolve_page(warm_corpus, "Alpha") == "Knowledge Base/Notes/Insights/alpha.md"


def test_unwatched_readers_waiting_on_the_same_title_build_both_get_the_page(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker used to give the result only to the request that started it."""
    freshness.clear()
    waiting = threading.Barrier(3)
    bulk = foreground_priority.bulk
    awaiting = foreground_priority.awaiting_bulk

    @contextmanager
    def together(scope, **kwargs):
        with scope(**kwargs):
            waiting.wait(timeout=5)
            yield

    # Both reads have joined by the time the worker starts checking the vault.
    monkeypatch.setattr(foreground_priority, "bulk", lambda **kw: together(bulk, **kw))
    monkeypatch.setattr(foreground_priority, "awaiting_bulk", lambda **kw: together(awaiting, **kw))

    def read(title):
        with request_budget.bound_to(None):
            return page_names.resolve_page(warm_corpus, title)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(read, ["Alpha", "Beta"])) == [
            "Knowledge Base/Notes/Insights/alpha.md", "Knowledge Base/Notes/Insights/beta.md",
        ]


def test_warm_corpus_supplies_cold_writer_snapshot_without_body_rebuild(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A warm semantic corpus replaces the writer's otherwise full disk resolver."""
    original_build = WikilinkResolver._build
    original_read_text = Path.read_text
    builds: list[None] = []
    markdown_reads: list[Path] = []

    def count_build(self: WikilinkResolver) -> None:
        builds.append(None)
        original_build(self)

    def count_read_text(self: Path, *args, **kwargs):
        if self.suffix == ".md":
            markdown_reads.append(self)
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(WikilinkResolver, "_build", count_build)
    monkeypatch.setattr(Path, "read_text", count_read_text)

    snapshot = find.writer_resolver_snapshot(warm_corpus)

    assert builds == []
    assert markdown_reads == []
    assert "Knowledge Base/Records/record" in snapshot.full_paths
    fresh = WikilinkResolver(warm_corpus)
    assert snapshot.full_paths == fresh.full_paths
    assert snapshot.stems == fresh.stems
    assert snapshot.titles == fresh.titles


def test_startup_writer_prime_avoids_repeated_membership_proof(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first writer can fork the warmed broad view without walking the vault again."""
    from evermatter import warmup

    warmup.prime_writer_resolver(warm_corpus)

    def no_walk(_root):
        raise AssertionError("a warmed writer walked unrelated pages")

    monkeypatch.setattr(vault, "walk_vault_md", no_walk)
    snapshot = find.writer_resolver_snapshot(warm_corpus)
    assert "Knowledge Base/Records/record" in snapshot.full_paths
    assert warm_corpus not in find._RECALL_RESOLVER_CACHE


def test_warm_corpus_snapshot_is_detached_from_pending_destination(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preview-only destinations remain local when the corpus supplies entries."""
    original_build = WikilinkResolver._build

    def no_disk_build(self: WikilinkResolver) -> None:
        raise AssertionError("warm corpus resolver preparation read the vault")

    monkeypatch.setattr(WikilinkResolver, "_build", no_disk_build)
    snapshot = find.writer_resolver_snapshot(warm_corpus)
    snapshot.add_pending("Knowledge Base/Notes/Insights/pending", title="Pending")

    assert "Knowledge Base/Notes/Insights/pending" in snapshot.full_paths
    assert find.cache_status()["resolvers"]["entries"] == 0
    monkeypatch.setattr(WikilinkResolver, "_build", original_build)
    fresh = WikilinkResolver(warm_corpus)
    assert "Knowledge Base/Notes/Insights/pending" not in fresh.full_paths


def test_resolver_entries_decline_when_direct_freshness_differs(
    warm_corpus: Path,
) -> None:
    """A caller's direct disk key cannot relabel an older cached corpus."""
    alpha = warm_corpus / "Knowledge Base" / "Notes" / "Insights" / "alpha.md"
    alpha.write_text(_page("Alpha renamed", "[[Beta]]"), encoding="utf-8")
    direct_key = find._walk_freshness_key(vault.walk_vault_md(warm_corpus))

    assert semantic_contract.current_writer_resolver_entries(
        warm_corpus, freshness_key=direct_key
    ) is None


def test_a_moved_corpus_caption_remains_visible_in_writer_timing(warm_corpus: Path) -> None:
    """A disk fallback must retain its checkpoint cause in the bounded span fields."""
    alpha = warm_corpus / "Knowledge Base/Notes/Insights/alpha.md"
    alpha.write_text(_page("Alpha renamed", "[[Beta]]"), encoding="utf-8")
    freshness.on_files_changed(warm_corpus, changed=(alpha,))
    token = "writer-caption-decline"
    handle = call_spans.MCP_CALL_TOKEN.set(token)
    try:
        snapshot = find.writer_resolver_snapshot(warm_corpus)
        assert snapshot.titles["alpha renamed"] == ("Knowledge Base/Notes/Insights/alpha",)
        rows = call_spans.pop_call_spans(token)
        fields = next(row["fields"] for row in rows if row["name"] == "writer.resolver_snapshot")
        assert fields["disk"] == 1
        assert fields["declined_checkpoint_differs"] == 1
    finally:
        call_spans.pop_call_spans(token)
        call_spans.MCP_CALL_TOKEN.reset(handle)


@contextmanager
def _broad_build_in_flight(root: Path, monkeypatch: pytest.MonkeyPatch):
    """A real broad resolver build on another thread, held before it reads the vault until the block ends."""
    entered, release = threading.Event(), threading.Event()
    real_build = WikilinkResolver._build

    def held_build(self: WikilinkResolver) -> None:
        entered.set()
        release.wait(timeout=30)
        real_build(self)

    monkeypatch.setattr(WikilinkResolver, "_build", held_build)
    builder = threading.Thread(target=find._get_query_resolver, args=(root,), daemon=True)
    builder.start()
    try:
        assert entered.wait(timeout=10), "the broad build never started"
        yield
    finally:
        release.set()
        builder.join(timeout=30)
        monkeypatch.setattr(WikilinkResolver, "_build", real_build)


def test_a_budgeted_writer_takes_the_corpus_route_while_a_broad_build_runs(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A budgeted write waited behind a whole-vault resolver build for as long as the build ran."""
    token = "writer-build-busy"
    handle = call_spans.MCP_CALL_TOKEN.set(token)
    budget = request_budget.set_current(request_budget.RequestBudget(seconds=50))
    try:
        with _broad_build_in_flight(warm_corpus, monkeypatch):
            started = time.monotonic()
            snapshot = find.writer_resolver_snapshot(warm_corpus)
            waited = time.monotonic() - started
            rows = call_spans.pop_call_spans(token)
    finally:
        request_budget.reset_current(budget)
        call_spans.pop_call_spans(token)
        call_spans.MCP_CALL_TOKEN.reset(handle)

    assert "Knowledge Base/Records/record" in snapshot.full_paths
    fields = next(row["fields"] for row in rows if row["name"] == "writer.resolver_snapshot")
    assert fields["build_busy"] == 1 and fields["corpus_entries"] == 1
    # The peek waits at most its bound before the corpus route; the bound here is loose for a loaded runner.
    assert waited < 5.0


def test_an_unbudgeted_writer_waits_for_the_broad_build_and_forks_its_result(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unbudgeted file-mode write built a second whole-vault resolver beside the one in flight."""
    token = "writer-build-wait"
    done: dict[str, object] = {}

    def write() -> None:
        handle = call_spans.MCP_CALL_TOKEN.set(token)
        try:
            done["snapshot"] = find.writer_resolver_snapshot(warm_corpus)
            done["rows"] = call_spans.pop_call_spans(token)
        finally:
            call_spans.MCP_CALL_TOKEN.reset(handle)

    writer = threading.Thread(target=write, daemon=True)
    with _broad_build_in_flight(warm_corpus, monkeypatch):
        writer.start()
        # Many times the budgeted peek's bound: a writer that only peeked has taken another route by now.
        writer.join(timeout=1.0)
        still_waiting = writer.is_alive()
    writer.join(timeout=30)

    assert still_waiting and not writer.is_alive()
    assert "Knowledge Base/Records/record" in done["snapshot"].full_paths
    fields = next(row["fields"] for row in done["rows"] if row["name"] == "writer.resolver_snapshot")
    assert fields["forked"] == 1 and "build_busy" not in fields and "lock_busy" not in fields


def test_resolver_entries_decline_when_broad_membership_exceeds_semantic_entries(
    warm_corpus: Path,
) -> None:
    """An unreadable non-governed file cannot silently disappear from writers."""
    cache_key = semantic_contract._corpus_cache_key(warm_corpus)
    census, context = semantic_contract._CORPUS_CONTEXT_CACHE[cache_key]
    missing = next(entry for entry in context.resolver_entries if entry[0].endswith("record.md"))
    incomplete = dataclasses.replace(
        context,
        resolver_entries=tuple(entry for entry in context.resolver_entries if entry != missing),
    )
    semantic_contract._CORPUS_CONTEXT_CACHE[cache_key] = (census, incomplete)

    assert semantic_contract.current_writer_resolver_entries(warm_corpus) is None


def test_resolver_entries_decline_when_an_event_arrives_during_capture(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newer event cannot attach a new caption to the prior entry snapshot."""
    original_walk = semantic_contract.vault.walk_vault_md
    alpha = warm_corpus / "Knowledge Base" / "Notes" / "Insights" / "alpha.md"

    def event_during_walk(root: Path):
        paths = tuple(original_walk(root))
        alpha.write_text(_page("Alpha updated", "[[Beta]]"), encoding="utf-8")
        freshness.on_files_changed(root, changed=(alpha,))
        return iter(paths)

    monkeypatch.setattr(semantic_contract.vault, "walk_vault_md", event_during_walk)

    assert semantic_contract.current_writer_resolver_entries(warm_corpus) is None


def test_a_write_published_during_the_proof_does_not_force_a_disk_build(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concurrent write retries the corpus route instead of walking and parsing the vault."""
    original_walk = semantic_contract.vault.walk_vault_md
    alpha = warm_corpus / "Knowledge Base" / "Notes" / "Insights" / "alpha.md"
    published: list[None] = []

    def write_during_first_walk(root: Path):
        paths = tuple(original_walk(root))
        if not published:
            published.append(None)
            alpha.write_text(_page("Alpha updated", "[[Beta]]"), encoding="utf-8")
            semantic_contract.publish_corpus_files_changed(root, changed=(alpha,))
        return iter(paths)

    def no_disk_build(self: WikilinkResolver) -> None:
        raise AssertionError("a write during the proof forced a disk build")

    monkeypatch.setattr(semantic_contract.vault, "walk_vault_md", write_during_first_walk)
    monkeypatch.setattr(WikilinkResolver, "_build", no_disk_build)

    snapshot = find.writer_resolver_snapshot(warm_corpus)

    assert snapshot.titles["alpha updated"] == ("Knowledge Base/Notes/Insights/alpha",)


def test_resolver_entries_decline_when_configuration_changes_during_capture(
    warm_corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Configuration proof is checked again after collecting path membership."""
    original_census = semantic_contract._config_census
    stable = original_census(warm_corpus)
    assert stable is not None
    changed = stable + (("simulated", "cfg", 1, 1),)
    calls = 0

    def changing_census(root: Path):
        nonlocal calls
        calls += 1
        return stable if calls == 1 else changed

    monkeypatch.setattr(semantic_contract, "_config_census", changing_census)

    assert semantic_contract.current_writer_resolver_entries(warm_corpus) is None
