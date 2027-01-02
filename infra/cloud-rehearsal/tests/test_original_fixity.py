"""The original-fixity rehearsal runs the restore runbook's blocks as written, so it must find exactly those blocks.

The run itself needs a K3s cell and is exercised by the `original-fixity` workflow mode. The blocks' own control
flow runs here against a stub `kubectl` and a stub cellctl interpreter.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cloud_rehearsal import images, original_fixity
from cloud_rehearsal.report import StepFailure

CELL_ID = "a" * 16
VARIABLES = {"CELL_ID": CELL_ID, "SNAPSHOT": "0" * 64, "ORIGINAL": "Evidence/private-name.bin", "KIND": "file",
             "EXPECTED": "1" * 64, "NOT_BEFORE": "1970-01-01T00:00:00+00:00"}


def test_the_shipped_runbook_yields_the_two_blocks_whose_behaviour_the_rehearsal_reads():
    # A runbook edit that adds, drops or reorders a block would otherwise surface only in a cluster run.
    offer, cleanup = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())

    assert "original-offer-job" in offer and "original-offer-job" not in cleanup
    assert "delete" in cleanup and "get --raw" in cleanup


def test_the_runbook_blocks_open_no_exec_session_and_use_no_break_glass_identity():
    # The offer procedure's point: the cell serves throughout and no operator enters it.
    blocks = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())

    for block in blocks:
        words = block.replace("\n", " ").split()
        assert "exec" not in words and "opening" not in block and "break-glass" not in block


def test_a_heading_inside_a_fence_does_not_end_the_section():
    text = (
        "## Restore one original\n\n```bash\n## a shell comment, not a heading\necho first\n```\n\n"
        "```bash\necho second\n```\n\n## Record\n\n```bash\necho another section\n```\n"
    )

    assert original_fixity.runbook_blocks(text) == ["## a shell comment, not a heading\necho first\n", "echo second\n"]


def test_a_section_with_another_block_count_stops_the_rehearsal():
    text = "## Restore one original\n\n```bash\necho only\n```\n\n## Record\n"

    with pytest.raises(StepFailure, match="1 closed bash blocks"):
        original_fixity.runbook_blocks(text)


def _stub_cluster(tmp_path: Path) -> dict[str, str]:
    """A `kubectl` that answers from the environment and logs each call, and a cellctl interpreter that logs its own."""
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "kubectl").write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$KUBECTL_CALLS"\n'
        'case "$*" in\n'
        '  *"get job/original-offer"*) printf "%s" "$STUB_JOB_STATE" ;;\n'
        '  *"logs job/original-offer"*) echo "$STUB_JOB_LOG" ;;\n'
        '  *"get --raw"*) printf "%s" "$STUB_READINESS" ;;\n'
        '  *"delete job/original-offer"*) exit "${STUB_DELETE_STATUS:-0}" ;;\n'
        "esac\n"
    )
    (stub / "kubectl").chmod(0o755)
    (tmp_path / "cellctl-python").write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$MANIFEST_CALLS"\n'
        'echo "path=$OFFER_PATH snapshot=$OFFER_SNAPSHOT kind=$OFFER_KIND sha256=$OFFER_SHA256" >> "$MANIFEST_ENV"\n'
        'case "$*" in *outside-backup-window*) exit "${STUB_WINDOW_STATUS:-0}" ;; esac\n'
    )
    (tmp_path / "cellctl-python").chmod(0o755)
    return {"PATH": f"{stub}{os.pathsep}{os.environ['PATH']}", "KUBECTL_CALLS": str(tmp_path / "kubectl-calls"),
            "MANIFEST_CALLS": str(tmp_path / "manifest-calls"), "MANIFEST_ENV": str(tmp_path / "manifest-env")}


def _run(block: str, tmp_path: Path, *, python: str | None = None, **stub: str) -> subprocess.CompletedProcess[str]:
    env = original_fixity.runbook_env(VARIABLES, tmp_path / "kubeconfig")
    env.update(_stub_cluster(tmp_path))
    env["CELLCTL_PYTHON"] = python or str(tmp_path / "cellctl-python")
    env.update(stub)
    return subprocess.run(["bash", "-c", block], cwd=images.REPO_ROOT, env=env, capture_output=True, text=True,
                          timeout=120, check=False)


def _calls(tmp_path: Path, name: str) -> list[str]:
    path = tmp_path / name
    return path.read_text().splitlines() if path.exists() else []


def test_the_first_block_passes_the_request_by_environment_and_ends_on_the_jobs_outcome(tmp_path):
    # A runbook edit that moves the path into an argument would put the original's name in the process list.
    offer, _ = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())

    result = _run(offer, tmp_path, STUB_JOB_STATE="1/", STUB_JOB_LOG=original_fixity.OFFER_READY)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == original_fixity.OFFER_READY
    applied = [call for call in _calls(tmp_path, "manifest-calls") if "original-offer-job" in call]
    assert len(applied) == 1 and VARIABLES["ORIGINAL"] not in applied[0]
    assert f"path={VARIABLES['ORIGINAL']} snapshot={VARIABLES['SNAPSHOT']} kind=file" in _calls(
        tmp_path, "manifest-env")[-1]


@pytest.mark.parametrize(("stub", "applied"), [
    ({"STUB_JOB_STATE": "/1", "STUB_JOB_LOG": "offer refused: no_matching_copy"}, True),
    ({"STUB_WINDOW_STATUS": "1", "STUB_JOB_LOG": ""}, False),
])
def test_the_first_block_fails_when_the_job_fails_or_the_backup_window_is_open(tmp_path, stub, applied):
    offer, _ = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())

    result = _run(offer, tmp_path, **stub)

    assert result.returncode != 0
    assert original_fixity.OFFER_READY not in result.stdout.splitlines()
    assert any("original-offer-job" in call for call in _calls(tmp_path, "manifest-calls")) is applied
    if applied:
        assert result.stdout.strip() == stub["STUB_JOB_LOG"]


def test_the_second_block_removes_the_request_before_it_reads_the_cells_readiness(tmp_path):
    _, cleanup = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())
    readiness = json.dumps({"status": "ready", "originals": {"state": "measured", "unresolved": 0}})

    result = _run(cleanup, tmp_path, python=sys.executable, STUB_READINESS=readiness)

    assert result.returncode == 0, result.stderr
    assert original_fixity._printed_originals(result.stdout.splitlines()) == {"state": "measured", "unresolved": 0}
    calls = _calls(tmp_path, "kubectl-calls")
    assert "delete job/original-offer secret/original-offer" in calls[0]
    assert "pods/cell-0:8766/proxy/health/ready" in calls[1]


def test_the_second_block_reads_nothing_when_the_request_could_not_be_removed(tmp_path):
    _, cleanup = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())

    result = _run(cleanup, tmp_path, python=sys.executable, STUB_DELETE_STATUS="1")

    assert result.returncode != 0 and result.stdout == ""
    assert not [call for call in _calls(tmp_path, "kubectl-calls") if "get --raw" in call]


def test_the_wait_for_fixity_samples_whether_the_cell_answers_ready_on_each_poll(monkeypatch):
    # The spec says the cell answers ready throughout the offer procedure: a sample that is not ready must reach the check.
    passes = iter(["t0", "t1", "t2"])
    answers = iter([True, False, True])

    def in_cell(ctx, cell_id, script, *args, what):
        if script == original_fixity.READINESS:
            return {"ready": next(answers), "originals": None}
        return {"off": False, "status": {"last_pass_at": next(passes)}}

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(original_fixity, "_in_cell", in_cell)
    monkeypatch.setattr(original_fixity.asyncio, "sleep", no_sleep)
    samples: list[bool] = []

    asyncio.run(original_fixity._await_passes(None, CELL_ID, 2, ready=samples))

    assert samples == [True, False, True]


@pytest.mark.parametrize(
    ("cell_id_name", "expected"),
    [
        ("EVERMATTER_CLOUD_CELL_ID", "EVERMATTER_ORIGINAL_FIXITY_PASS_SECONDS"),
        ("EXOMEM_CLOUD_CELL_ID", "EXOMEM_ORIGINAL_FIXITY_PASS_SECONDS"),
    ],
)
def test_the_pass_interval_takes_the_prefix_the_cells_manifest_uses(cell_id_name, expected):
    # cellctl's admission policy holds a pod's settings to the prefix of its image, so a cell on an older
    # image refuses a setting under the newer one.
    statefulset = {"spec": {"template": {"spec": {"containers": [
        {"name": "exomem", "env": [{"name": "TZ", "value": "UTC"}, {"name": cell_id_name, "value": CELL_ID}]}]}}}}

    assert original_fixity.cell_setting_name(statefulset, original_fixity.PASS_SECONDS_SETTING) == expected


def test_a_cell_that_names_no_cell_id_setting_stops_the_pass_interval_change():
    statefulset = {"spec": {"template": {"spec": {"containers": [{"name": "exomem", "env": []}]}}}}

    with pytest.raises(StepFailure, match="prefix is unknown"):
        original_fixity.cell_setting_name(statefulset, original_fixity.PASS_SECONDS_SETTING)
