from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]

FULL_CI_JOBS = {
    "frozen-verifier",
    "cloud-cellctl",
    "retrieval-quality",
    "semantic-write-latency",
    "graph-convergence",
    "docker",
}

#: The two sharded test tiers: (job id, the scope step's shard-count variable,
#: EVERMATTER_TEST_TIER value).
#: Together with the nightly-owned tests/test_latency_gate.py (the
#: `retrieval-latency` job) they cover exactly the previous lean suite —
#: pinned below by test_pr_tiers_partition_the_lean_suite_exactly.
PR_TIER_JOBS = (
    ("core-tests", "CORE_SHARDS", "core"),
    ("harness-tests", "HARNESS_SHARDS", "harness"),
)

#: Wall-clock session caps, enforced by pytest in each parallel worker lane.
CORE_SESSION_TIMEOUT = 1800
HARNESS_SESSION_TIMEOUT = 1320
HARNESS_MODULES_FILE = ROOT / "tests" / "harness_modules.txt"
NIGHTLY_OWNED_MODULE = "tests/test_latency_gate.py"

#: The test jobs the release PR skips. Lint, build, specs, capabilities, the
#: wheel onboarding gate and release evidence still run on it; the full run at
#: its base is its test proof.
RELEASE_PR_SKIPPED_JOBS = {
    "timing-tests",
    "core-tests",
    "recall-structural-reference",
    "harness-tests",
    "windows-held-filesystem",
    "tui",
    "link-capture",
    "product-e2e",
}


def _triggers(workflow: dict) -> dict:
    # PyYAML 1.1 parses the unquoted workflow key `on` as boolean true.
    return workflow.get("on") or workflow[True]


def _workflow_text() -> str:
    return (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def _workflow() -> dict:
    return yaml.safe_load(_workflow_text())


def _latency_workflow() -> dict:
    # Latency measurements run nightly and on dispatch; the Full gate does not wait for them.
    return yaml.safe_load(
        (ROOT / ".github/workflows/latency-measurements.yml").read_text(encoding="utf-8")
    )


def _cross_platform_workflow() -> dict:
    return yaml.safe_load(
        (ROOT / ".github/workflows/cross-platform.yml").read_text(encoding="utf-8")
    )


def _run_step(job: dict) -> dict:
    return next(step for step in job["steps"] if step.get("name", "").startswith("Run tests"))


def _harness_modules_from_file() -> list[str]:
    lines = HARNESS_MODULES_FILE.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


@pytest.mark.parametrize("job_id", [row[0] for row in PR_TIER_JOBS])
def test_pr_tiers_exercise_native_mcp_sdk_fields(job_id: str) -> None:
    assert _run_step(_workflow()["jobs"][job_id])["env"].get(
        "FASTMCP_MCP_CAMELCASE_COMPAT"
    ) == "false"


@pytest.mark.parametrize("job_id,shards,tier", PR_TIER_JOBS)
def test_pr_tier_lanes_have_time_bounds_and_versioned_timing_evidence(
    job_id: str, shards: str, tier: str
) -> None:
    workflow = _workflow()
    job = workflow["jobs"][job_id]

    assert job["timeout-minutes"] == (40 if tier == "core" else 30)
    run_step = _run_step(job)
    # Aggregate case durations overlap across workers; enforce the wall-clock caps directly.
    session_timeout = CORE_SESSION_TIMEOUT if tier == "core" else HARNESS_SESSION_TIMEOUT
    assert f"--session-timeout={session_timeout}" in run_step["run"]
    # Room for the checkout, the setup and the last test, so that pytest stops first and reports.
    assert session_timeout + 300 <= job["timeout-minutes"] * 60
    assert "--durations=50" in run_step["run"]
    assert "--durations-min=1" in run_step["run"]
    assert (
        f"--junitxml=test-results/junit-{tier}-"
        "${{ matrix.python-version }}-shard-${{ matrix.shard }}.xml"
    ) in run_step["run"]
    assert run_step["env"]["EVERMATTER_TEST_TIER"] == tier

    junit_step = next(
        step for step in job["steps"] if step.get("name") == "Upload test timing evidence"
    )
    assert junit_step["uses"].startswith("actions/upload-artifact@")
    assert junit_step["if"] == "always()"
    assert junit_step["with"]["name"] == (
        f"{tier}-py${{{{ matrix.python-version }}}}-shard-${{{{ matrix.shard }}}}-junit"
    )
    assert junit_step["with"]["path"] == (
        f"test-results/junit-{tier}-"
        # The glob also uploads the fresh-process check's junit files, which the queue reads.
        "${{ matrix.python-version }}-shard-${{ matrix.shard }}*.xml"
    )
    assert junit_step["with"]["if-no-files-found"] == "warn"


@pytest.mark.parametrize("job_id,shards,tier", PR_TIER_JOBS)
def test_pr_tier_lanes_use_isolated_shards(
    job_id: str, shards: str, tier: str
) -> None:
    workflow = _workflow()
    job = workflow["jobs"][job_id]
    matrix = job["strategy"]["matrix"]

    # The scope job alone chooses runtimes, shards and changed-test groups
    # (test_change_scope_builds_each_events_test_matrices covers each event).
    # An empty matrix is a pull request without test changes, so the job skips.
    assert matrix == {"include": f"${{{{ fromJSON(needs.scope.outputs.{tier}_matrix) }}}}"}
    condition = " ".join(job["if"].split())
    assert f"needs.scope.outputs.{tier}_matrix != '[]'" in condition
    assert "needs.scope.outputs.release != 'true'" in condition
    scope_env = next(
        step for step in workflow["jobs"]["scope"]["steps"] if step.get("id") == "docs-scope"
    )["env"]
    assert int(scope_env[shards]) > 1
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["requires-python"] == ">=3.11", "the PR leg is the supported floor"
    assert json.loads(scope_env["FULL_PYTHON_VERSIONS"])[0] == "3.11", "the floor is listed first"
    # The matrices take Full from release_evidence.py's decision, which must run first.
    steps = [step.get("id") for step in workflow["jobs"]["scope"]["steps"]]
    assert steps.index("scope") < steps.index("docs-scope")
    assert scope_env["FULL"] == "${{ steps.scope.outputs.full }}"

    shard_label = "${{ matrix.selection || format('shard {0}/{1}', matrix.shard, matrix.splits) }}"
    assert job["name"] == f"{tier} tests (py${{{{ matrix.python-version }}}}, {shard_label})"

    command = _run_step(job)["run"]
    assert "--splits=${{ matrix.splits }}" in command
    assert "--group=${{ matrix.shard }}" in command
    algorithm = "least_duration" if tier == "core" else "duration_based_chunks"
    assert f"--splitting-algorithm={algorithm}" in command
    assert '--durations-path="$EXOMEM_DURATIONS_PATH"' in command

    # The tier suites share the environment the lean lane always had: full
    # history for the benchmark contract receipts, the pinned Bun runtime,
    # the bounded bubblewrap install, and a current lockfile.
    checkout = next(
        step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")
    )
    assert checkout["with"]["fetch-depth"] == 0
    assert any(step.get("name") == "Install pinned Bun runtime" for step in job["steps"])
    assert any(
        step.get("name") == "Install process-isolation runtime" for step in job["steps"]
    )
    assert any(step.get("name") == "Verify lockfile is current" for step in job["steps"])

    assert HARNESS_MODULES_FILE.is_file()

    smoke_steps = [
        step for step in job["steps"] if step.get("name", "").startswith("Sample vault")
    ]
    if job_id == "core-tests":
        assert len(smoke_steps) == 1
        assert smoke_steps[0]["if"] == "matrix.shard == 1"
    else:
        assert smoke_steps == []


@pytest.mark.parametrize("job_id,shards,tier", PR_TIER_JOBS)
def test_nightly_full_runs_store_and_upload_refreshed_durations(
    job_id: str, shards: str, tier: str
) -> None:
    """The recorded test times come from Full runs, never from a commit.

    A committed file went stale once (#425). Nightly/dispatch full runs measure
    durations (`--store-durations`) and upload the per-shard result as an
    artifact; the `test-times` job merges them with
    `scripts/refresh_test_durations.py`.
    """
    job = _workflow()["jobs"][job_id]
    command = _run_step(job)["run"]
    store = " ".join(command.split())
    # The scope job's Full decision, so a merge queue dispatch never stores durations.
    assert "${{ needs.scope.outputs.full == 'true' && '--store-durations --clean-durations' || '' }}" in store

    durations_step = next(
        step for step in job["steps"] if step.get("name") == "Upload refreshed test durations"
    )
    assert durations_step["uses"].startswith("actions/upload-artifact@")
    assert durations_step["with"]["name"] == (
        f"test-durations-{tier}-py${{{{ matrix.python-version }}}}"
        "-shard-${{ matrix.shard }}"
    )
    assert durations_step["with"]["path"] == _run_step(job)["env"]["EXOMEM_DURATIONS_PATH"]

    assert (ROOT / "scripts/refresh_test_durations.py").is_file()


def test_no_shard_splits_by_recorded_times() -> None:
    """Shards that read different times would each skip tests that the other one skips too."""
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        if path.name == "cloud-cellctl.yml":
            continue  # The live cluster suite has its own file, which no job writes.
        text = path.read_text(encoding="utf-8")
        assert ".test_durations.json" not in text, path.name
        paths = set(re.findall(r"--durations-path=(\S+)", text))
        assert paths <= {'"$EXOMEM_DURATIONS_PATH"'}, path.name
        writers = re.findall(r"^.*(?:cp|curl|download|>).*\$EXOMEM_DURATIONS_PATH.*$", text, re.MULTILINE)
        assert not writers, path.name
    assert not (ROOT / ".test_durations.json").exists(), "no commit holds a measured time of these tests"


def test_a_full_main_run_publishes_the_merged_times_of_every_test_job() -> None:
    jobs = _workflow()["jobs"]
    publish = jobs["test-times"]
    measuring = {name for name, job in jobs.items() for step in job.get("steps", [])
                 if step.get("name") == "Upload refreshed test durations"}
    assert measuring and set(publish["needs"]) == {"scope", *measuring}
    download = next(step for step in publish["steps"] if "download-artifact" in step.get("uses", ""))
    uploads = [step["with"]["name"] for name in measuring for step in jobs[name]["steps"]
               if step.get("name") == "Upload refreshed test durations"]
    assert all(name.startswith(download["with"]["pattern"].removesuffix("*")) for name in uploads)
    for name in measuring:
        steps = jobs[name]["steps"]
        at, step = next((at, step) for at, step in enumerate(steps) if step.get("name") == "Upload refreshed test durations")
        # pytest-split adds up a failed attempt and its rerun, so a job with a failed test uploads no times:
        # without a status function, a condition holds only after every earlier step passed.
        assert step["if"] == "${{ needs.scope.outputs.full == 'true' }}", name
        assert [other for other in steps[:at] if other.get("name", "").startswith("Run tests")], name
    # A failed shard must not stop the others' times, and only a run on main may publish.
    assert publish["if"] == (
        "${{ !cancelled() && needs.scope.outputs.full == 'true' && github.ref == 'refs/heads/main' }}")
    # The readers look for this name, and for a file of the same name inside.
    upload = next(step["with"] for step in publish["steps"] if "upload-artifact" in step.get("uses", ""))
    assert (upload["name"], upload["path"]) == ("test-times", "test-times.json")
    # Without any passing test job there is no file, which is no fault of this job.
    assert upload["if-no-files-found"] == "warn"


def test_each_job_that_fetches_the_test_times_may_read_artifacts_and_write_nothing() -> None:
    jobs = _workflow()["jobs"]
    fetching = {
        name: step for name, job in jobs.items() for step in job.get("steps", [])
        if "scripts/refresh_test_durations.py" in step.get("run", "") or "scripts/test_change.py" in step.get("run", "")
        or "FULL_PYTHON_VERSIONS" in step.get("env", {})
    }
    assert set(fetching) == {"scope", "core-tests", "test-times"}
    for name, step in fetching.items():
        assert jobs[name]["permissions"] == {"actions": "read", "contents": "read"}, name
        assert step["env"]["GH_TOKEN"] == "${{ github.token }}", name


def test_harness_module_list_is_pinned_to_the_import_derivation() -> None:
    """tests/harness_modules.txt cannot silently diverge from the imports.

    The harness tier runs exactly the benchmark-importing test modules; the
    core tier ignores exactly that list. The list is checked in (CI must not
    depend on a generator running), and this pin re-derives it by import
    inspection so a new benchmark-importing test module fails here — loudly,
    with the regeneration command — instead of silently landing in the wrong
    tier.
    """
    script = ROOT / "scripts" / "generate_harness_modules.py"
    assert script.is_file(), "the harness-module derivation script must exist"
    spec = importlib.util.spec_from_file_location("generate_harness_modules_under_test", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    derived = module.derive_harness_modules()
    assert HARNESS_MODULES_FILE.is_file(), (
        "tests/harness_modules.txt is missing; generate it with "
        "`uv run python scripts/generate_harness_modules.py --write`"
    )
    assert _harness_modules_from_file() == derived, (
        "tests/harness_modules.txt is stale; regenerate with "
        "`uv run python scripts/generate_harness_modules.py --write`"
    )
    # ~109 modules at introduction. A collapse of the derivation (a rename of
    # the benchmarks dir, a broken AST walk) must read as red, not as an
    # empty-but-green tier.
    assert len(derived) >= 100
    assert NIGHTLY_OWNED_MODULE not in derived
    for module_path in derived:
        assert (ROOT / module_path).is_file(), f"{module_path} is listed but does not exist"


def _collect_items(label: str, tier: str | None, extra_args: list[str]) -> set[str]:
    env = os.environ.copy()
    env.pop("EVERMATTER_TEST_TIER", None)
    env.pop("EVERMATTER_VAULT_PATH", None)
    if tier is not None:
        env["EVERMATTER_TEST_TIER"] = tier
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import json
import sys
import pytest

class Collection:
    def pytest_collection_finish(self, session):
        items = [item.nodeid for item in session.items]
        print("EXOMEM_COLLECTION_ITEMS=" + json.dumps(items))

raise SystemExit(pytest.main(sys.argv[1:], plugins=[Collection()]))
""",
            "--collect-only",
            "-q",
            "--no-header",
            "-p",
            "no:cacheprovider",
            *extra_args,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, (
        f"{label} collection failed (rc={result.returncode}):\n"
        f"{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
    )
    rows = next(
        (
            json.loads(line.removeprefix("EXOMEM_COLLECTION_ITEMS="))
            for line in result.stdout.splitlines()
            if line.startswith("EXOMEM_COLLECTION_ITEMS=")
        ),
        [],
    )
    items = set(rows)
    assert items, f"{label} collection yielded no test nodes"
    return items


@pytest.mark.timeout(1800)
def test_pr_tiers_partition_the_lean_suite_exactly() -> None:
    """core ∪ harness ∪ (nightly-owned latency file) == the previous lean suite.

    The tier split must lose nothing and duplicate nothing: every test the
    lean lane used to run is in exactly one of the core tier, the harness
    tier, or the nightly `retrieval-latency` job's file. Asserted over real
    pytest collections — the same mechanism CI runs — rather than over the
    module lists that configure them, so a tier-selection defect in
    tests/conftest.py fails here and not in coverage.
    """
    full_items = _collect_items("full lean suite", None, [])
    workflow = _workflow()
    core_job = workflow["jobs"]["core-tests"]
    timing_job = workflow["jobs"]["timing-tests"]
    # Job-level environment values select timing cases; runtime defaults live on the steps.
    assert timing_job["env"] == core_job["env"]
    # The scope job names the runtimes that every shard of this run uses.
    assert timing_job["strategy"]["matrix"] == {
        "python-version": "${{ fromJSON(needs.scope.outputs.python_versions) }}"
    }
    assert timing_job["needs"] == core_job["needs"] == "scope", "timing checks must overlap the worker pools"
    serial_selections = list(core_job["env"].values())
    pooled_exclusions = []
    for variable, selection in core_job["env"].items():
        # Pytest separates a node ID from its module path with ::.
        option = "--deselect" if "::" in selection else "--ignore"
        assert f'{option}="${variable}"' in _run_step(core_job)["run"]
        pooled_exclusions.append(f"{option}={selection}")
    serial_step = _run_step(timing_job)
    assert all(f'"${variable}"' in serial_step["run"] for variable in timing_job["env"])
    assert serial_step["if"] == "steps.scope.outputs.docs_only != 'true'"
    assert "--splits" not in serial_step["run"]
    assert "-n " not in serial_step["run"]
    assert "-serial.xml" in serial_step["run"]
    assert serial_step["env"] == _run_step(core_job)["env"]
    assert any(
        step.get("with", {}).get("name") == "core-py${{ matrix.python-version }}-serial-junit"
        and step.get("if") == "always()"
        for step in timing_job["steps"]
    )
    core_items = _collect_items("pooled core tier", "core", pooled_exclusions)
    serial = _collect_items("serial core checks", "core", serial_selections)
    harness_items = _collect_items("harness tier", "harness", [])
    latency_items = _collect_items("nightly latency file", None, [NIGHTLY_OWNED_MODULE])
    latency_job = _latency_workflow()["jobs"]["retrieval-latency"]
    latency_step = next(
        step for step in latency_job["steps"] if step.get("name", "").startswith("Per-lane")
    )
    assert "-n " not in latency_step["run"], "clock checks need an idle runner"
    assert "--splits=4 --group=${{ matrix.shard }}" in latency_step["run"]
    assert "--splitting-algorithm=least_duration" in latency_step["run"]
    assert latency_job["strategy"]["matrix"]["shard"] == [1, 2, 3, 4]
    latency_shards: set[str] = set()
    for shard in latency_job["strategy"]["matrix"]["shard"]:
        selected = _collect_items(
            f"latency shard {shard}", None,
            [NIGHTLY_OWNED_MODULE, "--splits=4", f"--group={shard}",
             "--splitting-algorithm=least_duration"],
        )
        assert not latency_shards & selected, "latency shards repeat cases"
        latency_shards |= selected
    assert latency_shards == latency_items, "latency shards omit or add cases"
    full, core, harness, latency = full_items, core_items, harness_items, latency_items

    assert not core & serial, "the serial checks also run in the worker pool"
    core |= serial
    assert core | harness | latency == full, (
        f"tier union misses {len(full - (core | harness | latency))} node(s) and "
        f"adds {len((core | harness | latency) - full)} node(s)"
    )
    assert not core & harness, f"{len(core & harness)} node(s) collected by both PR tiers"
    assert not core & latency, "the core tier still collects the nightly-owned latency file"
    assert not harness & latency, "the harness tier collects the nightly-owned latency file"


def test_an_unknown_test_tier_fails_collection_loudly() -> None:
    """A typo'd EVERMATTER_TEST_TIER must refuse to collect, not run some suite.

    Silently ignoring an unknown tier value would run the full suite in a job
    that believes it ran one tier — green, with the split quietly gone.
    """
    env = os.environ.copy()
    env.pop("EVERMATTER_VAULT_PATH", None)
    env["EVERMATTER_TEST_TIER"] = "bogus"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--no-header",
            "-p",
            "no:cacheprovider",
            "tests/test_uv_lock_policy.py",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode != 0, "an unknown tier value collected anyway"
    assert "not a CI tier" in result.stdout + result.stderr


def test_every_package_install_is_bounded_and_retried() -> None:
    """A stalled mirror must fail fast and by name, not eat a job's budget.

    `apt-get` blocks forever on a mirror that accepts the connection and then
    stops sending. The isolation-runtime step in `ci.yml` had no bound of its
    own, so one dark mirror held it for 29m26s, exhausted the job's 30-minute
    timeout, and ended the shard `cancelled`. `gate` requires every dependency
    to be `success`, so that read as a failing required check and blocked a
    release twice -- for an outage that never reached a test.

    Both halves are load-bearing and this pins both. `scripts/ci-apt-install.sh`
    bounds each request and retries the fetch; the step timeout is the backstop
    for anything the helper's own bounds miss. A direct `apt-get` in a workflow
    reintroduces the unbounded case, so it fails here rather than in a release.
    """
    offenders: list[str] = []
    workflows = sorted(
        path
        for suffix in ("*.yml", "*.yaml")
        for path in (ROOT / ".github/workflows").glob(suffix)
    )
    assert workflows, "no workflows found; this contract would pass vacuously"

    installs = 0
    for path in workflows:
        workflow = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_name, job in (workflow.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                run = step.get("run") or ""
                if "apt-get" not in run and "ci-apt-install.sh" not in run:
                    continue
                installs += 1
                where = f"{path.name}::{job_name}::{step.get('name', '<unnamed step>')}"
                if "apt-get" in run:
                    offenders.append(
                        f"{where} calls apt-get directly; route it through "
                        "scripts/ci-apt-install.sh so the fetch is bounded"
                    )
                if not isinstance(step.get("timeout-minutes"), int):
                    offenders.append(
                        f"{where} installs packages with no step timeout-minutes; "
                        "without one it inherits the job budget and a stall "
                        "cancels the job instead of failing it"
                    )

    assert installs, "no package installs found; this contract would pass vacuously"
    assert not offenders, "unbounded package installs:\n  " + "\n  ".join(offenders)


def test_the_bounded_install_helper_bounds_each_attempt_not_just_the_loop() -> None:
    """The helper is the only thing standing between CI and an infinite fetch.

    `Acquire::*::Timeout` alone is not that bound, and this is measured: with
    those options set, a fetch still hung for the entire five minutes its caller
    allowed. They govern individual socket operations, so a mirror that dribbles
    or stalls off-socket never trips them.

    The external `timeout` is what actually ends an attempt, and the retry loop
    only means something because of it -- bound the loop instead of the attempt
    and the first stall consumes every retry, which is the bug this file's first
    version shipped. `timeout` must sit inside `sudo` so the kill reaches the
    root-owned `apt-get`; kill `sudo` instead and the child survives holding the
    dpkg lock, so the retry fails on the lock rather than reaching a mirror.
    """
    helper = ROOT / "scripts/ci-apt-install.sh"
    assert helper.is_file()
    script = helper.read_text(encoding="utf-8")

    assert "set -euo pipefail" in script
    # The bound that actually works, ordered so root can signal root.
    assert "sudo timeout --kill-after=10" in script
    assert "sudo apt-get" not in script, (
        "every apt-get must run under the bounded `sudo timeout ... apt-get` "
        "form; a bare `sudo apt-get` is the unbounded fetch again"
    )
    # Retries, which only help once an attempt can end on its own.
    assert 'CI_APT_ATTEMPTS:=3' in script
    assert 'CI_APT_UPDATE_TIMEOUT_SECONDS:=' in script
    assert 'CI_APT_INSTALL_TIMEOUT_SECONDS:=' in script
    # Kept as a cheap inner bound; useful, just never sufficient.
    assert "Acquire::Retries=3" in script
    assert "Acquire::http::Timeout=15" in script
    assert "Acquire::https::Timeout=15" in script


def test_retrieval_gates_run_as_three_independent_jobs() -> None:
    jobs = _workflow()["jobs"]
    latency_jobs = _latency_workflow()["jobs"]

    assert "retrieval-eval" not in jobs
    assert "pytest -m embeddings -v" in jobs["retrieval-quality"]["steps"][-1]["run"]
    assert any(
        "tests/test_latency_gate.py -q" in step.get("run", "")
        for step in latency_jobs["retrieval-latency"]["steps"]
    )
    semantic_command = jobs["semantic-write-latency"]["steps"][-1]["run"]
    assert "scripts/semantic_write_latency.py --check" in semantic_command


def test_latency_measurements_run_nightly_and_do_not_gate_the_release() -> None:
    workflow = _workflow()
    latency = _latency_workflow()
    triggers = _triggers(latency)
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    moved = set(latency["jobs"])
    assert moved == {
        "retrieval-latency", "recall-latency-series", "recall-latency-paired",
        "recall-latency-aggregate", "governance-projection-wire",
        "governance-projection-wire-vector-cpu", "lineage-latency", "read-engine-latency",
    }
    assert not moved & set(workflow["jobs"]), "a moved job is still defined in ci.yml"
    assert not moved & set(workflow["jobs"]["gate"]["needs"]), "the Full gate waits for latency jobs"


def test_paired_recall_shards_raw_cases_and_compares_only_complete_series() -> None:
    jobs = _latency_workflow()["jobs"]
    discovery, sampler, aggregate = (jobs[name] for name in (
        "recall-latency-series", "recall-latency-paired", "recall-latency-aggregate",
    ))
    assert all(job["runs-on"] == "ubuntu-24.04" for job in (discovery, sampler, aggregate))
    assert "needs" not in discovery
    assert set(sampler["needs"]) == {"recall-latency-series"}
    assert set(aggregate["needs"]) == {"recall-latency-series", "recall-latency-paired"}
    assert "!cancelled()" in aggregate["if"]
    assert sampler["strategy"]["matrix"]["shard"] == "${{ fromJSON(needs.recall-latency-series.outputs.shards) }}"
    assert sampler["strategy"]["fail-fast"] is False
    source = discovery["steps"][-1]["run"]
    assert 'git rev-parse --verify "refs/tags/$tag^{commit}"' in source
    assert "benchmarks/recall-latency/profile.json" in source
    sample = next(step for step in sampler["steps"] if "--paired --series" in step.get("run", ""))
    assert '--base-tag "$BASE_TAG" --base-commit "$BASE_COMMIT"' in sample["run"]
    assert '--shard "$SHARD" --shards "$SHARDS"' in sample["run"]
    assert sample["env"]["BASE_COMMIT"] == "${{ needs.recall-latency-series.outputs.base_commit }}"
    assert sample["timeout-minutes"] < sampler["timeout-minutes"]
    assert sampler["steps"][-1]["with"]["name"].endswith("${{ github.run_id }}-${{ github.run_attempt }}")
    download = next(step for step in aggregate["steps"] if "download-artifact" in step.get("uses", ""))
    assert download["with"]["merge-multiple"] is False
    compare = next(step for step in aggregate["steps"] if "--aggregate-paired" in step.get("run", ""))
    assert compare["env"]["PRODUCER_OUTCOME"] == "${{ needs.recall-latency-paired.result }}"
    assert '--producer-outcome "$PRODUCER_OUTCOME"' in compare["run"]
    assert aggregate["steps"][-1]["with"]["name"] == "recall-latency-paired-${{ matrix.series }}"
    instrument_jobs = [name for name, job in jobs.items() if any(
        "tests/test_recall_latency_gate.py" in step.get("run", "") for step in job.get("steps", [])
    )]
    assert instrument_jobs == ["recall-latency-series"]


def test_structural_recall_runs_on_the_pr_runtime_and_reference_sqlite() -> None:
    """A newer planner must not hide corpus scans on the shipped reference SQLite."""
    workflow = _workflow()
    job = workflow["jobs"]["recall-structural-reference"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"] == 15
    assert job["env"]["UV_NO_MANAGED_PYTHON"] == "true"
    assert job["env"]["UV_PYTHON_DOWNLOADS"] == "never"
    verify = next(step for step in job["steps"]
                  if step.get("name") == "Verify reference interpreter and SQLite")
    assert verify["run"].count('assert sqlite3.sqlite_version == "3.45.1"') == 2
    run = next(step for step in job["steps"] if step.get("name") == "Run structural recall gate")
    assert "--python /usr/bin/python3.12" in run["run"]
    assert "tests/test_ranking_catalogue_metadata.py::test_public_recall_work_does_not_scale_with_unrelated_pages" in run["run"]
    assert run["if"] == "steps.scope.outputs.docs_only != 'true'"
    assert "recall-structural-reference" in workflow["jobs"]["gate"]["needs"]
    assert "tests/test_ranking_catalogue_metadata.py" not in _harness_modules_from_file()


def test_governance_wire_characterization_runs_every_registered_route() -> None:
    job = _latency_workflow()["jobs"]["governance-projection-wire"]

    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] == 8
    assert job["strategy"]["fail-fast"] is False
    assert set(job["strategy"]["matrix"]["route"]) == {
        "keyword",
        "bm25",
        "vector-hard-off",
        "rerank-hard-off",
        "clip-hard-off",
        "graph",
        "graph-rerank-hard-off",
        "max-query",
        "max-limit",
        "max-shape",
        "hidden-index-missing",
        "pagination",
    }
    command = job["steps"][-1]["run"]
    assert "--python 3.13" in command
    assert "tests/test_governance_projection_wire_gate.py" in command
    assert job["steps"][-1]["env"]["EVERMATTER_GOVERNANCE_TIMING_ROUTE"] == (
        "${{ matrix.route }}"
    )
    assert job["steps"][-1]["env"]["EVERMATTER_DISABLE_EMBEDDINGS"] == "1"
    assert job["steps"][-1]["env"]["EVERMATTER_DISABLE_CLIP"] == "1"
    assert job["steps"][-1]["env"]["EVERMATTER_DISABLE_RANKING"] == "1"


def test_governance_vector_cpu_wire_characterization_is_exact() -> None:
    job = _latency_workflow()["jobs"]["governance-projection-wire-vector-cpu"]

    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] == 12
    assert job["strategy"]["fail-fast"] is False
    assert set(job["strategy"]["matrix"]["route"]) == {
        "keyword",
        "bm25",
        "vector-live",
        "rerank-hard-off",
        "clip-hard-off",
        "graph",
        "graph-rerank-hard-off",
        "max-query",
        "max-limit",
        "max-shape",
        "hidden-index-missing",
        "pagination",
    }
    step = job["steps"][-1]
    command = step["run"]
    assert "--extra embeddings" in command
    assert "--python 3.13" in command
    assert "tests/test_governance_projection_wire_gate.py" in command
    assert step["env"] == {
        "EVERMATTER_GOVERNANCE_TIMING_PROFILE": "vectors-cpu-torch-v1",
        # The profile certifies the English torch model hosted cells serve.
        "EVERMATTER_RECALL_MODEL": "BAAI/bge-base-en-v1.5",
        "EVERMATTER_GOVERNANCE_TIMING_ROUTE": "${{ matrix.route }}",
        "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
        "EVERMATTER_DISABLE_CLIP": "1",
        "EVERMATTER_DISABLE_RANKING": "1",
        "EVERMATTER_DEVICE": "cpu",
        "EVERMATTER_EMBED_BACKEND": "torch",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def test_full_jobs_share_one_scope_output_and_start_alongside_ordinary_checks() -> None:
    workflow = _workflow()
    assert _triggers(workflow)["pull_request"]["types"] == ["opened", "synchronize", "reopened"]
    jobs = workflow["jobs"]
    assert "needs" not in jobs["scope"] and "if" not in jobs["scope"]
    scope_step = next(step for step in jobs["scope"]["steps"] if step.get("id") == "scope")
    assert scope_step["run"] == "python3 scripts/release_evidence.py scope"
    for name in FULL_CI_JOBS:
        assert "scope" in ([jobs[name]["needs"]] if isinstance(jobs[name]["needs"], str) else jobs[name]["needs"])
        assert "needs.scope.outputs.full == 'true'" in jobs[name]["if"]
    for name in RELEASE_PR_SKIPPED_JOBS:
        assert jobs[name]["needs"] == "scope"
        # The tier jobs also skip on an empty matrix; every one skips on a release PR.
        assert "needs.scope.outputs.release != 'true'" in jobs[name]["if"]
    assert "if" not in jobs["release-evidence"]


def _scope_fixture_git(repository: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repository,
        env={
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        },
        capture_output=True,
        text=True,
        check=True,
    )


#: Jobs that compare the merge tree before narrowing docs-only work.
SCOPED_JOBS = ("scope", "product-e2e")


def _change_scope(
    repository: Path, event: str, matrices: dict[str, str] | None = None, times: dict[str, float] | None = None
) -> tuple[dict[str, str], str]:
    # A new copy of the test times, so the script asks GitHub for none.
    copy = repository / "cache" / "evermatter-tests" / "test-times.json"
    copy.parent.mkdir(parents=True)
    copy.write_text(json.dumps(times or {}))
    output = repository / "scope-output"
    summary = repository / "scope-summary"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ci_change_scope.py"), "the example check"],
        cwd=repository,
        env={
            **os.environ,
            "EVENT_NAME": event,
            "XDG_CACHE_HOME": str(repository / "cache"),
            **(matrices or {}),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    decision = dict(line.split("=", 1) for line in output.read_text().splitlines())
    return decision, summary.read_text() if summary.exists() else ""


@pytest.mark.parametrize(
    "old_path,new_path,earlier_runtime,docs_only",
    [
        ("openspec/spec.md", "openspec/spec.md", False, True),
        ("openspec/spec.md", None, False, True),
        ("docs/guide.md", "docs/guide.md", False, True),
        ("NOTES.md", "NOTES.md", False, True),
        # The sdist readme is a package input.
        ("README.md", "README.md", False, False),
        ("tests/fixtures/note.md", "tests/fixtures/note.md", False, False),
        ("src/example.py", "src/example.py", False, False),
        ("src/example.py", None, False, False),
        ("src/example.py", "openspec/moved.py", False, False),
        ("openspec/spec.md", "src/moved.md", False, False),
        ("openspec/spec.md", "openspec/spec.md", True, False),
    ],
)
def test_change_scope_covers_the_complete_merge_and_both_rename_paths(
    tmp_path: Path, old_path: str, new_path: str | None, earlier_runtime: bool, docs_only: bool
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    _scope_fixture_git(repository, "init", "-b", "main")
    for relative in {old_path, "src/runtime.py"}:
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("initial\n")
    (repository / "tests").mkdir(exist_ok=True)
    (repository / "tests/pr_guard_modules.txt").write_text("# no guard modules\n")
    _scope_fixture_git(repository, "add", ".")
    _scope_fixture_git(repository, "commit", "-m", "initial")
    _scope_fixture_git(repository, "checkout", "-b", "topic")
    if earlier_runtime:
        (repository / "src/runtime.py").write_text("changed runtime\n")
        _scope_fixture_git(repository, "commit", "-am", "runtime change")
    if new_path is None:
        (repository / old_path).unlink()
    elif old_path != new_path:
        destination = repository / new_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        (repository / old_path).rename(destination)
    else:
        (repository / old_path).write_text("changed\n")
    _scope_fixture_git(repository, "add", ".")
    _scope_fixture_git(repository, "commit", "-m", "final change")
    _scope_fixture_git(repository, "checkout", "main")
    _scope_fixture_git(repository, "merge", "--no-ff", "--no-edit", "topic")

    decision, summary = _change_scope(repository, "pull_request")

    if docs_only:
        assert decision == {
            "docs_only": "true",
            "pytest_args": "-m reads_repository_docs --splits=1 --group=1",
            "changed_tests": "",
        }
        assert "shard 1 each run all their marked tests" in summary
        assert "Docs-only change: the example check did not run" in summary
    else:
        assert decision == {
            "docs_only": "false",
            "pytest_args": "",
            "changed_tests": "",
        }
        assert not summary


def test_change_scope_runs_the_pull_requests_own_test_modules_in_measured_groups(tmp_path: Path) -> None:
    """Catches a deleted or crafted module name reaching the changed-tests jobs, and one job too long for its timeout."""
    repository = tmp_path / "repository"
    repository.mkdir()
    _scope_fixture_git(repository, "init", "-b", "main")
    for relative in ("tests/test_changed.py", "tests/test_deleted.py", "tests/test_unchanged.py", "src/runtime.py"):
        (repository / relative).parent.mkdir(parents=True, exist_ok=True)
        (repository / relative).write_text("initial\n")
    durations = {
        "tests/test_changed.py::test_first": 700.0,
        "tests/test_changed.py::test_second": 700.0,
        "tests/test_unchanged.py::test_slow": 5000.0,
    }
    (repository / "tests/harness_modules.txt").write_text("# no harness modules\n")
    (repository / "tests/pr_guard_modules.txt").write_text("# no guard modules\n")
    _scope_fixture_git(repository, "add", ".")
    _scope_fixture_git(repository, "commit", "-m", "initial")
    _scope_fixture_git(repository, "checkout", "-b", "topic")
    (repository / "tests/test_changed.py").write_text("changed\n")
    (repository / "tests/test_deleted.py").unlink()
    # The newline would add a docs_only line to $GITHUB_OUTPUT if the name passed the format check.
    for added in ("tests/store/test_added.py", "tests/helpers.py", "tests/test_crafted\ndocs_only=true\nx=.py"):
        (repository / added).parent.mkdir(parents=True, exist_ok=True)
        (repository / added).write_text("added\n")
    _scope_fixture_git(repository, "add", "-A")
    _scope_fixture_git(repository, "commit", "-m", "test changes")
    _scope_fixture_git(repository, "checkout", "main")
    _scope_fixture_git(repository, "merge", "--no-ff", "--no-edit", "topic")

    decision, _ = _change_scope(
        repository,
        "pull_request",
        {"FULL": "false", "FULL_PYTHON_VERSIONS": '["3.11"]', "CORE_SHARDS": "24", "HARNESS_SHARDS": "6"},
        durations,
    )

    assert decision["docs_only"] == "false"
    assert decision["changed_tests"] == "tests/store/test_added.py tests/test_changed.py"
    # 1400 measured seconds need two groups and the unmeasured added module a third; the unchanged
    # module's time does not count.
    assert json.loads(decision["core_matrix"]) == [
        {"python-version": "3.11", "shard": 1, "splits": 3, "selection": "changed tests 1/3"},
        {"python-version": "3.11", "shard": 2, "splits": 3, "selection": "changed tests 2/3"},
        {"python-version": "3.11", "shard": 3, "splits": 3, "selection": "changed tests 3/3"},
    ]
    assert json.loads(decision["harness_matrix"]) == []


def _load_change_scope():
    spec = importlib.util.spec_from_file_location("ci_change_scope", ROOT / "scripts" / "ci_change_scope.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: A core module and a harness module that exist in this checkout.
_CORE_MODULE = "tests/test_ci_reliability_contract.py"
_HARNESS_MODULE = "tests/test_cjk_readiness.py"


def _guard_scope_decision(tmp_path: Path, changed: str) -> dict[str, str]:
    """The pull-request scope output for a repository whose pull request changes only `changed`."""
    repository = tmp_path / "repository"
    repository.mkdir()
    _scope_fixture_git(repository, "init", "-b", "main")
    for relative in (
        "tests/test_guard_b.py",
        "tests/test_guard_a.py",
        "tests/test_guard_c.py",
        "tests/test_other.py",
        "native/crate/src/lib.rs",
        "native/read-engine/src/note/edited.rs",
        "benchmarks/read_conformance/cli.py",
        "benchmarks/write_conformance/cases.py",
        "src/runtime.py",
        "src/evermatter/edit.py",
        "docs/guide.md",
    ):
        (repository / relative).parent.mkdir(parents=True, exist_ok=True)
        (repository / relative).write_text("/// The body (`edit.apply_section_edit`).\n" if "edited" in relative else "initial\n")
    (repository / "tests/pr_guard_modules.txt").write_text(
        "# guards\ntests/test_guard_b.py\n\ntests/test_guard_a.py\ntests/test_guard_c.py\ntests/test_removed_guard.py\n"
    )
    (repository / "tests/harness_modules.txt").write_text("# no harness modules\n")
    _scope_fixture_git(repository, "add", ".")
    _scope_fixture_git(repository, "commit", "-m", "initial")
    _scope_fixture_git(repository, "checkout", "-b", "topic")
    (repository / changed).write_text("changed\n")
    _scope_fixture_git(repository, "commit", "-am", "change")
    _scope_fixture_git(repository, "checkout", "main")
    _scope_fixture_git(repository, "merge", "--no-ff", "--no-edit", "topic")
    decision, _ = _change_scope(
        repository,
        "pull_request",
        {"FULL": "false", "FULL_PYTHON_VERSIONS": '["3.11", "3.13"]', "CORE_SHARDS": "24", "HARNESS_SHARDS": "6"},
        {"tests/test_guard_a.py::test_slow": 30.0},
    )
    return decision


@pytest.mark.parametrize(
    ("path", "native"),
    [("native/crate/src/lib.rs", "true"), ("benchmarks/read_conformance/cli.py", "true"),
     ("benchmarks/write_conformance/cases.py", "true"), ("src/runtime.py", "false"), ("src/evermatter/edit.py", "true")],
)
def test_a_change_that_can_alter_the_engines_replies_builds_it_on_a_pull_request(tmp_path: Path, path: str, native: str) -> None:
    assert _guard_scope_decision(tmp_path, path)["native"] == native


def test_the_saves_of_the_engine_are_compared_wherever_the_engine_is_built() -> None:
    """Catches a comparison that waits for an engine which nobody built, and a built engine whose saves nobody compares."""
    jobs = _workflow()["jobs"]
    saves = jobs["engine-saves"]
    build = jobs["read-engine-build"]
    (given,) = [step for step in build["steps"] if "upload-artifact" in step.get("uses", "")]
    (taken,) = [step for step in saves["steps"] if "download-artifact" in step.get("uses", "")]
    assert set(saves["needs"]) == {"scope", "read-engine-build"} and saves["if"] == build["if"]
    assert taken["with"]["name"] == given["with"]["name"]
    # Each part has a step, and each file that a step names is there: a pull request without the engine runs none of them.
    steps = [(step.get("if", ""), step.get("run", "")) for step in saves["steps"]]
    assert all(any(f"'{part}'" in condition for condition, _ in steps) for part in saves["strategy"]["matrix"]["part"])
    # A step that serves several parts names the part before each of its lines. A line under another name runs in none.
    lines = [(condition, name) for condition, run in steps for name in re.findall(r"^(\w+): native/", run, re.MULTILINE)]
    assert lines and [name for condition, name in lines if f"'{name}'" not in condition] == []
    files = {file for _, run in steps for file in re.findall(r"native/\w+\.py", run)}
    assert files and [file for file in sorted(files) if not (ROOT / file).is_file()] == []


def test_each_step_whose_service_saves_with_the_engine_has_the_sqlite_for_it() -> None:
    """Catches a step on the runner's own SQLite. Its service offers no save to the engine, so the tests of those saves fail,
    or pass on the saves of Python."""
    started = re.compile(r"\bstore_mode_service\b|^from test_save_route import", re.MULTILINE)
    serving = {path.name for path in (ROOT / "native").glob("test_*.py") if started.search(path.read_text(encoding="utf-8"))}
    steps = [step.get("run", "") for step in _workflow()["jobs"]["engine-saves"]["steps"]]
    found = [run for run in steps if serving & set(re.findall(r"native/(test_\w+\.py)", run))]
    assert len(found) >= 3
    for run in found:
        before, _, _ = run.partition("-m pytest")
        assert "native/shared_store_sqlite.sh" in before and "export LD_PRELOAD" in before, run


def _engine_test_runner():
    spec = importlib.util.spec_from_file_location("engine_run_tests", ROOT / "native/run_tests.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_engine_test_module_is_in_one_part() -> None:
    """Catches a new module that no job runs, one that two jobs run, and one in a folder or under a name that is missed."""
    runner = _engine_test_runner()
    found = {path for form in ("test_*.py", "*_test.py") for path in (ROOT / "native").rglob(form)}
    placed = [module for part in runner.PARTS for module in runner.modules(part)]
    placed += [f"native/test_{name}.py" for name in runner.IN_NO_PART]
    # A step of the job for the saves can name one module in several of its processes.
    saves = [re.findall(r"native/test_\w+\.py", step.get("run", "")) for step in _workflow()["jobs"]["engine-saves"]["steps"]]
    placed += [module for named in saves for module in sorted(set(named))]
    assert sorted(placed) == sorted(path.relative_to(ROOT).as_posix() for path in found), "name it native/test_NAME.py, in one part"


def test_each_part_has_an_engine_job_and_runs_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a part without a job, and a call that leaves out a module or a test."""
    runner = _engine_test_runner()
    job = _workflow()["jobs"]["read-engine-tests"]
    assert sorted(job["strategy"]["matrix"]["part"]) == sorted(runner.PARTS)

    # A test of the debug build's clock runs once, on that build.
    monkeypatch.setenv("EVERMATTER_READ_ENGINE_DEBUG_BINARY", "debug-build")
    for part in runner.PARTS:
        named = [word for _, call in runner.commands(part) for word in call if word.startswith("native/")]
        clock = [node for node in runner.TIMED if node.split("::", 1)[0] in runner.modules(part)]
        assert sorted(named) == sorted([*runner.modules(part), *clock])
        left_out = [word for _, call in runner.commands(part) for word in call if word.startswith("--deselect=")]
        assert left_out == [f"--deselect={node}" for node in clock]
        assert [call for added, call in runner.commands(part) if added.get("EVERMATTER_READ_ENGINE_BINARY") == "debug-build"] == (
            [["-p", "conftest", *clock]] if clock else [])


def _package_modules(node: ast.ImportFrom, name: str) -> Path:
    """The file in the package that a relative import binds ``name`` to, or takes it from."""
    parent = ROOT.joinpath("src/evermatter", *(node.module or "").split("."))
    return next(path for path in (parent / f"{name}.py", parent / name / "__init__.py", parent.with_suffix(".py"))
                if path.is_file())


def test_a_change_to_what_the_engine_embeds_or_its_frame_is_built_from_builds_the_engine() -> None:
    """Catches a Python or data file that can break the engine while the pull request that changes it builds none."""
    needed = {ROOT / "src/evermatter/read_engine_client.py", ROOT / "src/evermatter/session_emission.py"}
    for source in (ROOT / "native").rglob("*.rs"):
        for embedded in re.findall(r'\binclude(?:_str|_bytes)?!\(\s*"([^"]+)"', source.read_text(encoding="utf-8")):
            needed.add((source.parent / embedded).resolve())
    embedded_pack = ROOT / "src/evermatter/vocabulary/packs/core/note-types.yaml"
    assert embedded_pack in needed, "the engine embeds the note types; the search above no longer finds it"
    # The frame of a recall carries the words that this module takes from a pack.
    words = (ROOT / "src/evermatter/working_set_anaphora.py").read_text(encoding="utf-8")
    sent_packs = re.findall(r'\bpack_text\("([^"]+)"\)', words)
    assert sent_packs, "the words of a recall come from a pack; the search above no longer finds it"
    needed |= {embedded_pack.with_name(name) for name in sent_packs}
    # The frame of a page read and of a records query carries values of these, and the words that they give a refusal.
    needed |= {ROOT / "src/evermatter" / f"{name}.py" for name in (
        "collection_store/title_lookup", "kbdir", "record_formats", "row_name_index")}

    # The function that sends the frame, and each module of the package that it takes a part of the frame from.
    door = ast.parse((ROOT / "src/evermatter/read_door_serve.py").read_text(encoding="utf-8"))
    (sender,) = [
        function for function in ast.walk(door) if isinstance(function, ast.FunctionDef)
        and any(isinstance(call, ast.Call) and {"store", "digests", "state"} <= {word.arg for word in call.keywords}
                for call in ast.walk(function))
    ]
    used = {name.id for name in ast.walk(sender) if isinstance(name, ast.Name)}
    for node in ast.walk(door):
        if isinstance(node, ast.ImportFrom) and node.level and (node in door.body or node in ast.walk(sender)):
            needed |= {_package_modules(node, name.name) for name in node.names if name.name in used}
    assert ROOT / "src/evermatter/read_gate.py" in needed, "the frame names the read gate's files"

    prefixes = _load_change_scope().NATIVE_PATHS
    paths = {path.relative_to(ROOT.resolve()).as_posix() for path in needed}
    assert sorted(path for path in paths if not path.startswith(prefixes)) == [], "add these to NATIVE_PATHS"


def test_a_change_to_either_reader_of_the_shared_link_cases_builds_the_engine() -> None:
    """Catches a change to the worker's reader of links that no build of the engine's reader is compared with."""
    prefixes = _load_change_scope().NATIVE_PATHS
    for path in ("src/evermatter/preview_links.py", "tests/fixtures/preview_links.json"):
        assert (ROOT / path).is_file() and path.startswith(prefixes), path


def test_a_change_to_a_settings_file_that_the_engine_writes_too_builds_the_engine() -> None:
    """Catches a new form of a settings file in Python that the engine, which writes the same file, does not get."""
    scope = _load_change_scope()
    settings = (ROOT / "native/read-engine/src/settings/mod.rs").read_text(encoding="utf-8")
    for name in ("reporting_detail", "time_zone_setting"):
        assert f"`{name}`" in settings and (ROOT / f"src/evermatter/{name}.py").is_file(), name
        assert scope.builds_the_engine([f"src/evermatter/{name}.py"], ROOT), name


def test_a_change_to_a_rule_that_the_engine_repeats_for_a_save_builds_the_engine() -> None:
    """Catches a new rule in a Python writer that the engine does not get, so that its saves lose what a person wrote."""
    scope = _load_change_scope()
    writers = ("edit", "held_uploads", "indexes", "markdown_regions", "markdown_relations", "note", "observe_memory", "planning", "preserve", "vault",
               "vault_store/write", "vocabulary/registry", "collection_store/schema")
    assert [name for name in writers if not scope.builds_the_engine([f"src/evermatter/{name}.py"], ROOT)] == []
    assert not scope.builds_the_engine(["src/evermatter/context_views.py", "src/evermatter/edit.md", "tests/test_edit.py"], ROOT)


def _imported_modules(path: Path) -> set[str]:
    """Each module of the package that the file at ``path`` imports anywhere, by its place in the repository."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.ImportFrom) or not (node.level or (node.module or "").split(".")[0] == "evermatter"):
            continue
        base = path.parents[node.level - 1] if node.level else ROOT / "src"
        parent = base.joinpath(*(node.module or "").split("."))
        for name in node.names:
            places = (parent / f"{name.name}.py", parent / name.name / "__init__.py", parent.with_suffix(".py"))
            found |= {place.relative_to(ROOT).as_posix() for place in places if place.is_file()}
    return found


def test_a_change_to_an_access_rule_that_the_engines_tests_use_builds_the_engine() -> None:
    """Catches a module that decides access beside those of NATIVE_PATHS, and that the engine's own tests already use."""
    package = ROOT / "src/evermatter"
    # These three answer whether a page may be read. A module that they and the engine's tests both use holds a part of
    # the rule, but for the modules below: those find, name or parse a file and refuse nobody.
    deciders = [package / "access.py", package / "governance/membership.py", package / "governance/page_admission.py"]
    no_rule = {f"src/evermatter/{name}.py" for name in (
        "context_refs", "extraction_parts", "held_fs", "layout", "memory_refs", "note_types", "preserve",
        "scene_frames", "state_paths", "vault", "vault_store/read", "vocabulary/instances")}
    shared = set().union(*map(_imported_modules, deciders)) & set().union(
        *map(_imported_modules, (ROOT / "native").rglob("*.py")))
    prefixes = _load_change_scope().NATIVE_PATHS
    missing = {module for module in shared if not module.startswith(prefixes)}
    assert missing == no_rule, "add a module that decides access to NATIVE_PATHS, and another one to no_rule"


def test_a_pull_request_that_changes_no_test_still_runs_the_guard_modules(tmp_path: Path) -> None:
    """Catches a change to source breaking a repository-wide invariant that no changed test covers."""
    decision = _guard_scope_decision(tmp_path, "src/runtime.py")

    # Sorted, without the guard that no longer exists, and on every runtime that Full covers.
    assert decision["changed_tests"] == "tests/test_guard_a.py tests/test_guard_b.py tests/test_guard_c.py"
    matrix = json.loads(decision["core_matrix"])
    assert {entry["python-version"] for entry in matrix} == {"3.11", "3.13"}
    # A missing guard measurement must not launch another whole group.
    assert len([entry for entry in matrix if entry["shard"]]) == 2
    # A source change also gets one job for the unchanged tests that it is likely to break.
    assert [entry for entry in matrix if not entry["shard"]] == [
        {"python-version": "3.11", "shard": 0, "splits": 1, "selection": "likely tests"}
    ]
    assert json.loads(decision["harness_matrix"]) == []


def test_a_docs_only_pull_request_runs_no_guard_module(tmp_path: Path) -> None:
    """Catches the guards joining a docs-only pull request, which runs only the tests that read docs."""
    decision = _guard_scope_decision(tmp_path, "docs/guide.md")

    assert decision["changed_tests"] == ""
    assert json.loads(decision["core_matrix"]) == [{"python-version": "3.11", "shard": 1, "splits": 1}]


def test_every_declared_guard_module_is_a_test_module_that_exists() -> None:
    """Catches a renamed or deleted guard module, which the scope step drops silently by design."""
    scope = _load_change_scope()
    listed = [
        line.strip()
        for line in (ROOT / "tests" / "pr_guard_modules.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]

    assert listed
    assert scope.changed_test_modules(listed, ROOT) == sorted(listed)


@pytest.mark.parametrize(
    "paths,full,core,harness",
    [
        # A pull request that changes no test module still runs the guard modules: core on every runtime, and the
        # guards that tests/harness_modules.txt also lists on the floor only.
        (["src/evermatter/__init__.py"], False, {("3.11", "changed"), ("3.13", "changed")}, {("3.11", "changed")}),
        # Its own modules run too: core on every runtime, harness on the floor only.
        (
            ["src/evermatter/__init__.py", _CORE_MODULE, _HARNESS_MODULE],
            False,
            {("3.11", "changed"), ("3.13", "changed")},
            {("3.11", "changed")},
        ),
        # A change to more tests than the shards hold still runs changed-test groups, capped below.
        (
            sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_*.py")),
            False,
            {("3.11", "changed"), ("3.13", "changed")},
            {("3.11", "changed")},
        ),
        # Docs-only runs the marked tests in one shard per tier.
        (["docs/guide.md"], False, {("3.11", 1)}, {("3.11", 1)}),
        # A push to main runs every shard on the floor.
        (None, False, {("3.11", shard) for shard in range(1, 25)}, {("3.11", shard) for shard in range(1, 7)}),
        # Full runs every shard on every runtime.
        (
            None,
            True,
            {(python, shard) for python in ("3.11", "3.13") for shard in range(1, 25)},
            {(python, shard) for python in ("3.11", "3.13") for shard in range(1, 7)},
        ),
    ],
    ids=["pr-without-tests", "pr-with-core-and-harness-tests", "pr-with-most-tests", "docs-only-pr", "push", "full"],
)
def test_change_scope_builds_each_events_test_matrices(
    paths: list[str] | None, full: bool, core: set, harness: set
) -> None:
    """Catches a pull request running every shard again, and a main push or Full run losing shards."""
    if _HARNESS_MODULE not in _harness_modules_from_file():
        pytest.fail(f"{_HARNESS_MODULE} left the harness tier; pick another harness module")
    scope = _load_change_scope()

    built = scope.job_matrices(
        paths, full=full, runtimes=["3.11", "3.13"], core_shards=24, harness_shards=6, durations={}, root=ROOT
    )

    for entries, shard_count in zip(built, (24, 6)):
        for python in {entry["python-version"] for entry in entries}:
            # More groups than shards would put more jobs on a pull request than a push runs.
            assert sum(entry["python-version"] == python for entry in entries) <= shard_count
    for entries, expected in zip(built, (core, harness)):
        assert {
            (entry["python-version"], "changed" if "selection" in entry else entry["shard"])
            for entry in entries
        } == expected
        shards = [entry for entry in entries if "selection" not in entry]
        for entry in shards:
            # A split count above the runtime's shard count leaves groups that no job runs.
            assert entry["splits"] == sum(other["python-version"] == entry["python-version"] for other in shards)


def test_an_unmeasured_changed_module_gets_a_group_of_its_own() -> None:
    """Catches a new module with no recorded durations counted as free, so a slow one shares one group
    with every other changed module and overruns the session timeout."""
    scope = _load_change_scope()
    durations = {"tests/test_known.py::test_a": 10.0}

    measured = scope.changed_test_groups(["tests/test_known.py"], "3.11", durations, 24)
    with_new = scope.changed_test_groups(["tests/test_known.py", "tests/test_new.py"], "3.11", durations, 24)

    assert len(measured) == 1
    assert len(with_new) == 2


@pytest.mark.timeout(300)
def test_changed_tests_selection_keeps_the_tier_and_ignore_rules() -> None:
    """Catches the changed-tests jobs running a module that another tier, the TUI job or a serial job owns."""
    workflow = _workflow()
    core_job = workflow["jobs"]["core-tests"]
    run = _run_step(core_job)["run"]
    tui_directory = workflow["env"]["EXOMEM_TUI_TEST_DIRECTORY"]
    assert '--ignore="$EXOMEM_TUI_TEST_DIRECTORY"' in run
    assert '--changed-tests="$EXOMEM_CHANGED_TESTS"' in run
    # Without it a harness changed-tests group would run the whole harness tier.
    assert '--changed-tests="$EXOMEM_CHANGED_TESTS"' in _run_step(workflow["jobs"]["harness-tests"])["run"]
    serial_module = core_job["env"]["EXOMEM_SERIAL_CORE_MODULE"]
    harness_module = next(
        line
        for line in (ROOT / "tests" / "harness_modules.txt").read_text(encoding="utf-8").splitlines()
        if line.startswith("tests/")
    )
    tui_module = next((ROOT / tui_directory).glob("test_*.py")).relative_to(ROOT).as_posix()
    core_module = "tests/test_ci_reliability_contract.py"
    changed = " ".join((core_module, harness_module, serial_module, tui_module))

    items = _collect_items(
        "changed tests",
        "core",
        [f"--ignore={tui_directory}", f"--ignore={serial_module}", f"--changed-tests={changed}"],
    )

    assert {item.split("::", 1)[0] for item in items} == {core_module}


def test_the_likely_tests_job_loads_its_choice_and_no_other_job_does() -> None:
    """Catches the likely-tests job running the pull request's own modules again, or a whole tier."""
    job = _workflow()["jobs"]["core-tests"]
    steps = {step.get("name", ""): step for step in job["steps"]}

    assert steps["Select the pull request's own test modules"]["if"] == "matrix.selection && matrix.shard != 0"
    choose = steps["Choose the other tests that the change is likely to break"]
    assert choose["if"] == "matrix.shard == 0"
    assert "scripts/test_change.py --base HEAD^1 --ci" in choose["run"] and '>> "$GITHUB_ENV"' in choose["run"]
    run = _run_step(job)["run"]
    # pytest takes the last --group, and entry 0 has no group of its own.
    assert run.index("--group=${{ matrix.shard }}") < run.index("matrix.shard == 0 && '--group=1 -p test_change'")


@pytest.mark.parametrize(
    "event,has_parent",
    [("pull_request", False), ("push", True), ("schedule", True), ("workflow_dispatch", True)],
)
def test_change_scope_runs_everything_for_unknown_history_and_non_pr_events(
    tmp_path: Path, event: str, has_parent: bool
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    _scope_fixture_git(repository, "init", "-b", "main")
    path = repository / "openspec/spec.md"
    path.parent.mkdir()
    path.write_text("initial\n")
    _scope_fixture_git(repository, "add", ".")
    _scope_fixture_git(repository, "commit", "-m", "initial")
    if has_parent:
        path.write_text("changed\n")
        _scope_fixture_git(repository, "commit", "-am", "spec change")

    decision, summary = _change_scope(repository, event)

    assert decision == {
        "docs_only": "false",
        "pytest_args": "",
        "changed_tests": "",
    }
    assert not summary


@pytest.mark.parametrize("job_id", SCOPED_JOBS)
def test_change_scope_compares_the_merge_commit_with_its_base(job_id: str) -> None:
    """A checkout of the PR head would compare only its last commit."""
    job = _workflow()["jobs"][job_id]
    checkout = next(
        step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")
    )
    assert "ref" not in checkout["with"]
    assert checkout["with"]["fetch-depth"] in (0, 2)
    scope = next(
        step for step in job["steps"] if "scripts/ci_change_scope.py" in step.get("run", "")
    )
    assert scope["env"]["EVENT_NAME"] == "${{ github.event_name }}"


def test_change_scope_relies_on_docs_paths_being_outside_package_inputs() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    build = project["tool"]["hatch"]["build"]
    wheel = build["targets"]["wheel"]
    # These distribution roots justify omitting unchanged installed inputs.
    assert set(wheel["packages"]) == {"src/evermatter", "src/exomem", "src/kb_mcp"}
    assert "force-include" not in build and "force-include" not in wheel
    assert set(build["targets"]["sdist"]["include"]) == {"/src", "/LICENSE", "/README.md", "/pyproject.toml"}


def test_release_evidence_is_enforced_on_the_release_pr() -> None:
    """Release checks use the same tested-tree selector as evidence automation."""
    workflow = _workflow()
    job = workflow["jobs"]["release-evidence"]
    report, checkout, install, scope, step, reconcile_checkout, *_, reconcile = job["steps"]
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert "scripts/release_evidence.py" in checkout["with"]["sparse-checkout"]
    assert scope["shell"] == "bash"
    assert "scripts/check_release_pr_files.py" in scope["run"]
    assert step["if"] == (
        "needs.scope.outputs.release == 'true' && needs.scope.outputs.reconcile != 'true'"
    )
    # A reconciliation PR is checked by code from its base, never from its own head.
    assert reconcile_checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert "release_cuts.py check-reconciliation" in reconcile["run"]
    assert step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert step["env"]["GH_REPO"] == "${{ github.repository }}"
    assert step["run"] == 'python3 scripts/release_evidence.py select --source "$BASE_SHA"'
    assert "release-evidence" in workflow["jobs"]["gate"]["needs"]


def test_full_receipt_records_the_checkout_only_after_required_dependencies_pass() -> None:
    steps = _workflow()["jobs"]["gate"]["steps"]
    check, checkout, record, upload = steps
    assert check["name"] == "Require the selected CI tier to succeed"
    for step in (checkout, record, upload):
        assert step["if"] == "needs.scope.outputs.full == 'true'"
    assert record["run"] == "python3 scripts/release_evidence.py record --output full-ci-evidence.json"
    assert upload["with"]["name"] == "full-ci-evidence-${{ github.run_id }}-${{ github.run_attempt }}"
    assert upload["with"]["if-no-files-found"] == "error"


def test_superseded_feedback_runs_cancel_and_one_stable_gate_covers_both_tiers() -> None:
    workflow = _workflow()

    assert workflow["concurrency"] == {
        "group": (
            "ci-${{ (github.event_name == 'schedule' || "
            "github.event_name == 'workflow_dispatch') && "
            "format('full-{0}', github.ref) || "
            "github.event.pull_request.number || github.ref }}"
        ),
        "cancel-in-progress": (
            "${{ github.event_name == 'pull_request' || github.event_name == 'push' }}"
        ),
    }

    gate = workflow["jobs"]["gate"]
    assert gate["name"] == "required CI gate"
    assert gate["if"] == "${{ !cancelled() }}"
    # release-evidence-landed runs after the gate and depends on it.
    # quality and quality-report are the shared engineering-practices check and its report, kept out
    # of the required gate so the required checks stay unchanged; the merge guard reads both. The push-run
    # cancel is a best-effort saving that must not decide evidence, and the tracking
    # issue and the merge queue verdict only report the gate's result. Without new test times, the
    # last published ones stay in use.
    assert set(gate["needs"]) == set(workflow["jobs"]) - {
        "gate",
        "release-evidence-landed",
        "cancel-superseded-push-run",
        "main-failing-issue",
        "merge-queue-verdict",
        "test-times",
        "quality",
        "quality-report",
    }
    # The gate part answers without waiting for a test job; the report part reads their run times.
    assert workflow["jobs"]["quality"]["needs"] == ["scope"]
    assert workflow["jobs"]["quality"]["steps"][-1]["with"] == {"part": "gate"}
    assert "quality" in workflow["jobs"]["quality-report"]["needs"]
    assert workflow["jobs"]["quality-report"]["steps"][-1]["with"] == {"part": "report"}
    assert {"core-tests", "harness-tests"} <= set(gate["needs"])
    assert "test" not in gate["needs"]
    assert gate["steps"][0]["env"]["RESULTS"] == "${{ toJSON(needs) }}"
    full_ci = " ".join(str(gate["steps"][0]["env"]["FULL_CI"]).split())
    assert full_ci == "${{ needs.scope.outputs.full == 'true' }}"
    # The same words start the engine's jobs, so a job that was asked for and skipped is red.
    asked = "needs.scope.outputs.native == 'true' && needs.scope.outputs.release != 'true'"
    assert gate["steps"][0]["env"]["ENGINE_CI"] == f"${{{{ {asked} }}}}"
    assert [_workflow()["jobs"][job]["if"] for job in ("read-engine-build", "read-engine-tests", "engine-saves")] == [asked] * 3
    assert "release-please" not in full_ci



def test_main_failing_issue_runs_only_for_pushes_to_main_and_writes_only_issues() -> None:
    """Catches the tracking job writing issues for a pull request or schedule, or holding wider rights."""
    job = _workflow()["jobs"]["main-failing-issue"]

    assert job["needs"] == "gate"
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main'" in job["if"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}


@pytest.mark.parametrize(
    "full_ci,engine_ci,results,failures",
    [
        (False, False, {"core-tests": "success", "retrieval-quality": "skipped"}, []),
        (True, True, {"core-tests": "success", "retrieval-quality": "success"}, []),
        (True, True, {"core-tests": "success", "retrieval-quality": "skipped"}, ["retrieval-quality"]),
        (False, False, {"build": "failure", "core-tests": "cancelled"}, ["build", "core-tests"]),
        (False, False, {"read-engine-build": "skipped", "read-engine-tests": "skipped"}, []),
        (False, True, {"read-engine-build": "success", "read-engine-tests": "success", "docker": "skipped"}, []),
        (False, True, {"read-engine-build": "skipped", "read-engine-tests": "skipped"}, ["read-engine-build", "read-engine-tests"]),
        (False, True, {"read-engine-build": "success", "read-engine-tests": "skipped"}, ["read-engine-tests"]),
        (False, True, {"read-engine-build": "success", "engine-saves": "skipped"}, ["engine-saves"]),
    ],
)
def test_required_gate_reports_every_dependency_that_blocks_the_selected_tier(
    full_ci: bool, engine_ci: bool, results: dict[str, str], failures: list[str]
) -> None:
    """The stable required check must identify every failed job, preserving its verdict."""
    step = _workflow()["jobs"]["gate"]["steps"][0]
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        env={
            **os.environ,
            "RESULTS": json.dumps({job: {"result": state} for job, state in results.items()}),
            "FULL_CI": json.dumps(full_ci),
            "ENGINE_CI": json.dumps(engine_ci),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == (1 if failures else 0), result.stderr
    for job in failures:
        assert f"CI dependency {job} returned {results[job]}" in result.stderr
    for job in results.keys() - set(failures):
        assert job not in result.stderr


def test_native_held_filesystem_has_a_required_ntfs_gate() -> None:
    workflow = _workflow()
    job = workflow["jobs"]["windows-held-filesystem"]

    assert job["runs-on"] == "windows-latest"
    assert job["timeout-minutes"] == 26
    # A person's first use, from the installed wheel, runs on Windows in the same required job.
    journey = next(step for step in job["steps"] if step.get("name") == "Installed journey on Windows")
    assert "scripts/e2e_windows_journey.py" in journey["run"]
    assert journey["timeout-minutes"] < job["timeout-minutes"]
    # Every test module must load on Windows, or the cross-platform run stops at collection.
    collection = next(step for step in job["steps"] if step.get("name") == "Every test module loads on Windows")
    assert "--collect-only" in collection["run"] and collection["run"].rstrip().endswith(" tests")
    assert collection["timeout-minutes"] < job["timeout-minutes"]
    preparation = next(
        step for step in job["steps"] if step.get("name") == "Require NTFS and 8.3 aliases"
    )["run"]
    assert "Get-Volume" in preparation
    assert 'FileSystem -ne "NTFS"' in preparation
    assert "at least two writable NTFS volumes" in preparation
    assert "fsutil.exe 8dot3name set" in preparation
    assert "$LASTEXITCODE" in preparation

    command = next(
        step for step in job["steps"] if step.get("name") == "Native held-filesystem gate"
    )["run"]
    assert "--python 3.13" in command
    assert "tests/test_held_fs_contract.py" in command
    assert "tests/test_held_fs_windows.py" in command
    assert "tests/test_windows_read_engine_absent.py" in command, "the only required check that imports the package on Windows"
    assert "--session-timeout=600" in command
    assert "windows-held-filesystem" in workflow["jobs"]["gate"]["needs"]


def test_the_cross_platform_split_count_matches_its_shard_matrix() -> None:
    """A mismatch here loses coverage without losing green.

    `--splits=N` and the shard matrix are two independent numbers that have to
    agree. Raise the matrix without the flag and the extra groups error; raise
    the flag without the matrix and the tests in the missing groups are simply
    never run, on a lane that still reports success. The second failure is
    invisible, which is why it is asserted rather than reviewed.
    """
    job = _cross_platform_workflow()["jobs"]["suite"]
    shards = job["strategy"]["matrix"]["shard"]
    run_step = next(step for step in job["steps"] if step.get("name", "").startswith("Run tests"))

    assert shards == list(range(1, len(shards) + 1))
    assert f"--splits={len(shards)}" in run_step["run"]
    assert "--group=${{ matrix.shard }}" in run_step["run"]
    assert job["name"].endswith(f"shard ${{{{ matrix.shard }}}}/{len(shards)})")


@pytest.mark.parametrize(
    "pin",
    [
        "EXOMEM_TEST_OLDER_READER_VERSION",
        "EXOMEM_TEST_OLDER_READER_SHA256",
        "EXOMEM_TEST_PREVIOUS_SCHEMA_VERSION",
        "EXOMEM_TEST_PREVIOUS_SCHEMA_SHA256",
    ],
)
def test_cross_platform_installs_the_same_older_readers_as_ci(pin: str) -> None:
    """A pin bump that edits only ci.yml leaves the nightly lane testing another release."""
    assert _cross_platform_workflow()["env"][pin] == _workflow()["env"][pin]


def test_cross_platform_matrix_runs_nightly_and_manually_only() -> None:
    workflow = _cross_platform_workflow()
    triggers = _triggers(workflow)

    assert "push" not in triggers
    assert triggers["schedule"] == [{"cron": "41 2 * * *"}]
    assert "workflow_dispatch" in triggers
    assert "pull_request" in triggers

    job = workflow["jobs"]["suite"]
    condition = " ".join(job["if"].split())
    assert "github.event_name == 'schedule'" in condition
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "github.event_name == 'pull_request'" not in condition
    assert "release-please--branches--main" not in condition
    assert workflow["concurrency"] == {
        "group": "cross-platform-${{ github.event.pull_request.number || github.ref }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
    assert job["strategy"]["matrix"]["os"] == [
        "windows-latest",
        "macos-latest",
    ]


def test_release_controller_uses_main_and_pinned_native_actions_for_fixed_cuts() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release-evidence-automation.yml").read_text()
    )
    assert set(_triggers(workflow)) == {"workflow_dispatch"}
    job = workflow["jobs"]["cut"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert job["environment"] == "release"
    checkout = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout")
        and step.get("with", {}).get("path") != "candidate"
    )
    assert checkout["with"]["ref"] == "main"
    actions = [
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("googleapis/release-please-action@")
    ]
    assert len(actions) == 1
    for action in actions:
        assert action["uses"].endswith("45996ed1f6d02564a971a2fa1b5860e934307cf7")
        assert action["with"]["target-branch"] == "${{ steps.cut.outputs.branch }}"
    assert actions[0]["with"]["skip-github-release"] is True
    publish = next(
        step for step in job["steps"] if "release_cuts.py publish" in step.get("run", "")
    )
    assert publish["env"]["GH_TOKEN"] == "${{ steps.landing-token.outputs.token }}"
    steps = job["steps"]
    preflight = next(index for index, step in enumerate(steps) if "check-head" in step.get("run", ""))
    candidate_index = next(index for index, step in enumerate(steps) if step.get("with", {}).get("path") == "candidate")
    candidate = steps[candidate_index]
    assert preflight < candidate_index
    assert candidate["with"]["ref"] == "${{ steps.proposal.outputs.head }}"
    assert candidate["with"]["persist-credentials"] is False
    assert checkout["with"]["persist-credentials"] is False
    generation = next(step for step in steps if step.get("working-directory") == "candidate")
    assert "GH_TOKEN" not in generation.get("env", {})
    assert "git push" not in generation["run"]
    publisher = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())
    assert all(
        "release-please-action" not in step.get("uses", "")
        for current in publisher["jobs"].values()
        for step in current.get("steps", [])
    )
    assert "needs" not in publisher["jobs"]["plan"]
    assert "verify-tag" in publisher["jobs"]["plan"]["steps"][-1]["run"]
    landed = _workflow()["jobs"]["release-evidence-landed"]
    assert "refs/heads/release-cuts/" in landed["if"]
    assert workflow["permissions"] == {
        "actions": "write",
        "contents": "read",
        "pull-requests": "read",
    }


def test_python_qualification_does_not_wait_for_image_publication() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())
    job = workflow["jobs"]["qualify-python"]
    assert set(job["needs"]) == {"plan", "build-artifacts", "publish-pypi"}
    assert "needs.publish-pypi.result == 'success'" in job["if"]
    assert "needs.plan.outputs.pypi_present == 'true'" in job["if"]
    assert "needs.plan.outputs.dry_run != 'true'" in job["if"]
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    qualify = next(step for step in job["steps"] if step.get("name", "").startswith("Qualify official"))
    assert '--run-id "$GITHUB_RUN_ID" --attempt "$PRODUCER_ATTEMPT"' in qualify["run"]
    assert '--verification-attempt "$GITHUB_RUN_ATTEMPT"' in qualify["run"]
    assert qualify["env"]["PRODUCER_ATTEMPT"] == "${{ needs.build-artifacts.outputs.producer_attempt }}"
    build = workflow["jobs"]["build-artifacts"]
    assert build["outputs"]["producer_attempt"] == "${{ steps.producer.outputs.attempt }}"
    producer = next(step for step in build["steps"] if step.get("id") == "producer")
    assert producer["run"] == 'echo "attempt=$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"'
    assert job["steps"][-1]["with"]["name"] == "python-qualification-${{ github.run_id }}-${{ github.run_attempt }}"


def test_the_read_engine_cannot_hold_up_or_fail_a_release() -> None:
    """The engine is optional, so a build that fails or a package name that PyPI refuses must cost only the engine."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())["jobs"]
    build, keep, publish = jobs["build-engine"], jobs["keep-engine"], jobs["publish-engine"]
    engine = {"build-engine", "keep-engine", "publish-engine", "engine-differs"}
    for name, job in jobs.items():
        needs = {job["needs"]} if isinstance(job.get("needs"), str) else set(job.get("needs", ()))
        assert name in engine or not needs & engine, name
    for job in (build, keep, publish):
        assert job["continue-on-error"] is True and job["timeout-minutes"] <= 40
        assert "publish-pypi" in job["needs"]
        assert "needs.publish-pypi.result == 'success' || needs.plan.outputs.pypi_present == 'true'" in job["if"]
    assert build["strategy"]["fail-fast"] is False
    # A retry can have nothing to build, or one target that failed again. The other wheels still go out.
    assert "build-engine" not in keep["if"]
    # Dependency build scripts run in the build job, so it holds no write token and no PyPI identity.
    assert build["permissions"] == {"contents": "read"} and "environment" not in build
    assert keep["permissions"] == {"contents": "write"} and "environment" not in keep
    assert all("needs.plan.outputs.dry_run != 'true'" in job["if"] for job in (keep, publish))
    fetch = next(step for step in keep["steps"] if "download-artifact" in step.get("uses", ""))
    built = next(step for step in build["steps"] if "upload-artifact" in step.get("uses", ""))
    assert fetch["with"]["pattern"] == "engine-wheel-*" and "'dry-run-engine-wheel'" in built["with"]["name"]


def test_the_job_with_the_engine_s_pypi_identity_runs_only_code_named_by_its_hash() -> None:
    """Catches a moved tag or a new release of a tool that would run with the right to publish."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())["jobs"]
    publish, keep = jobs["publish-engine"], jobs["keep-engine"]
    assert publish["permissions"] == {"id-token": "write"}
    assert [re.sub(r"@[0-9a-f]{40}$", "", step["uses"]) for step in publish["steps"]] == [
        "actions/download-artifact", "pypa/gh-action-pypi-publish"
    ]
    handed = next(step for step in keep["steps"] if "upload-artifact" in step.get("uses", ""))
    assert publish["steps"][0]["with"]["name"] == handed["with"]["name"]
    [install] = [step["run"] for step in keep["steps"] if "pip install" in step.get("run", "")]
    assert install.split()[-2:] == ["-r", ".release-tools/infra/scripts/release-packaging.txt"]


def test_an_engine_file_on_pypi_that_is_not_the_release_s_copy_fails_the_run() -> None:
    """The plan only warns about the engine, so another file under the release's name would pass unseen."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())["jobs"]
    job = jobs["engine-differs"]
    assert job["needs"] == "plan" and "continue-on-error" not in job
    assert job["if"] == "${{ !cancelled() && needs.plan.outputs.engine_differs != '' }}"
    [step] = job["steps"]
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        env={"PATH": os.environ["PATH"], "DIFFERS": "a.whl b.whl", "TAG": "v1.2.3"}, capture_output=True, text=True,
    )
    assert result.returncode == 1 and result.stdout.startswith("::error::") and "a.whl b.whl" in result.stdout


def test_each_action_is_pinned_to_a_commit() -> None:
    """A tag can move to other code, and the job would run it."""
    # The project's own action. One of its jobs may write to pull requests, but none to code, commit statuses or releases.
    own = {("ci.yml", job, "Artexis10/engineering-practices@v1") for job in ("quality", "quality-report")}
    github, found, moving = ROOT / ".github", 0, set()
    for path in sorted({*github.glob("workflows/*.y*ml"), *github.rglob("action.y*ml")}):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, group in (document.get("jobs") or {"runs": document["runs"]}).items():
            for entry in (group, *group.get("steps", ())):
                found += "uses" in entry
                # A local action outside `.github` is one that this test does not read.
                if "uses" in entry and not re.search(r"^\./\.github/|@[0-9a-f]{40}$|@sha256:[0-9a-f]{64}$", entry["uses"]):
                    moving.add((path.name, name, entry["uses"]))
    assert found
    assert moving <= own


def test_the_release_scripts_install_only_the_wheel_that_the_lock_pins() -> None:
    """Catches a requirement that pip would also fill with other bytes, or with a build from source."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [packaging] = [package for package in lock["package"] if package["name"] == "packaging"]
    [wheel] = packaging["wheels"]
    lines = (ROOT / "infra/scripts/release-packaging.txt").read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if not line.startswith("#")] == [
        "--require-hashes", "--only-binary :all:", f"packaging=={packaging['version']} --hash={wheel['hash']}"]


def test_the_registry_job_unpacks_no_publisher_with_another_checksum(tmp_path: Path) -> None:
    """The job can publish in the project's name, so the tool that it downloads has a fixed checksum."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text(encoding="utf-8"))["jobs"]
    [fetch] = [step for step in jobs["publish-mcp-registry"]["steps"] if step.get("name") == "Install mcp-publisher"]

    # The step itself, with a download that brings a tool other than the one that its checksum names.
    tools, work = tmp_path / "bin", tmp_path / "work"
    tools.mkdir()
    work.mkdir()
    (work / "mcp-publisher").write_text("another tool", encoding="utf-8")
    subprocess.run(["tar", "-czf", tmp_path / "other.tar.gz", "-C", work, "mcp-publisher"], check=True)
    (work / "mcp-publisher").unlink()
    curl = tools / "curl"
    curl.write_text(f"""#!/bin/sh
while [ "$1" != -o ]; do shift; done
cp '{tmp_path / "other.tar.gz"}' "$2"
""", encoding="utf-8")
    curl.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", fetch["run"]], cwd=work, capture_output=True, text=True,
        env={**fetch["env"], "PATH": f"{tools}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)},
    )
    assert result.returncode != 0
    assert not list(work.iterdir())


def test_the_two_pypi_jobs_never_share_an_environment() -> None:
    """PyPI refuses the token of a new project that it cannot create, for each job that matches its publisher."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())["jobs"]
    environments = {
        name: job.get("environment")
        for name, job in jobs.items()
        if any("gh-action-pypi-publish" in step.get("uses", "") for step in job.get("steps", ()))
    }
    assert environments == {"publish-pypi": "pypi", "publish-engine": "pypi-core"}


@pytest.mark.parametrize(
    ("answer", "event", "dry_run", "enabled", "expected"),
    [
        ("missing", "workflow_dispatch", "false", "true", "true missing=1 unknown=0"),
        # Every merge pushes. A package name that PyPI refuses must not make each one start another publish run.
        ("missing", "push", "false", "true", "true missing=0 unknown=0"),
        ("present", "workflow_dispatch", "false", "true", "false missing=0 unknown=0"),
        # `unknown` stops the whole release for the main package. For the engine it only warns.
        (None, "workflow_dispatch", "false", "true", "false missing=0 unknown=0"),
        ("dry run", "workflow_dispatch", "true", "false", "true missing=0 unknown=0"),
        ("missing", "workflow_dispatch", "false", "false", "false missing=0 unknown=0"),
        # Not published, and the main package still goes out. The job `engine-differs` fails the run.
        ("differs", "workflow_dispatch", "false", "true", "false missing=0 unknown=0 a.whl b.whl"),
    ],
)
def test_the_plan_never_stops_a_release_for_the_read_engine(
    answer: str | None, event: str, dry_run: str, enabled: str, expected: str, tmp_path: Path
) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())
    plan_step = next(step for step in workflow["jobs"]["plan"]["steps"] if step.get("id") == "plan")["run"]
    track = plan_step[plan_step.index("rows=()") : plan_step.index("asset_state=")]
    start = plan_step.index("engine=false")
    decision = plan_step[start : plan_step.index("\nfi\n", start) + 4]  # the plan's own lines, run as they are
    reply = {"state": answer, "build": [], "differs": ["a.whl", "b.whl"] if answer == "differs" else []}
    stub = tmp_path / "python3"
    stub.write_text("#!/bin/bash\n" + (f"echo '{json.dumps(reply)}'\n" if answer else "exit 1\n"))
    stub.chmod(0o755)

    result = subprocess.run(
        ["bash", "-c", f'set -euo pipefail\n{track}\n{decision}\necho "$engine missing=${{#missing[@]}} unknown=${{#unknown[@]}} $engine_differs"'],
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}", "tag": "v1.2.3", "version": "1.2.3",
            "EVENT": event, "DRY_RUN": dry_run, "PYPI_ENABLED": enabled,
        },
        capture_output=True, text=True, check=True,
    )

    assert result.stdout.splitlines()[-1].strip() == expected
    assert ("::warning::" in result.stdout) == (answer is None)
    assert workflow["jobs"]["plan"]["outputs"]["engine_differs"] == "${{ steps.plan.outputs.engine_differs }}"
    assert 'echo "engine_differs=$engine_differs"' in plan_step


@pytest.mark.parametrize(
    ("ref", "dry_run", "writes"),
    [
        ("refs/heads/main", "false", True),  # the push that follows a merge
        ("refs/tags/v1.2.3", "false", True),  # the publish run that a dispatch hands to the release tag
        ("refs/heads/feature/notes", "false", False),  # a dispatch from a branch that no review has passed
        ("refs/tags/v9.9.9", "false", False),  # another tag's run
        ("refs/heads/main", "true", False),  # a dry run writes nothing
    ],
)
def test_only_a_real_run_on_main_or_the_release_tag_writes_release_notes_to_github(ref: str, dry_run: str, writes: bool) -> None:
    """Catches a dispatch from an unreviewed branch uploading `release-notes.json` to every recent release, where the upload path then refuses to replace it."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())
    plan_step = next(step for step in workflow["jobs"]["plan"]["steps"] if step.get("id") == "plan")["run"]
    start = plan_step.index("notes_publish=false")
    decision = plan_step[start : plan_step.index("\nfi\n", start) + 4]  # the plan's own lines, run as they are

    answer = subprocess.run(
        ["bash", "-c", f'{decision}\necho "$notes_publish"'],
        env={"GITHUB_REF": ref, "DRY_RUN": dry_run, "tag": "v1.2.3", "PATH": os.environ["PATH"]},
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    assert answer == ("true" if writes else "false")
    # The notes job reads only that decision: it runs dry unless the plan says "true", and its group never shares a real run's.
    notes = workflow["jobs"]["release-notes"]
    assert workflow["jobs"]["plan"]["outputs"]["notes_publish"] == "${{ steps.plan.outputs.notes_publish }}"
    assert notes["env"]["DRY_RUN"] == "${{ needs.plan.outputs.notes_publish != 'true' }}"
    assert notes["concurrency"]["group"] == "release-notes-${{ needs.plan.outputs.notes_publish == 'true' && 'publish' || 'dry-run' }}"


@pytest.mark.parametrize(
    ("ref", "event", "dry_run", "missing_arguments"),
    [
        ("refs/heads/main", "push", "false", "missing"),  # the sweep of the window
        ("refs/heads/main", "workflow_dispatch", "false", "missing --also v1.2.3"),  # main's code heals one older tag as well
        ("refs/tags/v1.2.3", "workflow_dispatch", "false", "missing --only v1.2.3"),  # a recovery run: its own tag, no sweep
        ("refs/heads/main", "workflow_dispatch", "true", None),  # a dry run builds its own tag and lists nothing
    ],
)
def test_a_real_run_on_a_release_tag_publishes_the_notes_of_its_own_tag_and_never_sweeps(
    ref: str, event: str, dry_run: str, missing_arguments: str | None, tmp_path: Path
) -> None:
    """Catches a recovery run on an older tag sweeping the window with that tag's older generator and escaping, which the permanent file and page section then keep on newer releases."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())
    scan = next(step for step in workflow["jobs"]["release-notes"]["steps"] if step.get("id") == "scan")["run"]
    stub = tmp_path / "bin" / "python3"
    stub.parent.mkdir()
    stub.write_text('#!/bin/bash\necho "${@:2}"\n')  # the scan step's own `python3 scripts/release_notes_asset.py ...` call, answered with its arguments
    stub.chmod(0o755)
    github_output = tmp_path / "output"

    subprocess.run(
        ["bash", "-c", scan],
        env={
            "GITHUB_REF": ref, "EVENT": event, "DRY_RUN": dry_run, "TAG": "v1.2.3",
            "GITHUB_OUTPUT": str(github_output), "PATH": f"{stub.parent}:{os.environ['PATH']}",
        },
        capture_output=True, text=True, check=True,
    )

    assert github_output.read_text().strip() == f"tags={'v1.2.3' if missing_arguments is None else missing_arguments}"


#: The worst cross-platform session observed, in seconds. No longer censored:
#: with the cap above real runtime, all six Windows shards ran to completion at
#: 1950s, 2575s, 2698s, 2788s, 2886s and 2896s. The previous value of 2705 was a
#: floor taken from a shard the old cap had truncated, which is exactly the kind
#: of number that reads as a measurement while being a bound.
#:
#: Measured rather than predicted, and the measurement is why. CI records its test
#: times on Linux and this lane does not run on Linux, so a prediction from them
#: needs a platform factor -- and the factor is not a constant. Four-way sessions
#: ran 2482s, 2449s and 2595s; six-way ran 2184s, 2250s and 2644s. Fifty percent
#: more shards bought six percent of runtime, so most of a shard here is not test
#: execution that splits, and no linear model over the recorded times describes it.
#: Finding that fixed cost is its own change; until then the cap clears the
#: measurement.
MEASURED_WORST_CROSS_PLATFORM_SESSION = 2896

_FOLDED_RUN_RE = re.compile(
    r"^(?P<indent>\s*)-?\s*run:\s*>[-+]?\s*$(?P<body>(?:\n(?:(?P=indent)\s+.*|\s*))*)",
    re.MULTILINE,
)


def test_the_cross_platform_cap_clears_the_runtime_actually_measured() -> None:
    """The cap must sit above what a healthy shard takes, not above a prediction.

    At 2700s it sat below: shards reported clean summaries -- `2929 passed, 0
    failed in 45:02` -- and then exit 1, so a green suite read as a red lane.

    Deliberately not derived from the recorded test times. Applying that rule here
    passed while the lane was failing, because CI records Linux times and this
    lane runs on Windows and macOS. The
    correction is not a constant either: six shards ran only six percent faster
    than four, so the runtime does not scale with the split and a linear model
    over those times would keep being wrong in a new way.
    """
    workflow = _cross_platform_workflow()
    job = workflow["jobs"]["suite"]
    command = _run_step(job)["run"]

    timeout = int(re.search(r"--session-timeout=(\d+)", command).group(1))
    job_seconds = job["timeout-minutes"] * 60

    assert timeout > MEASURED_WORST_CROSS_PLATFORM_SESSION, (
        f"--session-timeout={timeout}s is at or below the worst session measured "
        f"({MEASURED_WORST_CROSS_PLATFORM_SESSION}s), so a healthy shard reports as a failure"
    )
    assert timeout >= 1.15 * MEASURED_WORST_CROSS_PLATFORM_SESSION, (
        f"--session-timeout={timeout}s leaves no margin over the worst measured "
        "session; runner variance will cross it again"
    )
    assert timeout < job_seconds, (
        "the session cap must stay inside the job budget, so a hang is reported by "
        "pytest rather than killed silently by the runner"
    )


def test_no_folded_run_script_carries_a_yaml_style_comment() -> None:
    """A `#` inside a folded `>` scalar is part of the command, not a comment.

    Folding joins the lines with spaces, so one `#` comments out every flag after
    it and the lane silently stops running what the file appears to say. Found by
    doing it: an explanation added beside `--session-timeout` would have disabled
    that flag, `--durations` and `--junitxml` on every shard.

    Reads the raw file rather than the parsed tree, because `yaml.safe_load`
    discards the scalar style that is the whole distinction -- a `#` is a correct
    shell comment in a literal `|` block.
    """
    offenders: list[str] = []
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for body in _FOLDED_RUN_RE.finditer(path.read_text(encoding="utf-8")):
            for number, line in enumerate(body.group("body").splitlines(), start=1):
                if "#" in line:
                    offenders.append(f"{path.name}: folded run block line {number}: {line.strip()}")

    assert not offenders, (
        "a `#` inside a folded `>` run scalar is part of the command and comments "
        f"out every flag after it: {offenders}"
    )


def test_full_package_receipt_contract_has_the_required_generator_checks() -> None:
    """A Full receipt may replace projection only while its gate proves all generated packages."""
    workflow = _workflow()
    build = workflow["jobs"]["build"]
    assert "if" not in build and "build" in workflow["jobs"]["gate"]["needs"]
    commands = [step.get("run", "") for step in build["steps"]]
    assert "uv lock --check" in commands
    assert "uv run --frozen python scripts/cloud-plugin.py check" in commands
    plugin = next(command for command in commands if "test_committed_plugin_matches_the_packaged_sources" in command)
    selectors = set(shlex.split(plugin))
    assert {
        "tests/test_plugin_sync.py::test_committed_plugin_matches_the_packaged_sources",
        "tests/test_plugin_sync.py::test_manifest_matches_apart_from_the_version",
        "tests/test_plugin_sync.py::test_plugin_version_matches_the_selected_release",
    } <= selectors


def test_a_pull_request_builds_arm64_for_every_image_trigger_except_python_sources() -> None:
    """The arm64 selector keeps its own copy of the trigger paths; this keeps the two in step.

    A build input added to the trigger list but not to ARM64_PATHS would skip the arm64
    build on exactly the pull requests that can break it.
    """
    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-images.yml").read_text(encoding="utf-8"))
    triggers = _triggers(workflow)["pull_request"]["paths"]
    pick = next(step for step in workflow["jobs"]["architectures"]["steps"] if step.get("id") == "pick")
    arm64_paths = re.compile(pick["env"]["ARM64_PATHS"])
    for glob in triggers:
        sample = glob.replace("**", "example/file.py")
        is_python_source = glob == "src/**" or glob.endswith("/src/**")
        assert bool(arm64_paths.search(sample)) is not is_python_source, glob


def test_every_checkout_step_has_its_own_limit():
    # A runner that hangs inside the checkout otherwise uses up the whole job limit and fails the required gate.
    workflow = _workflow()
    unlimited = [
        name for name, job in workflow["jobs"].items() for step in job.get("steps", ())
        if str(step.get("uses", "")).startswith("actions/checkout@") and not step.get("timeout-minutes")
    ]
    assert unlimited == []


def test_a_stalled_fetch_leaves_the_checkout_time_for_its_other_tries():
    # Git waits for a silent server without end. The checkout action tries a failed fetch up to three times, with at most 20 s between.
    workflow = _workflow()
    assert int(workflow["env"]["GIT_HTTP_LOW_SPEED_LIMIT"]) > 0
    limits = [
        step["timeout-minutes"] * 60 for job in workflow["jobs"].values() for step in job.get("steps", ())
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert 3 * int(workflow["env"]["GIT_HTTP_LOW_SPEED_TIME"]) + 2 * 20 < min(limits)
