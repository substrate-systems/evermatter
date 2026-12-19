"""The store-mode-measure gates over invented numbers: one case per verdict branch, and the phase budgets."""

from __future__ import annotations

import datetime as dt

import pytest

from cloud_rehearsal import store_measure_gates as gates

READ_BAR = {"id": "store-load-owner-first-read", "percentile": 50, "comparison": "<=", "threshold_ms": 300,
            "min_samples": 3}
HOLD_BAR = {"id": "governed-write-hold", "percentile": 99, "comparison": "<=", "threshold_ms": 100,
            "min_samples": 5}


def test_the_aa_rule_passes_a_store_arm_inside_the_main_arms_spread():
    main_a = [100.0, 110.0, 90.0, 105.0, 95.0, 100.0]
    main_b = [104.0, 118.0, 92.0, 109.0, 99.0, 106.0]  # +4..+8 over main A
    store = [101.0, 112.0, 91.0, 107.0, 96.0, 102.0]  # +1..+2 over main A

    result = gates.aa_rule(store, main_a, main_b)

    assert result["verdict"] == gates.PASS
    assert result["store_minus_main_a"]["high"] <= result["main_b_minus_main_a"]["high"]


def test_the_aa_rule_fails_a_store_arm_slower_than_the_main_arms_spread():
    main_a = [100.0, 110.0, 90.0, 105.0, 95.0, 100.0]
    main_b = [101.0, 111.0, 91.0, 106.0, 96.0, 101.0]  # +1 over main A
    store = [130.0, 140.0, 121.0, 136.0, 124.0, 131.0]  # +29..+31 over main A

    assert gates.aa_rule(store, main_a, main_b)["verdict"] == gates.FAIL


def test_the_aa_rule_leaves_a_single_round_unjudged():
    assert gates.aa_rule([1.0], [1.0], [1.0])["verdict"] == gates.INCOMPLETE


def test_a_round_where_one_arm_failed_drops_out_of_every_arm():
    kept = gates.complete_rounds({"store": [1.0, None, 3.0], "main_a": [4.0, 5.0, 6.0], "main_b": [7.0, 8.0, None]})

    assert kept == {"store": [1.0], "main_a": [4.0], "main_b": [7.0]}


def test_a_read_budget_passes_when_the_store_arm_is_within_it():
    result = gates.budget_with_old_debt([120.0, 150.0, 180.0], [400.0, 420.0, 450.0], [90.0, 95.0, 99.0], READ_BAR)

    assert result["verdict"] == gates.PASS


def test_a_read_budget_fails_when_only_the_store_arm_misses_it():
    result = gates.budget_with_old_debt([350.0, 360.0, 380.0], [120.0, 150.0, 180.0], [400.0, 420.0, 450.0], READ_BAR)

    assert result["verdict"] == gates.FAIL


def test_a_read_budget_missed_by_both_main_arms_too_is_old_debt():
    result = gates.budget_with_old_debt([350.0, 360.0, 380.0], [310.0, 320.0, 330.0], [400.0, 420.0, 450.0], READ_BAR)

    assert result["verdict"] == gates.OLD_DEBT
    assert gates.combine([result["verdict"], gates.PASS]) == gates.PASS


def test_the_hold_bar_reads_its_percentile_and_threshold_from_the_bar():
    within = gates.bar_verdict([10.0, 20.0, 30.0, 40.0, 99.0], HOLD_BAR)
    over = gates.bar_verdict([10.0, 20.0, 30.0, 40.0, 101.0], HOLD_BAR)
    too_few = gates.bar_verdict([10.0, 20.0], HOLD_BAR)

    assert (within["verdict"], over["verdict"], too_few["verdict"]) == (gates.PASS, gates.FAIL, gates.INCOMPLETE)


def test_only_journal_holds_inside_the_measured_window_are_samples():
    since = dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.UTC)
    until = dt.datetime(2026, 1, 1, 11, 0, tzinfo=dt.UTC)
    records = [
        ["2026-01-01T09:59:59.999+00:00", 500.0],  # before the window: the vault's seeding writes
        ["2026-01-01T10:00:00.000+00:00", 12.5],
        ["2026-01-01T10:30:00.000+00:00", None],  # refused before the boundary: no hold
        ["2026-01-01T10:30:00.000+00:00", 40],
        ["not a stamp", 30.0],
        ["2026-01-01T11:00:00.001+00:00", 700.0],  # after the window: the reads under load
    ]

    assert gates.holds_in_window(records, since, until) == [12.5, 40.0]


def test_a_gate_with_one_failed_check_fails_and_one_unjudged_check_is_incomplete():
    assert gates.combine([gates.PASS, gates.FAIL, gates.INCOMPLETE]) == gates.FAIL
    assert gates.combine([gates.PASS, gates.INCOMPLETE]) == gates.INCOMPLETE


def test_the_restore_gate_needs_every_check():
    assert gates.restore_gate({"page": True, "row": True, "fence": True, "write": True}) == gates.PASS
    assert gates.restore_gate({"page": True, "row": False, "fence": True, "write": True}) == gates.FAIL
    assert gates.restore_gate({"page": True, "row": True, "fence": None, "write": True}) == gates.INCOMPLETE


def test_idle_cpu_passes_inside_the_file_arms_spread_and_fails_outside_it():
    file_a = [20.0, 22.0, 21.0, 19.0, 20.0]
    file_b = [23.0, 20.0, 25.0, 18.0, 21.0]  # largest |B - A| is 4
    near = [22.0, 24.0, 23.0, 21.0, 22.0]  # mean +2
    far = [30.0, 31.0, 29.0, 30.0, 30.0]  # mean +9.6

    assert gates.idle_gate(near, file_a, file_b)["verdict"] == gates.PASS
    assert gates.idle_gate(far, file_a, file_b)["verdict"] == gates.FAIL


def test_the_ladder_fit_recovers_fixed_bytes_and_bytes_per_write():
    assert gates.ladder_fit([(1, 1_200.0), (10, 3_000.0), (150, 31_000.0)]) == pytest.approx((1_000.0, 200.0))


def test_backup_bytes_within_twice_file_mode_in_both_components_pass_for_every_mix():
    file = [(1, 1_200.0), (10, 3_000.0), (150, 31_000.0)]  # 1000 fixed, 200 a write
    store = [(1, 2_300.0), (10, 5_900.0), (150, 61_900.0)]  # 1900 fixed, 400 a write

    assert gates.backup_cost_gate(store, file, store_markdown_share=0.5)["verdict"] == gates.PASS


def test_backup_bytes_over_the_bound_route_to_6_2_when_markdown_makes_most_of_the_excess():
    file = [(1, 1_200.0), (10, 3_000.0), (150, 31_000.0)]  # 1000 fixed, 200 a write
    store = [(1, 3_600.0), (10, 9_000.0), (150, 93_000.0)]  # 3000 fixed, 600 a write

    result = gates.backup_cost_gate(store, file, store_markdown_share=0.6)

    assert (result["verdict"], result["route"]) == (gates.FAIL, "wait_for_6_2")


def test_backup_bytes_over_the_bound_in_one_component_depend_on_the_mix_and_route_to_a_churn_fix():
    file = [(1, 1_200.0), (10, 3_000.0), (150, 31_000.0)]  # 1000 fixed, 200 a write
    store = [(1, 2_500.0), (10, 7_000.0), (150, 77_000.0)]  # 2000 fixed, 500 a write

    result = gates.backup_cost_gate(store, file, store_markdown_share=0.05)

    assert (result["verdict"], result["route"]) == (gates.MIX_DEPENDENT, "backup_churn_fix")


@pytest.mark.parametrize("store", [
    pytest.param([(1, 3_100.0), (10, -1.0), (150, 6_000.0)], id="repository-shrank"),
    pytest.param([(1, 3_100.0), (10, 3_000.0), (150, 2_500.0)], id="negative-cost-per-write"),
])
def test_backup_cost_is_incomplete_when_measured_growth_yields_a_negative_cost(store):
    file = [(1, 1_200.0), (10, 3_000.0), (150, 31_000.0)]

    assert gates.backup_cost_gate(store, file, store_markdown_share=0.1) == {"verdict": gates.INCOMPLETE}


def test_peak_rss_is_judged_against_three_quarters_of_each_limit():
    gib = 1024**3
    result = gates.memory_gate({
        "migration": {"peak_rss_bytes": 2.0 * gib, "limit_bytes": 3 * gib},
        "preparer": {"peak_rss_bytes": 400 * 1024**2, "limit_bytes": 512 * 1024**2},
        "import_release": {"peak_rss_bytes": None, "limit_bytes": gib},
    })

    assert result["runs"]["migration"]["verdict"] == gates.PASS
    assert result["runs"]["preparer"]["verdict"] == gates.FAIL
    assert result["runs"]["import_release"]["verdict"] == gates.INCOMPLETE
    assert result["verdict"] == gates.FAIL


def test_a_quiescence_wait_names_cpu_for_an_arm_with_empty_queues_and_queues_for_one_with_index_work():
    # The report's quiescence record names what held a phase; a wrong reason sends the next diagnosis astray.
    from cloud_rehearsal import store_measure

    store_encoding = {"vault_store": {"mode": "store", "queued_projections": 0, "derived_pending": 0}}
    file_indexing = {"vault_store": {"mode": "file"}, "deferred": {"lexical": {"count": 3}}}

    assert store_measure.busy_reasons(store_encoding, 900.0) == ["cpu"]
    assert store_measure.busy_reasons(file_indexing, 10.0) == ["queues"]
    assert store_measure.busy_reasons(store_encoding, 10.0) == []


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_phase_within_its_budget_passes_and_the_phases_after_a_stop_are_not_run():
    clock = FakeClock()
    phases = gates.PhaseClock({"stack": 2, "build": 1}, clock=clock)

    with phases.phase("stack"):
        clock.now += 100

    report = phases.report()
    assert report["phases"]["stack"]["verdict"] == gates.PASS
    assert report["phases"]["build"]["verdict"] == "not_run"
    assert report["verdict"] == "not_run"


def test_a_phase_that_spends_its_budget_stops_and_fails_its_own_budget_check():
    clock = FakeClock()
    phases = gates.PhaseClock({"rounds": 1}, clock=clock)

    with pytest.raises(gates.BudgetExceeded), phases.phase("rounds") as phase:
        for _ in range(10):
            clock.now += 15
            phase.check()

    assert phases.report()["phases"]["rounds"]["verdict"] == "overrun"
    assert phases.report()["verdict"] == "overrun"


def test_a_phase_whose_last_step_ended_past_the_budget_is_an_overrun():
    clock = FakeClock()
    phases = gates.PhaseClock({"build": 1}, clock=clock)

    with pytest.raises(gates.BudgetExceeded), phases.phase("build"):
        clock.now += 61

    assert phases.report()["phases"]["build"]["verdict"] == "overrun"


def test_each_jobs_phase_budgets_end_before_the_measure_steps_timeout():
    # A budget raised past the step's timeout would let the workflow kill the job before its own budget check.
    import yaml

    from cloud_rehearsal import images, store_measure

    workflow = yaml.safe_load((images.REPO_ROOT / ".github/workflows/cloud-rehearsal.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["store-mode-measure"]["steps"]
    step_minutes = next(step["timeout-minutes"] for step in steps if step.get("name") == "Measure")

    assert {job: sum(budgets.values()) <= step_minutes for job, budgets in store_measure.BUDGETS.items()} == {
        "a": True, "b": True, "c": True}
