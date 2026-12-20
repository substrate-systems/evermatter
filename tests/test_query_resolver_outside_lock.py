"""The broad resolver's warm-up builds outside the resolver lock and parks for a request.

A whole-vault resolver build used to hold `find._RESOLVER_LOCK` from its first page to its last. A recall
beside it waited that long for the lock, and the warm-up could not yield to the recall, because a park
under the lock would have made the recall wait out the park too. The build now runs outside the lock,
one per vault, and publishes under it only when no newer resolver reached the cache meanwhile.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from evermatter import find as find_module
from evermatter import foreground_priority, freshness, vault

WARM_THREAD = "exomem-query-resolver-warm"
NOTES = "Knowledge Base/Notes/Insights"


@pytest.fixture(autouse=True)
def _enable_resolver_warm(monkeypatch: pytest.MonkeyPatch):
    """This suite exercises the warm thread; the suite defaults it off."""
    monkeypatch.delenv("EVERMATTER_DISABLE_RESOLVER_WARM", raising=False)
    yield
    # Never leave a daemon thread walking this test's tmp vault.
    assert find_module.await_recall_resolver_warm(timeout=30.0)
    find_module.unload_ram_caches()


def _seed(root: Path, count: int) -> Path:
    notes = root / NOTES
    notes.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        (notes / f"page-{index}.md").write_text(
            f"---\ntitle: Page {index}\ntype: insight\nstatus: active\n---\n\nBody {index}.\n",
            encoding="utf-8",
        )
    return root


@contextmanager
def _warm_up_held_in_its_build(root: Path, monkeypatch: pytest.MonkeyPatch):
    """Start the broad resolver's warm-up and hold it at its first yield inside the build.

    Yields the warm-up's future and the waits of its yields inside the build. The held yield runs on
    once the block calls `release.set()` or ends.
    """
    at_yield, release = threading.Event(), threading.Event()
    waits: list[float] = []
    real_yield = foreground_priority.yield_to_foreground

    def observed_yield(**kwargs):  # noqa: ANN003, ANN202
        building = root in find_module._QUERY_RESOLVER_BUILDS
        if threading.current_thread().name != WARM_THREAD or not building:
            return real_yield(**kwargs)
        if not at_yield.is_set():
            at_yield.set()
            release.wait(timeout=30)
        waited = real_yield(**kwargs)
        waits.append(waited)
        return waited

    monkeypatch.setattr(foreground_priority, "yield_to_foreground", observed_yield)
    warm = find_module._schedule_query_resolver_rebuild(root)
    assert warm is not None
    try:
        assert at_yield.wait(timeout=10), "the warm-up never yielded inside its build"
        yield warm, release, waits
    finally:
        release.set()
        warm.result(timeout=30)


def test_a_recall_takes_the_resolver_lock_while_the_warm_up_build_parks_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recall beside the warm-up waited for the whole build, and the build never parked for it."""
    root = _seed(tmp_path, count=40)
    with _warm_up_held_in_its_build(root, monkeypatch) as (warm, release, waits):
        with foreground_priority.foreground():
            release.set()
            # The build is between two pages and holds no resolver lock.
            assert find_module._RESOLVER_LOCK.acquire(timeout=1.0), "the warm-up build holds the resolver lock"
            find_module._RESOLVER_LOCK.release()
            recall = find_module.recall_resolver_snapshot(root)
            assert not warm.done(), "the warm-up ran beside the request instead of parking at its next yield"
        _started, _watched, built = warm.result(timeout=30)

    assert recall.title_key_for_path(f"{NOTES}/page-0.md") == "page 0"
    assert waits and waits[0] > 0.0, "the warm-up build did not park while the request was in flight"
    # Once the request ended, the parked build finished and published the shared resolver.
    assert find_module._get_query_resolver(root) is built
    assert f"{NOTES}/page-39" in built.full_paths


def test_a_build_that_began_before_a_newer_publish_does_not_overwrite_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A build that finished after a newer resolver reached the cache replaced it with an older one."""
    root = _seed(tmp_path, count=5)
    with _warm_up_held_in_its_build(root, monkeypatch) as (warm, release, _waits):
        # A save lands after the warm-up listed the vault, and the save's fan-out publishes the shared resolver.
        (root / NOTES / "fresh.md").write_text(
            "---\ntitle: Fresh\ntype: insight\nstatus: active\n---\n\nNew.\n", encoding="utf-8",
        )
        entries = [(f"{NOTES}/page-{index}.md", f"Page {index}") for index in range(5)]
        newer = find_module.prime_resolver_from_entries(root, [*entries, (f"{NOTES}/fresh.md", "Fresh")])
        release.set()
        _started, _watched, older = warm.result(timeout=30)

    assert f"{NOTES}/fresh" not in older.full_paths
    served = find_module._get_query_resolver(root)
    assert served is newer
    assert served.titles["fresh"] == (f"{NOTES}/fresh",)


def test_a_save_during_a_cold_build_reaches_the_resolver_that_build_publishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The watcher patches only a published resolver, and a cold build publishes after the save it missed.

    That build published at the key it read before the save, so the next call found it behind and paid a
    second whole-vault build: in a writer's `shared_resolver`, inline.
    """
    root = _seed(tmp_path, count=120)
    freshness.seed(root, "vault", ((str(path), freshness.stat_signature(path)) for path in vault.walk_vault_md(root)))
    listed, release = threading.Event(), threading.Event()
    builds: list[object] = []
    real_build = vault.WikilinkResolver._build

    def build_then_hold(self) -> None:  # noqa: ANN001
        real_build(self)  # the build has read every page before the save lands
        builds.append(self)
        listed.set()
        release.wait(timeout=30)

    monkeypatch.setattr(vault.WikilinkResolver, "_build", build_then_hold)
    try:
        cold = threading.Thread(target=find_module._get_query_resolver, args=(root,), daemon=True)
        cold.start()
        assert listed.wait(timeout=30), "the cold build never read the vault"
        saved = f"{NOTES}/saved-meanwhile.md"
        (root / saved).write_text(
            "---\ntitle: Saved meanwhile\ntype: insight\nstatus: active\n---\n\nNew.\n", encoding="utf-8",
        )
        # The watcher's three calls for the batch, in its order.
        freshness.on_files_changed(root, changed=[root / saved])
        vault.on_inbound_files_changed(root, [saved], [])
        find_module.on_resolver_files_changed(root, [saved], [])
        release.set()
        cold.join(timeout=30)

        served = find_module._get_query_resolver(root)
        assert len(builds) == 1, "the next call rebuilt the whole vault"
        assert served.titles["saved meanwhile"] == (f"{NOTES}/saved-meanwhile",)
    finally:
        release.set()
        freshness.clear()
