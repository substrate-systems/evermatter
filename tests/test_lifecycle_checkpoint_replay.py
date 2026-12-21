"""The lifecycle checkpoint driver reads a real client's stream and hook tap without misscoring it.

The fixture is a Claude Code 2.1.353 session captured on a disposable vault, trimmed and with its paths
replaced. A misread here would score a refresh that never happened, or score a session that ran on an
API key or without its memory server.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from epistemic.journeys import lifecycle_checkpoint_replay as driver

FIXTURE = Path(__file__).parent / "fixtures" / "lifecycle_checkpoint_replay"
CASE = {"id": "probe", "clause": "a captured probe"}


def _run(tmp_path: Path, **init_changes) -> dict:
    run = tmp_path / "run"
    shutil.copytree(FIXTURE, run)
    if init_changes:
        lines = (run / "stream-turn.jsonl").read_text().splitlines()
        events = [json.loads(line) for line in lines]
        for event in events:
            if event.get("subtype") == "init":
                event.update(init_changes)
        (run / "stream-turn.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")
    return driver.classify(run, case=CASE, arm="controller", model="claude-sonnet-5-5")


def test_a_captured_session_reads_as_its_memory_calls_controller_calls_and_statuses(tmp_path):
    record = _run(tmp_path)

    assert record["status"] == "ran" and record["fault"] is None
    summary = record["summary"]
    assert summary["memory_calls"] == ["search_memory", "recall_context"]
    assert summary["task_refreshes"] == 0
    assert summary["controller_calls"] == 3
    assert {"ready", "evidence_observed", "unassociated"} <= set(summary["statuses"])
    assert summary["denials"] == 0
    assert record["sessions"]["turn"]["answer"]


@pytest.mark.parametrize(
    ("change", "fault"),
    [
        ({"apiKeySource": "ANTHROPIC_API_KEY"}, "credential source"),
        ({"mcp_servers": [{"name": "exomem", "status": "failed"}]}, "memory server"),
        ({"model": "claude-sonnet-5"}, "model"),
    ],
)
def test_a_session_on_the_wrong_surface_is_blocked_and_never_scored(tmp_path, change, fault):
    record = _run(tmp_path, **change)

    assert record["status"] == "blocked"
    assert fault in record["fault"]


def test_a_crashed_hook_blocks_the_run(tmp_path):
    run = tmp_path / "run"
    shutil.copytree(FIXTURE, run)
    lines = (run / "hooks.jsonl").read_text().splitlines()
    crashed = json.loads(lines[-1])
    crashed["exit"] = 1
    (run / "hooks.jsonl").write_text("\n".join([*lines[:-1], json.dumps(crashed)]) + "\n")

    record = driver.classify(run, case=CASE, arm="controller", model="claude-sonnet-5-5")

    assert record["status"] == "blocked" and "hook exited" in record["fault"]
