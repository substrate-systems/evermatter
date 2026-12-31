"""D1-T5: the dreamer worker's lifecycle, budgets, abort and checkpoint.

`run_once` is the test seam: one bounded tick, ignoring the idle gate. The
loop around it (`start`/`stop`) is exercised for its lifecycle only.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from evermatter import (
    deferred_index,
    dreamer,
    dreamer_families,
    dreamer_policy,
    dreamer_store,
    foreground_activity,
    freshness,
    graph_drain,
)
from evermatter import vault as vault_module


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    freshness.clear()
    dreamer.reset_for_tests()
    dreamer_store.clear_reader_memo()
    monkeypatch.delenv("EVERMATTER_DREAMER", raising=False)
    yield
    dreamer.reset_for_tests()
    freshness.clear()
    dreamer_store.clear_reader_memo()


def _write(vault: Path, rel: str, body: str = "body") -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: insight\nstatus: active\n---\n# Page\n\n{body}\n", encoding="utf-8"
    )
    return path


def _vault(tmp_path: Path, count: int) -> Path:
    vault = tmp_path / "vault"
    for index in range(count):
        _write(vault, f"Knowledge Base/Notes/Insights/page-{index:02d}.md")
    freshness.seed(
        vault,
        "vault",
        [(str(p), freshness.stat_signature(p)) for p in vault_module.walk_vault_md(vault)],
    )
    return vault


class _Recorder:
    """A fake family that records every page it is handed."""

    def __init__(self, hook=None) -> None:
        self.pages: list[str] = []
        self.hook = hook

    def family(self) -> dreamer_families.Family:
        def on_page(ctx, rel):
            self.pages.append(rel)
            if self.hook is not None:
                self.hook(ctx, rel, len(self.pages))

        return dreamer_families.Family(
            name="upkeep_test",
            kinds=("test.kind",),
            on_page=on_page,
            on_delete=lambda ctx, rel: self.pages.append(f"deleted:{rel}"),
            revalidate=lambda ctx, row: None,
        )


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    rec = _Recorder()
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    return rec


def _config(tmp_path: Path, value: str) -> None:
    import os

    Path(os.environ["EVERMATTER_CONFIG_PATH"]).write_text(json.dumps({"dreamer": value}), "utf-8")


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == dreamer.THREAD_NAME and t.is_alive()]


def test_start_is_idempotent_and_stop_joins(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    vault = tmp_path / "vault"
    vault.mkdir()
    first = dreamer.start(vault)
    assert first is not None and first.name == dreamer.THREAD_NAME
    assert dreamer.start(vault) is first
    assert len(_threads()) == 1
    dreamer.stop(timeout=2.0)
    assert not first.is_alive()
    dreamer.stop(timeout=2.0)
    assert _threads() == []


def test_off_creates_no_thread_and_no_sidecar(tmp_path: Path) -> None:
    vault = _vault(tmp_path, 2)
    assert dreamer.setting() == "off"
    assert dreamer.start(vault) is None
    assert _threads() == []
    assert not dreamer_store.sidecar_path(vault).exists()
    status = dreamer.status(vault)
    assert status["setting"] == "off"
    assert status["state"] == "off"
    assert status["running"] is False
    assert status["sidecar"] is None
    assert not dreamer_store.sidecar_path(vault).exists()


def test_paused_runs_no_tick(tmp_path: Path, monkeypatch, recorder) -> None:
    _config(tmp_path, "paused")
    vault = _vault(tmp_path, 2)
    ticks: list[str] = []
    monkeypatch.setattr(dreamer, "run_once", lambda *a, **k: ticks.append("tick"))
    thread = dreamer.start(vault)
    assert thread is not None
    assert _wait_for(lambda: dreamer._STATE.loops >= 1)
    assert ticks == []
    assert dreamer.status()["state"] == "paused"
    assert not dreamer_store.sidecar_path(vault).exists()
    # Resume is a config change the live loop reads on its next poll.
    _config(tmp_path, "on")
    assert dreamer.setting() == "on"


def test_tick_respects_page_cpu_and_wall_budgets(tmp_path: Path, recorder) -> None:
    vault = _vault(tmp_path, 10)
    by_pages = dreamer.run_once(vault, budget=dreamer.Budget(pages=3, cpu=10.0, wall=10.0))
    assert by_pages.stop_reason == "pages"
    assert len(by_pages.processed) == 3

    cpu = [0.0]

    def thread_time() -> float:
        cpu[0] += 0.07
        return cpu[0]

    by_cpu = dreamer.run_once(
        vault,
        clock=dreamer.Clock(thread_time=thread_time),
        budget=dreamer.Budget(pages=32, cpu=0.2, wall=10.0),
    )
    assert by_cpu.stop_reason == "cpu"
    assert 1 <= len(by_cpu.processed) < 4

    wall = [100.0]

    def monotonic() -> float:
        wall[0] += 0.4
        return wall[0]

    by_wall = dreamer.run_once(
        vault,
        clock=dreamer.Clock(monotonic=monotonic),
        budget=dreamer.Budget(pages=32, cpu=10.0, wall=1.0),
    )
    assert by_wall.stop_reason == "wall"
    assert 1 <= len(by_wall.processed) < 3
    done = by_pages.processed + by_cpu.processed + by_wall.processed
    assert len(set(done)) == len(done)


def test_tick_stops_before_the_next_page_on_foreground_or_generation_move(
    tmp_path: Path, monkeypatch
) -> None:
    vault = _vault(tmp_path, 6)
    entered = threading.Event()
    release = threading.Event()

    holders: list[threading.Thread] = []

    def hold() -> None:
        with foreground_activity.foreground_scope(vault):
            entered.set()
            release.wait(5)

    def on_second_page(ctx, rel, count) -> None:
        if count == 2:
            holder = threading.Thread(target=hold, daemon=True)
            holders.append(holder)
            holder.start()
            assert entered.wait(5)

    rec = _Recorder(on_second_page)
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    try:
        result = dreamer.run_once(vault)
    finally:
        release.set()
        for holder in holders:
            holder.join(5)
    assert result.stop_reason == "foreground"
    assert len(result.processed) == 2
    assert rec.pages == list(result.processed)

    # A request that came and went between two pages stops the tick too.
    def request_between_pages(ctx, rel, count) -> None:
        if count == 1:
            with foreground_activity.foreground_scope(vault):
                pass

    rec = _Recorder(request_between_pages)
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    between = dreamer.run_once(vault)
    assert between.stop_reason == "foreground"
    assert len(between.processed) == 1

    # And so does a vault change.
    def change_on_first_page(ctx, rel, count) -> None:
        if count == 1:
            edited = _write(vault, "Knowledge Base/Notes/Insights/page-05.md", "moved")
            freshness.on_files_changed(vault, changed=[edited])

    rec = _Recorder(change_on_first_page)
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    moved = dreamer.run_once(vault)
    assert moved.stop_reason == "generation"
    assert len(moved.processed) == 1


def test_a_killed_tick_resumes_with_only_the_remainder(tmp_path: Path, monkeypatch) -> None:
    vault = _vault(tmp_path, 7)

    def crash_on_fifth(ctx, rel, count) -> None:
        if count == 5:
            raise RuntimeError("killed mid-page")

    rec = _Recorder(crash_on_fifth)
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    killed = dreamer.run_once(vault)
    assert killed.stop_reason == "error"
    assert killed.error_code == "RuntimeError"
    assert len(killed.processed) == 4

    rec = _Recorder()
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    resumed = dreamer.run_once(vault)
    assert resumed.stop_reason == "drained"
    assert list(resumed.processed) == [
        f"Knowledge Base/Notes/Insights/page-{i:02d}.md" for i in range(4, 7)
    ]
    assert set(killed.processed).isdisjoint(resumed.processed)


def test_three_failures_back_off_and_report_failed(tmp_path: Path, monkeypatch) -> None:
    vault = _vault(tmp_path, 3)

    def always(ctx, rel, count) -> None:
        raise RuntimeError("broken family")

    rec = _Recorder(always)
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    for attempt in range(1, 4):
        result = dreamer.run_once(vault)
        assert result.stop_reason == "error"
        assert dreamer.status()["consecutive_failures"] == attempt
    status = dreamer.status(vault)
    assert status["state"] == "failed"
    assert status["failed_since"] is not None
    assert status["sidecar"]["state"] == "failed"
    assert status["sidecar"]["last_error_code"] == "RuntimeError"
    signals = dreamer.gather_signals(vault)
    assert signals.consecutive_failures == 3
    import dataclasses

    ready = dataclasses.replace(
        signals, idle_seconds=3600.0, vault_quiet_seconds=3600.0, graph_debt=False
    )
    assert dreamer_policy.decide(ready).reason == "backoff"

    rec = _Recorder()
    monkeypatch.setattr(dreamer_families, "REGISTRY", [rec.family()])
    healed = dreamer.run_once(vault)
    assert healed.stop_reason == "drained"
    assert dreamer.status()["consecutive_failures"] == 0
    assert dreamer.status()["state"] != "failed"


def test_hourly_cpu_ledger_rolls() -> None:
    ledger = dreamer.CpuLedger(window=3600.0)
    ledger.add(0.0, 50.0)
    ledger.add(1800.0, 20.0)
    assert ledger.used(1800.0) == pytest.approx(70.0)
    assert ledger.used(1800.0) >= dreamer_policy.HOURLY_CPU_SECONDS
    assert ledger.used(3600.0) == pytest.approx(20.0)
    assert ledger.used(5400.0) == pytest.approx(0.0)


# ----------------------------------------------------------------------
# a damaged sidecar is derived state: wipe and reseed, as connect does
# ----------------------------------------------------------------------


def _damaged_vault(tmp_path: Path) -> Path:
    import dreamer_fixture as fx

    vault = fx.build(tmp_path)
    results = fx.run_to_quiet(vault)
    assert all(result.stop_reason != "error" for result in results), results
    fx.edit(
        vault,
        fx.CAVITATION,
        fx.insight("Pump cavitation", sources=["field-report-one"], updated="2026-05-09"),
    )
    return vault


def test_a_sidecar_damaged_mid_file_is_wiped_and_reseeded(tmp_path: Path) -> None:
    import sqlite3

    vault = _damaged_vault(tmp_path)
    path = dreamer_store.sidecar_path(vault)
    size = path.stat().st_size
    with path.open("r+b") as handle:
        handle.seek(size // 2)
        handle.write(b"\xff" * 4096)
    dreamer_store.clear_reader_memo()
    stops = [dreamer.run_once(vault) for _ in range(4)]
    assert any(result.stop_reason != "error" for result in stops), stops
    import dreamer_fixture as fx

    results = fx.run_to_quiet(vault)
    assert all(result.stop_reason != "error" for result in results), results
    check = sqlite3.connect(str(path))
    try:
        assert check.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    finally:
        check.close()
    view = dreamer_store.read_view(vault)
    assert view is not None and view.candidates, "the reseed rebuilt nothing"
    assert dreamer.status()["consecutive_failures"] == 0


def test_a_locked_sidecar_is_not_wiped(tmp_path: Path) -> None:
    import sqlite3

    vault = _damaged_vault(tmp_path)
    path = dreamer_store.sidecar_path(vault)
    holder = sqlite3.connect(str(path), timeout=0, isolation_level=None)
    before = holder.execute("SELECT count(*) FROM candidates").fetchone()[0]
    holder.execute("BEGIN EXCLUSIVE")
    try:
        result = dreamer.run_once(vault)
        assert result.stop_reason == "error", result
        assert holder.execute("SELECT count(*) FROM candidates").fetchone()[0] == before
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert path.exists()


def test_a_busy_vault_in_quiet_mode_still_gets_a_tick_once_the_bound_passes(
    tmp_path: Path, monkeypatch, recorder
) -> None:
    """The live service is pinned to quiet and agents call all day: the worker
    holds for the idle preference only until the bound, then ticks."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setenv("EVERMATTER_MODE", "quiet")
    vault = _vault(tmp_path, 2)
    skew = [0.0]
    clock = dreamer.Clock(monotonic=lambda: time.monotonic() + skew[0])
    with foreground_activity.foreground_scope(vault):
        pass  # a request has just ended: busy, not idle

    dreamer._loop_once(vault, clock)
    held = dreamer.status()
    assert (held["ticks"], held["waiting_reason"]) == (0, "foreground")

    skew[0] = dreamer_policy.MAX_DEFER_SECONDS + 1.0
    dreamer._loop_once(vault, clock)
    assert dreamer.status()["ticks"] == 1
    assert recorder.pages, "the tick processed pages although the vault is busy"


def test_a_slow_deferred_queue_delays_upkeep_without_starving_it(
    tmp_path: Path, monkeypatch, recorder
) -> None:
    """A full-upsert queue that drains a dozen rows per pass can outlast days.
    The worker reads that real queue and holds a tick for it only until the bound."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(foreground_activity, "idle_seconds", lambda _vault: 3600.0)  # idle an hour
    vault = _vault(tmp_path, 2)
    assert deferred_index.add_full(vault, ["Knowledge Base/Notes/Insights/page-00.md"]) == 1
    skew = [0.0]
    clock = dreamer.Clock(monotonic=lambda: time.monotonic() + skew[0])

    dreamer._loop_once(vault, clock)  # the worker first sees the vault: settling, not a tick
    skew[0] = dreamer_policy.MAX_DEFER_SECONDS + 1.0
    dreamer._loop_once(vault, clock)
    assert dreamer.status()["ticks"] == 1, "the queue held upkeep past the bound"
    assert recorder.pages

    skew[0] += 1.0  # the vault is settled and a tick just completed: the queue now holds
    dreamer._loop_once(vault, clock)
    held = dreamer.status()
    assert (held["ticks"], held["waiting_reason"]) == (1, "index_backlog")


def test_the_worker_gives_only_a_reseed_the_larger_tick(tmp_path: Path, monkeypatch, recorder) -> None:
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(foreground_activity, "idle_seconds", lambda _vault: 3600.0)
    vault = _vault(tmp_path, 40)
    skew = [0.0]
    clock = dreamer.Clock(monotonic=lambda: time.monotonic() + skew[0])
    budgets: list[dreamer.Budget | None] = []
    real = dreamer.run_once

    def run_once(*args, budget=None, **kwargs):
        budgets.append(budget)
        # A loaded machine ends no tick early here: the page limit alone does.
        return real(*args, budget=dreamer.Budget(cpu=600.0, wall=600.0), **kwargs)

    monkeypatch.setattr(dreamer, "run_once", run_once)
    dreamer._loop_once(vault, clock)  # the worker first sees the vault
    for _ in range(3):
        skew[0] += dreamer_policy.MAX_DEFER_SECONDS + 1.0
        dreamer._loop_once(vault, clock)
    assert len(recorder.pages) == 40
    larger = dreamer.Budget(cpu=dreamer_policy.RESEED_TICK_CPU_SECONDS, wall=dreamer_policy.RESEED_TICK_WALL_SECONDS)
    # The first tick finds the reseed, the second finishes it, and the third finds nothing.
    assert budgets == [None, larger, None]


def test_the_larger_budget_ends_with_the_last_untried_page_and_leaves_the_ordinary_one_whole(
    tmp_path: Path, monkeypatch
) -> None:
    """Fails when one page that can never run keeps the larger budget, or when upkeep pauses for an hour after a reseed."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    vault = _vault(tmp_path, 3)

    def on_page(_ctx, rel: str) -> None:
        if rel.endswith("page-00.md"):
            raise dreamer_families.Deferred("derivation_pending", page_alone=True)

    monkeypatch.setattr(dreamer_families, "REGISTRY", [dreamer_families.Family(
        name="recorder", kinds=(), on_page=on_page, on_delete=on_page, revalidate=lambda *_args: None,
    )])
    dreamer.run_once(vault, budget=dreamer.Budget(pages=1, cpu=600.0, wall=600.0))
    assert dreamer.gather_signals(vault).reseeding is True
    # A backlog from an older release may not have the flag of a reseed.
    store = dreamer_store.DreamerStore(vault)
    conn = store.connect()
    with store.write(conn):
        store.set_meta(conn, "reseeding", None)
    conn.close()
    dreamer.run_once(vault, budget=dreamer.Budget(pages=0, cpu=600.0, wall=600.0))
    assert dreamer._STATE.reseed_ledger.used(time.monotonic()) > 0, "such a tick is charged to its own ledger"
    dreamer._STATE.reseed_ledger.add(time.monotonic(), dreamer_policy.HOURLY_CPU_SECONDS + 1.0)
    signals = dreamer.gather_signals(vault)
    assert signals.reseeding is True and signals.hour_cpu_used > dreamer_policy.HOURLY_CPU_SECONDS

    assert len(dreamer.run_once(vault, budget=dreamer.Budget(cpu=600.0, wall=600.0)).processed) == 2
    signals = dreamer.gather_signals(vault)
    assert signals.reseeding is False, "only the page that cannot run is left"
    assert signals.hour_cpu_used < dreamer_policy.HOURLY_CPU_SECONDS


def test_a_worker_that_may_not_run_keeps_no_copy_of_the_names(tmp_path: Path, monkeypatch, recorder) -> None:
    monkeypatch.setenv("EVERMATTER_DREAMER", "paused")
    vault = _vault(tmp_path, 1)
    dreamer._RESOLVER["kept"] = (vault, frozenset(), object())
    dreamer._loop_once(vault, dreamer.Clock())
    assert dreamer._RESOLVER == {}


def test_the_bound_counts_from_the_last_completed_tick(
    tmp_path: Path, monkeypatch, recorder
) -> None:
    vault = _vault(tmp_path, 1)
    skew = [0.0]
    clock = dreamer.Clock(monotonic=lambda: time.monotonic() + skew[0])
    assert dreamer.gather_signals(vault, clock).seconds_since_tick < 5.0, "from the worker's start"
    skew[0] = 100.0
    assert dreamer.gather_signals(vault, clock).seconds_since_tick >= 100.0
    dreamer.run_once(vault, clock=clock)  # whatever its stop reason
    assert dreamer.gather_signals(vault, clock).seconds_since_tick < 5.0


def test_a_tick_cut_off_at_page_zero_does_not_restart_the_bound(
    tmp_path: Path, monkeypatch, recorder
) -> None:
    """On a busy vault each tick is cut off at once by the next request. If that
    restarted the bound, the next tick would wait again and upkeep would starve."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    vault = _vault(tmp_path, 2)
    skew = [dreamer_policy.MAX_DEFER_SECONDS + 1.0]
    clock = dreamer.Clock(monotonic=lambda: time.monotonic() + skew[0])
    with foreground_activity.foreground_scope(vault):
        pass  # a request has just ended: busy, not idle
    real_foreground_since = foreground_activity.foreground_since
    monkeypatch.setattr(foreground_activity, "foreground_since", lambda *args, **kwargs: True)

    dreamer._loop_once(vault, clock)
    dreamer._loop_once(vault, clock)
    assert dreamer.status()["ticks"] == 2, "the second loop ran a tick despite the first cut-off"
    assert not recorder.pages
    assert dreamer.gather_signals(vault, clock).seconds_since_tick >= dreamer_policy.MAX_DEFER_SECONDS

    monkeypatch.setattr(foreground_activity, "foreground_since", real_foreground_since)
    dreamer._loop_once(vault, clock)
    assert recorder.pages, "a tick that was not cut off processed pages"


def test_a_stopped_worker_never_comes_back(tmp_path: Path, monkeypatch) -> None:
    """A worker stopped mid-tick past the join timeout finishes that tick and
    exits: a later start runs a new worker, never the old one again."""
    vault = _vault(tmp_path, 2)
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(dreamer_policy, "IDLE_SECONDS", 0.2)
    monkeypatch.setattr(dreamer_policy, "SETTLE_FLOOR_SECONDS", 0.2)
    monkeypatch.setattr(dreamer_policy, "settle_seconds", lambda _last: 0.2)
    entered = threading.Event()
    release = threading.Event()
    real = dreamer.run_once

    def slow(*args, **kwargs):
        if threading.current_thread() is first:
            entered.set()
            release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(dreamer, "run_once", slow)
    first = dreamer.start(vault)
    assert first is not None and entered.wait(15)
    dreamer.stop(timeout=0.1)
    assert first.is_alive()  # still inside its tick
    second = dreamer.start(vault)
    try:
        assert second is not None and second is not first
        release.set()
        first.join(timeout=5)
        assert not first.is_alive(), "the stopped worker was revived by the next start"
    finally:
        release.set()
        dreamer.stop(timeout=5)


def test_an_interrupted_tick_keeps_the_held_reason(tmp_path: Path, monkeypatch) -> None:
    """A tick cut off before it reaches the held pages learns nothing about
    them, so status keeps saying why they are held."""
    import dreamer_fixture as fx

    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    vault = fx.build_realistic(tmp_path)  # a cold identity cache holds its pages
    results = fx.run_to_quiet(vault)
    assert results[-1].stop_reason == "deferred", results
    assert dreamer.status()["waiting_reason"] == "identity_cache_cold"
    cut = dreamer.run_once(vault, should_stop=lambda: True)
    assert cut.stop_reason == "stop" and cut.processed == (), cut
    status = dreamer.status()
    assert status["waiting_reason"] == "identity_cache_cold", status
    assert status["state"] == "waiting", status


def test_the_worker_thread_serves_an_overlay_label_on_a_governed_vault(
    tmp_path: Path, monkeypatch
) -> None:
    """The worker thread is an owner-local caller: no request principal crosses
    into it. Unbound, it admits as the floor, cannot read a governed status
    overlay, and defers for good every page whose label only the overlay defines."""
    import dreamer_fixture as fx
    from test_governance_egress import _reset_caches
    from test_upkeep_vocabulary_egress_twin import _govern

    from evermatter import lifecycle_statuses

    vault = fx.build(tmp_path, with_graph=False)
    fx.write(vault, fx.ENTITY, fx.entity(status="verified"))
    overlay = lifecycle_statuses.registry_path(vault)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        "schema_version: 1\nentries:\n  verified:\n    attributes: {class: live}\n",
        encoding="utf-8",
    )
    _govern(vault, ["Notes/A-Restricted/**"])
    _reset_caches()
    freshness.clear()
    fx.seed(vault)
    fx.publish_graph(vault)
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(dreamer_policy, "IDLE_SECONDS", 0.2)
    monkeypatch.setattr(dreamer_policy, "SETTLE_FLOOR_SECONDS", 0.2)
    monkeypatch.setattr(dreamer_policy, "settle_seconds", lambda _last: 0.2)

    def produced() -> set[str]:
        dreamer_store.clear_reader_memo()
        view = dreamer_store.read_view(vault)
        return {row["family"] for row in (view.candidates if view else ())}

    assert dreamer.start(vault) is not None
    try:
        assert _wait_for(
            lambda: dreamer_families.HYDRATION_FAMILY in produced(), timeout=30.0
        ), (produced(), dreamer.status(vault).get("waiting_reason"))
    finally:
        dreamer.stop(timeout=5.0)


@pytest.fixture
def standing(tmp_path: Path, monkeypatch, recorder):
    """A hosted worker whose loop the test runs by hand, and the hours that the test adds."""
    monkeypatch.setenv("EVERMATTER_DREAMER", "on")
    monkeypatch.setattr(foreground_activity, "idle_seconds", lambda _vault: 3600.0)
    monkeypatch.setattr(dreamer, "_run", lambda _vault, stop: stop.wait(60))
    hours = [0.0]
    clock = dreamer.Clock

    def moved() -> dreamer.Clock:
        return clock(
            time=lambda: time.time() + hours[0] * 3600.0,
            monotonic=lambda: time.monotonic() + hours[0] * 3600.0,
        )

    monkeypatch.setattr(dreamer, "Clock", moved)
    vault = _vault(tmp_path, 2)
    dreamer.start(vault)
    return vault, hours


def _upkeep(vault: Path) -> dict:
    from evermatter import upkeep

    return upkeep.review(vault)


def test_a_standstill_is_reported_after_two_hours_whatever_the_worker_waits_for(
    standing, monkeypatch
) -> None:
    vault, hours = standing
    dreamer.run_once(vault)
    began = time.strftime("%Y-%m-%dT%H", time.gmtime())
    assert "waiting" not in _upkeep(vault)

    waits = set()
    # The gate holds every tick, and its reason flips, which restarts `waiting_since`.
    for step in range(1, 20):
        hours[0] = step / 10
        graph, budget = (True, 3600.0) if step % 2 else (False, -1.0)
        monkeypatch.setattr(graph_drain, "debt_pending", lambda _root, held=graph: held)
        monkeypatch.setattr(dreamer_policy, "HOURLY_CPU_SECONDS", budget)
        dreamer._loop_once(vault, dreamer.Clock())
        waits.add(dreamer.status()["waiting_reason"])
    assert waits == {"graph_debt", "budget_exhausted"}
    assert dreamer.failure() is None

    hours[0] = 2.0
    since = dreamer.failure()["since"]
    assert since.startswith(began)
    assert dreamer.status()["stalled_since"] is not None
    answer = _upkeep(vault)
    assert answer["status"] == "available"
    assert answer["waiting"] == {
        "message": f"Background upkeep has made no progress since {since}. "
        "Saving and recall are not affected.",
        "since": since,
        "source": "worker",
    }
    assert answer["diagnostics"] == {"waiting_reason": "graph_debt"}

    # A run that finds nothing left is progress.
    dreamer.run_once(vault)
    assert dreamer.failure() is None and "waiting" not in _upkeep(vault)


def test_ticks_that_only_defer_are_a_standstill(standing, monkeypatch) -> None:
    vault, hours = standing

    def defers(*_args) -> None:
        raise dreamer_families.Deferred("records_unavailable")

    family = _Recorder(defers).family()
    monkeypatch.setattr(dreamer_families, "REGISTRY", [family])
    for hour in (0.5, 1.0, 1.5, 2.1):
        assert dreamer.failure() is None
        hours[0] = hour
        assert dreamer.run_once(vault).stop_reason == "deferred"
    assert dreamer.failure() is not None
    assert _upkeep(vault)["diagnostics"] == {"waiting_reason": "records_unavailable"}


def test_a_worker_that_never_ticked_reports_its_standstill_too(standing) -> None:
    vault, hours = standing
    hours[0] = 2.0
    answer = _upkeep(vault)
    assert (answer["status"], answer["reason"]) == ("unavailable", "no_tick_yet")
    assert answer["waiting"]["message"].startswith("Background upkeep has made no progress since ")


@pytest.mark.parametrize("posture", ["off", "paused", "standby"])
def test_a_worker_that_may_not_run_reports_no_standstill(standing, monkeypatch, posture) -> None:
    from evermatter import service_standby

    vault, hours = standing
    dreamer.run_once(vault)
    service_standby.reset_for_tests()
    try:
        if posture == "standby":
            service_standby.enter_standby()
        else:
            monkeypatch.setenv("EVERMATTER_DREAMER", posture)
        hours[0] = 3.0
        dreamer._loop_once(vault, dreamer.Clock())
        hours[0] = 6.0
        assert dreamer.failure() is None and "waiting" not in _upkeep(vault)

        # The time it was not allowed to run does not count once it may run again.
        dreamer._loop_once(vault, dreamer.Clock())
        service_standby.reset_for_tests()
        monkeypatch.setenv("EVERMATTER_DREAMER", "on")
        monkeypatch.setattr(graph_drain, "debt_pending", lambda _root: True)
        dreamer._loop_once(vault, dreamer.Clock())
        assert dreamer.failure() is None
        hours[0] = 8.1
        assert dreamer.failure() is not None
    finally:
        service_standby.reset_for_tests()
