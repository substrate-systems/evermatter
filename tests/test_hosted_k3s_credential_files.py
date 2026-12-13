"""Render proof for the K3s credential files (harden-k3s-credential-custody)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = ROOT / "infra/ansible"
K3S_ROLE = ANSIBLE / "roles/k3s"
ANSIBLE_PLAYBOOK = (
    Path(os.environ["ANSIBLE_PLAYBOOK_BIN"]) if "ANSIBLE_PLAYBOOK_BIN" in os.environ else None
)

SERVER_TOKEN = "server-token-sentinel_0123456789abcdef0123456789"
AGENT_TOKEN = "agent-token-sentinel_0123456789abcdef0123456789"
JOIN_TOKEN = "K10" + "a" * 64 + "::node:" + AGENT_TOKEN
ACCESS_KEY = "access-key-sentinel_0123456789abcd"
SECRET_KEY = "secret/key+sentinel_0123456789abcd="
SENTINELS = (SERVER_TOKEN, AGENT_TOKEN, JOIN_TOKEN, ACCESS_KEY, SECRET_KEY)


def _yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _task(path: Path, name: str) -> dict:
    return next(task for task in _yaml(path) if task["name"] == name)


def _credential_task(task: dict, destinations: dict[str, str]) -> dict:
    rewritten = yaml.safe_load(yaml.safe_dump(task))
    module_name, module = next(
        (key, value)
        for key, value in rewritten.items()
        if key.startswith("ansible.builtin.") and isinstance(value, dict)
    )
    if "dest" in module:
        module["dest"] = destinations[module["dest"]]
    if "path" in module:
        module["path"] = destinations[module["path"]]
    module.pop("owner", None)
    module.pop("group", None)
    rewritten.pop("notify", None)
    if "src" in module and not str(module["src"]).startswith("/"):
        source = str(module["src"])
        base = K3S_ROLE / ("templates" if source.endswith(".j2") else "files")
        module["src"] = str(base / source)
    return rewritten


@pytest.mark.skipif(
    ANSIBLE_PLAYBOOK is None, reason="set ANSIBLE_PLAYBOOK_BIN for local role execution"
)
def test_k3s_credentials_render_to_root_only_files_not_config(tmp_path: Path) -> None:
    rendered = {
        name: tmp_path / name
        for name in (
            "server-config.yaml",
            "agent-config.yaml",
            "k3s.service",
            "etcd-s3.env",
            "server-token",
            "agent-token",
            "join-token",
        )
    }
    destinations = {
        "{{ k3s_server_token_file }}": str(rendered["server-token"]),
        "{{ k3s_agent_token_file }}": str(rendered["agent-token"]),
        "{{ k3s_etcd_s3_env_file }}": str(rendered["etcd-s3.env"]),
        "{{ k3s_join_token_file }}": str(rendered["join-token"]),
    }
    server_tasks = [
        _task(K3S_ROLE / "tasks/server.yml", name)
        for name in (
            "Install the K3s server token file",
            "Install the K3s agent token file",
            "Install the etcd snapshot upload key environment",
        )
    ]
    agent_task = _task(K3S_ROLE / "tasks/agent.yml", "Install the K3s agent join token file")
    credential_tasks = [
        _credential_task(task, destinations) for task in [*server_tasks, agent_task]
    ]

    play = tmp_path / "render.yml"
    play.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "tasks": [
                        {
                            "ansible.builtin.include_vars": {
                                "file": str(K3S_ROLE / "defaults/main.yml")
                            }
                        },
                        {
                            "ansible.builtin.set_fact": {
                                "k3s_server_token": SERVER_TOKEN,
                                "k3s_agent_token": AGENT_TOKEN,
                                "k3s_agent_join_token": JOIN_TOKEN,
                                "k3s_etcd_s3_access_key": ACCESS_KEY,
                                "k3s_etcd_s3_secret_key": SECRET_KEY,
                                "private_node_ip": "10.0.0.2",
                                "k3s_server_private_ip": "10.0.0.1",
                                "k3s_resolved_private_interface": "eth0",
                            }
                        },
                        *credential_tasks,
                        *(
                            {
                                "ansible.builtin.template": {
                                    "src": str(K3S_ROLE / "templates" / source),
                                    "dest": str(rendered[name]),
                                    "mode": "0600",
                                }
                            }
                            for source, name in (
                                ("config.yaml.j2", "server-config.yaml"),
                                ("agent-config.yaml.j2", "agent-config.yaml"),
                                ("k3s.service.j2", "k3s.service"),
                            )
                        ),
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [str(ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local", str(play)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    server_config_text = rendered["server-config.yaml"].read_text(encoding="utf-8")
    agent_config_text = rendered["agent-config.yaml"].read_text(encoding="utf-8")
    for text in (server_config_text, agent_config_text):
        for sentinel in SENTINELS:
            assert sentinel not in text
    server_config = yaml.safe_load(server_config_text)
    assert server_config["token-file"] == "/etc/rancher/k3s/server-token"
    assert server_config["agent-token-file"] == "/etc/rancher/k3s/agent-token"
    for forbidden in ("token", "agent-token", "etcd-s3-access-key", "etcd-s3-secret-key"):
        assert forbidden not in server_config
    agent_config = yaml.safe_load(agent_config_text)
    assert agent_config["token-file"] == "/etc/rancher/k3s/join-token"
    assert "token" not in agent_config

    assert rendered["server-token"].read_text(encoding="utf-8") == SERVER_TOKEN + "\n"
    assert rendered["agent-token"].read_text(encoding="utf-8") == AGENT_TOKEN + "\n"
    assert rendered["join-token"].read_text(encoding="utf-8") == JOIN_TOKEN + "\n"
    assert rendered["etcd-s3.env"].read_text(encoding="utf-8") == (
        f"AWS_ACCESS_KEY_ID={ACCESS_KEY}\nAWS_SECRET_ACCESS_KEY={SECRET_KEY}\n"
    )
    unit = rendered["k3s.service"].read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/rancher/k3s/etcd-s3.env" in unit
    for sentinel in SENTINELS:
        assert sentinel not in unit

    for task in [*server_tasks, agent_task]:
        module = next(
            value
            for key, value in task.items()
            if key.startswith("ansible.builtin.") and isinstance(value, dict)
        )
        assert task["no_log"] is True
        assert module["mode"] == "0600"


POST_ROTATION_PASSWORD = "post-rotation-sentinel"
SNAPSHOT_PASSWORD = "snapshot-sentinel"
POST_ROTATION_TOKEN = "K10sentinelca::server:" + POST_ROTATION_PASSWORD
SNAPSHOT_TOKEN = "K10sentinelca::server:" + SNAPSHOT_PASSWORD
GUARD_TASK_NAMES = {
    "Read the digest of the server token K3s runs on",
    "Check for a pending cluster-reset restore",
    "Hash the selected server token",
    "Refuse a server token change outside a rotation",
}


def _run_restore_guard(
    tmp_path: Path,
    *,
    state_token: str | None,
    selected_token: str,
    restore: bool,
    flag_present: bool,
) -> subprocess.CompletedProcess[str]:
    validate = _yaml(K3S_ROLE / "tasks/validate.yml")
    tasks = [task for task in validate if task.get("name") in GUARD_TASK_NAMES]
    assert len(tasks) == 4
    state_file = tmp_path / "server-token-state"
    if state_token is not None:
        state_file.write_text(state_token + "\n", encoding="utf-8")
    elif state_file.exists():
        state_file.unlink()
    flag_file = tmp_path / "reset-flag"
    if flag_present:
        flag_file.write_text("pending\n", encoding="utf-8")
    elif flag_file.exists():
        flag_file.unlink()
    play = tmp_path / "server-token-guard-restore-order.yml"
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
                        "k3s_server_token_state_file": str(state_file),
                        "k3s_etcd_reset_flag_file": str(flag_file),
                        "k3s_etcd_restore": restore,
                    },
                    "vars_files": [str(K3S_ROLE / "defaults/main.yml")],
                    "tasks": tasks,
                }
            ]
        ),
        encoding="utf-8",
    )
    effective_vars = {
        "k3s_server_token": selected_token,
        "k3s_server_token_state_file": str(state_file),
        "k3s_etcd_reset_flag_file": str(flag_file),
        "k3s_etcd_restore": restore,
    }
    return subprocess.run(
        [
            str(ANSIBLE_PLAYBOOK),
            "-i",
            "localhost,",
            "-c",
            "local",
            str(play),
            "-e",
            json.dumps(effective_vars),
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )


@pytest.mark.skipif(
    ANSIBLE_PLAYBOOK is None, reason="set ANSIBLE_PLAYBOOK_BIN for local role execution"
)
def test_server_token_guard_follows_the_documented_restore_order(tmp_path: Path) -> None:
    runs: list[subprocess.CompletedProcess[str]] = []

    def run(**kwargs) -> subprocess.CompletedProcess[str]:
        result = _run_restore_guard(tmp_path, **kwargs)
        runs.append(result)
        return result

    assert (
        run(
            state_token=POST_ROTATION_TOKEN,
            selected_token=POST_ROTATION_TOKEN,
            restore=False,
            flag_present=False,
        ).returncode
        == 0
    )
    assert (
        run(
            state_token=None,
            selected_token=POST_ROTATION_TOKEN,
            restore=False,
            flag_present=False,
        ).returncode
        == 0
    )
    assert (
        run(
            state_token=POST_ROTATION_TOKEN,
            selected_token=SNAPSHOT_TOKEN,
            restore=False,
            flag_present=False,
        ).returncode
        != 0
    )
    assert (
        run(
            state_token=POST_ROTATION_TOKEN,
            selected_token=SNAPSHOT_TOKEN,
            restore=True,
            flag_present=False,
        ).returncode
        != 0
    )
    assert (
        run(
            state_token=POST_ROTATION_TOKEN,
            selected_token=SNAPSHOT_TOKEN,
            restore=False,
            flag_present=True,
        ).returncode
        != 0
    )
    assert (
        run(
            state_token=POST_ROTATION_TOKEN,
            selected_token=SNAPSHOT_TOKEN,
            restore=True,
            flag_present=True,
        ).returncode
        == 0
    )
    assert (
        run(
            state_token=POST_ROTATION_TOKEN,
            selected_token=SNAPSHOT_TOKEN,
            restore=True,
            flag_present=False,
        ).returncode
        != 0
    )
    assert (
        run(
            state_token=SNAPSHOT_TOKEN,
            selected_token=SNAPSHOT_TOKEN,
            restore=False,
            flag_present=False,
        ).returncode
        == 0
    )

    output = "".join(result.stdout + result.stderr for result in runs)
    assert POST_ROTATION_PASSWORD not in output
    assert SNAPSHOT_PASSWORD not in output
