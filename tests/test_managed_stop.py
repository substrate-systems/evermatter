from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from evermatter import managed_stop

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="managed stops run under systemd on Linux")


def test_background_work_and_a_stop_exclude_each_other_across_processes(tmp_path: Path) -> None:
    identity = managed_stop.prepare_lock(tmp_path)
    other_process = "\n".join((
        "import os, sys",
        "from pathlib import Path",
        "from evermatter.managed_stop import try_lock",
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


def test_a_lost_stop_lock_holds_background_work_without_failing_the_read(tmp_path: Path) -> None:
    """Fails when a deleted lock makes every read that would start background work raise."""
    pid = os.getpid()
    worker = managed_stop.WorkerIdentity(pid, managed_stop.process_start(pid), managed_stop.prepare_lock(tmp_path))
    reservation = managed_stop.WorkerReservation(tmp_path, worker, "boot", "/unit")
    permit = reservation.claim()
    assert permit is not None
    permit.close()

    (tmp_path / managed_stop.LOCK_NAME).unlink()

    assert reservation.claim() is None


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


def test_a_file_mode_stop_cannot_dispatch_until_its_repair_fallback_is_durable(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    record = managed_stop.lexical_repair_record(tmp_path, vault)
    worker = managed_stop.register_worker(
        tmp_path / managed_stop.WORKER_SOCKET_NAME, repair_key=managed_stop._lexical_repair_key(vault),
    )
    reservation = managed_stop.reserve_stop(tmp_path, worker)
    assert reservation is not None
    publish = managed_stop.write_record

    def failed_fallback(path, value):
        if path == record:
            raise OSError("the fallback could not be flushed")
        publish(path, value)

    try:
        with monkeypatch.context() as fault:
            fault.setattr(managed_stop, "write_record", failed_fallback)
            with pytest.raises(OSError, match="fallback could not be flushed"):
                reservation.arm_dispatch()
        assert managed_stop.read_intent(tmp_path).phase == managed_stop.StopPhase.PREPARED
        reservation.arm_dispatch()
        assert managed_stop.read_intent(tmp_path).phase == managed_stop.StopPhase.DISPATCH_POSSIBLE
        fallback = managed_stop.read_record(record)
        assert fallback["lag_only"] is False
        assert fallback["stop_attempt"] == reservation.intent.attempt
        managed_stop.write_intent(tmp_path, replace(reservation.intent, phase=managed_stop.StopPhase.PREPARED))
        reservation.clear()
        assert not record.exists()
    finally:
        reservation.close()


@pytest.mark.parametrize("drained", [False, True])
def test_stop_repair_respects_proved_drain_and_preserves_a_previous_lag(tmp_path, monkeypatch, drained):
    vault = tmp_path / "vault"
    record = managed_stop.lexical_repair_record(tmp_path, vault)
    managed_stop.write_record(record, {"lag_only": True, "owner": None})
    worker = managed_stop.register_worker(
        tmp_path / managed_stop.WORKER_SOCKET_NAME, repair_key=managed_stop._lexical_repair_key(vault),
    )
    reservation = managed_stop.reserve_stop(tmp_path, worker)
    assert reservation is not None
    monkeypatch.setattr(managed_stop, "_worker_reservation", managed_stop.WorkerReservation(
        tmp_path, worker, reservation.intent.boot, reservation.intent.control_group,
    ))
    try:
        managed_stop._arm_stop(tmp_path, reservation.intent, requests_drained=drained)
        managed_stop.settle_stop_repair(vault, lag_only=None)
        assert managed_stop.read_record(record)["lag_only"] is drained
    finally:
        reservation.close()


@pytest.mark.parametrize("replaced", [False, True])
def test_bound_sigterm_drains_the_supervisor_before_it_stops_its_worker(tmp_path, replaced):
    child = """
import asyncio, sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from evermatter import managed_stop, service_manager
from evermatter.service_ingress import ServiceIngress

root = Path(sys.argv[1])
worker = managed_stop.register_worker(root / managed_stop.WORKER_SOCKET_NAME, repair_key="")
replaced = sys.argv[2] == "replacement"
original = replace(worker, started=worker.started - 1) if replaced else worker
managed_stop.write_intent(root, managed_stop.StopIntent(
    "attempt", managed_stop.StopPhase.DISPATCH_POSSIBLE, managed_stop.boot_identity(),
    managed_stop.control_group(worker.pid), original, "example", "binding", 10,
))

async def start():
    print("accepting", flush=True)

async def stop(timeout):
    assert managed_stop.read_intent(root).requests_drained is not replaced
    (root / "drained-before-stop").touch()

supervisor = SimpleNamespace(
    records=SimpleNamespace(directory=root), runtime=SimpleNamespace(pid=worker.pid, stop=stop),
    ingress=ServiceIngress(), start=start, phase="ready", transition_task=None, local_port=None,
)
asyncio.run(service_manager.serve(supervisor, host="127.0.0.1", port=0))
"""
    environment = dict(os.environ, PYTHONPATH=str(Path(managed_stop.__file__).resolve().parents[1]))
    with subprocess.Popen(
        [sys.executable, "-c", child, ".", "replacement" if replaced else "original"], cwd=tmp_path, env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as supervisor:
        try:
            import select

            assert select.select([supervisor.stdout], [], [], 15)[0]
            ready = supervisor.stdout.readline().strip()
            assert ready == "accepting", supervisor.stderr.read() if not ready else ready
            supervisor.send_signal(signal.SIGTERM)
            _, errors = supervisor.communicate(timeout=15)
            assert supervisor.returncode == 0, errors
            assert (tmp_path / "drained-before-stop").is_file()
        finally:
            if supervisor.poll() is None:
                supervisor.kill()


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


@pytest.mark.parametrize("target", ["helper", "drop-in"])
@pytest.mark.parametrize("kind", ["pipe", "oversize"])
def test_helper_install_refuses_unsafe_previous_files(tmp_path, target, kind):
    managed = tmp_path / "managed"
    managed.mkdir()
    helper = managed / "stop-reservation-helper.py"
    dropin = tmp_path / "example.service.d" / "40-evermatter-stop-reservation.conf"
    dropin.parent.mkdir()
    unsafe, untouched = (helper, dropin) if target == "helper" else (dropin, helper)
    untouched.write_bytes(b"previous bytes")
    if kind == "pipe":
        os.mkfifo(unsafe)
        refusal = "must be a regular file"
    else:
        limit = managed_stop._STOP_HELPER_LIMIT if target == "helper" else managed_stop._STOP_DROPIN_LIMIT
        with unsafe.open("wb") as handle:
            handle.truncate(limit + 1)
        refusal = "is too large"
    before = unsafe.stat()

    script = """
import sys
from pathlib import Path
from evermatter import managed_stop
root = Path(sys.argv[1])
unit_file = root / 'example.service'
values = {'FragmentPath': str(unit_file), 'MainPID': 42, 'ControlGroup': '/test', 'ExecStop': []}
managed_stop.preflight_grace_helper = lambda: None
managed_stop._systemd_unit = lambda unit: 'loaded'
managed_stop._unit_property = lambda _unit, _interface, prop: values[prop]
def unexpected_reload(*args, **kwargs):
    raise AssertionError('the unsafe file reached daemon reload')
managed_stop.subprocess.run = unexpected_reload
try:
    managed_stop.install_grace_helper(root / 'managed', 'example', unit_file, Path(sys.executable))
except OSError as error:
    sys.exit(str(error))
"""
    environment = dict(os.environ, PYTHONPATH=str(Path(managed_stop.__file__).resolve().parents[1]))
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], env=environment,
                            capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 1 and result.stderr.strip() == f"the managed stop {target} {refusal}"
    after = unsafe.stat()
    assert (after.st_ino, after.st_mode, after.st_size) == (before.st_ino, before.st_mode, before.st_size)
    assert untouched.read_bytes() == b"previous bytes"


def test_helper_install_restores_exact_previous_bytes_after_reload_failure(tmp_path, monkeypatch):
    managed = tmp_path / "managed"
    managed.mkdir()
    helper = managed / "stop-reservation-helper.py"
    previous_helper = b"previous helper\x00\xff"
    helper.write_bytes(previous_helper)
    unit_file = tmp_path / "example.service"
    dropin = tmp_path / "example.service.d" / "40-evermatter-stop-reservation.conf"
    dropin.parent.mkdir()
    python = Path(sys.executable)
    arguments = managed_stop._helper_arguments(managed, "example", python)
    quoted = " ".join(map(managed_stop._systemd_literal, arguments))
    previous_dropin = f"[Service]\nExecStop=:{quoted}\nTimeoutStopSec=30s\n".encode()
    dropin.write_bytes(previous_dropin)
    values = {"FragmentPath": str(unit_file), "MainPID": 42, "ControlGroup": "/test", "ExecStop": [],
              "TimeoutStopUSec": 30_000_000}
    monkeypatch.setattr(managed_stop, "preflight_grace_helper", lambda: None)
    monkeypatch.setattr(managed_stop, "_systemd_unit", lambda _unit: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda _unit, _interface, prop: values[prop])
    reloads = []

    def reload(command, **_kwargs):
        reloads.append((helper.read_bytes(), dropin.read_bytes()))
        if len(reloads) == 1:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(managed_stop.subprocess, "run", reload)
    with pytest.raises(subprocess.CalledProcessError):
        managed_stop.install_grace_helper(managed, "example", unit_file, python, grace=40)

    assert len(reloads) == 2
    assert reloads[0][0] != previous_helper and reloads[0][1] != previous_dropin
    assert reloads[1] == (previous_helper, previous_dropin)


def test_an_ordinary_stop_helper_needs_no_systemd_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("MAINPID", "123")
    monkeypatch.setattr(managed_stop, "_busctl", lambda *_args: pytest.fail("ordinary stop contacted systemd"))

    assert managed_stop.main(["grace", str(tmp_path), "example"]) == 0


def test_resume_cannot_send_a_new_stop_if_the_installed_helper_disappears(tmp_path, monkeypatch):
    worker = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    intent = managed_stop.StopIntent(
        "attempt", managed_stop.StopPhase.DISPATCH_POSSIBLE, managed_stop.boot_identity(),
        managed_stop.control_group(worker.pid), worker, "example", "binding", 0,
        exact_worker=True,
    )
    calls = []
    monkeypatch.setattr(managed_stop, "_systemd_unit", lambda *_args: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda *_args: 30_000_000)
    monkeypatch.setattr(managed_stop, "_unit_stop_state", lambda *_args: (False, False))
    monkeypatch.setattr(managed_stop, "_request_unit_stop", lambda *_args: calls.append("stop"))
    with pytest.raises(FileNotFoundError):
        managed_stop.dispatch_unit_stop(tmp_path, intent, resume=True)
    assert not calls


def test_cleanup_resume_cannot_dispatch_against_a_replacement_generation(tmp_path, monkeypatch):
    worker = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    helper = tmp_path / "stop-reservation-helper.py"
    helper.write_bytes(Path(managed_stop.__file__).read_bytes())
    helper.chmod(0o600)
    intent = managed_stop.StopIntent(
        "attempt", managed_stop.StopPhase.DISPATCH_POSSIBLE, managed_stop.boot_identity(),
        managed_stop.control_group(worker.pid), replace(worker, started=worker.started + 1), "example", "binding", 0,
        exact_worker=True,
    )
    calls = []

    def reject(unit):
        calls.append(unit)
        return False

    monkeypatch.setattr(managed_stop, "_systemd_unit", lambda *_args: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda *_args: 30_000_000)
    monkeypatch.setattr(managed_stop, "_unit_stop_state", lambda *_args: (False, False))
    monkeypatch.setattr(managed_stop, "_request_unit_stop", reject)

    with pytest.raises(ValueError, match="replacement worker changed"):
        managed_stop.dispatch_unit_stop(tmp_path, intent, resume=True)
    assert calls == []
    assert not managed_stop.dispatch_unit_stop(tmp_path, intent, resume=False, observe_only=True)
    assert calls == []
    monkeypatch.setattr(managed_stop, "_unit_intent", lambda *_args: intent)
    observe = ["dispatch-unit", str(tmp_path), "example", "binding", "3", "attempt", "--observe-only"]
    assert managed_stop.main(observe) == 4
    with monkeypatch.context() as unreadable:
        def deny_proc_read(_pid):
            raise PermissionError("cannot read the recorded worker generation")

        unreadable.setattr(managed_stop, "process_start", deny_proc_read)
        assert managed_stop.main(observe) == 2
    assert calls == []


def test_an_ordinary_resume_observes_queued_work_without_resending(tmp_path, monkeypatch):
    worker = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    intent = managed_stop.StopIntent(
        "attempt", managed_stop.StopPhase.DISPATCH_POSSIBLE, managed_stop.boot_identity(),
        managed_stop.control_group(worker.pid), worker, "example", "binding", 0,
    )
    monkeypatch.setattr(managed_stop, "_systemd_unit", lambda *_args: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda *_args: 30_000_000)
    monkeypatch.setattr(managed_stop, "_request_unit_stop", lambda *_args: pytest.fail("ordinary resume sent a stop"))

    monkeypatch.setattr(managed_stop, "_unit_stop_state", lambda *_args: (False, False))
    assert not managed_stop.dispatch_unit_stop(tmp_path, intent, resume=True)

    states = iter([(True, False), (False, True)])
    monkeypatch.setattr(managed_stop, "_unit_stop_state", lambda *_args: next(states))
    assert managed_stop.dispatch_unit_stop(tmp_path, intent, resume=True)


def test_exact_cleanup_prepare_rejects_reuse_of_the_verified_pid(tmp_path, capsys):
    replacement = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    group = managed_stop.control_group(replacement.pid)
    prepared = managed_stop.main([
        "prepare-unit", str(tmp_path), "example", "binding", "3", str(replacement.pid), group, "30",
        "--exact-worker-start", str(replacement.started + 1),
    ])

    assert prepared == 2
    assert "worker generation changed after launcher verification" in capsys.readouterr().err
    assert managed_stop.read_intent(tmp_path) is None


@pytest.mark.parametrize(
    ("stop_timeout", "error"),
    [(46_000_000, None), (30_000_000, "set the loaded TimeoutStopSec to at least 46s")],
    ids=["setup-and-grace", "grace-without-setup"],
)
def test_dispatch_requires_the_loaded_unit_to_allow_the_recorded_grace(
    tmp_path, monkeypatch, stop_timeout, error,
):
    worker = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    helper = tmp_path / "stop-reservation-helper.py"
    helper.write_bytes(Path(managed_stop.__file__).read_bytes())
    helper.chmod(0o600)
    intent = managed_stop.StopIntent(
        "attempt", managed_stop.StopPhase.DISPATCH_POSSIBLE, managed_stop.boot_identity(),
        managed_stop.control_group(worker.pid), worker, "example", "binding", 30,
    )
    calls = []

    def reject_stop(unit):
        calls.append(unit)
        return False

    monkeypatch.setattr(managed_stop, "_systemd_unit", lambda *_args: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda *_args: stop_timeout)
    monkeypatch.setattr(managed_stop, "_request_unit_stop", reject_stop)

    if error is None:
        assert managed_stop.dispatch_unit_stop(tmp_path, intent, resume=False) is False
        assert calls == ["example.service"]
    else:
        with pytest.raises(ValueError, match=error):
            managed_stop.dispatch_unit_stop(tmp_path, intent, resume=False)
        assert not calls


def test_stopped_binding_applies_manager_settings_before_the_unit_file(tmp_path, monkeypatch):
    binding = tmp_path / "worker.env"
    vault, state = tmp_path / "vault", tmp_path / "state"
    binding.write_text(f"EXOMEM_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n")
    values = {
        "EnvironmentFiles": [[str(binding), False]], "Environment": [], "UnsetEnvironment": [],
        "MainPID": 0, "Job": [0, "/"], "ActiveState": "inactive", "WorkingDirectory": str(tmp_path),
    }
    monkeypatch.setattr(managed_stop, "verify_unit_runtime", lambda *_args, **_kwargs: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda _unit, _interface, prop: values[prop])
    monkeypatch.setattr(managed_stop, "_busctl", lambda *_args: [f"EVERMATTER_VAULT_PATH={tmp_path / 'old'}"])

    args = (tmp_path, "service", tmp_path / "service.unit", Path(sys.executable), binding, vault, state)
    with pytest.raises(ValueError, match="different values"):
        managed_stop.verify_unit_binding(*args)
    binding.write_text(f"EVERMATTER_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n")
    managed_stop.verify_unit_binding(*args)


def test_held_cleanup_binding_refuses_a_queued_job(tmp_path, monkeypatch):
    binding = tmp_path / "worker.env"
    vault, state = tmp_path / "vault", tmp_path / "state"
    binding.write_text(f"EVERMATTER_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n")
    worker = managed_stop.register_worker(tmp_path / managed_stop.WORKER_SOCKET_NAME)
    group = managed_stop.control_group(worker.pid)
    intent = managed_stop.StopIntent(
        "cleanup", managed_stop.StopPhase.DISPATCH_POSSIBLE, managed_stop.boot_identity(), group,
        replace(worker, started=worker.started + 1), "service", "binding", 0, exact_worker=True,
    )
    managed_stop.write_intent(tmp_path, intent)
    values = {
        "EnvironmentFiles": [[str(binding), False]], "Environment": [], "UnsetEnvironment": [],
        "MainPID": worker.pid, "Job": [0, "/"], "ActiveState": "active", "ControlGroup": group,
    }
    monkeypatch.setattr(managed_stop, "verify_unit_runtime", lambda *_args, **_kwargs: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda _unit, _interface, prop: values[prop])
    monkeypatch.setattr(managed_stop, "_busctl", lambda *_args: [])
    args = (tmp_path, "service", tmp_path / "service.unit", Path(sys.executable), binding, vault, state)

    managed_stop.verify_unit_binding(*args, main_pid=worker.pid, port=8765, held_cleanup="cleanup")

    values["Job"] = [42, "/org/freedesktop/systemd1/job/42"]
    with pytest.raises(ValueError, match="could not verify the supervisor waiting for cleanup recovery"):
        managed_stop.verify_unit_binding(*args, main_pid=worker.pid, port=8765, held_cleanup="cleanup")


def test_refresh_binding_refuses_a_serving_worker_that_records_no_placement(tmp_path, monkeypatch):
    """A worker from before stop reservation writes no record. The unattended run keeps such a worker serving
    because this check refuses it. Fails when a refresh accepts a worker whose placement nothing proves."""
    binding = tmp_path / "worker.env"
    vault, state = tmp_path / "vault", tmp_path / "state"
    binding.write_text(f"EVERMATTER_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n")
    monkeypatch.setattr(managed_stop, "verify_unit_runtime", lambda *_args, **_kwargs: "loaded")
    monkeypatch.setattr(managed_stop, "_busctl", lambda *_args: [])
    args = (tmp_path, "service", tmp_path / "service.unit", Path(sys.executable), binding, vault, state)
    with subprocess.Popen(["sleep", "60"]) as supervisor:
        try:
            values = {
                "EnvironmentFiles": [[str(binding), False]], "Environment": [], "UnsetEnvironment": [],
                "MainPID": supervisor.pid, "ControlGroup": managed_stop.control_group(os.getpid()),
            }
            monkeypatch.setattr(managed_stop, "_unit_property", lambda _unit, _interface, prop: values[prop])
            serving = {"main_pid": supervisor.pid, "worker_pid": os.getpid(), "port": 8765}

            with pytest.raises(ValueError, match="the worker does not prove its running binding"):
                managed_stop.verify_unit_binding(*args, **serving)

            managed_stop.register_worker(
                tmp_path / managed_stop.WORKER_SOCKET_NAME, placement=managed_stop.worker_placement(vault, state),
            )
            assert managed_stop.verify_unit_binding(*args, **serving).pid == os.getpid()
        finally:
            supervisor.kill()


def test_refresh_binding_refuses_an_optional_environment_file_pattern(tmp_path, monkeypatch):
    binding = tmp_path / "worker.env"
    vault, state = tmp_path / "vault", tmp_path / "state"
    binding.write_text(f"EVERMATTER_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n")
    (tmp_path / "extra-local.env").write_text(f"EXOMEM_VAULT_PATH={tmp_path / 'other'}\n")
    files = [[str(binding), False], [str(tmp_path / "absent.env"), True]]
    values = {
        "EnvironmentFiles": files, "Environment": [], "UnsetEnvironment": [],
        "MainPID": 0, "Job": [0, "/"], "ActiveState": "inactive",
    }
    monkeypatch.setattr(managed_stop, "verify_unit_runtime", lambda *_args, **_kwargs: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda _unit, _interface, prop: values[prop])
    monkeypatch.setattr(managed_stop, "_busctl", lambda *_args: [])

    args = (tmp_path, "service", tmp_path / "service.unit", Path(sys.executable), binding, vault, state)
    managed_stop.verify_unit_binding(*args)
    files.append([str(tmp_path / "extra-*.env"), True])
    with pytest.raises(ValueError, match="replace EnvironmentFile= patterns with explicit absolute paths"):
        managed_stop.verify_unit_binding(*args)


@pytest.mark.parametrize(("kind", "refusal"), [
    ("pipe", "the managed EnvironmentFile must be a regular file"),
    ("oversize", "the managed EnvironmentFile is too large"),
    ("symlink", None),
])
def test_refresh_binding_reads_required_environment_files_safely(tmp_path, kind, refusal):
    binding, extra = tmp_path / "worker.env", tmp_path / "site.env"
    binding.write_text(f"EVERMATTER_VAULT_PATH={tmp_path / 'vault'}\n", encoding="utf-8")
    if kind == "pipe":
        os.mkfifo(extra)
    elif kind == "oversize":
        with extra.open("wb") as handle:
            handle.truncate(managed_stop._ENVIRONMENT_FILE_LIMIT + 1)
    else:
        target = tmp_path / "site-target.env"
        target.write_text(f"EVERMATTER_STATE_ROOT={tmp_path / 'state'}\n", encoding="utf-8")
        extra.symlink_to(target)

    # Run out of process so a regression cannot leave pytest hanging on a pipe with no writer.
    script = """
import sys
from pathlib import Path
from evermatter import managed_stop
root = Path(sys.argv[1])
binding = root / 'worker.env'
values = {'EnvironmentFiles': [[str(binding), False], [str(root / 'site.env'), False]],
          'Environment': [], 'UnsetEnvironment': [], 'MainPID': 0,
          'Job': [0, '/'], 'ActiveState': 'inactive'}
managed_stop.verify_unit_runtime = lambda *args, **kwargs: 'loaded'
managed_stop._unit_property = lambda _unit, _interface, prop: values[prop]
managed_stop._busctl = lambda *args: []
try:
    managed_stop.verify_unit_binding(root, 'service', root / 'service.unit', Path(sys.executable),
                                     binding, root / 'vault', root / 'state')
except OSError as error:
    sys.exit(str(error))
"""
    environment = dict(os.environ, PYTHONPATH=str(Path(managed_stop.__file__).resolve().parents[1]))
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], env=environment,
                            capture_output=True, text=True, timeout=15, check=False)
    if refusal is None:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 1 and result.stderr.strip() == refusal


@pytest.fixture
def launcher_unit(tmp_path, monkeypatch):
    import venv

    install = tmp_path / "launcher"
    venv.EnvBuilder(with_pip=False).create(install)
    python = install / "bin" / "python"
    site_packages = install / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    package = site_packages / "evermatter"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "service_manager.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    unit_file = tmp_path / "example.service"
    cwd = tmp_path / "work"
    cwd.mkdir()
    overlay = tmp_path / "worker.env"
    overlay.touch()
    argv = [str(python), "-m", "evermatter.service_manager", "serve", "--runtime-dir", str(tmp_path)]
    values = {
        "FragmentPath": str(unit_file), "ExecStart": [[str(python), argv]], "MainPID": 0,
        "RootDirectory": "", "RootImage": "", "PAMName": "", "WorkingDirectory": str(cwd),
        "ControlGroup": managed_stop.control_group(os.getpid()),
        "EnvironmentFiles": [[str(overlay), False]], "Environment": [], "UnsetEnvironment": [],
    }
    monkeypatch.setattr(managed_stop, "_systemd_unit", lambda _unit: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda _unit, _interface, prop: values[prop])
    monkeypatch.setattr(managed_stop, "_busctl", lambda *_args: [])
    return (tmp_path, "example", unit_file, python), cwd, overlay, values, argv


def test_launcher_preflight_requires_unshadowed_legacy_imports(launcher_unit):
    args, cwd, overlay, _, argv = launcher_unit
    managed_stop.verify_unit_launcher(*args, main_pid=0)

    overlay.write_text(f"PYTHONPATH={cwd}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="can redirect launcher imports"):
        managed_stop.verify_unit_launcher(*args, main_pid=0)

    overlay.write_text("", encoding="utf-8")
    (cwd / "evermatter.py").write_text("raise AssertionError('must never import the shadow')\n", encoding="utf-8")
    with pytest.raises(ValueError, match="could not verify the installed launcher import"):
        managed_stop.verify_unit_launcher(*args, main_pid=0)

    argv.insert(1, "-I")
    overlay.write_text(f"PYTHONPATH={cwd}\n", encoding="utf-8")
    managed_stop.verify_unit_launcher(*args, main_pid=0)

    argv.insert(2, "-E")
    with pytest.raises(ValueError, match="does not use the installed launcher"):
        managed_stop.verify_unit_runtime(*args)


def test_launcher_proof_checks_running_environment_and_argv(launcher_unit):
    args, cwd, _, values, argv = launcher_unit
    with subprocess.Popen(argv, cwd=cwd, env={"PYTHONPATH": str(cwd)}, stderr=subprocess.PIPE) as running:
        try:
            values["MainPID"] = running.pid
            with pytest.raises(ValueError, match="the running supervisor can redirect launcher imports"):
                managed_stop.verify_unit_launcher(*args, main_pid=running.pid)
        finally:
            running.terminate()
            running.communicate(timeout=10)

    argv.insert(1, "-I")
    with subprocess.Popen(argv, cwd=cwd, env={"PYTHONPATH": str(cwd)}, stderr=subprocess.PIPE) as running:
        try:
            values["MainPID"] = running.pid
            managed_stop.verify_unit_launcher(*args, main_pid=running.pid)
            argv.extend(["--port", "8765"])
            with pytest.raises(ValueError, match="running supervisor does not match the verified launcher"):
                managed_stop.verify_unit_launcher(*args, main_pid=running.pid)
        finally:
            running.terminate()
            running.communicate(timeout=10)


@pytest.mark.parametrize("worker_overlay", [False, True], ids=["manager-setting", "worker-file"])
def test_refresh_binding_proves_the_hosted_state_anchor(tmp_path, monkeypatch, worker_overlay):
    binding = tmp_path / "worker.env"
    vault, hosted = tmp_path / "vault", tmp_path / "hosted"
    state = hosted / "vault-state"
    inherited = []
    values = {
        "EnvironmentFiles": [[str(binding), False]], "Environment": [],
        "UnsetEnvironment": ["EVERMATTER_HOSTED_STATE_ROOT"] if worker_overlay else [],
        "MainPID": 0, "Job": [0, "/"], "ActiveState": "inactive",
    }
    monkeypatch.setattr(managed_stop, "verify_unit_runtime", lambda *_args, **_kwargs: "loaded")
    monkeypatch.setattr(managed_stop, "_unit_property", lambda _unit, _interface, prop: values[prop])
    monkeypatch.setattr(managed_stop, "_busctl", lambda *_args: inherited)

    def set_hosted_root(path):
        settings = f"EVERMATTER_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n"
        assignment = f"EVERMATTER_HOSTED_STATE_ROOT={path}"
        if worker_overlay:
            settings += assignment + "\n"
        else:
            inherited[:] = [assignment]
        binding.write_text(settings)

    args = (tmp_path, "service", tmp_path / "service.unit", tmp_path / "incomplete-launcher", binding, vault, state)
    set_hosted_root(hosted)
    managed_stop.verify_unit_binding(*args)
    set_hosted_root(tmp_path / "other-host")
    # Hosted placement precedes proof of a running replacement, even with a positive PID.
    for pid in (0, os.getpid()):
        values["MainPID"] = pid
        with pytest.raises(ValueError, match="set EVERMATTER_HOSTED_STATE_ROOT"):
            managed_stop.verify_unit_binding(*args, main_pid=pid)


@pytest.mark.skipif(
    os.environ.get("EVERMATTER_RUN_MANAGED_SYSTEMD_TESTS") != "1",
    reason="Explicit isolated systemd user-unit integration run",
)
def test_loaded_environment_file_controls_the_vault_proof(tmp_path):
    unit = f"exomem-binding-proof-{uuid.uuid4().hex[:12]}.service"
    unit_home = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd" / "user"
    unit_home.mkdir(parents=True, exist_ok=True)
    unit_file = unit_home / unit
    conf = unit_file.with_name(f"{unit}.d") / "50-replacement.conf"
    binding = tmp_path / "worker.env"
    other_binding = tmp_path / "alternate source.env"
    vault, state, runtime = (tmp_path / name for name in ("vault", "state", "managed"))
    python = Path(sys.executable)
    other_value = r'{"path":"relative\\name"}'.replace("\\", "\\\\").replace('"', '\\"') + "\nsecond line"
    binding.write_text(
        f'OTHER="{other_value}"\nEVERMATTER_VAULT_PATH="{vault}"\nEVERMATTER_STATE_ROOT="{state}"\n'
    )
    other_binding.write_text(f"EVERMATTER_VAULT_PATH={tmp_path / 'other'}\nEVERMATTER_STATE_ROOT={state}\n")
    unit_file.write_text(
        f"[Service]\nEnvironment=EVERMATTER_VAULT_PATH={tmp_path / 'inline'}\n"
        f"EnvironmentFile={binding}\n"
        f"WorkingDirectory={tmp_path}\n"
        f'ExecStart="{python}" -m evermatter.service_manager serve --runtime-dir "{runtime}" --port 8765\n'
    )

    def reload_units():
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=10)

    try:
        reload_units()
        managed_stop.verify_unit_binding(runtime, unit, unit_file, python, binding, vault, state, port=8765)
        with pytest.raises(ValueError, match="different listener port"):
            managed_stop.verify_unit_binding(runtime, unit, unit_file, python, binding, vault, state, port=8766)
        binding.write_text(f"EVERMATTER_VAULT_PATH={vault} # another path\nEVERMATTER_STATE_ROOT={state}\n")
        with pytest.raises(ValueError, match="literal placement values"):
            managed_stop.verify_unit_binding(runtime, unit, unit_file, python, binding, vault, state)
        binding.write_text(f"OTHER=continued\\\nEVERMATTER_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n")
        with pytest.raises(ValueError, match="literal placement values"):
            managed_stop.verify_unit_binding(runtime, unit, unit_file, python, binding, vault, state)
        conf.parent.mkdir()
        conf.write_text(f"[Service]\nEnvironmentFile={other_binding}\n")
        other_binding.write_text(f'OTHER="{other_value}"\n')
        binding.write_text(f"EVERMATTER_VAULT_PATH={vault}\nEVERMATTER_STATE_ROOT={state}\n")
        reload_units()
        managed_stop.verify_unit_binding(runtime, unit, unit_file, python, binding, vault, state)
        other_binding.write_text(f"OTHER=note\u2028EVERMATTER_VAULT_PATH={tmp_path / 'other'}\n")
        with pytest.raises(ValueError, match="supervisor would launch"):
            managed_stop.verify_unit_binding(runtime, unit, unit_file, python, binding, vault, state)
        conf.write_text(f"[Service]\nEnvironmentFile=\nEnvironmentFile={other_binding}\n")
        reload_units()
        with pytest.raises(ValueError, match="different environment file"):
            managed_stop.verify_unit_binding(runtime, unit, unit_file, python, binding, vault, state)
    finally:
        conf.unlink(missing_ok=True)
        if conf.parent.exists():
            conf.parent.rmdir()
        unit_file.unlink(missing_ok=True)
        reload_units()


@pytest.mark.skipif(
    os.environ.get("EVERMATTER_RUN_MANAGED_SYSTEMD_TESTS") != "1",
    reason="Explicit isolated systemd user-unit integration run",
)
@pytest.mark.parametrize(
    ("wait_for_stop", "stop_environment", "timeout"),
    [(False, "UnsetEnvironment=MAINPID", 30), (True, "Environment=MAINPID={worker_pid}", 3)],
    ids=["holder-exits-without-mainpid", "dispatch-waits-with-worker-as-mainpid"],
)
def test_systemd_keeps_the_supervisors_grace(
    tmp_path: Path, capsys, wait_for_stop: bool, stop_environment: str, timeout: int,
) -> None:
    unit = f"exomem-stop-proof-{uuid.uuid4().hex[:12]}.service"
    service_id = unit.removesuffix(".service")
    unit_home = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd" / "user"
    unit_home.mkdir(parents=True, exist_ok=True)
    unit_file = unit_home / unit
    dropin = unit_file.with_name(f"{unit_file.name}.d")
    override = dropin / "60-test-mainpid.conf"
    managed = tmp_path / "managed"
    managed.mkdir(mode=0o700)
    busctl = shutil.which("busctl")
    assert busctl
    delayed_busctl = tmp_path / "busctl"
    delayed_busctl.write_text(
        '#!/bin/sh\nfor argument in "$@"; do\n'
        '    if [ "$argument" = MainPID ]; then sleep 1; fi\n'
        f'done\nexec {shlex.quote(busctl)} "$@"\n'
    )
    delayed_busctl.chmod(0o700)
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "root, source = map(Path, sys.argv[1:])\n"
        "sys.path.insert(0, str(source))\n"
        "from evermatter import managed_stop\n"
        "identity = managed_stop.register_worker(root / 'managed' / managed_stop.WORKER_SOCKET_NAME, repair_key='')\n"
        "(root / 'worker-pid').write_text(str(identity.pid))\n"
        "while not (root / 'request').exists(): time.sleep(0.02)\n"
        "(root / 'in-flight').touch()\n"
        "while not (root / 'supervisor-signalled').exists(): time.sleep(0.02)\n"
        "time.sleep(2.5)\n"
        "(root / 'answer').write_text('finished')\n"
    )
    supervisor = tmp_path / "supervisor.py"
    supervisor.write_text(
        "import signal, subprocess, sys, threading\n"
        "from pathlib import Path\n"
        "stopping = threading.Event()\n"
        "signal.signal(signal.SIGTERM, lambda *_: stopping.set())\n"
        "worker = subprocess.Popen([sys.executable, *sys.argv[1:]])\n"
        "stopping.wait()\n"
        "(Path(sys.argv[2]) / 'supervisor-signalled').touch()\n"
        "raise SystemExit(worker.wait(timeout=10))\n"
    )
    arguments = [sys.executable, str(supervisor), str(worker), str(tmp_path), str(Path(managed_stop.__file__).parents[1])]
    with unit_file.open("x", encoding="utf-8") as descriptor:
        descriptor.write(
            f"[Service]\nType=simple\nKillMode=control-group\nSendSIGKILL=yes\nTimeoutStopSec={timeout}\n"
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
        if timeout == 3:
            dropin.mkdir()
            override.write_text("[Service]\nTimeoutStopSec=3\n")
            systemctl("daemon-reload")
            with pytest.raises(ValueError, match="set the loaded TimeoutStopSec to at least 19s"):
                managed_stop.install_grace_helper(managed, service_id, unit_file, Path(sys.executable), grace=3)
            assert not (managed / "stop-reservation-helper.py").exists()
            assert systemctl("show", "--property=MainPID", "--value", unit) == before
            override.unlink()
            systemctl("daemon-reload")
        managed_stop.install_grace_helper(managed, service_id, unit_file, Path(sys.executable), grace=3)
        assert systemctl("show", "--property=MainPID", "--value", unit) == before
        unit_path = managed_stop._systemd_unit(unit)
        assert managed_stop._unit_property(unit_path, "Service", "TimeoutStopUSec") == max(timeout, 19) * 1_000_000
        pid = int((tmp_path / "worker-pid").read_text())
        identity = managed_stop.serving_worker(managed, pid)
        assert identity is not None
        group = managed_stop.control_group(pid)
        assert int(before) != pid
        path_setting = managed_stop._systemd_literal(f"PATH={tmp_path}:{os.environ['PATH']}")
        override.write_text(f"[Service]\nEnvironment={path_setting}\n{stop_environment.format(worker_pid=pid)}\n")
        systemctl("daemon-reload")

        (tmp_path / "request").touch()
        wait_for((tmp_path / "in-flight").is_file)
        stop = managed_stop.try_lock(managed, identity.lock, exclusive=True)
        assert stop is not None
        try:
            assert managed_stop.main([
                "prepare-unit", str(managed), service_id, "generated-binding", str(stop), str(pid), group, "3",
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
        override.unlink(missing_ok=True)
        if dropin.exists():
            (dropin / "40-evermatter-stop-reservation.conf").unlink(missing_ok=True)
            dropin.rmdir()
        systemctl("daemon-reload")


@pytest.mark.skipif(
    os.environ.get("EVERMATTER_RUN_MANAGED_SYSTEMD_TESTS") != "1",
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
    os.environ.get("EVERMATTER_RUN_MANAGED_SYSTEMD_TESTS") != "1",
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
        arguments = [sys.executable, "-m", "evermatter.service_manager", "serve", "--runtime-dir", str(directory)]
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


def _serving_reservation(directory: Path) -> managed_stop.WorkerReservation:
    worker = managed_stop.register_worker(directory / managed_stop.WORKER_SOCKET_NAME)
    return managed_stop.WorkerReservation(
        directory, worker, managed_stop.boot_identity(), managed_stop.control_group(worker.pid),
    )


def test_a_stop_that_waits_out_its_bound_names_the_work_and_lets_it_resume(tmp_path: Path) -> None:
    """Fails when a timed-out stop leaves new background work held back, or reports no holder it could name, or
    when the shutdown's repair record cannot get past the marker and the queued repair is lost."""
    reservation = _serving_reservation(tmp_path)
    finish = threading.Event()
    long_unit = reservation.claim()
    assert long_unit is not None
    running = long_unit.start_thread(finish.wait, name="example-long-unit")
    drain = managed_stop.StopDrain(tmp_path, reservation.identity, seconds=2.0)
    refused = []

    def claim_while_the_stop_waits() -> None:
        while not (tmp_path / managed_stop.STOP_WANTED_NAME).exists():
            time.sleep(0.01)
        refused.append(reservation.claim())
        shutdown = reservation.claim(past_stop_marker=True)
        refused.append(shutdown is not None)
        if shutdown is not None:
            shutdown.close()

    newcomer = threading.Thread(target=claim_while_the_stop_waits)
    newcomer.start()
    try:
        with pytest.raises(managed_stop.BackgroundWorkBusy) as busy:
            drain.wait()
    finally:
        newcomer.join()
        finish.set()
        running.join()

    assert refused == [None, True], "new work waits while the stop does; the shutdown's record write does not"
    assert "example-long-unit" in busy.value.holders
    assert "example-long-unit" in str(busy.value)
    assert not (tmp_path / managed_stop.STOP_WANTED_NAME).exists()
    resumed = reservation.claim()
    assert resumed is not None, "background work claims again once the stop gives up"
    resumed.close()


def test_a_stop_names_one_long_holder_when_no_other_work_asks_for_a_permit(tmp_path: Path) -> None:
    """Fails when the name waits for a second piece of work to be refused, so a stop that one long unit holds
    names nothing."""
    reservation = _serving_reservation(tmp_path)
    finish = threading.Event()
    long_unit = reservation.claim()
    assert long_unit is not None
    running = long_unit.start_thread(finish.wait, name="example-long-unit")
    try:
        with pytest.raises(managed_stop.BackgroundWorkBusy) as busy:
            managed_stop.StopDrain(tmp_path, reservation.identity, seconds=2.0).wait()
    finally:
        finish.set()
        running.join()

    assert busy.value.holders == ("example-long-unit",)
    assert str(busy.value) == "the serving worker has background work in progress (example-long-unit)"


def test_a_stop_names_each_holder_that_stays_and_tells_them_all(tmp_path: Path) -> None:
    """Fails when the work is not told that a stop waits, or is still told after the stop gave up, or when work
    that ended during the wait is named beside the work that stays."""
    reservation = _serving_reservation(tmp_path)
    finish, told = threading.Event(), []
    long_unit, ends_early = reservation.claim(), reservation.claim()
    synchronous = reservation.claim(name="example-refresh")
    assert long_unit is not None and ends_early is not None and synchronous is not None
    running = long_unit.start_thread(finish.wait, name="example-long-unit")
    yielding = ends_early.start_thread(lambda: told.append(managed_stop.work_stop().wait(30)), name="example-load")
    try:
        with contextlib.closing(synchronous), pytest.raises(managed_stop.BackgroundWorkBusy) as busy:
            managed_stop.StopDrain(tmp_path, reservation.identity, seconds=3.0).wait()
        yielding.join(30)
        assert told == [True]
        assert busy.value.holders == ("example-long-unit", "example-refresh")

        deadline = time.monotonic() + 30
        while long_unit.stop_waits() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not long_unit.stop_waits()
    finally:
        finish.set()
        running.join()


def test_a_marker_left_by_a_stop_that_died_holds_no_work_back(tmp_path: Path) -> None:
    """Fails when a stop that crashed mid-wait leaves background work refused until the next boot."""
    reservation = _serving_reservation(tmp_path)
    finished = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"],
                              capture_output=True, text=True, check=True)
    dead = int(finished.stdout)
    worker = reservation.identity
    managed_stop.write_record(tmp_path / managed_stop.STOP_WANTED_NAME, {
        "protocol": managed_stop.PROTOCOL, "token": "abandoned", "boot": reservation.boot,
        "worker": [worker.pid, worker.started], "stopper": [dead, 1], "expires": time.clock_gettime(time.CLOCK_BOOTTIME) + 600,
    })

    permit = reservation.claim()
    assert permit is not None
    permit.close()
