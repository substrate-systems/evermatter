from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from exomem import managed_stop

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="managed stops run under systemd on Linux")


def test_background_work_and_a_stop_exclude_each_other_across_processes(tmp_path: Path) -> None:
    identity = managed_stop.prepare_lock(tmp_path)
    other_process = "\n".join((
        "import os, sys",
        "from pathlib import Path",
        "from exomem.managed_stop import try_lock",
        "held = try_lock(Path(sys.argv[1]), tuple(map(int, sys.argv[2:4])), exclusive=sys.argv[4] == 'stop')",
        "if held is None:",
        "    sys.exit(3)",
        "os.close(held)",
    ))
    command = [sys.executable, "-c", other_process, str(tmp_path), *map(str, identity)]
    environment = dict(os.environ, PYTHONPATH=str(Path(managed_stop.__file__).resolve().parents[1]))

    work = managed_stop.try_lock(tmp_path, identity, exclusive=False)
    assert work is not None
    try:
        assert subprocess.run([*command, "work"], env=environment, timeout=15, check=False).returncode == 0
        assert subprocess.run([*command, "stop"], env=environment, timeout=15, check=False).returncode == 3
    finally:
        os.close(work)

    stopping = managed_stop.try_lock(tmp_path, identity, exclusive=True)
    assert stopping is not None
    try:
        assert subprocess.run([*command, "work"], env=environment, timeout=15, check=False).returncode == 3
    finally:
        os.close(stopping)


def test_a_replacement_lock_file_cannot_authorise_the_old_worker(tmp_path: Path) -> None:
    identity = managed_stop.prepare_lock(tmp_path)
    (tmp_path / managed_stop.LOCK_NAME).rename(tmp_path / "previous-lock")
    managed_stop.prepare_lock(tmp_path)

    with pytest.raises(ValueError, match="identity changed"):
        managed_stop.try_lock(tmp_path, identity, exclusive=True)


def test_a_stale_worker_record_cannot_verify_a_reused_pid(tmp_path: Path) -> None:
    socket = tmp_path / managed_stop.WORKER_SOCKET_NAME
    serving = managed_stop.register_worker(socket)
    assert managed_stop.serving_worker(tmp_path, serving.pid) == serving

    record_path = socket.with_name(f"{socket.name}.stop.json")
    record = managed_stop.read_record(record_path)
    assert record is not None
    managed_stop.write_record(record_path, {**record, "started": serving.started - 1})

    assert managed_stop.serving_worker(tmp_path, serving.pid) is None


def test_dispatch_record_continues_to_hold_work_when_the_stop_lock_is_released(tmp_path: Path) -> None:
    worker = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    boot = managed_stop.boot_identity()
    group = managed_stop.control_group(worker.pid)
    reservation = managed_stop.WorkerReservation(tmp_path, worker, boot, group)
    stop = managed_stop.try_lock(tmp_path, worker.lock, exclusive=True)
    assert stop is not None
    try:
        managed_stop.write_intent(tmp_path, managed_stop.StopIntent(
            "attempt", managed_stop.StopPhase.DISPATCH_POSSIBLE, boot, group, worker, None, None,
        ))
        assert reservation.claim() is None
    finally:
        os.close(stop)

    assert reservation.claim() is None


def test_an_abandoned_prepared_intent_cannot_stop_work(tmp_path: Path) -> None:
    worker = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    boot = managed_stop.boot_identity()
    group = managed_stop.control_group(worker.pid)
    managed_stop.write_intent(tmp_path, managed_stop.StopIntent(
        "attempt", managed_stop.StopPhase.PREPARED, boot, group, worker, None, None,
    ))
    reservation = managed_stop.WorkerReservation(tmp_path, worker, boot, group)

    permit = reservation.claim()
    assert permit is not None
    permit.close()


def test_a_missing_dispatch_client_prevents_installing_the_stop_helper(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(managed_stop.shutil, "which", lambda name: None)
    unit_file = tmp_path / "example.service"
    unit_file.write_text("[Service]\nExecStart=/bin/true\n")
    managed = tmp_path / "managed"
    managed.mkdir()

    with pytest.raises(ValueError, match="dbus-send"):
        managed_stop.install_grace_helper(managed, "example", unit_file, Path(sys.executable))

    assert not list(managed.iterdir())
    assert not unit_file.with_name("example.service.d").exists()


@pytest.mark.skipif(
    os.environ.get("EXOMEM_RUN_MANAGED_SYSTEMD_TESTS") != "1",
    reason="Explicit isolated systemd user-unit integration run",
)
@pytest.mark.parametrize("wait_for_stop", [False, True], ids=["holder-exits", "dispatch-waits"])
def test_systemd_keeps_the_supervisors_grace(tmp_path: Path, capsys, wait_for_stop: bool) -> None:
    unit = f"exomem-stop-proof-{uuid.uuid4().hex[:12]}.service"
    service_id = unit.removesuffix(".service")
    unit_home = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd" / "user"
    unit_home.mkdir(parents=True, exist_ok=True)
    unit_file = unit_home / unit
    managed = tmp_path / "managed"
    managed.mkdir(mode=0o700)
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "root, source = map(Path, sys.argv[1:])\n"
        "sys.path.insert(0, str(source))\n"
        "from exomem import managed_stop\n"
        "identity = managed_stop.register_worker(root / 'managed' / managed_stop.WORKER_SOCKET_NAME)\n"
        "(root / 'worker-pid').write_text(str(identity.pid))\n"
        "while not (root / 'request').exists(): time.sleep(0.02)\n"
        "(root / 'in-flight').touch()\n"
        "time.sleep(3)\n"
        "(root / 'answer').write_text('finished')\n"
    )
    supervisor = tmp_path / "supervisor.py"
    supervisor.write_text(
        "import signal, subprocess, sys, threading\n"
        "stopping = threading.Event()\n"
        "signal.signal(signal.SIGTERM, lambda *_: stopping.set())\n"
        "worker = subprocess.Popen([sys.executable, *sys.argv[1:]])\n"
        "stopping.wait()\n"
        "raise SystemExit(worker.wait(timeout=10))\n"
    )
    arguments = [sys.executable, str(supervisor), str(worker), str(tmp_path), str(Path(managed_stop.__file__).parents[1])]
    with unit_file.open("x", encoding="utf-8") as descriptor:
        descriptor.write(
            "[Service]\nType=simple\nKillMode=control-group\nSendSIGKILL=yes\nTimeoutStopSec=15\n"
            "Restart=always\nRestartSec=1\nEnvironment=PYTHONDONTWRITEBYTECODE=1\n"
            + "ExecStart=:" + " ".join(managed_stop._systemd_literal(argument) for argument in arguments) + "\n"
        )

    def systemctl(*arguments, check=True):
        return subprocess.run(
            ["systemctl", "--user", *arguments], check=check, timeout=20, text=True, capture_output=True,
        ).stdout.strip()

    def wait_for(predicate):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        pytest.fail("the isolated unit did not reach the expected state")

    try:
        systemctl("daemon-reload")
        systemctl("start", unit)
        wait_for((tmp_path / "worker-pid").is_file)
        before = systemctl("show", "--property=MainPID", "--value", unit)
        managed_stop.install_grace_helper(managed, service_id, unit_file, Path(sys.executable))
        assert systemctl("show", "--property=MainPID", "--value", unit) == before
        pid = int((tmp_path / "worker-pid").read_text())
        identity = managed_stop.serving_worker(managed, pid)
        assert identity is not None
        group = managed_stop.control_group(pid)

        (tmp_path / "request").touch()
        wait_for((tmp_path / "in-flight").is_file)
        stop = managed_stop.try_lock(managed, identity.lock, exclusive=True)
        assert stop is not None
        try:
            assert managed_stop.main([
                "prepare-unit", str(managed), service_id, "generated-binding", str(stop), str(pid), group, "10",
            ]) == 0
            attempt = capsys.readouterr().out.strip()
            assert managed_stop.main(["arm-unit", str(managed), service_id, "generated-binding", str(stop), attempt]) == 0
            if wait_for_stop:
                assert managed_stop.main([
                    "dispatch-unit", str(managed), service_id, "generated-binding", str(stop), attempt,
                ]) == 0
            else:
                assert managed_stop._request_unit_stop(unit)
        finally:
            os.close(stop)

        wait_for(lambda: systemctl("show", "--property=ActiveState", "--value", unit) == "inactive")
        assert (tmp_path / "answer").read_text() == "finished"
        assert systemctl("show", "--property=MainPID", "--value", unit) == "0"
        cgroup = Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.procs"
        assert not cgroup.exists() or not cgroup.read_text().strip()
    finally:
        systemctl("stop", unit, check=False)
        systemctl("reset-failed", unit, check=False)
        unit_file.unlink(missing_ok=True)
        dropin = unit_file.with_name(f"{unit_file.name}.d")
        if dropin.exists():
            (dropin / "40-evermatter-stop-reservation.conf").unlink(missing_ok=True)
            dropin.rmdir()
        systemctl("daemon-reload")


@pytest.mark.skipif(
    os.environ.get("EXOMEM_RUN_MANAGED_SYSTEMD_TESTS") != "1",
    reason="Explicit isolated systemd user-unit integration run",
)
def test_systemd_rejects_a_protected_stop_that_conflicts_with_a_pending_start() -> None:
    unit = f"exomem-stop-proof-{uuid.uuid4().hex[:12]}.service"
    unit_home = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd" / "user"
    unit_home.mkdir(parents=True, exist_ok=True)
    unit_file = unit_home / unit
    with unit_file.open("x", encoding="utf-8") as descriptor:
        descriptor.write("[Service]\nType=notify\nTimeoutStartSec=20\nExecStart=/bin/sleep infinity\n")

    def systemctl(*arguments, check=True):
        return subprocess.run(
            ["systemctl", "--user", *arguments], check=check, timeout=10, text=True, capture_output=True,
        ).stdout.strip()

    try:
        systemctl("daemon-reload")
        systemctl("start", "--no-block", unit)
        path = managed_stop._systemd_unit(unit)
        job = managed_stop._unit_property(path, "Unit", "Job")
        assert job[0] and not managed_stop._request_unit_stop(unit)
        assert managed_stop._unit_property(path, "Unit", "Job") == job
    finally:
        systemctl("stop", unit, check=False)
        unit_file.unlink(missing_ok=True)
        systemctl("daemon-reload")


@pytest.mark.skipif(
    os.environ.get("EXOMEM_RUN_MANAGED_SYSTEMD_TESTS") != "1",
    reason="Explicit isolated systemd user-unit integration run",
)
def test_a_loaded_runtime_override_cannot_rebind_a_stopped_bootstrap(tmp_path: Path) -> None:
    unit = f"exomem-stop-proof-{uuid.uuid4().hex[:12]}.service"
    unit_home = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd" / "user"
    unit_home.mkdir(parents=True, exist_ok=True)
    unit_file = unit_home / unit
    runtime = tmp_path / "managed"
    dropin = unit_home / f"{unit}.d"
    override = dropin / "runtime.conf"

    def start_line(directory):
        arguments = [sys.executable, "-m", "exomem.service_manager", "serve", "--runtime-dir", str(directory)]
        return "ExecStart=:" + " ".join(map(managed_stop._systemd_literal, arguments)) + "\n"

    def reload_units():
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=10, capture_output=True)

    try:
        with unit_file.open("x", encoding="utf-8") as handle:
            handle.write("[Service]\n" + start_line(runtime))
        reload_units()
        managed_stop.verify_unit_runtime(runtime, unit, unit_file, Path(sys.executable))

        dropin.mkdir()
        override.write_text("[Service]\nExecStart=\n" + start_line(tmp_path / "different"), encoding="utf-8")
        reload_units()
        with pytest.raises(ValueError, match="different managed runtime"):
            managed_stop.verify_unit_runtime(runtime, unit, unit_file, Path(sys.executable))
    finally:
        override.unlink(missing_ok=True)
        if dropin.exists():
            dropin.rmdir()
        unit_file.unlink(missing_ok=True)
        reload_units()
