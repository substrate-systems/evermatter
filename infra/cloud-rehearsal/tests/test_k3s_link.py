"""The k3s-link rehearsal's own logic, which a CI run would otherwise exercise only after its twenty-minute setup."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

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
