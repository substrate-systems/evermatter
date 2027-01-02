"""The k3s-link rehearsal's own logic, which a CI run would otherwise exercise only after its twenty-minute setup."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from cloud_rehearsal import k3s_link
from cloud_rehearsal.k3s_link import VXLAN, WIREGUARD, capture_findings, supervisor_script


def supervise(tmp_path: Path, *child: str) -> tuple[subprocess.Popen[str], Path, Path]:
    held, pidfile = tmp_path / "held", tmp_path / "k3s.pid"
    process = subprocess.Popen(["/bin/sh", "-c", supervisor_script(str(held), str(pidfile)), "k3s-node", *child],
                               text=True)
    return process, held, pidfile


def wait_until(condition, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def child_pid(pidfile: Path) -> int | None:
    text = pidfile.read_text().strip() if pidfile.exists() else ""
    return int(text) if text else None


def test_k3s_stopping_on_its_own_stops_the_container_with_its_status(tmp_path: Path) -> None:
    # A supervisor that restarted K3s here would turn the 5.7 reconcile fatal into a server that never comes up,
    # and the check would record a timeout instead of the exit it exists to observe.
    process, _, _ = supervise(tmp_path, "/bin/sh", "-c", "exit 3")
    assert process.wait(timeout=5) == 3


def test_k3s_stopped_while_held_starts_again_only_once_the_hold_is_gone(tmp_path: Path) -> None:
    # The in-place restart the 1.2 switch depends on: the container, and so its network namespace and pods, must
    # outlive K3s, and K3s must not come back before the flannel devices are deleted.
    process, held, pidfile = supervise(tmp_path, "/bin/sh", "-c", "sleep 30")
    try:
        wait_until(lambda: child_pid(pidfile) is not None)
        first = child_pid(pidfile)
        held.touch()
        os.kill(first, signal.SIGTERM)
        wait_until(lambda: not alive(first))
        time.sleep(1.5)
        assert process.poll() is None and child_pid(pidfile) == first
        held.unlink()
        wait_until(lambda: child_pid(pidfile) not in (None, first))
        assert process.poll() is None and alive(child_pid(pidfile))
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_a_container_stop_ends_k3s_and_the_container(tmp_path: Path) -> None:
    # docker stop and docker restart signal the supervisor, not K3s: one that ignored the signal, or left K3s
    # running, would make every 5.7 and 5.8 restart wait out Docker's timeout and kill K3s uncleanly.
    process, _, pidfile = supervise(tmp_path, "/bin/sh", "-c", "sleep 30")
    wait_until(lambda: child_pid(pidfile) is not None)
    child = child_pid(pidfile)
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=5) == 143
    wait_until(lambda: not alive(child))


def wireguard_capture(**changes: int) -> dict[str, int]:
    return {VXLAN: 0, WIREGUARD: 40, "host network": 12, "other": 0, **changes}


def test_a_wireguard_capture_of_flannel_and_host_traffic_only_passes() -> None:
    # Host-network traffic (the API server, the kubelet) crosses the link outside the encryption claim; counting it
    # as a leak would fail every run.
    assert capture_findings(wireguard_capture(), marker_seen=False, backend=WIREGUARD) == []


def test_a_wireguard_capture_without_wireguard_packets_proves_nothing() -> None:
    # A capture on the wrong interface or window holds no VXLAN and no marker either, and would otherwise pass.
    assert capture_findings(wireguard_capture(**{WIREGUARD: 0}), marker_seen=False, backend=WIREGUARD)


@pytest.mark.parametrize(("changes", "marker_seen"), [
    ({VXLAN: 3}, False),
    ({"other": 2}, False),
    ({}, True),
], ids=["vxlan packets", "packets outside flannel and the host network", "the response in clear"])
def test_a_wireguard_capture_that_shows_pod_traffic_outside_wireguard_fails(changes: dict[str, int],
                                                                          marker_seen: bool) -> None:
    assert capture_findings(wireguard_capture(**changes), marker_seen=marker_seen, backend=WIREGUARD)


def test_a_vxlan_capture_must_show_the_response_in_clear() -> None:
    # The control: a capture that cannot see the plaintext response on VXLAN could not see a leak on WireGuard.
    packets = {VXLAN: 40, WIREGUARD: 0, "host network": 12, "other": 0}
    assert capture_findings(packets, marker_seen=True, backend=VXLAN) == []
    assert capture_findings(packets, marker_seen=False, backend=VXLAN)


def test_server_and_agent_configs_reference_token_files_without_values(tmp_path: Path) -> None:
    # The 4.1 checks prove the pinned K3s accepts these files; this pure test
    # catches the rehearsal writing a value back into either rendered config.
    from cloud_rehearsal.k3s_link import Link, Node, write_agent_config, write_server_config

    link = object.__new__(Link)
    link.role = {
        "server_token_file": "/etc/rancher/k3s/server-token",
        "agent_token_file": "/etc/rancher/k3s/agent-token",
        "join_token_file": "/etc/rancher/k3s/join-token",
    }
    link.server_token = "server-sentinel-token-for-rehearsal-000"
    link.agent_tokens = {"A": "agent-sentinel-token-for-rehearsal-0000"}
    link.agent_token = "A"
    link.ca_hash = "a" * 64
    server = Node("server", "192.0.2.10", "server-container", tmp_path / "server-config.yaml", {}, tmp_path / "flannel.json")
    server.server_token_file = tmp_path / "server-token"
    server.agent_token_file = tmp_path / "agent-token"
    agent = Node("agent", "192.0.2.11", "agent-container", tmp_path / "agent-config.yaml", {}, tmp_path / "agent-flannel.json")
    agent.join_token_file = tmp_path / "join-token"
    link.server, link.agent = server, agent

    write_server_config(link, "A")
    write_agent_config(link, "A")

    server_config = yaml.safe_load(server.config.read_text(encoding="utf-8"))
    agent_config = yaml.safe_load(agent.config.read_text(encoding="utf-8"))
    assert server_config == {"token-file": "/etc/rancher/k3s/server-token",
                             "agent-token-file": "/etc/rancher/k3s/agent-token"}
    assert agent_config == {"server": "https://172.29.84.10:6443", "token-file": "/etc/rancher/k3s/join-token"}
    assert server.server_token_file.read_text(encoding="utf-8") == link.server_token + "\n"
    assert server.agent_token_file.read_text(encoding="utf-8") == link.agent_tokens["A"] + "\n"
    assert agent.join_token_file.read_text(encoding="utf-8").endswith("::node:" + link.agent_tokens["A"] + "\n")
    for path in (server.server_token_file, server.agent_token_file, agent.join_token_file):
        assert path.stat().st_mode & 0o777 == 0o600
    rendered = server.config.read_text(encoding="utf-8") + agent.config.read_text(encoding="utf-8")
    assert link.server_token not in rendered
    assert link.agent_tokens["A"] not in rendered


def test_node_mounts_bind_each_token_file_at_the_role_path(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from cloud_rehearsal.k3s_link import Link, Node, node_mounts

    link = object.__new__(Link)
    link.role = {
        "conf_path": "/etc/rancher/k3s/flannel-net-conf.json",
        "server_token_file": "/etc/rancher/k3s/server-token",
        "agent_token_file": "/etc/rancher/k3s/agent-token",
        "join_token_file": "/etc/rancher/k3s/join-token",
    }
    link.stack = SimpleNamespace(workdir=tmp_path, adaptations=[])
    node = Node("server", "192.0.2.10", "container", tmp_path / "config.yaml", {}, tmp_path / "flannel.json")
    node.server_token_file = tmp_path / "server-token"
    node.agent_token_file = tmp_path / "agent-token"
    node.join_token_file = tmp_path / "join-token"

    mounts = " ".join(node_mounts(link, node))
    assert f"source={node.server_token_file},target=/etc/rancher/k3s/server-token" in mounts
    assert f"source={node.agent_token_file},target=/etc/rancher/k3s/agent-token" in mounts
    assert f"source={node.join_token_file},target=/etc/rancher/k3s/join-token" in mounts


def test_server_token_guard_carries_the_reset_input(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(k3s_link, "run", fake_run)
    state = tmp_path / "server-token-state"
    state.write_text("state-token\n", encoding="utf-8")
    flag = tmp_path / "reset-flag"
    flag.write_text("pending\n", encoding="utf-8")

    result = k3s_link.run_server_token_guard(None, state, "selected-token", tmp_path,
                                             reset_flag_file=flag, restore=True)

    assert result.returncode == 0
    play = yaml.safe_load((tmp_path / "server-token-guard.yml").read_text(encoding="utf-8"))[0]
    names = {task["name"] for task in play["tasks"]}
    assert "Check for a pending cluster-reset restore" in names
    inputs = json.loads((tmp_path / "server-token-guard-vars.json").read_text(encoding="utf-8"))
    assert inputs["k3s_etcd_reset_flag_file"] == str(flag)
    assert inputs["k3s_etcd_restore"] is True
    assert inputs["k3s_server_token"] == "selected-token"
    assert calls and "ansible-playbook" in calls[0]
    assert calls[0][-2:] == ["-e", f"@{tmp_path / 'server-token-guard-vars.json'}"]
    assert not any("selected-token" in part for part in calls[0])


def test_rotation_transport_carries_the_host_style_k3s_shim(tmp_path: Path) -> None:
    class Server:
        container = "server-container"

        def volume_at(self, path: str) -> str:
            assert path == k3s_link.K3S_DATA
            return "server-data-volume"

    class Stack:
        workdir = tmp_path

    link = object.__new__(k3s_link.Link)
    link.rotation_workdir = tmp_path
    link.stack = Stack()
    link.server = Server()
    link.labels = []
    link.tools_image = "tools-image"
    k3s = tmp_path / "k3s"
    k3s.write_bytes(b"k3s-binary")
    kubeconfig = tmp_path / "k3s.yaml"
    kubeconfig.write_text("kubeconfig", encoding="utf-8")

    transport = k3s_link.rotation_transport(link)

    assert f"type=bind,source={k3s},target=/opt/k3s/k3s,readonly" in transport
    assert f"type=bind,source={k3s},target=/opt/k3s/kubectl,readonly" in transport
    shim = tmp_path / "k3s-shim"
    assert f"type=bind,source={shim},target=/usr/local/bin/k3s,readonly" in transport
    content = shim.read_text(encoding="utf-8")
    assert 'if [ "${1:-}" = kubectl ]; then shift; exec /opt/k3s/kubectl "$@"; fi' in content
    assert 'exec /opt/k3s/k3s "$@"' in content
    assert shim.stat().st_mode & 0o111


def test_server_token_probe_uses_the_server_role_route(tmp_path: Path, monkeypatch) -> None:
    calls = []

    class Response:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

    class Client:
        def __init__(self, **_kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            pass

        def get(self, url: str, auth: tuple[str, str]):
            calls.append((url, auth))
            status = {"old-token": 401, "new-token": Client.new_status}[auth[1]]
            return Response(status)

    Client.new_status = 200
    monkeypatch.setattr(k3s_link.httpx, "Client", Client)
    monkeypatch.setattr(k3s_link, "server_tls", lambda _link: object())
    monkeypatch.setattr(k3s_link, "require_rotation_step", lambda *_args: "old 401, new 200")
    monkeypatch.setattr(k3s_link, "wait_for", lambda probe, **_kwargs: probe())
    escrow = tmp_path / "escrow"
    escrow.mkdir()
    (escrow / "k3s-server-token.v1").write_text("old-token\n", encoding="utf-8")
    monkeypatch.setattr(k3s_link, "rotation_escrow", lambda _link: escrow)
    link = object.__new__(k3s_link.Link)
    link.rotated_server_token = "new-token"

    record = k3s_link.StepRecord(number=21, name="4.1 probe")
    asyncio.run(k3s_link.check_server_token_probe(link, record))

    assert record.evidence["runner_encrypt_status"] == {"v1": 401, "v2": 200}
    assert calls
    assert all(url.endswith("/v1-k3s/encrypt/status") for url, _auth in calls)
    assert all("/readyz" not in url and "server-bootstrap" not in url for url, _auth in calls)
    assert all(auth[0] == "server" for _url, auth in calls)

    calls.clear()
    Client.new_status = 403
    failed = k3s_link.StepRecord(number=21, name="4.1 probe")
    with pytest.raises(k3s_link.StepFailure, match="old refusal and new admission"):
        asyncio.run(k3s_link.check_server_token_probe(link, failed))
    assert failed.evidence["runner_encrypt_status"] == {"v1": 401, "v2": 403}


def test_rotation_step_passes_recipients_and_persistent_state_dir(tmp_path: Path, monkeypatch) -> None:
    link = object.__new__(k3s_link.Link)
    link.rotation_workdir = tmp_path
    link.rotation_since = "2026-01-01T00:00:00+00:00"
    monkeypatch.setattr(k3s_link, "rotation_transport", lambda _link: ["transport"])
    monkeypatch.setattr(k3s_link, "rotation_escrow", lambda _link: tmp_path / "escrow")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(k3s_link, "run", fake_run)
    result = k3s_link.run_rotation_step(link, "14-rotate-server-token")

    assert result.returncode == 0
    command = calls[0]
    assert "--age-recipient" in command
    assert command[command.index("--age-recipient") + 1] == k3s_link.REHEARSAL_AGE_RECIPIENT
    assert command[command.index("--state-dir") + 1] == str(tmp_path / "rotation-state")
    assert "08-escrow-agent-token" not in command


def test_every_resource_names_its_run_without_a_label_argument(monkeypatch) -> None:
    monkeypatch.setattr(k3s_link.infra.shutil, "which", lambda name: None)
    own = ["--label", "io.exomem.rehearsal.run=0a1b2c3d"]

    assert k3s_link.resource_labels("0a1b2c3d", None, None) == (own, own)
    labels, image_labels = k3s_link.resource_labels("0a1b2c3d", "owner=me", "owner=image")
    assert labels == [*own, "--label", "owner=me"]
    assert image_labels == [*own, "--label", "owner=image"]
