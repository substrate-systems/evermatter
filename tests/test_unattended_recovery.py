"""The launcher cannot finish an unattended refresh and has to restore or resume.

The harness runs each module on one worker. Keep the recovery cases together on a separate
worker so that installing and recovering can share the time budget.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from benchmark_capabilities import require_posix_executable_scripts
from test_unattended_install import (
    LAUNCHER_VERSION,
    RESUME_COMMAND,
    ROOT,
    SERVING_VERSION,
    World,
    _executable,
    _launcher_installs,
    _world,
    pytestmark as pytestmark,
)

from evermatter import doctor as doctor_module


def test_a_mixed_rollback_does_not_start_the_unit(tmp_path: Path) -> None:
    """The version matches but a dependency from the failed install remains in the launcher."""
    require_posix_executable_scripts()
    world = _world(tmp_path, install_fails=True, retain_extra=True)
    assert world.run("--refresh-launcher").returncode != 0
    assert world.stopped() and world.state()["starts"] == 0
    assert world.report()["step"] == "launcher_install_rollback"


def test_resume_cannot_use_another_copy_after_an_interrupted_install(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path, install_fails=True, rollback_install_fails=True)
    assert world.run("--refresh-launcher").returncode != 0 and world.stopped()
    (world.runtime / "launcher-rollback/bin/python").write_text("different launcher")
    world.set(rollback_install_fails=False)
    assert world.run("--refresh-launcher", "--resume-stopped-transition").returncode != 0
    assert world.stopped() and world.state()["starts"] == 0
    assert "saved launcher copy" in world.report()["detail"]


def test_a_failed_launcher_install_is_rolled_back_offline_and_the_old_launcher_serves(tmp_path: Path) -> None:
    """A half-installed launcher cannot be left to the next boot. Fails when the old release is not reinstalled
    from the frozen set, not started, or the failure is reported as a success."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(install_fails=True, profile_too_large=True)
    result = world.run("--unattended", "--profile", "media")
    assert world.lines("install out of space")
    assert not (world.runtime / "launcher-recovery-space").exists()

    assert result.returncode != 0
    assert not (tmp_path / "launcher/bin/forward-extra").exists()
    assert not (world.runtime / "launcher-rollback").exists()
    assert world.state()["launcher_version"] == LAUNCHER_VERSION
    assert world.state()["starts"] == 1 and world.state()["service"]["state"] == "active"
    report = world.report()
    assert report["outcome"] == "failed" and report["step"] == "launcher_install"
    assert report["restored_version"] == LAUNCHER_VERSION and report["unit_state"] == "serving"
    assert world.lines("managed operator") == [], "no upgrade is staged over a launcher that did not refresh"
    assert world.receipt() is None


def test_resume_rolls_back_from_the_proven_cache_when_its_environment_changes(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(install_fails=True, rollback_install_fails=True)
    original_cache = tmp_path / "proof cache"

    assert world.run("--refresh-launcher", env={"UV_CACHE_DIR": str(original_cache)}).returncode != 0
    assert world.stopped()
    world.set(rollback_install_fails=False, broken_launcher=True)

    resumed = world.run(
        "--refresh-launcher", "--resume-stopped-transition", env={"UV_CACHE_DIR": str(tmp_path / "another cache")},
    )

    assert resumed.returncode != 0
    assert world.report()["unit_state"] == "serving"
    assert world.report()["restored_version"] == LAUNCHER_VERSION
    assert not (tmp_path / "launcher/bin/forward-extra").exists()


@pytest.mark.parametrize("phase", ["installed", "starting", "failed"])
def test_resume_starts_a_proven_offline_rollback_without_reinstalling(tmp_path: Path, phase: str) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    (tmp_path / "launcher/startup.py").write_text("value = 1")
    world.set(
        install_fails=True,
        kill_after_receipt_phase=None if phase == "failed" else phase,
        start_fails=phase == "failed",
    )

    interrupted = world.run("--refresh-launcher")
    assert interrupted.returncode != 0 and world.stopped()
    receipt = world.receipt()
    assert receipt["phase"] == phase and receipt["rollback_install"]["version"] == LAUNCHER_VERSION
    cache = tmp_path / "launcher/__pycache__/startup.cpython-313.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"stale")
    world.set(stale_cache=str(cache))
    install_calls = world.lines("uv pip install")
    start_calls = world.lines("systemctl --user start")
    world.set(kill_after_receipt_phase=None, start_fails=False, rollback_install_fails=True, cgroup_not_empty=True)
    resume = ("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    refused = world.run(*resume)
    assert refused.returncode != 0 and "could not be proven safe to start" in refused.stderr
    assert world.report()["unit_state"] == "unknown" and world.receipt() == receipt
    assert world.lines("systemctl --user start") == start_calls and world.lines("uv pip install") == install_calls

    world.set(cgroup_not_empty=False)
    if phase == "installed":
        world.set(state_unavailable=True)
        assert world.run(*resume).returncode != 0
        assert world.report()["unit_state"] == "unknown" and world.receipt() == receipt
        assert cache.exists() and not world.lines("stale launcher startup")
        assert world.lines("systemctl --user start") == start_calls
        world.set(state_unavailable=False)
        extra = tmp_path / "launcher/bin/forward-extra"
        extra.touch()
        assert world.run(*resume).returncode != 0
        assert world.stopped() and world.receipt() == receipt
        assert world.lines("systemctl --user start") == start_calls
        extra.unlink()
    resumed = world.run(*resume)

    assert resumed.returncode != 0
    assert world.report()["step"] == "launcher_install" and world.report()["restored_version"] == LAUNCHER_VERSION
    assert world.report()["unit_state"] == "serving" and not world.stopped() and world.receipt() is None
    assert "warm_state" not in world.report()
    assert world.state()["starts"] == 1 and len(world.lines("protected stop dispatch")) == 1
    assert world.lines("uv pip install") == install_calls and world.lines("managed operator") == []


def test_an_offline_rollback_that_fails_leaves_the_unit_stopped(tmp_path: Path) -> None:
    """With neither release installable, starting the unit would run a broken launcher. Fails when it is started."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(install_fails=True, rollback_install_fails=True)
    result = world.run("--unattended")

    assert result.returncode != 0
    assert world.state()["starts"] == 0 and world.stopped()
    report = world.report()
    assert report["step"] == "launcher_install_rollback" and report["unit_state"] == "stopped"
    assert "docs/managed-service-upgrades.md" in report["next_step"]


def test_a_start_that_never_becomes_ready_preserves_the_unattributed_unit(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(never_ready=True)
    failed = world.run("--unattended")

    assert failed.returncode != 0
    assert not world.stopped() and world.state()["starts"] == 1
    assert world.lines("managed operator") == []
    report = world.report()
    assert report["step"] == "verify" and report["unit_state"] == "unknown"
    assert RESUME_COMMAND in report["next_step"] and world.receipt()["phase"] == "starting"
    assert world.lines("protected cleanup prepare") == []
    assert world.state()["transient"] == "failed"
    install_calls = world.lines("uv pip install")

    world.set(never_ready=False)
    # The command the report names, as `World.run` spells it.
    resumed = world.run("--refresh-launcher", "--resume-stopped-transition")

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.state()["starts"] == 1 and world.state()["service"]["state"] == "active"
    assert world.report()["outcome"] == "completed"
    assert world.report().get("rollback_version") == LAUNCHER_VERSION, "the resume reads the release it would roll back to"
    assert world.receipt() is None
    assert world.lines("uv pip install") == install_calls
    assert world.lines("managed operator") == [], "the resume finishes the refresh; the next install stages"


def test_failed_authentication_proof_drains_the_exact_replacement(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(mcp_code=200)

    refused = world.run("--refresh-launcher")

    assert refused.returncode != 0 and "unauthenticated /mcp" in refused.stderr
    assert world.stopped() and world.receipt()["phase"] == "failed"
    assert world.report()["unit_state"] == "stopped" and RESUME_COMMAND in world.report()["next_step"]
    assert len(world.lines("protected cleanup prepare")) == 1
    assert len(world.lines("protected stop dispatch")) == 2
    assert world.lines("systemctl --user stop") == []


@pytest.mark.parametrize("mcp_code", [200, 401], ids=["failed-probe", "successful-probe"])
def test_start_verification_does_not_transfer_to_a_new_worker(tmp_path: Path, mcp_code: int) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    replacement = [world.config["status"]["worker_pid"] + 1, 11]
    world.set(mcp_code=mcp_code, replace_worker_during_probe=replacement)

    refused = world.run("--refresh-launcher", "--package-version", "0.219.0")

    assert refused.returncode != 0 and not world.stopped()
    assert world.state()["probe_replacement"] == replacement
    assert world.report()["unit_state"] == "serving" and RESUME_COMMAND in world.report()["next_step"]
    assert world.receipt()["phase"] == "starting" and not (world.runtime / "stop-intent.json").exists()
    assert world.lines("protected cleanup prepare") == [] and len(world.lines("protected stop dispatch")) == 1
    assert world.lines("managed operator") == []
    if mcp_code == 401:
        assert "worker changed during startup verification" in refused.stderr


def test_live_resume_rechecks_worker_generation_after_verification(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(kill_before_receipt_phase="accepted")
    assert world.run("--refresh-launcher").returncode != 0
    receipt = world.receipt()
    record = world.runtime / "active.json"
    saved = record.read_bytes()
    record.unlink()
    assert world.run("--refresh-launcher", "--resume-stopped-transition").returncode != 0
    assert not world.stopped() and world.receipt() == receipt
    assert world.report()["unit_state"] == "unknown" and RESUME_COMMAND in world.report()["next_step"]
    record.write_bytes(saved)
    # Reuse the same PID with different start ticks while resume verifies its endpoints.
    world.set(kill_before_receipt_phase=None, replace_worker_during_probe=[world.config["status"]["worker_pid"], 11])

    refused = world.run("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    assert refused.returncode != 0 and "replacement worker could not be verified" in refused.stderr
    assert world.receipt() == receipt and not world.stopped()
    assert world.lines("protected cleanup prepare") == [] and len(world.lines("protected stop dispatch")) == 1
    assert world.lines("managed operator") == []


def test_refresh_refuses_an_unproved_launcher_import_before_stopping(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(unsafe_launcher_imports=True)

    refused = world.run("--refresh-launcher")

    assert refused.returncode != 0 and "imported the installed launcher" in refused.stderr
    assert not world.stopped() and world.receipt() is None
    assert world.lines("protected stop dispatch") == [] and _launcher_installs(world) == []


def test_live_resume_does_not_accept_a_different_supervisor_import(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(kill_before_receipt_phase="accepted")
    assert world.run("--refresh-launcher").returncode != 0
    receipt = world.receipt()
    world.set(kill_before_receipt_phase=None, replacement_launcher_imports_changed=True)

    refused = world.run("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    assert refused.returncode != 0 and "replacement worker could not be verified" in refused.stderr
    assert world.receipt() == receipt and not world.stopped()
    assert len(world.lines("protected stop dispatch")) == 1 and world.lines("managed operator") == []


@pytest.mark.parametrize(
    ("failure", "unit_state"),
    [("cleanup_preparation_fails", "serving"), ("replacement_environment_changed", "unknown")],
)
def test_unproved_cleanup_preserves_the_replacement_and_requires_explicit_resume(
    tmp_path: Path, failure: str, unit_state: str,
) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(mcp_code=200, **{failure: True})

    refused = world.run("--refresh-launcher")

    assert refused.returncode != 0 and world.state()["service"]["state"] == "active"
    assert world.receipt()["phase"] == "starting"
    assert world.report()["unit_state"] == unit_state and RESUME_COMMAND in world.report()["next_step"]
    assert len(world.lines("protected stop dispatch")) == 1
    assert world.lines("systemctl --user stop") == []
    world.set(mcp_code=401, **{failure: False})

    resumed = world.run("--refresh-launcher", "--resume-stopped-transition")

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert not world.stopped() and world.state()["starts"] == 1 and world.receipt() is None


def test_cleanup_with_a_lost_reply_keeps_exact_authority_for_resume(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(mcp_code=200, cleanup_reply_lost=True)

    refused = world.run("--refresh-launcher")

    assert refused.returncode != 0 and not world.stopped()
    assert world.report()["unit_state"] == "unknown" and RESUME_COMMAND in world.report()["next_step"]
    intent_path = world.runtime / "stop-intent.json"
    assert json.loads(intent_path.read_text(encoding="utf-8"))["exact_worker"] is True
    assert len(world.lines("protected stop dispatch")) == 2 and world.lines("systemctl --user stop") == []
    world.set(mcp_code=401, cleanup_reply_lost=False)
    install_calls = world.lines("uv pip install")

    resumed = world.run("--refresh-launcher", "--resume-stopped-transition")

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert not world.stopped() and world.state()["starts"] == 2 and world.receipt() is None
    assert not intent_path.exists() and world.lines("uv pip install") == install_calls


def test_cleanup_retires_only_after_a_different_same_boot_worker_is_verified(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(mcp_code=200, cleanup_reply_lost=True)
    assert world.run("--refresh-launcher").returncode != 0
    intent_path = world.runtime / "stop-intent.json"
    intent = intent_path.read_bytes()
    receipt = world.receipt()
    supervisor = world.state()["service"]["pid"]
    world.set(status={**world.config["status"], "worker_pid": world.config["status"]["worker_pid"] + 1})
    install_calls = world.lines("uv pip install")
    resume = ("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    # A different status PID alone does not establish exit of the recorded generation.
    assert world.run(*resume).returncode != 0
    assert intent_path.read_bytes() == intent and world.receipt() == receipt
    world.set(stop_worker_exited=True)
    assert world.run(*resume).returncode != 0  # The replacement still fails the authentication check.
    assert intent_path.read_bytes() == intent and world.receipt() == receipt

    world.set(mcp_code=401)
    resumed = world.run(*resume)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert not intent_path.exists() and world.receipt() is None
    assert world.state()["service"]["pid"] == supervisor and world.state()["starts"] == 1
    assert len(world.lines("protected stop dispatch")) == 2 and world.lines("systemctl --user stop") == []
    assert world.lines("uv pip install") == install_calls
    assert "--package-version 0.219.0" in world.lines("managed operator")[0]


def test_resume_releases_obsolete_cleanup_with_no_admitted_worker(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(mcp_code=200, cleanup_reply_lost=True)
    assert world.run("--refresh-launcher").returncode != 0
    intent_path = world.runtime / "stop-intent.json"
    assert intent_path.exists()
    supervisor = world.state()["service"]["pid"]
    world.set(stop_worker_exited=True, cleanup_held=True, mcp_code=401, replacement_environment_changed=True)
    resume = ("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    assert world.run(*resume).returncode != 0
    assert intent_path.exists() and world.receipt()["phase"] == "starting"

    world.set(replacement_environment_changed=False)
    resumed = world.run(*resume)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert len(world.lines("verify held cleanup binding")) == 2
    assert not intent_path.exists() and world.receipt() is None
    assert world.state()["service"]["pid"] == supervisor and world.state()["starts"] == 1
    assert len(world.lines("protected stop dispatch")) == 2 and world.lines("systemctl --user stop") == []
    assert "--package-version 0.219.0" in world.lines("managed operator")[0]


def test_the_start_waits_as_long_as_the_supervisor_gives_a_cold_start(tmp_path: Path) -> None:
    """The supervisor lets a cold worker warm for its cold-start window, which has a floor above a small
    configured budget. Here the budget is 3 s, the floor 20 s and the worker ready after 5 s. Fails when the run
    waits only the configured budget and stops a unit that the supervisor would still let warm."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(cold_start_floor=20, ready_delay=5)
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.state()["service"]["state"] == "active" and world.report()["outcome"] == "completed"


def test_a_run_ended_by_a_signal_reports_the_stop_even_when_the_command_in_flight_succeeds(tmp_path: Path) -> None:
    """A signal reaches the run while the launcher install is in flight, and the install then exits 0. Fails when
    the run reads that status as its own, writes no failed report and leaves the report saying `running` while
    the unit is stopped."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(install_signals_the_run=True)
    result = world.run("--unattended")

    assert result.returncode != 0
    assert world.stopped() and world.state()["starts"] == 0
    report = world.report()
    assert report["outcome"] == "failed" and report["step"] == "launcher_install"
    assert report["unit_state"] == "stopped" and "SIGTERM" in report["detail"]
    assert not (world.runtime / "launcher-recovery-space").exists()
    assert RESUME_COMMAND in report["next_step"]
    assert world.receipt()["phase"] == "failed"


def test_a_second_unattended_run_after_a_stop_refuses_and_keeps_the_stopped_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standing rule runs `--unattended` again after a refresh left the unit stopped. The stopped supervisor
    answers no status, so that run can finish nothing. Fails when it replaces the report with a refusal that
    "changed nothing", which doctor shows as a warning while the service is down, or when it names a command
    that cannot work."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(start_fails=True)
    assert world.run("--unattended").returncode != 0
    stopped_report = world.report()
    assert stopped_report["unit_state"] == "stopped" and RESUME_COMMAND in stopped_report["next_step"]
    runs_before = len(world.lines("systemd-run"))

    again = world.run("--unattended")

    assert again.returncode != 0
    assert RESUME_COMMAND in again.stderr and "left exomem stopped" in again.stderr
    assert world.report() == stopped_report, "the refusal must not replace the report of the run that stopped the unit"
    assert len(world.lines("systemd-run")) == runs_before, "the refusal comes before the transient unit"
    assert world.state()["transient"] == "failed" and world.state()["starts"] == 0 and world.stopped()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    check = doctor_module._check_unattended_upgrade()
    assert check.status == "fail" and "left the service stopped" in check.message
    assert RESUME_COMMAND in check.remediation


def test_a_lost_systemd_reply_keeps_the_protected_stop_for_explicit_resume(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(stop_job_reply_lost=True)

    result = world.run("--refresh-launcher")

    assert result.returncode != 0
    assert world.state()["service"]["state"] == "active"
    assert world.report()["unit_state"] == "unknown"
    assert len(world.lines("protected stop dispatch")) == 1
    intent_path = world.runtime / "stop-intent.json"
    intent_bytes = intent_path.read_bytes()
    intent = json.loads(intent_bytes)
    receipt = world.receipt()
    assert intent["phase"] == "dispatch-possible"
    assert receipt["stop_attempt"] == intent["attempt"]

    restart = subprocess.run(
        ["bash", str(ROOT / "scripts" / "restart.sh")],
        env=world.env, capture_output=True, text=True, check=False,
    )
    assert restart.returncode != 0
    assert "needs recovery" in restart.stderr
    assert world.lines("systemctl --user restart") == []

    world.set(stop_job_reply_lost=False)
    refused = world.run("--refresh-launcher", "--resume-stopped-transition")
    assert refused.returncode != 0 and "no queued stop job" in refused.stderr
    assert world.state()["service"]["state"] == "active"
    assert len(world.lines("protected stop dispatch")) == 1
    assert world.receipt() == receipt and intent_path.read_bytes() == intent_bytes
    report = world.report()
    assert report["unit_state"] == "unknown"
    assert "Leave the unit and receipt as they are" in report["next_step"]
    assert "observe a queued systemd stop job" in report["next_step"]
    assert "the recorded worker generation exits" in report["next_step"]
    assert "the next planned reboot finishes" in report["next_step"]
    assert RESUME_COMMAND in report["next_step"]

    world.set(pending_bound_stop=True)
    resumed = world.run("--refresh-launcher", "--resume-stopped-transition")

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.report()["outcome"] == "completed"
    assert len(world.lines("protected stop dispatch")) == 1
    assert len(world.lines("protected stop observed")) == 1
    assert not (world.runtime / "stop-intent.json").exists()


def test_same_boot_resume_retires_the_ordinary_stop_only_for_a_verified_replacement(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(stop_job_reply_lost=True)
    assert world.run("--refresh-launcher").returncode != 0
    receipt = world.receipt()
    intent_path = world.runtime / "stop-intent.json"
    intent = intent_path.read_bytes()
    supervisor = world.state()["service"]["pid"]
    world.set(stop_job_reply_lost=False, status={**world.config["status"], "worker_pid": 502})
    resume = ("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    assert world.run(*resume).returncode != 0
    assert intent_path.read_bytes() == intent and world.receipt() == receipt

    world.set(stop_worker_exited=True, mcp_code=200)
    assert world.run(*resume).returncode != 0
    assert intent_path.read_bytes() == intent and world.receipt() == receipt

    world.set(mcp_code=401)
    resumed = world.run(*resume)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert not intent_path.exists() and world.receipt() is None
    assert world.report()["step"] == "maintenance:stop_superseded"
    assert not (world.runtime / "launcher-rollback").exists()
    assert world.state()["service"]["pid"] == supervisor and world.state()["starts"] == 0
    assert len(world.lines("protected stop dispatch")) == 1 and world.lines("systemctl --user stop") == []
    assert world.lines("managed operator") == [] and _launcher_installs(world) == []


def test_a_launcher_killed_after_clearing_its_stop_intent_still_reports_resume(tmp_path, monkeypatch):
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(kill_after_clearing_stop_intent=True)

    assert world.run("--refresh-launcher").returncode != 0
    assert world.stopped() and world.receipt()["phase"] == "stopped"
    assert not (world.runtime / "stop-intent.json").exists()
    assert world.report()["outcome"] == "running"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    check = doctor_module._check_unattended_upgrade()
    assert RESUME_COMMAND in check.remediation

    world.set(kill_after_clearing_stop_intent=False)
    result = world.run("--refresh-launcher", "--resume-stopped-transition")
    assert result.returncode == 0, result.stderr + result.stdout
    assert world.report()["outcome"] == "completed"


def _record_reboot(world: World) -> tuple[Path, dict]:
    receipt = world.receipt()
    intent_path = world.runtime / "stop-intent.json"
    previous_boot = "00000000-0000-4000-8000-000000000001"
    assert receipt["captured_boot"] != previous_boot
    if intent_path.exists():
        intent = json.loads(intent_path.read_text(encoding="utf-8"))
        assert intent["attempt"] == receipt["stop_attempt"] and intent["boot"] == receipt["captured_boot"]
        intent_path.write_text(json.dumps({**intent, "boot": previous_boot}), encoding="utf-8")
    receipt = {**receipt, "captured_boot": previous_boot}
    world.receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    return intent_path, receipt


@pytest.mark.parametrize("receipt_phase", ["captured", "stopped"])
def test_a_reboot_after_dispatch_recovers_the_stop_even_if_the_pid_was_reused(tmp_path: Path, receipt_phase: str) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(
        kill_after_protected_dispatch=receipt_phase == "captured",
        kill_before_clearing_stop_intent=receipt_phase == "stopped",
    )

    assert world.run("--refresh-launcher").returncode != 0
    assert world.stopped()
    intent_path, receipt = _record_reboot(world)
    assert receipt["phase"] == receipt_phase
    world.set(
        kill_after_protected_dispatch=False,
        kill_before_clearing_stop_intent=False,
        reused_pids=[str(receipt["worker_pid"])],
    )

    fresh = world.run("--refresh-launcher")
    assert fresh.returncode != 0
    assert RESUME_COMMAND in fresh.stderr
    assert world.receipt() == receipt

    resumed = world.run("--refresh-launcher", "--resume-stopped-transition")
    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.report()["outcome"] == "completed"
    assert world.state()["starts"] == 1 and not world.stopped()
    assert not intent_path.exists() and world.receipt() is None
    assert len(world.lines("protected stop dispatch")) == 1


@pytest.mark.parametrize("interruption", ["dispatch", "proved_stop", "starting", "retirement", "exchanged"])
def test_reboot_retires_the_stop_while_the_replacement_keeps_serving(tmp_path, interruption, monkeypatch):
    require_posix_executable_scripts()
    world = _world(tmp_path)
    (tmp_path / "launcher/startup.py").write_text("value = 1")
    world.set(
        kill_after_protected_dispatch=interruption in {"dispatch", "retirement"},
        kill_after_clearing_stop_intent=interruption == "proved_stop",
        kill_before_receipt_phase={"starting": "started", "exchanged": "installed"}.get(interruption),
        install_fails=interruption in {"starting", "exchanged"},
    )
    assert world.run("--refresh-launcher").returncode != 0
    install_calls = world.lines("uv pip install")
    starts = world.state()["starts"]
    intent_path, receipt = _record_reboot(world)
    supervisor = receipt["worker_pid"] + 20
    world.update_state(service={"state": "active", "pid": supervisor, "alive": True})
    world.set(
        kill_after_protected_dispatch=False,
        kill_after_clearing_stop_intent=interruption == "retirement",
        kill_before_receipt_phase=None,
        status={**world.config["status"], "worker_pid": supervisor + 1},
    )

    resume = ("--refresh-launcher", "--resume-stopped-transition")
    if interruption != "retirement":
        resume += ("--package-version", "0.219.0")
    if interruption == "proved_stop":
        assert not intent_path.exists() and receipt["phase"] == "stopped"
        refused = world.run("--unattended")
        assert refused.returncode != 0 and RESUME_COMMAND in refused.stderr
    if interruption == "starting":
        assert not intent_path.exists() and receipt["phase"] == "starting"
        assert world.state()["launcher_version"] == LAUNCHER_VERSION
        # Older receipts did not record the successful rollback installation.
        del receipt["rollback_install"]
        world.receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    cache = tmp_path / "launcher/__pycache__/startup.cpython-313.pyc"
    if interruption in {"exchanged", "starting"}:
        cache.parent.mkdir()
        cache.write_bytes(b"generated")
    resumed = world.run(*resume)
    if interruption == "retirement":
        assert resumed.returncode != 0
        assert world.receipt()["phase"] == "superseded"
        assert not intent_path.exists()
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        assert RESUME_COMMAND in doctor_module._check_unattended_upgrade().remediation
        refused = world.run("--unattended")
        assert refused.returncode != 0 and RESUME_COMMAND in refused.stderr
        assert world.report()["step"] == "maintenance:stop_superseded"
        world.set(kill_after_clearing_stop_intent=False)
        resumed = world.run(*resume)

    if interruption in {"exchanged", "starting"}:
        assert resumed.returncode != 0 and world.report()["outcome"] == "failed"
        assert world.report()["restored_version"] == LAUNCHER_VERSION and world.report()["unit_state"] == "serving"
        assert cache.read_bytes() == b"generated"
    else:
        assert resumed.returncode == 0, resumed.stderr + resumed.stdout
        assert world.report()["step"] == "maintenance:stop_superseded"
    assert world.state()["service"]["pid"] == supervisor and not world.stopped()
    assert not intent_path.exists() and world.receipt() is None
    assert len(world.lines("protected stop dispatch")) == 1
    assert world.lines("uv pip install") == install_calls and world.state()["starts"] == starts
    assert "Staging a managed release" not in resumed.stdout


@pytest.mark.parametrize(
    ("interrupted_phase", "receipt_phase", "reboot"),
    [
        ("starting", "installed", True),
        ("started", "starting", False),
        ("started", "starting", True),
        ("accepted", "started", True),
    ],
)
def test_resume_finishes_an_installed_refresh_with_a_serving_replacement(
    tmp_path: Path, interrupted_phase: str, receipt_phase: str, reboot: bool,
) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(kill_before_receipt_phase=interrupted_phase)

    assert world.run("--refresh-launcher").returncode != 0
    receipt = world.receipt()
    assert receipt["phase"] == receipt_phase
    starts = world.state()["starts"]
    supervisor = world.state()["service"]["pid"]
    if reboot:
        intent_path, receipt = _record_reboot(world)
        assert not intent_path.exists()
        supervisor = receipt["worker_pid"] + 20
    world.update_state(service={"state": "active", "pid": supervisor, "alive": True}, launcher_version=LAUNCHER_VERSION)
    world.set(
        kill_before_receipt_phase=None,
        status={**world.config["status"], "worker_pid": supervisor + 1},
    )
    install_calls = world.lines("uv pip install")
    resume = ("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    fresh = world.run("--unattended")
    assert fresh.returncode != 0 and RESUME_COMMAND in fresh.stderr
    refused = world.run(*resume)
    assert refused.returncode != 0 and "installed launcher could not be verified" in refused.stderr
    assert world.receipt() == receipt and world.lines("managed operator") == []

    world.update_state(launcher_version=SERVING_VERSION, ready_calls=0)
    ready = world.config["ready"]
    world.set(ready=[ready, {**ready, "matrix_warm": {"state": "running"}}, ready])
    resumed = world.run(*resume)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.receipt() is None and world.report()["refreshed"] is True
    assert world.state()["ready_calls"] >= 3 and world.report()["warm_state"] == "finished"
    assert world.state()["service"]["pid"] == supervisor and world.state()["starts"] == starts
    assert len(world.lines("protected stop dispatch")) == 1 and world.lines("systemctl --user stop") == []
    assert world.lines("uv pip install") == install_calls
    (stage,) = world.lines("managed operator")
    assert "--package-version 0.219.0" in stage


def test_resume_starts_a_proven_install_without_the_index(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(kill_before_receipt_phase="starting")

    assert world.run("--refresh-launcher").returncode != 0
    receipt = world.receipt()
    assert world.stopped() and receipt["phase"] == "installed"
    assert not (world.runtime / "stop-intent.json").exists()
    install_calls = world.lines("uv pip install")
    alternate_receipt_root = {"EVERMATTER_TRANSITION_RECEIPT_ROOT": str(tmp_path / "different-receipts")}
    restart = subprocess.run(
        ["bash", str(ROOT / "scripts" / "restart.sh")],
        env={**world.env, **alternate_receipt_root}, capture_output=True, text=True, check=False,
    )
    assert restart.returncode != 0 and "launcher refresh needs recovery" in restart.stderr
    assert world.lines("systemctl --user restart") == []
    world.set(kill_before_receipt_phase=None, install_fails=True)
    launcher_module = Path(world.config["trees"]["launcher"]) / "evermatter" / "service_manager.py"
    original = launcher_module.read_bytes()
    launcher_module.write_bytes(original + b"# changed after install\n")
    resume = ("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    refused = world.run(*resume)
    assert refused.returncode != 0 and "installed launcher could not be verified" in refused.stderr
    assert world.receipt() == receipt and world.stopped() and world.state()["starts"] == 0

    launcher_module.write_bytes(original)
    world.set(cgroup_not_empty=True)
    assert world.run(*resume).returncode != 0
    assert world.receipt() == receipt and world.state()["starts"] == 0
    assert world.report()["unit_state"] == "unknown"
    world.set(cgroup_not_empty=False)
    resumed = world.run(*resume, env=alternate_receipt_root)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.receipt() is None and world.report()["refreshed"] is True
    assert world.state()["starts"] == 1 and not world.stopped()
    assert world.lines("uv pip install") == install_calls
    (stage,) = world.lines("managed operator")
    assert "--package-version 0.219.0" in stage


def test_resume_recovers_a_stopped_install_after_the_start_receipt(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(kill_after_receipt_phase="starting")

    interrupted = world.run("--refresh-launcher")
    assert interrupted.returncode != 0
    receipt = world.receipt()
    assert receipt["phase"] == "starting" and world.stopped() and world.state()["starts"] == 0
    install_calls = world.lines("uv pip install")
    world.set(kill_after_receipt_phase=None, control_group="", cgroup_not_empty=True, install_fails=True)
    resume = ("--refresh-launcher", "--resume-stopped-transition", "--package-version", "0.219.0")

    refused = world.run(*resume)
    assert refused.returncode != 0 and "could not be proven safe to start" in refused.stderr
    assert world.receipt() == receipt and world.lines("systemctl --user start") == []

    world.set(cgroup_not_empty=False)
    resumed = world.run(*resume)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.receipt() is None and world.state()["starts"] == 1 and not world.stopped()
    assert world.lines("uv pip install") == install_calls
    (stage,) = world.lines("managed operator")
    assert "--package-version 0.219.0" in stage


def test_failed_space_allocation_retires_the_copy_before_the_next_preflight(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    _executable(tmp_path / "bin/fallocate", "#!/bin/sh\nexit 1\n")

    assert world.run("--refresh-launcher").returncode != 0
    assert not world.stopped() and world.receipt() is None
    assert "could not save the launcher rollback set" in world.report()["detail"]
    assert not (world.runtime / "launcher-rollback").exists()
    assert not (world.runtime / "unattended-rollback.txt").exists()
    assert not (world.runtime / "launcher-recovery-space").exists()
    assert not (world.runtime / "stop-intent.json").exists()


def test_resume_finishes_releasing_space_after_the_allocation_was_unlinked(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path, install_fails=True, rollback_install_fails=True)
    assert world.run("--refresh-launcher").returncode != 0 and world.stopped()
    reserve = world.runtime / "launcher-recovery-space"
    reserve.mkdir()
    world.set(rollback_install_fails=False)

    assert world.run("--refresh-launcher", "--resume-stopped-transition").returncode != 0
    assert world.report()["unit_state"] == "serving" and world.state()["starts"] == 1
    assert not reserve.exists() and world.receipt() is None


def test_a_rejected_systemd_transaction_withdraws_its_protected_stop(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(stop_job_conflict=True)

    result = world.run("--refresh-launcher")

    assert result.returncode != 0
    assert world.state()["service"]["state"] == "active"
    assert world.report()["unit_state"] == "unchanged"
    assert "conflicting systemd job" in world.report()["next_step"]
    assert not (world.runtime / "launcher-rollback").exists()
    assert not (world.runtime / "unattended-rollback.txt").exists()
    assert len(world.lines("protected stop dispatch")) == 1
    assert not (world.runtime / "stop-intent.json").exists()
    assert world.receipt() is None


def test_a_different_loaded_vault_refuses_backup_and_stop(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(loaded_environment_changed=True)

    refused = world.run("--refresh-launcher")

    assert refused.returncode != 0 and "backup could not be bound" in refused.stderr
    assert world.lines("verify managed vault binding")
    assert not world.lines("backup run") and not world.lines("protected stop dispatch")
    assert not world.stopped() and world.receipt() is None


def test_a_resume_with_no_recorded_stop_is_refused(tmp_path: Path) -> None:
    """Without the receipt of an earlier stop there is no proof that the unit stopped for this refresh."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.update_state(service={"state": "inactive", "pid": 0, "alive": False, "exit_at": None, "restart_at": None})
    result = world.run("--refresh-launcher", "--resume-stopped-transition")

    assert result.returncode != 0
    assert world.lines("uv pip install") == []
    assert world.state()["starts"] == 0


def test_resume_preserves_an_unrelated_file_at_the_reserve_path(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    blocks = world.runtime / "launcher-recovery-space/blocks"
    blocks.parent.mkdir()
    blocks.write_text("unrelated")
    assert world.run("--refresh-launcher", "--resume-stopped-transition").returncode != 0
    assert blocks.read_text() == "unrelated" and world.state()["starts"] == 0


def test_resume_after_exchange_needs_an_empty_group_before_install_or_start(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path, install_fails=True, kill_before_receipt_phase="installed")
    assert world.run("--refresh-launcher").returncode != 0 and world.stopped()
    receipt, installs = world.receipt(), world.lines("uv pip install")
    assert receipt and "rollback_install" not in receipt
    world.set(kill_before_receipt_phase=None, cgroup_not_empty=True)
    assert world.run("--refresh-launcher", "--resume-stopped-transition").returncode != 0
    assert world.stopped() and world.state()["starts"] == 0 and world.receipt() == receipt
    assert world.lines("uv pip install") == installs and world.report()["unit_state"] == "unknown"


# D4c: the published launcher copy and its rollback set retire only on a launcher that a recorded digest proves.
RESUME = ("--refresh-launcher", "--resume-stopped-transition")
DIGEST_LINE = "# launcher-digest: "


def _serve_after_reboot(world: World, **options: object) -> tuple[dict, int]:
    """A reboot lands, and Restart=always starts a ready replacement under the unit."""
    _, receipt = _record_reboot(world)
    supervisor = receipt["worker_pid"] + 20
    world.update_state(service={"state": "active", "pid": supervisor, "alive": True})
    world.set(**options, status={**world.config["status"], "worker_pid": supervisor + 1})
    return receipt, supervisor


def _kept(world: World) -> tuple[Path, Path]:
    return world.runtime / "launcher-rollback", world.runtime / "unattended-rollback.txt"


def test_a_replacement_that_regenerated_bytecode_still_retires_the_copy(tmp_path: Path) -> None:
    """A serving interpreter rewrites source-backed bytecode. Fails when the check reads generated files and so
    keeps the copy of a launcher whose installed files did not change."""
    require_posix_executable_scripts()
    world = _world(tmp_path, kill_before_receipt_phase="installed")
    (tmp_path / "launcher/startup.py").write_text("value = 1")
    cache = tmp_path / "launcher/__pycache__/startup.cpython-313.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"snapshot")
    assert world.run("--refresh-launcher").returncode != 0
    _, supervisor = _serve_after_reboot(world, kill_before_receipt_phase=None)
    cache.write_bytes(b"regenerated")
    cache.with_name(cache.name + ".4242").write_bytes(b"partial")

    resumed = world.run(*RESUME)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.report()["step"] == "maintenance:stop_superseded" and world.receipt() is None
    assert not any(path.exists() for path in _kept(world))
    assert world.state()["service"]["pid"] == supervisor and len(world.lines("protected stop dispatch")) == 1


def test_a_restore_that_cleared_stale_bytecode_still_retires_the_copy(tmp_path: Path) -> None:
    """A stopped restore deletes changed bytecode that the snapshot held. Fails when the check reads that
    deletion as a changed launcher."""
    require_posix_executable_scripts()
    world = _world(tmp_path, install_fails=True, kill_after_receipt_phase="installed")
    (tmp_path / "launcher/startup.py").write_text("value = 1")
    cache = tmp_path / "launcher/__pycache__/startup.cpython-313.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"snapshot")
    assert world.run("--refresh-launcher").returncode != 0 and world.stopped()
    assert world.receipt()["rollback_install"]["version"] == LAUNCHER_VERSION
    cache.write_bytes(b"stale")
    world.set(kill_after_receipt_phase=None)

    resumed = world.run(*RESUME)

    assert resumed.returncode != 0 and not cache.exists()
    assert world.report()["restored_version"] == LAUNCHER_VERSION and world.report()["unit_state"] == "serving"
    assert world.receipt() is None and not any(path.exists() for path in _kept(world))


def test_a_refreshed_launcher_records_its_digest_and_retires_the_copy(tmp_path: Path) -> None:
    """The forward install changes the launcher's installed files. Fails when the success path refuses its own
    verified launcher or leaves the copy behind."""
    require_posix_executable_scripts()
    world = _world(tmp_path, install_writes_launcher=True)

    result = world.run("--refresh-launcher")

    assert result.returncode == 0, result.stderr + result.stdout
    assert (tmp_path / "launcher/installed-release").read_text() == SERVING_VERSION
    assert world.report()["refreshed"] is True and world.receipt() is None
    assert not any(path.exists() for path in _kept(world))


@pytest.mark.parametrize("install", ["forward", "rollback"])
def test_resume_clears_a_receipt_whose_copy_was_already_retired(tmp_path: Path, install: str) -> None:
    """A crash between the retirement and the receipt clear leaves no copy and no set. Fails when the receipt is
    not marked before the copy goes, or when resume then demands the retired set."""
    require_posix_executable_scripts()
    world = _world(
        tmp_path, install_writes_launcher=True, install_fails=install == "rollback", kill_after_receipt_phase="accepted",
    )
    assert world.run("--refresh-launcher").returncode != 0
    receipt = world.receipt()
    assert receipt["phase"] == "accepted" and receipt["copy_retired"] is True
    copy, record = _kept(world)
    # Only the forward launcher differs from the snapshot, so only it appends its digest.
    assert (DIGEST_LINE in record.read_text()) == (install == "forward")
    # Finish the retirement that the crash interrupted: the copy goes first, then its record.
    shutil.rmtree(copy)
    record.unlink()
    supervisor, starts = world.state()["service"]["pid"], world.state()["starts"]
    world.set(kill_after_receipt_phase=None, status={**world.config["status"], "worker_pid": supervisor + 1})

    resumed = world.run(*RESUME)

    if install == "forward":
        assert resumed.returncode == 0, resumed.stderr + resumed.stdout
        assert world.report()["refreshed"] is True
    else:
        assert resumed.returncode != 0 and world.report()["restored_version"] == LAUNCHER_VERSION
        assert world.report()["unit_state"] == "serving"
    assert world.receipt() is None and not copy.exists() and not record.exists()
    assert world.state()["service"]["pid"] == supervisor and world.state()["starts"] == starts


@pytest.mark.parametrize("changed", [False, True], ids=["matching", "changed"])
def test_a_fresh_refresh_retires_a_copy_that_no_transition_owns(tmp_path: Path, changed: bool) -> None:
    """No transition can restore from a set without a receipt. Fails when the next fresh run keeps the copy, or
    retires the copy of a launcher that matches no recorded digest without saying so in the report."""
    require_posix_executable_scripts()
    world = _world(tmp_path, install_fails=True, kill_after_receipt_phase="accepted")
    assert world.run("--refresh-launcher").returncode != 0
    copy, record = _kept(world)
    assert copy.is_dir() and record.is_file()
    # An older release cleared the receipt before the copy and died in between.
    world.receipt_path.unlink()
    if changed:
        (tmp_path / "launcher/local-patch.py").write_text("patched = True\n")
    world.set(install_fails=False, kill_after_receipt_phase=None)

    result = world.run("--refresh-launcher")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.report()["refreshed"] is True and world.receipt() is None
    assert not copy.exists() and not record.exists()
    assert ("match no digest that its rollback set records" in world.report()["detail"]) == changed


def test_a_fresh_refresh_after_a_death_before_the_first_receipt_checks_the_copy_it_retires(tmp_path: Path) -> None:
    """The run dies after publishing the copy and before its first receipt. Fails when the next fresh run, which
    withdraws before it reads the active worker, cannot check the copy and says so in its report."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    dies = world.root / "bin/fallocate"
    dies.write_text("#!/bin/sh\nkill -9 \"$PPID\"\n")  # dies while it reserves the recovery space
    dies.chmod(0o755)
    assert world.run("--refresh-launcher").returncode != 0
    assert world.receipt() is None
    copy, record = _kept(world)
    assert copy.is_dir() and record.is_file()
    dies.unlink()

    result = world.run("--refresh-launcher")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.report()["refreshed"] is True and not copy.exists() and not record.exists()
    assert "could not be checked" not in world.report()["detail"]


def test_resume_accepts_a_recorded_forward_install_after_a_reboot_before_its_digest(tmp_path: Path) -> None:
    """A reboot lands after the forward install is recorded and before its digest is appended. Fails when resume
    accepts a launcher whose packages changed after the recorded install, or keeps the proven launcher's copy."""
    require_posix_executable_scripts()
    world = _world(tmp_path, install_writes_launcher=True, kill_before_receipt_phase="starting")
    assert world.run("--refresh-launcher").returncode != 0
    assert world.receipt()["phase"] == "installed" and world.receipt()["forward_install"]["packages"]
    starts, installs = world.state()["starts"], world.lines("uv pip install")
    receipt, supervisor = _serve_after_reboot(world, kill_before_receipt_phase=None)
    copy, record = _kept(world)
    saved = record.read_text()
    assert DIGEST_LINE not in saved
    extra = tmp_path / "launcher/bin/forward-extra"
    extra.touch()

    refused = world.run(*RESUME)
    assert refused.returncode != 0 and "packages changed after the recorded install" in refused.stderr
    assert world.receipt() == receipt and copy.is_dir() and record.read_text() == saved
    assert RESUME_COMMAND in world.report()["next_step"]

    extra.unlink()
    resumed = world.run(*RESUME)

    assert resumed.returncode == 0, resumed.stderr + resumed.stdout
    assert world.report()["refreshed"] is True and world.receipt() is None
    assert not copy.exists() and not record.exists()
    assert world.state()["service"]["pid"] == supervisor and world.state()["starts"] == starts
    assert world.lines("uv pip install") == installs and world.lines("restore launcher") == []


def test_resume_restores_the_copy_under_a_changed_serving_launcher(tmp_path: Path) -> None:
    """A reboot starts a launcher that the forward install changed before the install was recorded. Nothing
    proves it, so no run retires its copy until the explicit resume stops it and restores the copy. Fails when a
    run retires that copy, or when the resume supersedes the recorded stop instead of restoring."""
    require_posix_executable_scripts()
    world = _world(tmp_path, install_writes_launcher=True, kill_before_receipt_phase="installed")
    assert world.run("--refresh-launcher").returncode != 0
    installed = tmp_path / "launcher/installed-release"
    assert installed.exists() and "forward_install" not in world.receipt()
    installs = world.lines("uv pip install")
    receipt, supervisor = _serve_after_reboot(world, kill_before_receipt_phase=None, cleanup_preparation_fails=True)
    copy, record = _kept(world)
    saved = record.read_text()

    fresh = world.run("--unattended")
    assert fresh.returncode != 0 and RESUME_COMMAND in fresh.stderr
    refused = world.run(*RESUME)
    report = world.report()
    assert refused.returncode != 0 and report["outcome"] == "failed" and report["unit_state"] == "serving"
    assert "matches no digest" in report["detail"] and RESUME_COMMAND in report["next_step"]
    assert world.receipt() == receipt and copy.is_dir() and record.read_text() == saved
    assert world.state()["service"]["pid"] == supervisor and world.lines("restore launcher") == []

    world.set(cleanup_preparation_fails=False)
    resumed = world.run(*RESUME)

    report = world.report()
    assert resumed.returncode != 0 and report["restored_version"] == LAUNCHER_VERSION
    assert report["unit_state"] == "serving" and "matched no digest" in report["detail"]
    assert world.receipt() is None and not copy.exists() and not record.exists() and not installed.exists()
    assert len(world.lines("restore launcher")) == 1 and len(world.lines("protected stop dispatch")) == 2
    assert not world.stopped() and world.state()["service"]["pid"] != supervisor
    assert world.lines("uv pip install") == installs
