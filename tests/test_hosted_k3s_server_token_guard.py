"""Local contract tests for the K3s server-token validation guard."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
VALIDATE = ROOT / "infra/ansible/roles/k3s/tasks/validate.yml"
TOKEN_A = "snapshot-server-token-sentinel-a-0123456789"
TOKEN_B = "post-rotation-server-token-sentinel-b-0123456789"
TASK_NAMES = {
    "Read the digest of the server token K3s runs on",
    "Check for a pending cluster-reset restore",
    "Hash the selected server token",
    "Refuse a server token change outside a rotation",
}


def _guard_play(tmp_path: Path, selected_token: str) -> Path:
    tasks = [
        task
        for task in yaml.safe_load(VALIDATE.read_text(encoding="utf-8"))
        if task.get("name") in TASK_NAMES
    ]
    assert len(tasks) == len(TASK_NAMES)
    play = tmp_path / "server-token-guard.yml"
    play.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "vars": {
                        "ansible_python_interpreter": "{{ ansible_playbook_python }}",
                        "k3s_node_role": "server",
                        "k3s_server_token": selected_token,
                    },
                    "tasks": tasks,
                }
            ]
        ),
        encoding="utf-8",
    )
    return play


def _run_guard(
    tmp_path: Path,
    *,
    state_token: str | None,
    selected_token: str,
    flag_present: bool,
    restore_input: bool,
) -> subprocess.CompletedProcess[str]:
    binary = os.environ.get("ANSIBLE_PLAYBOOK_BIN")
    if not binary:
        pytest.skip("set ANSIBLE_PLAYBOOK_BIN to run the local guard contract")
    state = tmp_path / "server-token-state"
    if state_token is not None:
        state.write_text(state_token + "\n", encoding="utf-8")
    flag = tmp_path / "reset-flag"
    if flag_present:
        flag.write_text("pending\n", encoding="utf-8")
    extra = json.dumps(
        {
            "k3s_server_token_state_file": str(state),
            "k3s_etcd_reset_flag_file": str(flag),
            "k3s_etcd_restore": restore_input,
        }
    )
    return subprocess.run(
        [
            binary,
            "-i",
            "localhost,",
            "-c",
            "local",
            str(_guard_play(tmp_path, selected_token)),
            "-e",
            extra,
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "ANSIBLE_NOCOLOR": "1"},
        timeout=120,
    )


@pytest.mark.parametrize(
    ("state_token", "selected_token", "flag_present", "restore_input", "expected"),
    [
        # After the reset: the state is post-rotation, the selection is the snapshot's.
        (TOKEN_B, TOKEN_A, True, False, 1),
        (TOKEN_B, TOKEN_A, True, True, 0),
        # The one-shot input never bypasses the stale-selection guard without a reset.
        (TOKEN_B, TOKEN_A, False, True, 1),
        # After the first start the state is the snapshot token and the flag is gone.
        (TOKEN_A, TOKEN_A, False, True, 0),
        (TOKEN_A, TOKEN_B, False, True, 1),
        # First install has no state file.
        (None, TOKEN_A, False, False, 0),
    ],
    ids=[
        "after-reset-without-input-refused",
        "after-reset-with-input-accepted",
        "input-without-flag-refused",
        "after-first-start-accepted",
        "after-first-start-stale-refused",
        "first-install-accepted",
    ],
)
def test_server_token_guard_restore_order(
    tmp_path: Path,
    state_token: str | None,
    selected_token: str,
    flag_present: bool,
    restore_input: bool,
    expected: int,
) -> None:
    result = _run_guard(
        tmp_path,
        state_token=state_token,
        selected_token=selected_token,
        flag_present=flag_present,
        restore_input=restore_input,
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) == (expected == 0), output
    assert TOKEN_A not in output
    assert TOKEN_B not in output
