"""The catalogue-prewarm mode reads a live cluster, so its readings of Kubernetes objects, logs and clocks
are checked here; the scenarios themselves run in the `catalogue-prewarm` workflow mode.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import os
import re
import subprocess
import sys
from decimal import Decimal
from types import SimpleNamespace

import pytest
import yaml
from cellctl import reconcile

from cloud_rehearsal import bump_parser_version, images, large_import
from cloud_rehearsal import catalogue_prewarm as cp
from cloud_rehearsal.report import StepFailure

BUILD_LABELS = {"exomem.io/cell-job": "catalogue-build"}
UTC = dt.UTC


def _job(**status) -> dict:
    return {"kind": "Job", "metadata": {"name": "catalogue-build-0123456789abcdef", "labels": BUILD_LABELS,
                                        "creationTimestamp": "2026-01-01T10:00:00Z"},
            "spec": {"activeDeadlineSeconds": 1800}, "status": status}


def _pod(*, node: str | None = None, phase: str = "Pending", unschedulable: bool = False, labels=BUILD_LABELS) -> dict:
    conditions = [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
                   "message": "0/1 nodes are available: 1 Insufficient cpu."}] if unschedulable else []
    return {"kind": "Pod", "metadata": {"name": "catalogue-build-0123456789abcdef-x", "labels": labels},
            "spec": {"nodeName": node} if node else {}, "status": {"phase": phase, "conditions": conditions}}


def _manifest_source(line: str) -> str:
    return f'"""Parser notes: PARSER_VERSION = 1 is the old value."""\n\n# PARSER_VERSION = 2\n{line}\nOTHER = 3\n'


def test_the_image_script_raises_only_the_assignment_and_not_a_mention_of_the_name():
    # A text replace would also edit the docstring or the comment, and the image would keep its old catalogue identity.
    source = _manifest_source("PARSER_VERSION = 9  # bumped by the parser change")

    raised = bump_parser_version.bumped(source, 2)

    assert "PARSER_VERSION = 11  # bumped" in raised
    assert raised.replace("PARSER_VERSION = 11", "PARSER_VERSION = 9") == source


def test_the_image_script_refuses_a_file_without_the_assignment_instead_of_building_an_unchanged_image():
    with pytest.raises(SystemExit, match="PARSER_VERSION"):
        bump_parser_version.bumped("OTHER = 1\n", 1)


@pytest.mark.parametrize("layout", ["renamed", "before-the-rename"])
def test_the_image_script_bumps_the_package_directory_of_either_layout(tmp_path, layout):
    # A renamed image keeps only the alias in `exomem/`, so the old name alone would write into a missing file.
    site = tmp_path / "site"
    package = "evermatter" if layout == "renamed" else "exomem"
    (site / package).mkdir(parents=True)
    (site / package / "__init__.py").write_text("")
    (site / package / "semantic_index.py").write_text("PARSER_VERSION = 4\n")
    if layout == "renamed":
        (site / "exomem").mkdir()
        (site / "exomem" / "__init__.py").write_text("")

    subprocess.run([sys.executable, "-S", bump_parser_version.__file__, "3"], env={"PYTHONPATH": str(site)}, check=True)

    assert (site / package / "semantic_index.py").read_text() == "PARSER_VERSION = 7\n"


def test_a_build_pod_bound_to_a_node_counts_as_running_and_an_unbound_one_as_waiting():
    # Scenario 3 relies on cellctl treating the unbound build as waiting, which defers the attempt only for a grace.
    running = cp.build_view([_job(), _pod(node="node-1", phase="Pending")])
    waiting = cp.build_view([_job(), _pod(unschedulable=True)])

    assert (running["state"], running["bound"]) == ("running", True)
    assert (waiting["state"], waiting["bound"]) == ("waiting", False)
    assert waiting["pods"][0]["unschedulable"] and "Insufficient cpu" in waiting["pods"][0]["message"]


def test_a_completed_job_is_complete_even_though_its_pod_is_no_longer_running():
    view = cp.build_view([_job(succeeded=1, conditions=[{"type": "Complete", "status": "True"}],
                               startTime="2026-01-01T10:00:05Z", completionTime="2026-01-01T10:03:05Z"),
                          _pod(node="node-1", phase="Succeeded")])

    assert view["state"] == "complete"
    assert cp._seconds(view["started_at"], view["completed_at"]) == 180


def test_the_cells_own_pod_is_not_taken_for_a_build_pod():
    items = [_pod(node="node-1", phase="Running", labels={"app": "cell"}), _job()]

    assert cp.build_view(items)["pods"] == []


def test_a_build_that_vanished_unfinished_is_cancelled_and_one_that_hit_its_deadline_is_timed_out():
    # Reading both as "completed" would let a cancelled build pass scenario 2's precondition.
    running = cp.build_view([_job(startTime="2026-01-01T10:00:05Z"), _pod(node="n", phase="Running")])
    expired = cp.build_view([_job(failed=1, startTime="2026-01-01T10:00:05Z",
                                  conditions=[{"type": "Failed", "status": "True", "reason": "DeadlineExceeded"}])])
    gone_at = dt.datetime(2026, 1, 1, 10, 2, 0, tzinfo=UTC)

    assert cp.build_outcome(running, gone_at)["outcome"] == "cancelled"
    assert cp.build_outcome(running, None)["outcome"] == "still_running"
    assert cp.build_outcome(expired, None)["outcome"] == "timed_out"
    assert cp.build_outcome(None, None)["outcome"] == "never_created"


def test_the_old_pod_counts_as_stopping_when_it_is_terminating_or_gone_and_the_new_pod_when_it_is_ready():
    def cell_pod(uid, *, terminating=False, ready_at=None):
        metadata = {"name": f"cell-0-{uid}", "uid": uid, **({"deletionTimestamp": "2026-01-01T10:05:00Z"} if terminating else {})}
        status = {"conditions": [{"type": "Ready", "status": "True", "lastTransitionTime": ready_at}]} if ready_at else {}
        return {"kind": "Pod", "metadata": metadata, "status": status}

    assert cp.serving_view([cell_pod("old")], "old")["old"] == "serving"
    assert cp.serving_view([cell_pod("old", terminating=True)], "old")["old"] == "terminating"
    after = cp.serving_view([cell_pod("new", ready_at="2026-01-01T10:06:00Z")], "old")
    assert (after["old"], after["new_ready_at"]) == ("gone", "2026-01-01T10:06:00Z")


def test_peaks_come_from_the_busiest_interval_and_a_single_sample_is_reported_unknown_not_zero():
    samples = [{"mono": 0.0, "cpu_usage_usec": 0, "memory_current": 100, "memory_peak": 100, "memory_anon": 50},
               {"mono": 10.0, "cpu_usage_usec": 10_000_000, "memory_current": 300, "memory_peak": 900, "memory_anon": 200},
               {"mono": 20.0, "cpu_usage_usec": 40_000_000, "memory_current": 200, "memory_peak": 900, "memory_anon": 100}]

    peaks = cp.reduce_samples(samples)
    one = cp.reduce_samples(samples[:1])

    assert peaks["cpu_cores_peak"] == 3.0 and peaks["memory_peak_bytes"] == 900 and peaks["anon_peak_bytes"] == 200
    assert one["cpu_cores_peak"] is None and "cpu" in one["unknown"]


def test_memory_falls_back_to_the_highest_current_reading_when_the_kernel_has_no_peak_counter():
    samples = [{"mono": 0.0, "cpu_usage_usec": 0, "memory_current": 100, "memory_peak": None, "memory_anon": None},
               {"mono": 5.0, "cpu_usage_usec": 5_000_000, "memory_current": 700, "memory_peak": None, "memory_anon": None}]

    peaks = cp.reduce_samples(samples)

    assert peaks["memory_peak_bytes"] == 700 and "current" in peaks["memory_peak_source"]


def test_a_sample_tells_memory_by_kind_and_leaves_what_the_kernel_can_reclaim_out_of_the_non_reclaimable_figure(tmp_path):
    # The memory-limit set takes its limits from this figure, so page cache in it would lift a limit that must kill.
    (tmp_path / "memory.stat").write_text("anon 1000\nfile 90000\nshmem 200\nslab_reclaimable 5000\nslab_unreclaimable 30\n"
                                          "kernel_stack 4\npagetables 5\nsock 1\npgsteal_kswapd 800\npgsteal_direct 60\n")
    (tmp_path / "memory.events").write_text("low 0\nhigh 0\nmax 7\noom 2\noom_kill 1\n")
    script = large_import.SAMPLE_SCRIPT.replace("cg = '/sys/fs/cgroup/'", f"cg = {str(tmp_path) + '/'!r}")

    sample = json.loads(subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True).stdout)
    peaks = cp.reduce_samples([sample])

    assert peaks["unreclaimable_peak_bytes"] == 1240 and peaks["memory_limit_hits"] == 7
    assert sample["memory_kills"] == 1 and peaks["memory_freed_pages"] == 60  # kswapd's pages say nothing of the limit
    assert sample["memory_kinds"] == {"anon": 1000, "file": 90000, "shmem": 200, "slab_reclaimable": 5000,
                                      "slab_unreclaimable": 30, "kernel_stack": 4, "pagetables": 5, "sock": 1}


LIMIT = 200 * cp.MIB


@pytest.mark.parametrize("hits, peak, freed, used, unreadable", [
    (0, LIMIT, 30000, "memory.peak at the limit, with memory.stat pgsteal_direct", []),
    (0, LIMIT - cp.MIB, 30000, "memory.peak at the limit, with memory.stat pgsteal_direct", []),
    (7, LIMIT, None, "memory.events max", ["memory.stat pgsteal_direct"]),
    (0, LIMIT // 2, 0, None, []),
    (0, LIMIT // 2, 30000, None, []),
    (0, LIMIT, 0, None, []),
    (0, LIMIT, None, None, ["memory.stat pgsteal_direct"]),
    (None, None, None, None, ["memory.events max", "memory.peak", "memory.stat pgsteal_direct"]),
], ids=["the-pod-took-the-hit", "the-pod-held-a-little-more", "the-container-took-the-hit", "never-near",
        "never-near-on-a-full-node", "near-without-a-hit", "one-counter-unreadable", "nothing-readable"])
def test_a_near_limit_build_needs_proof_of_its_limit_that_its_own_container_can_read(
        monkeypatch, hits, peak, freed, used, unreadable):
    """The pod has the container's limit and holds more, so the kernel counts the hit where the container cannot read it."""

    async def completed(run, _shared, **_kwargs):
        run.memory_limit = LIMIT
        run.record["peaks"] = cp.reduce_samples([
            {"mono": 0.0, "memory_limit_hits": hits and 0, "memory_peak": peak and 1, "memory_freed_pages": freed and 0},
            {"mono": 5.0, "memory_limit_hits": hits, "memory_peak": peak, "memory_freed_pages": freed}])

    run = _run()
    monkeypatch.setattr(cp, "_build_memory", lambda *_args: contextlib.nullcontext(LIMIT))
    monkeypatch.setattr(cp, "_completed_build", completed)
    try:
        asyncio.run(cp._near_limit_build(run, {}))
    except StepFailure as failure:
        assert used is None and all(name in str(failure) for name in unreadable)

    assert run.checks["page_cache_reclaimed_at_the_limit"] is (used is not None)
    assert (run.record["limit_pressure"]["used"], run.record["limit_pressure"]["unreadable"]) == (used, unreadable)


def test_a_build_killed_at_its_memory_limit_shows_the_limit_and_the_kill_on_its_pod():
    pod = _pod(node="node-1", phase="Failed")
    pod["spec"]["containers"] = [{"name": "catalogue-build", "resources": {"limits": {"cpu": "2", "memory": "90Mi"}}}]
    pod["status"]["containerStatuses"] = [{"state": {"terminated": {"exitCode": 137, "reason": "OOMKilled"}}}]

    view = cp.build_view([_job(failed=1, conditions=[{"type": "Failed", "status": "True"}]), pod])

    assert view["state"] == "failed"
    assert (view["pods"][0]["ended_reason"], view["pods"][0]["memory_limit_bytes"]) == ("OOMKilled", 90 * cp.MIB)


def test_the_builds_new_resources_replace_the_ones_the_charts_policy_pins_and_nothing_else():
    # The API server refuses a build whose resources differ from the policy's, so a missed pin stops every build.
    chart = images.REPO_ROOT / "infra/helm/platform"
    values = yaml.safe_load((chart / "values.yaml").read_text())["cellctl"]["catalogueBuildResources"]
    pin = re.compile(r"c\.resources\.(requests|limits) == \{\{ \.Values\.cellctl\.catalogueBuildResources\.\1 \| toJson \}\}")
    pins = [match[0].replace(match[0].split(" == ")[1], json.dumps(values[match[1]], separators=(",", ":"), sort_keys=True))
            for match in pin.finditer((chart / "templates/cellctl.yaml").read_text())]
    policy = {"spec": {"validations": [{"expression": " && ".join(["c.env == [{'name': 'TMPDIR'}]", *pins])},
                                       {"expression": "true"}]}}
    lowered = {kind: {**profile, "memory": "90Mi"} for kind, profile in values.items()}

    changed = cp.with_build_resources(policy, lowered)

    assert len(pins) == 2
    expression = changed["spec"]["validations"][0]["expression"]
    assert expression.count('"memory":"90Mi"') == 2 and expression.startswith("c.env == [{'name': 'TMPDIR'}] && ")
    assert values["limits"]["memory"] not in expression
    assert cp.with_build_resources(changed, values) == policy  # what the harness puts back is what the chart rendered
    assert cp.with_build_resources({"spec": {"validations": [{"expression": "true"}]}}, lowered) is None


def test_the_missed_build_is_counted_from_cellctls_own_log_line_and_only_since_the_scenario_began(caplog):
    with caplog.at_level(logging.WARNING):
        reconcile._log_missing_build("0123456789abcdef", "failed")
    line = caplog.messages[0]
    text = (f"2026-01-01T10:00:00.123456789Z {line}\n2026-01-01T11:00:00.123456789Z {line}\n"
            "error: the server closed the stream\n2026-01-01T11:00:01Z another line\n")
    began = dt.datetime(2026, 1, 1, 10, 30, tzinfo=UTC)

    assert cp.count_lines(text, began, "0123456789abcdef", "no finished catalogue build", "(failed)") == 1
    assert cp.count_lines(text, began, "0123456789abcdef", "no finished catalogue build", "(cut-short)") == 0


def test_every_scenario_set_upgrades_first_with_the_build_that_the_others_measure_against_and_has_a_release_for_each():
    for names in cp.SCENARIO_SETS.values():
        assert next(name for name in names if name != "serving_alone") == "completed_build"
        assert len(names) <= len(cp.RELEASES) and set(names) <= set(cp.SCENARIOS)
    # The large vault is read alone before any build runs beside it.
    assert cp.SCENARIO_SETS["vault-size"][0] == "serving_alone"


# Logs as a cloud cell does: the product's redaction and JSON formatter, two adoption and route events and a
# plain line, which the redaction blanks.
CLOUD_CELL_LOG = """
import json, logging, sys
sys.path.insert(0, sys.argv[1])
from exomem import privacy_log
from exomem.log_events import JsonLinesFormatter, log_event
privacy_log.install_hosted_log_redaction()
handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonLinesFormatter())
log = logging.getLogger("exomem.rehearsal")
log.addHandler(handler)
log.setLevel(logging.INFO)
log_event(log, logging.INFO, sys.argv[2], fields={"outcome": "adopted", "staged": 1, "cleanup": "done"})
log.info("lexical catalogue pages materialized route=rebuilt")
log_event(log, logging.INFO, sys.argv[3], fields={"route": "rebuilt", "basis": "identity", "reparsed": 0, "removed": 0,
                                                  "inserted": 12000, "unchanged": 0, "elapsed_ms": 88000})
"""


def test_the_adoption_and_rebuild_evidence_survives_a_cloud_cells_log_redaction():
    # A cloud cell blanks every plain log line, so reading free text would see no adoption and no rebuild at all.
    result = subprocess.run([sys.executable, "-c", CLOUD_CELL_LOG, str(images.REPO_ROOT / "src"), cp.ADOPTION_EVENT,
                             cp.ROUTE_EVENT], env={**os.environ, "EXOMEM_CLOUD_CELL": "1"}, capture_output=True,
                            text=True, check=True)
    records = [json.loads(line) for line in result.stdout.splitlines()]
    events = [{"event": r["event"], "fields": r.get("fields") or {}} for r in records]

    log = cp.catalogue_log(events)

    assert "materialized" not in records[1]["message"]  # the redaction ran, so this is what a cloud cell keeps
    assert log["adoption"] == ["adopted"]
    assert [r["inserted"] for r in log["rebuilt"]] == [12000] and log["reconciled"] == []


@pytest.mark.parametrize("product", ["exomem", "evermatter"])
def test_the_cells_log_is_read_oldest_first_under_either_product_name(tmp_path, product):
    for name, outcome in ((f"{product}.log.2", "first"), (f"{product}.log.1", "second"), (f"{product}.log", "last")):
        (tmp_path / name).write_text(json.dumps({"event": cp.ADOPTION_EVENT, "fields": {"outcome": outcome}}) + "\n")

    result = subprocess.run([sys.executable, "-c", cp.LOG, cp.ADOPTION_EVENT],
                            env={**os.environ, "EVERMATTER_LOG_DIR": str(tmp_path)}, capture_output=True, text=True,
                            check=True)

    assert [event["fields"]["outcome"] for event in json.loads(result.stdout)] == ["first", "second", "last"]


def _watched(kind: str, uid: str, *, build: bool, deleting: bool = False) -> str:
    metadata = {"name": f"pod-{uid}", "uid": uid, "labels": BUILD_LABELS if build else {"app": "cell"},
                **({"deletionTimestamp": "2026-01-01T10:05:00Z"} if deleting else {})}
    return json.dumps({"type": kind, "object": {"kind": "Pod", "metadata": metadata}}, indent=4)


def test_the_build_counts_as_gone_before_the_stop_only_when_the_watch_saw_its_pod_deleted_first():
    # kubectl prints each watch event as an indented object; the order of those events is the only proof of "before".
    serving_stops = _watched("MODIFIED", "old", build=False, deleting=True)
    build_deleted = _watched("DELETED", "b1", build=True)
    start = [_watched("ADDED", "old", build=False), _watched("ADDED", "b1", build=True)]

    in_order = cp.watch_events("\n".join([*start, build_deleted, serving_stops]))
    too_late = cp.watch_events("\n".join([*start, serving_stops, build_deleted]))
    cut_short = cp.watch_events("\n".join([*start, build_deleted]) + '\n{"type": "MOD')

    assert cp.stop_order(in_order, "old")[0] is True
    assert cp.stop_order(too_late, "old")[0] is False
    assert cp.stop_order(cut_short, "old") == (False, "the pod watch saw no stop of the serving pod")


def test_the_forced_boundary_is_a_whole_minute_the_chart_accepts_after_the_restart_margin():
    now = dt.datetime(2026, 1, 1, 10, 5, 20, tzinfo=UTC)

    window = cp.plan_force_window(now, lead_seconds=90)

    assert window.boundary_at == dt.datetime(2026, 1, 1, 10, 30, tzinfo=UTC)
    assert window.force_minutes == 30 and window.window_hour == 10
    assert window.start_at == window.boundary_at - dt.timedelta(seconds=90)


def test_a_boundary_too_late_in_the_hour_moves_to_the_next_hours_half_past():
    # forceMinutes counts back from the hour end and is at most 30, so the next hour half past is the first fit.
    now = dt.datetime(2026, 1, 1, 10, 58, 0, tzinfo=UTC)

    window = cp.plan_force_window(now, lead_seconds=60)

    assert window.boundary_at == dt.datetime(2026, 1, 1, 11, 30, tzinfo=UTC) and window.window_hour == 11


def test_a_scenario_that_would_cross_midnight_waits_until_just_after_it_and_one_that_ends_before_starts_at_once():
    # cellctl re-dates the window annotations at 00:00 UTC; a wrong day here would hold a run for a day or move its window.
    late = dt.datetime(2026, 1, 1, 23, 30, 0, tzinfo=UTC)

    assert cp.seconds_until_day_fits(late, 45 * 60) == 35 * 60
    assert cp.seconds_until_day_fits(late, 20 * 60) == 0


def test_the_window_opens_at_once_when_the_work_ends_before_the_boundary_and_waits_for_the_next_hour_otherwise():
    early = dt.datetime(2026, 1, 1, 10, 10, 0, tzinfo=UTC)
    late = dt.datetime(2026, 1, 1, 10, 55, 0, tzinfo=UTC)

    assert cp.seconds_until_window_fits(early, 540, 1) == 0
    assert cp.seconds_until_window_fits(late, 540, 1) == 5 * 60 + cp.WINDOW_OPEN_MARGIN
    with pytest.raises(ValueError, match="cannot fit"):
        cp.seconds_until_window_fits(early, 3500, 1)


def _node(cpu: str) -> dict:
    return {"metadata": {"name": "node-1"}, "status": {"allocatable": {"cpu": cpu}}}


def _requesting(cpu: str, *, node: str = "node-1", phase: str = "Running", init: str | None = None) -> dict:
    spec = {"nodeName": node, "containers": [{"resources": {"requests": {"cpu": cpu}}}]}
    if init:
        spec["initContainers"] = [{"resources": {"requests": {"cpu": init}}}]
    return {"spec": spec, "status": {"phase": phase}}


def test_free_cpu_counts_the_scheduler_view_of_running_pods_and_not_finished_ones():
    # Counting a finished pod, or an init container's request twice, would size the filler wrong and let the build bind.
    pods = [_requesting("500m"), _requesting("250m", init="1"), _requesting("2", phase="Succeeded"),
            _requesting("3", node="node-2")]

    assert cp.free_cpu(_node("4"), pods) == Decimal("2.5")


def test_the_filler_leaves_less_than_the_build_requests_and_is_skipped_when_the_node_is_already_that_full():
    assert cp.filler_millicores(Decimal("3"), "2") == 1500
    assert cp.filler_millicores(Decimal("1.5"), "2") is None


RELEASE = "registry.test/cell:v3"
SETTLED_ROW = {"observed_state": "running", "ready": True, "hold_kind": None, "observed_image": RELEASE}


def _cell_statefulset(**annotations: str) -> dict:
    return {"kind": "StatefulSet", "metadata": {"name": "cell", "annotations": {
        "exomem.io/upgrade-window": "4 default", **annotations}}}


def test_a_hold_annotation_left_after_the_ready_exit_blocks_the_next_scenario_while_the_row_still_reads_ready():
    # cellctl acts on the left annotations at its next pass and stops the upgraded cell on its previous image;
    # a gate that read only the row would start the next scenario on that cell.
    left = _cell_statefulset(**{"exomem.io/hold": "upgrade", "exomem.io/previous-image": "registry.test/cell:v2"})

    failed = cp.scenario_gate(SETTLED_ROW, left, {"paused": False}, RELEASE)

    assert list(failed) == ["statefulset_carries_no_hold"]
    assert "exomem.io/previous-image" in failed["statefulset_carries_no_hold"]


def test_a_cell_held_again_on_its_previous_image_fails_the_serving_and_the_image_gates():
    held = {"observed_state": "stopped", "ready": False, "hold_kind": "upgrade", "observed_image": "registry.test/cell:v2"}

    failed = cp.scenario_gate(held, _cell_statefulset(), {"paused": False}, RELEASE)

    assert set(failed) == {"cell_serving_with_no_hold", "cell_on_the_released_image"}


def test_a_paused_rollout_blocks_the_next_scenario_even_when_the_cell_serves_its_release():
    # Only an operator resumes the rollout, and the next release would never reach the cell.
    paused = {"paused": True, "error_code": "upgrade_failed", "held_cell_id": "0123456789abcdef"}

    failed = cp.scenario_gate(SETTLED_ROW, _cell_statefulset(), paused, RELEASE)

    assert list(failed) == [cp.ROLLOUT_GATE] and "upgrade_failed" in failed[cp.ROLLOUT_GATE]


def test_a_settled_cell_passes_an_unpublished_release_is_not_judged_and_an_unread_statefulset_never_passes():
    on_older = {**SETTLED_ROW, "observed_image": "registry.test/cell:v2"}

    assert cp.scenario_gate(SETTLED_ROW, _cell_statefulset(), {}, RELEASE) == {}
    assert cp.scenario_gate(on_older, _cell_statefulset(), {}, None) == {}
    assert list(cp.scenario_gate(SETTLED_ROW, None, {}, RELEASE)) == ["statefulset_carries_no_hold"]


RECEIPT = {"queued_write": {"ref": "evermatter://queued-write/1", "status": "accepted"}}


CELL, CANARY = "0123456789abcdef", "fedcba9876543210"
OOM = {"reason": "OOMKilled", "exitCode": 137, "finishedAt": "2026-01-01T10:00:00Z"}


def _serving_pod(cell: str = CELL, *, restarts: int = 0, state: dict | None = None, last: dict | None = None,
                 phase: str = "Running", stopping: bool = False, uid: str = "") -> dict:
    status = {"name": "exomem", "ready": True, "restartCount": restarts, "state": state or {"running": {}},
              "lastState": {"terminated": last} if last else {}}
    return {"kind": "Pod", "metadata": {"name": "cell-0", "namespace": cp.namespace_name(cell), "uid": uid or f"uid-{cell}", "labels": {},
                                        **({"deletionTimestamp": "2026-01-01T10:00:00Z"} if stopping else {})},
            "spec": {"containers": [{"name": "exomem"}]}, "status": {"phase": phase, "containerStatuses": [status]}}


READING = {"memory_current": 700, "memory_peak": 900, "memory_limit": 1000, "memory_unreclaimable": 500, "memory_limit_hits": 3,
           "memory_kills": 0, "memory_kinds": {"anon": 400, "file": 200}, "ready": {"repair": {"phase": "idle"}}, "threads": [1, 2]}


def _read_ok(*_args, **_kwargs) -> SimpleNamespace:
    return SimpleNamespace(returncode=0, stdout=json.dumps(READING), stderr="")


def _run(name: str = "completed_build", **ctx) -> cp.Run:
    context = SimpleNamespace(a=SimpleNamespace(cell_id=CANARY), b=SimpleNamespace(cell_id=CELL), **{
        "kube_json": lambda *_args: {"items": []}, **ctx})
    settings = SimpleNamespace(idle_minutes=1, force_minutes=1)
    plan = SimpleNamespace(settings=settings, scaled=float, notes=12000, scenarios="memory-limit",
                           images=("cell:2", "cell:3", "cell:4"))
    return cp.Run(context, plan, {"checks": {}}, name)


@pytest.mark.parametrize("pod, ends", [
    (_serving_pod(), 0),
    (_serving_pod(phase="Pending", state={"waiting": {"reason": "ContainerCreating"}}), 0),
    (_serving_pod(restarts=1, last=OOM), 1),
    (_serving_pod(state={"terminated": OOM}), 1),
    (_serving_pod(restarts=1, state={"waiting": {"reason": "CrashLoopBackOff"}}, last=OOM), 2),
    (_serving_pod(state={"terminated": OOM}, stopping=True), 0),
    (_serving_pod(restarts=1, last=OOM, state={"terminated": OOM}, stopping=True), 1),
], ids=["serving", "starting", "restarted", "ended-now", "waiting-to-restart-again", "planned-stop", "died-before-its-planned-stop"])
def test_an_end_of_the_serving_container_counts_once_and_not_when_the_stop_was_planned(pod, ends):
    assert cp.serving_health(pod)["ends"] == ends


def test_an_evicted_pod_counts_as_an_end_and_a_build_or_seeding_pod_is_not_a_serving_pod():
    evicted = _serving_pod()
    evicted["status"] = {"phase": "Failed", "reason": "Evicted"}
    build, helper = _serving_pod(), _serving_pod()
    build["metadata"]["labels"] = BUILD_LABELS
    helper["spec"]["containers"] = [{"name": "helper"}]

    assert cp.serving_health(evicted)["ends"] == 1
    assert cp.serving_pods([evicted, build, helper]) == [evicted]


def _cells(pods: list[dict], **ctx) -> tuple[cp.Cells, list[dict]]:
    kept: list[dict] = []
    context = _run(kube_json=lambda *_args: {"items": pods}, **{"exec_in": _read_ok, **ctx}).ctx
    return cp.Cells(context, SimpleNamespace(sample=kept.append)), kept


def test_each_sample_keeps_both_cells_restarts_and_memory_by_kind_and_the_receipt_keeps_the_highest():
    pods = [_serving_pod(CANARY, restarts=2, last=OOM), _serving_pod(), _serving_pod("a" * 16)]
    cells, kept = _cells(pods)

    assert cells.baseline() == {"canary": 2, "scenario-cell": 0}
    cells.look()
    cells.look()  # not due yet, so it reads nothing

    assert [(row["role"], row["restarts"], row["last_termination_reason"], row["last_exit_code"]) for row in kept] == [
        ("canary", 2, "OOMKilled", 137), ("scenario-cell", 0, None, None)]
    assert all(row["cgroup"]["memory_kinds"] == {"anon": 400, "file": 200} and row["cgroup"]["ready"] and
               "threads" not in row["cgroup"] for row in kept)
    summary = cp.serving_summary(cells.rows)[1]
    assert (summary["memory_current_bytes"], summary["memory_peak_bytes"], summary["memory_kinds_highest_bytes"]) == (
        700, 900, {"anon": 400, "file": 200})


def test_a_failed_reading_leaves_memory_unknown_and_still_tells_the_restarts():
    cells, kept = _cells([_serving_pod(restarts=1, last=OOM)], exec_in=lambda *_args, **_kwargs: SimpleNamespace(
        returncode=1, stdout="", stderr="container not found"))
    with pytest.raises(cp.ServingDeath):
        cells.look()

    assert kept[0]["cgroup"] is None and kept[0]["unread"] and kept[0]["restarts"] == 1
    assert cp.serving_summary(cells.rows)[0]["memory_peak_bytes"] is None


@pytest.mark.parametrize("meets", ["touch", "poll", "row-wait"])
def test_an_end_outside_a_planned_stop_is_raised_with_its_reason_wherever_the_scenario_meets_it(monkeypatch, meets):
    """A touch takes a refused request as a busy cell, so a death that it meets must not read as one more refusal."""

    _no_pause(monkeypatch)
    pods = [_serving_pod(CANARY), _serving_pod()]

    async def row(_cell_id):
        return {"observed_state": "running", "ready": False}

    async def rollout():
        return {}

    run = _run(kube_json=lambda *_args: {"items": pods}, cell=row, rollout=rollout, runtime_pod=lambda _cell_id: pods[1],
               exec_in=lambda *args, **_kwargs: SimpleNamespace(returncode=137, stdout="", stderr=""))
    run.cells.look()
    pods[1] = _serving_pod(restarts=1, last=OOM)
    run.cells.looked_at = None if meets != "touch" else run.cells.looked_at  # a failed read looks at once, due or not
    steps = {"touch": lambda: run.touch(), "poll": lambda: asyncio.run(run.poll()),
             "row-wait": lambda: asyncio.run(run.wait_row(CELL, lambda _row: False, timeout=60, description="the cell"))}

    with pytest.raises(cp.ServingDeath, match="scenario-cell.*OOMKilled, exit code 137"):
        steps[meets]()
    assert not issubclass(cp.ServingDeath, StepFailure)
    run.cells.look(force=True)  # one end fails one scenario, not every later one too


def test_a_failure_that_a_serving_containers_end_caused_names_that_end_first(monkeypatch):
    _no_pause(monkeypatch)
    run = _run(kube_json=lambda *_args: {"items": [_serving_pod(restarts=1, last=OOM)]}, exec_in=_read_ok)

    said = asyncio.run(cp._cause(run, StepFailure("the build never started")))

    assert said.startswith("the scenario-cell's serving container ended") and said.endswith("the build never started")
    assert asyncio.run(cp._cause(run, StepFailure("another failure"))) == "another failure"


def test_a_planned_restart_is_followed_by_one_ordinary_request():
    # cellctl reads no idle age from a process that has had no request, so without one only the forced boundary upgrades it.
    run, touches = _run(), []
    run.record["image"] = "cell:2"

    async def watch(_done, **_kwargs):
        return "ready"

    run.watch, run.touch = watch, lambda: touches.append("request") or True

    assert asyncio.run(cp._wait_ready_on_target(run)) == "ready"
    assert touches == ["request"] and run.record["requests_after_restart"] == ["answered"]


def _alone(monkeypatch) -> tuple[cp.Run, list[str]]:
    """The ten-minute reading with a clock that only its pauses move."""

    now, did = [0.0], []

    async def pause(seconds: float) -> None:
        now[0] += seconds

    async def nothing(*_args, **_kwargs) -> None: ...

    monkeypatch.setattr(cp.asyncio, "sleep", pause)
    monkeypatch.setattr(cp, "time", SimpleNamespace(monotonic=lambda: now[0]))
    run = _run("serving_alone")
    run.settle, run.park_window, run.facts = nothing, lambda: None, lambda _what: {"vault": {"notes": 1}}
    run.touch = lambda: did.append("search") or True
    return run, did


def test_the_reading_alone_lasts_ten_minutes_with_searches_and_edits_and_publishes_nothing(monkeypatch):
    run, did = _alone(monkeypatch)

    async def save_edit(_run, _phrase, _token, _saved):
        did.append("edit")
        if did.count("edit") == 2:
            raise StepFailure("the edit exited 1")  # one refused call is a reading, and the ten minutes go on
        return True, ""

    monkeypatch.setattr(cp, "_save_edit", save_edit)
    asyncio.run(cp._serving_alone(run, {}))

    assert run.record["alone"]["seconds"] >= cp.ALONE_SECONDS - cp.POLL_SECONDS
    assert (did.count("search"), did.count("edit")) == (10, 4)
    assert run.checks == {"every_search_answered": True, "every_edit_written": False} and "image" not in run.record


def test_a_container_that_ends_during_the_reading_alone_ends_the_reading(monkeypatch):
    run, did = _alone(monkeypatch)

    async def save_edit(*_args):
        return True, ""

    pods = [_serving_pod()]
    run.ctx.kube_json, run.ctx.exec_in = lambda *_args: {"items": pods}, _read_ok
    monkeypatch.setattr(cp, "_save_edit", save_edit)
    run.touch = lambda: did.append("search") or (len(did) == 3 and pods.__setitem__(0, _serving_pod(restarts=1, last=OOM))) or True

    with pytest.raises(cp.ServingDeath, match="OOMKilled"):
        asyncio.run(cp._serving_alone(run, {}))
    assert len(did) == 3


@pytest.mark.parametrize("dies", [False, True], ids=["searchable", "dies-while-it-builds"])
def test_the_notes_are_written_to_the_stopped_cell_by_the_restores_helper_and_the_cell_then_starts_on_them(monkeypatch, dies):
    """The helper's manifest is the shipped renderer's own, so this also fails when that renderer changes its contract."""

    _no_pause(monkeypatch)
    order: list[str] = []
    cell = {"observed_state": "running", "ready": True, "hold_kind": None}
    held = iter([0, 7, 12000])
    restarted = []

    async def fetchrow(_sql, _cell_id, was, wanted):
        assert cell["observed_state"] == was
        order.append(wanted)
        cell.update(observed_state=wanted, ready=wanted == "running")
        return {"cell_id": CELL}

    async def read_cell(_cell_id):
        return dict(cell)

    async def nothing(*_args, **_kwargs):
        return "token"

    def kubectl(*args, input_text=None, **_kwargs):
        if args[0] == "apply":
            pod = json.loads(input_text)
            assert pod["spec"]["containers"][0]["image"] == image and pod["metadata"]["name"] == cp.SEED_POD
            assert pod["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] == "cell-data"
        if args[0] == "exec":
            assert args[-4:-2] == ("12000", "/data/vault/Notes/Catalogue r1") and cell["observed_state"] == "stopped"
        order.append({"apply": "helper", "exec": "write", "delete": "helper gone"}.get(args[0], args[0]))
        return SimpleNamespace(returncode=0, stdout='{"notes": 12000, "bytes": 1}\n', stderr="")

    def kube_json(*args):
        if args[1] == "statefulset":
            return {"spec": {"template": {"spec": {"containers": [{"name": "exomem", "image": image}]}}}}
        return {"items": [_serving_pod(restarts=1, last=OOM) if restarted else _serving_pod()]}

    def exec_in(_namespace, _pod, *command, **_kwargs):
        script, args = command[2], command[3:]
        if script == cp.NOTES_ROOT:
            answer = "/data/vault/Notes"
        elif script == cp.MCP_PROBE:
            order.append("search")
            if dies:
                restarted.append(True)
                return SimpleNamespace(returncode=137, stdout="", stderr="")
            answer = {"is_error": False, "result": {"found": args[0]}}
        elif script == cp.HELD_PAGES:
            answer = next(held)
        else:
            answer = READING
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer), stderr="")

    image = "registry/cell@sha256:" + "a" * 64
    monkeypatch.setattr(cp.substrate_mod, "seed_invite", nothing)
    ctx = _run(fetchrow=fetchrow, cell=read_cell, kubectl=kubectl, kube_json=kube_json, exec_in=exec_in, identify=nothing,
               runtime_pod=lambda _cell_id: _serving_pod(), substrate=None, browser=SimpleNamespace(redeem_invite=nothing),
               stack=SimpleNamespace(run_id="r1")).ctx
    ctx.b.email, record = "tenant-b@example.com", {}
    provision = cp._provision(ctx, _run().plan, record, cp.Cells(ctx))

    if dies:
        with pytest.raises(cp.ServingDeath, match="OOMKilled"):
            asyncio.run(provision)
        assert order.count("search") == 1
        return
    assert asyncio.run(provision) == "Catalogue r1"
    assert order == ["stopped", "helper", "wait", "write", "helper gone", "running", "search", "search", "search"]
    assert record["fixture"]["written_while"] == "stopped" and record["fixture"]["pages_held"] == 12000


def test_the_seeding_script_writes_the_notes_with_the_sentinel_in_the_first(tmp_path):
    folder = tmp_path / "Notes" / "Fixture"
    done = subprocess.run([sys.executable, "-I", "-c", cp.SEED, "3", str(folder), "sentinel-1", "2"], capture_output=True, text=True,
                          check=True)

    assert json.loads(done.stdout)["notes"] == 3 == len(list(folder.glob("*.md")))
    assert [path.name for path in folder.glob("*.md") if "sentinel-1" in path.read_text()] == ["note-00000.md"]


def test_a_failure_keeps_both_cells_current_and_previous_logs_their_repair_events_and_the_kernels_log(monkeypatch, tmp_path):
    asked = []

    def kubectl(*args, **_kwargs):
        asked.append(args)
        return SimpleNamespace(returncode=0, stdout="line\n", stderr="")

    monkeypatch.setattr(cp, "kernel_log", lambda: SimpleNamespace(stdout="Memory cgroup out of memory\n", stderr=""))
    events = [{"event": "lexical_repair_started"}]
    ctx = _run(kubectl=kubectl, kube_json=lambda *_args: {"items": [_serving_pod()]}, stack=SimpleNamespace(workdir=tmp_path),
               exec_in=lambda *args, **_kwargs: SimpleNamespace(returncode=0, stdout=json.dumps(events))).ctx
    diagnostics = cp.Diagnostics(ctx)

    written = diagnostics.capture_failure("completed_build-failure", cp.Cells(ctx, diagnostics))

    logs = {(args[2], "--previous" in args) for args in asked if args[0] == "logs"}
    assert logs == {(cp.namespace_name(cell), previous) for cell in (CELL, CANARY) for previous in (True, False)}
    assert all((diagnostics.root / name).is_file() for name in written)
    assert "Memory cgroup" in (diagnostics.root / "completed_build-failure-runner-dmesg.txt").read_text()
    found = json.loads((diagnostics.root / "completed_build-failure-catalogue-events.json").read_text())
    assert found == {"canary": "unread: no serving pod", "scenario-cell": events}


def _no_pause(monkeypatch) -> None:
    async def pause(_seconds: float) -> None: ...

    monkeypatch.setattr(cp.asyncio, "sleep", pause)


# The product's answers to a save, reduced: a busy cell refuses it inside an ordinary result, with the wait it advises.
SAVED = {"user_summary": "Saved -> the edit", "title": "the edit"}
BUSY = {"error": {"code": "COLLECTION_STORE_BUSY", "retry": {"tool": "create_note", "after_s": 1}}}
INVALID = {"error": {"code": "INVALID_NOTE", "message": "The title is empty."}}


def _edited_cell(answers: list[dict], states: list[str], lands_after: int):
    """A cell that writes the note, named by its title as the product names it, only after `lands_after` looks for it."""

    looks: list[str] = []

    def in_cell(script: str, *args: str, what: str):
        if script == cp.MCP_PROBE and args[1] == "write":
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
            looks[:] = [] if "error" in answer else [args[0]]
            return {"is_error": False, "result": answer}
        if script == cp.MCP_PROBE and args[1] == "search":
            return {"is_error": False, "result": {}}
        if script == cp.MCP_PROBE:
            assert args == (RECEIPT["queued_write"]["ref"], "receipt")
            return {"is_error": False, "result": {"queued_write": {"state": states.pop(0) if len(states) > 1 else states[0]}}}
        if script == cp.TOKEN_NOTES and looks:
            looks.append(args[0])
        landed = [f"Knowledge Base/Notes/Insights/{looks[0]}.md"] if looks and len(looks) > lands_after else []
        if script == cp.MANIFEST:
            return {"seed.md": [1, 1, "a"], **{path: [1, 1, "b"] for path in landed}}
        return landed if script == cp.TOKEN_NOTES else {"staged": [cp.STAGED_PREFIX + "new.sqlite"]}

    return in_cell


@pytest.mark.parametrize("answers, answered, states, lands_after, written", [
    ([SAVED], "committed", [], 0, True),
    ([BUSY, BUSY, SAVED], "committed", [], 0, True),
    ([BUSY], "busy", [], 10**6, False),
    ([INVALID], "refused", [], 10**6, False),
    ([RECEIPT], "accepted", ["queued", "applying", "applied"], 3, True),
    ([RECEIPT], "accepted", ["applied"], 4, True),
    ([RECEIPT], "accepted", ["queued"], 0, False),
    ([RECEIPT], "accepted", ["queued", "failed"], 10**6, False),
    ([RECEIPT], "accepted", ["applied"], 10**6, False),
    ([SAVED], "committed", [], 10**6, False),
], ids=["committed", "busy-then-committed", "always-busy", "refused", "accepted-then-applied",
        "applied-before-its-note-shows", "never-settles", "fails", "never-lands", "committed-without-a-note"])
def test_the_edits_footprint_is_read_once_its_save_has_settled_and_its_note_is_on_disk(
        monkeypatch, answers, answered, states, lands_after, written):
    _no_pause(monkeypatch)
    clock = iter(range(0, 10**6, 5))  # each look at the clock is five seconds later
    monkeypatch.setattr(cp, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    run = _run()
    run.in_cell = _edited_cell(list(answers), list(states), lands_after)

    footprint = asyncio.run(cp._edit_before_stop(run))

    assert run.checks["edit_after_the_build_written"] is written, run.record["edit"]
    assert (run.record["edit"]["answered"], run.record["edit"]["settled"]) == (answered, answered == "committed" or states[-1:] == ["applied"])
    if lands_after < 10**6:
        assert run.checks["edit_created_its_note"] and footprint["added"] == [footprint["note"]]
    else:
        assert not run.checks["edit_created_its_note"] and footprint["note"] is None


def test_the_probe_finds_a_note_whose_file_is_named_by_its_title(tmp_path):
    folder = tmp_path / "Knowledge Base/Notes/Insights"
    folder.mkdir(parents=True)
    for name in ("Edited after the build 0a1b2c3d.md", "Edited after the build ffffffff.md", "0a1b2c3d.json"):
        (folder / name).write_text("text")

    found = subprocess.run([sys.executable, "-c", cp.TOKEN_NOTES, "0a1b2c3d"], capture_output=True, text=True, check=True,
                           env={"EVERMATTER_VAULT_PATH": str(tmp_path)})

    assert json.loads(found.stdout) == ["Knowledge Base/Notes/Insights/Edited after the build 0a1b2c3d.md"]


@pytest.mark.parametrize("answers, states", [([SAVED], []), ([RECEIPT], ["queued"]), ([BUSY], [])],
                         ids=["committed", "accepted", "busy"])
def test_the_wait_for_the_edits_note_never_lets_the_cell_go_idle(monkeypatch, answers, states):
    """An idle cell stops for its upgrade, and a look at the vault's files is no request."""

    now, asked = [0.0], []

    async def pause(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(cp.asyncio, "sleep", pause)
    monkeypatch.setattr(cp, "time", SimpleNamespace(monotonic=lambda: now[0]))
    run, cell = _run(), _edited_cell(list(answers), list(states), 10**6)

    def in_cell(script: str, *args: str, what: str):
        now[0] += 3.0  # an exec into the cell takes seconds
        if script == cp.MCP_PROBE:
            asked.append(now[0])
        return cell(script, *args, what=what)

    run.in_cell = in_cell
    asyncio.run(cp._save_edit(run, "Edited 0a1b2c3d", "0a1b2c3d", {}))

    gaps = [later - earlier for earlier, later in zip(asked, [*asked[1:], now[0]], strict=True)]
    assert now[0] >= cp.EDIT_TIMEOUT and max(gaps) < run.plan.settings.idle_minutes * 60 / 2
    assert run.last_touch == asked[-1]


def test_the_report_keeps_what_every_failed_check_saw():
    run = _run()
    run.check("passes", True, said="unused")
    run.check("fails", False, blocking=False, said="the reason")
    with pytest.raises(StepFailure, match="another reason"):
        run.check("ends_the_scenario", False, said="another reason")
    assert run.record["failed_checks"] == {"fails": "the reason", "ends_the_scenario": "another reason"}


WHOLE = {"events": 0, "journals_without_a_head": 0, "issues": []}


def _finish_a_build(monkeypatch, run, manifests, edited: list[str], in_cell, after_edit=dict, chains=WHOLE, **fakes) -> None:
    """Run the completed build's scenario to its end over the two vault manifests, with every wait answered at once."""

    async def nothing(*_args, **_kwargs) -> None: ...

    async def watch(_done, **_kwargs):
        run.last_view = {"state": "complete"}
        return SimpleNamespace(build={"bound": True, "state": "running"}, idle={"last_request_age_seconds": 10**6},
                               attempting=False, row={"hold_kind": None}, serving={"old": "serving"}, mono=0.0)

    async def edit(_run):
        return {"added": edited, "changed": [], "removed": [], "note": edited[0], "after": after_edit()}

    manifests = iter(manifests)
    for name, fake in {"_begin": nothing, "_manifest": lambda _run, _when: next(manifests), "_wait_ready_on_target": nothing,
                       "_staged_before_stop": lambda _run, _view: "new", "_edit_before_stop": edit,
                       "_common_checks": lambda _run, _ready: None,
                       "_after_restart": lambda _run: {"identity": "new-identity", "live_matches": True}, **fakes}.items():
        monkeypatch.setattr(cp, name, fake)
    run.open_window, run.watch, run.touch, run.outcome_seen = nothing, watch, lambda: True, "succeeded"
    run.in_cell = lambda script, *args, what: (
        {args[0]: True} if script == cp.CATALOGUED else chains if script == cp.JOURNAL_CHAINS else in_cell(script, *args))
    run.catalogue_log = lambda: {"adoption": ["adopted"], "rebuilt": [], "reconciled": []}
    run.cellctl_lines, run.finish = lambda _text: [], lambda: None
    asyncio.run(cp._completed_build(run, {"fixture_folder": "Seeded"}))


def _event(kind: str = "disclosure", phase: str = "recorded", number: int = 1) -> str:
    return json.dumps({"event_type": kind, "phase": phase, "outcomes": [], "seq": number, "timestamp": "2026-01-01T10:00:00Z"}) + "\n"


@pytest.mark.parametrize("before, edited, after, name, error", [
    (_event(), _event(), _event() * 3, None, None),
    (None, None, _event() * 2, None, None),
    (None, _event(), _event() * 2, None, None),
    (_event(), _event(), _event() + _event("critical", "intent"), None, None),
    (_event(), _event(), _event("token_mint") + _event(), None, "its earlier content changed"),
    (_event() * 2, _event() * 2, _event(), None, "its earlier content changed"),
    (_event(), _event() + _event(number=2), _event() + _event(number=3), None, "its earlier content changed"),
    (_event(), _event(), _event() + _event()[:-9], None, "it does not end with a whole event"),
    (_event(), _event(), _event() + "not an event\n", None, "an added line is not an event: JSONDecodeError"),
    (_event(), _event(), _event() * 2, "other.jsonl", None),
], ids=["grew", "new", "new-with-the-edit", "another-kind", "rewritten", "cut", "lost-a-line-of-the-edit", "half-a-line",
        "no-event", "another-file-beside-it"])
def test_only_disclosures_added_to_an_unchanged_journal_are_no_change_beyond_the_edit(
        monkeypatch, tmp_path, before, edited, after, name, error):
    """The cell's background work adds them after the save's answer, so the edit's own footprint can miss them."""

    note = "Notes/Edited 0a1b2c3d.md"
    path = f"Knowledge Base/_Governance/events/{'0a' * 16}/{name or '2026-01.jsonl'}"
    journal = tmp_path / path
    journal.parent.mkdir(parents=True)
    (tmp_path / "Notes").mkdir()

    def in_cell(script: str, *args: str) -> dict:
        ran = subprocess.run([sys.executable, "-c", script, *args], capture_output=True, text=True, check=True,
                             env={"EVERMATTER_VAULT_PATH": str(tmp_path)})
        return json.loads(ran.stdout)

    def manifest(content: str | None) -> dict:
        if content is not None:
            journal.write_text(content)
        return in_cell(cp.MANIFEST)

    def manifests():
        yield manifest(before)
        (tmp_path / note).write_text("text")
        yield manifest(after)

    run, passes = _run(), error is None and name is None and "critical" not in after
    try:
        _finish_a_build(monkeypatch, run, manifests(), [note], in_cell, after_edit=lambda: manifest(edited))
    except StepFailure:
        assert not passes

    changes = run.record["vault_changes"]
    assert run.checks["vault_changed_only_by_the_edit"] is passes
    assert changes["unexpected"]["beyond_the_edit"] == ([] if passes else [path])
    if name is None:
        assert (changes["journals"][path]["accepted"], changes["journals"][path]["error"]) == (passes, error)
        assert not passes or changes["journals"][path]["events"] == {
            "disclosure/recorded": after.count("\n") - (before or "").count("\n")}


@pytest.mark.parametrize("codes, without_a_head, passes", [
    ([], 0, True), (["anchor_lag"], 0, True), (["truncated_tail"], 0, False), (["broken_link", "sequence_break"], 0, False),
    ([], 1, False),
], ids=["whole", "a-line-not-yet-counted", "the-last-line-lost", "a-line-between-lost", "no-head-to-compare-with"])
def test_an_event_lost_at_the_stop_fails_the_build_though_no_manifest_saw_it(monkeypatch, tmp_path, codes, without_a_head, passes):
    """An event can be written after the edit's manifest. Only the head that the cell records then tells of its loss."""

    # The product's modules need more than this project installs, so its answer is given here and its names are checked.
    answer = {"instances": {"a": {"tail_seq": 3}, "b": {"tail_seq": 1}}, "unanchored_instances": without_a_head,
              "issues": [{"code": code} for code in codes]}
    product = (images.REPO_ROOT / "src/evermatter/governance/receipts.py").read_text()
    assert all(name in product for name in ("def verify_chain(", *(f'"{name}"' for name in (*codes, *answer, "tail_seq", "code"))))
    package = tmp_path / "evermatter" / "governance"
    package.mkdir(parents=True)
    (package / "receipts.py").write_text(f"def verify_chain(_vault): return {answer!r}\n")
    said = subprocess.run([sys.executable, "-c", cp.JOURNAL_CHAINS], capture_output=True, text=True, check=True,
                          env={"EVERMATTER_VAULT_PATH": str(tmp_path), "PYTHONPATH": str(tmp_path)}).stdout
    run, note = _run(), "Notes/Edited 0a1b2c3d.md"

    _finish_a_build(monkeypatch, run, [{}, {note: [1, 1, "a"]}], [note], None, chains=json.loads(said))

    assert run.record["governance_journals"] == {"events": 4, "journals_without_a_head": without_a_head, "issues": codes}
    assert run.checks["governance_journals_lost_no_event"] is passes and run.checks["vault_changed_only_by_the_edit"]
    assert run.problems == ([] if passes else ["governance_journals_lost_no_event"])


@pytest.mark.parametrize("lost, failed", [
    ("_staged_before_stop", {"staged_copy_read_before_stop", "staged_catalogue_is_the_new_identity"}),
    ("_edit_before_stop", {"edit_read_before_stop", "edit_caught_up_in_the_live_catalogue"}),
])
def test_one_lost_reading_before_the_stop_leaves_the_other_proof_whole(monkeypatch, lost, failed):
    run, note = _run(), "Notes/Edited 0a1b2c3d.md"

    def absent(*_args):
        raise StepFailure("the runtime is absent")

    after = {} if lost == "_edit_before_stop" else {note: [1, 1, "a"]}
    _finish_a_build(monkeypatch, run, [{}, after], [note], None, **{lost: absent})

    assert set(run.problems) == failed and run.record["phase"] == "unrelated_state"
    assert run.record["failed_checks"][next(name for name in failed if "read_before" in name)] == "the runtime is absent"


def test_a_completed_build_leaves_its_memory_to_the_next_scenarios_when_a_later_check_fails(monkeypatch):
    run, shared = _run(), {}

    async def nothing(*_args, **_kwargs) -> None: ...

    async def watch(_done, *, what: str, **_kwargs):
        if what == "the idle attempt to start":
            raise StepFailure("the attempt never started")
        run.last_view = {"state": "complete", "started_at": "2026-01-01T10:00:00Z", "completed_at": "2026-01-01T10:03:00Z"}
        run.samples = [{"mono": 1.0, "memory_unreclaimable": 700}, {"mono": 2.0, "memory_unreclaimable": 900}]
        return SimpleNamespace(build={"bound": True, "state": "complete"}, idle=None, attempting=False,
                               row={"hold_kind": None}, serving={"old": "serving"})

    async def edit(_run):
        return {"added": [], "changed": [], "removed": [], "note": None}

    monkeypatch.setattr(cp, "_begin", nothing)
    monkeypatch.setattr(cp, "_manifest", lambda _run, _when: {})
    monkeypatch.setattr(cp, "_staged_before_stop", lambda _run, _view: "new")
    monkeypatch.setattr(cp, "_edit_before_stop", edit)
    run.open_window, run.watch, run.touch = nothing, watch, lambda: True

    with pytest.raises(StepFailure, match="never started"):
        asyncio.run(cp._completed_build(run, shared))
    assert shared["unreclaimable_bytes"] == 900


def test_a_build_that_cannot_be_sized_stops_before_it_publishes_its_release(monkeypatch):
    began = []

    async def begin(run) -> None:
        began.append(run.name)

    monkeypatch.setattr(cp, "_begin", begin)
    for name in ("near_limit_build", "killed_build"):
        with pytest.raises(StepFailure, match="was not measured"):
            asyncio.run(cp.SCENARIOS[name][0](_run(name), {"build_resources": {}}))
    assert began == []


@pytest.mark.parametrize("window_works, dies", [(True, None), (False, None), (True, "completed_build"), (True, "killed_build")],
                         ids=["the-cell-takes-the-release", "the-cell-cannot", "its-serving-container-ended", "one-ends-after-a-pass"])
def test_a_scenario_that_stops_early_does_not_leave_its_release_to_the_next(monkeypatch, window_works, dies):
    """The stage publishes one release per scenario, and the next scenario starts from a cell that runs the last one."""

    cell = {"observed_state": "running", "ready": True, "hold_kind": None, "observed_image": "cell:1"}
    order: list[str] = []

    async def read_cell(_cell_id):
        return dict(cell)

    async def rollout():
        return {"paused": False}

    async def wait_row(_run, _cell_id, done, **_kwargs):
        if not done(cell):
            raise StepFailure("the cell did not take the release")

    async def open_window(run, **_kwargs):
        order.append(f"window for {run.name}")
        if window_works:
            cell["observed_image"] = run.record["image"]

    async def stops_early(run, _shared):
        order.append(run.name)
        run.record["image"] = run.plan.images[run.index]
        raise cp.ServingDeath("an early stop") if dies == run.name else StepFailure("an early stop")

    pods: list[dict] = []

    async def passes(run, _shared):
        order.append(run.name)
        if dies == run.name:  # after the scenario's own last look
            pods.append(_serving_pod(restarts=1, last=OOM))
        run.record["image"] = cell["observed_image"] = run.plan.images[run.index]

    async def provision(_ctx, _plan, _record, _cells):
        return "Fixture"

    class NoDiagnostics:
        def __init__(self, _ctx) -> None: ...
        def follow_cellctl(self) -> None: ...
        def sample(self, _row) -> None: ...
        def capture(self, *_args) -> list[str]: return []
        def capture_failure(self, label, _cells) -> list[str]: return order.append(label) or [label]
        def stop(self) -> dict: return {}

    _no_pause(monkeypatch)
    monkeypatch.setattr(cp, "GATE_SETTLE_SECONDS", 0)
    monkeypatch.setattr(cp, "seconds_until_day_fits", lambda _now, _span: 0)
    monkeypatch.setattr(cp, "Diagnostics", NoDiagnostics)
    monkeypatch.setattr(cp, "_provision", provision)
    monkeypatch.setattr(cp, "_configuration", lambda _ctx, _plan: {
        "cellctl_environment": {cp.RESOURCES_ENV: "{}"}, "build_profile": {}})
    monkeypatch.setattr(cp.Run, "open_window", open_window)
    monkeypatch.setattr(cp.Run, "wait_row", wait_row)
    monkeypatch.setattr(cp.Run, "touch", lambda run: order.append(f"request for {run.name}") or True)
    monkeypatch.setattr(cp, "SCENARIOS", {"completed_build": (stops_early, 1), "near_limit_build": (passes, 1),
                                          "killed_build": (passes, 1)})
    read = SimpleNamespace(returncode=0, stdout='{"metadata": {}}')
    ctx = _run(cell=read_cell, rollout=rollout, kube_json=lambda *_args: {"items": pods}, exec_in=_read_ok, kubectl=lambda *args, **kwargs: read,
               report=SimpleNamespace(overlays=[], stages={"catalogue_prewarm": {}})).ctx

    with pytest.raises(StepFailure, match="an early stop"):
        asyncio.run(cp.run_catalogue_prewarm(ctx, _run().plan))

    scenarios = ctx.report.stages["catalogue_prewarm"]["evidence"]["scenarios"]
    first = scenarios["completed_build"]
    # The evidence is read before the recovery replaces the pod, whose previous log says why its container ended.
    assert order[:3] == ["completed_build", "completed_build-failure", "window for completed_build"]
    assert (first["state"], first["failure"], first["failure_diagnostics"]) == ("FAILED", "an early stop", ["completed_build-failure"])
    if window_works:
        assert order[3] == "request for completed_build"
        assert first["recovery"]["outcome"] == "recovered" and not first["gate_after"]["failed"]
        late = dies == "killed_build"
        assert [scenarios[name]["state"] for name in ("near_limit_build", "killed_build")] == ["PASS", "FAILED" if late else "PASS"]
        assert ("OOMKilled" in scenarios["killed_build"].get("failure", "")) is late is ("killed_build-late-failure" in order)
    else:
        assert first["recovery"]["outcome"] == "failed" and "cell_on_the_released_image" in first["gate_after"]["failed"]
        assert [scenarios[name]["state"] for name in ("near_limit_build", "killed_build")] == ["BLOCKED", "BLOCKED"]
