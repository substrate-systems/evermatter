"""Operator tests use a private fake control socket and isolated release root."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from base64 import urlsafe_b64encode
from pathlib import Path

import pytest

from evermatter import managed_runtime
from evermatter.install_info import DISTRIBUTION_NAMES

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="managed service operator is Linux-only")

ROOT = Path(__file__).resolve().parents[1]


def _wheel(
    path: Path,
    *,
    version: str = "9.9.9",
    name: str = "exomem",
    hash_algorithm: str = "sha256",
    signature: bool = False,
    compatibility: bool = False,
    requires: str = "",
    files: dict[str, bytes] | None = None,
) -> Path:
    """Build the smallest installable local wheel of this package for staging tests."""
    dist_info = f"{name.replace('-', '_')}-{version}.dist-info"
    path.parent.mkdir(parents=True, exist_ok=True)
    members = {
        "evermatter/__init__.py": b"",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            + (f"Requires-Dist: {requires}\n" if requires else "")
        ).encode(),
        **(files or {}),
        f"{dist_info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    if compatibility:
        # Conditional future adapter declaration, exercised from its installed wheel.
        # Release boundary: the staged-wheel probe imports `exomem.state_migration`; the D5 removal review flips it.
        members["exomem/__init__.py"] = b""
        members["exomem/state_migration.py"] = (
            b"def declared_descriptor_ids(): return ('claims-store',)\n"
            b"def supported_state_compatibility_ids(): return ('collections-store-v1',)\n"
        )
        members["exomem/service_manager.py"] = b"WORKER_PROTOCOL = 1\n"
    record = "\n".join(
        f"{name},{hash_algorithm}={urlsafe_b64encode(hashlib.new(hash_algorithm, content).digest()).decode().rstrip('=')},{len(content)}"
        for name, content in members.items()
    )
    members[f"{dist_info}/RECORD"] = (record + f"\n{dist_info}/RECORD,,\n").encode()
    if signature:
        members[f"{dist_info}/RECORD.jws"] = b"signature"
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


#: A fake release interpreter's answer to staging's lock-file question: this release carries none.
_NO_RELEASE_LOCK = "case \"$2\" in */install_info.py) echo; exit 0;; esac\n"


def _operator(tmp_path: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    variables = os.environ.copy()
    variables["PYTHONPATH"] = str(ROOT / "src")
    variables["EVERMATTER_STATE_ROOT"] = str(tmp_path / "state")
    if not env or "HOME" not in env:
        operator_home = tmp_path / "operator-home"
        operator_home.mkdir(exist_ok=True)
        variables["HOME"] = str(operator_home)
    if env:
        variables.update(env)
    return subprocess.run(
        [sys.executable, "-m", "evermatter.service_upgrade", "--runtime-dir", str(tmp_path / "managed"), *args],
        cwd=ROOT,
        env=variables,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )


def test_operator_uses_disposable_child_home_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent_home = os.environ.get("HOME")
    child_homes = []

    def fake_run(argv, **kwargs):
        child_homes.append(kwargs["env"]["HOME"])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert _operator(tmp_path, "--status").returncode == 0
    assert Path(child_homes[0]).parent == tmp_path
    assert Path(child_homes[0]).is_dir()
    assert os.environ.get("HOME") == parent_home

    explicit_home = tmp_path / "explicit-home"
    explicit_home.mkdir()
    assert _operator(tmp_path, "--status", env={"HOME": str(explicit_home)}).returncode == 0
    assert child_homes[1] == str(explicit_home)
    assert os.environ.get("HOME") == parent_home


def _control(
    tmp_path: Path,
    *,
    phase: str = "ready",
    count: int | None = None,
    launcher_python: str | None = None,
    active_python: str | None = None,
    upgrade_blocker: str | None = None,
    stop_reservation_protocol: int | None = 1,
    async_upgrade: bool = False,
) -> tuple[list[dict], threading.Thread]:
    runtime = tmp_path / "managed"
    runtime.mkdir(mode=0o700)
    launcher = Path(launcher_python) if launcher_python else tmp_path / "launcher" / "bin" / "python"
    if launcher_python is None:
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        launcher.chmod(0o700)
    requests: list[dict] = []
    ready = threading.Event()

    def serve() -> None:
        completed_upgrade = None
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(runtime / "control.sock"))
            listener.listen(4)
            listener.settimeout(3)
            ready.set()
            while len(requests) < (count if count is not None else (2 if phase == "ready" else 1)):
                try:
                    client, _ = listener.accept()
                except TimeoutError:
                    return
                with client:
                    payload = client.makefile("rb").readline()
                    request = json.loads(payload)
                    requests.append(request)
                    if request["command"] == "upgrade":
                        if set(request["target"]) - {"python", "version", "state_descriptors"}:
                            response = {"ok": False, "error": "target carries fields the managed protocol does not define"}
                        elif async_upgrade:
                            transition = "test-transition"
                            active = {**request["target"], "stop_reservation_protocol": stop_reservation_protocol}
                            completed_upgrade = {
                                "ok": True,
                                "phase": "ready",
                                "active": active,
                                "last_transition": {"transition": transition, "ok": True, "active": active},
                            }
                            response = {"ok": True, "accepted": True, "transition": transition}
                        else:
                            response = {"ok": True, "phase": "ready", "active": request["target"]}
                    elif completed_upgrade is not None:
                        response = completed_upgrade
                    else:
                        response = {
                            "ok": True,
                            "phase": phase,
                            "active": {"python": active_python or str(launcher), "version": "0.1.0"},
                            "launcher_python": str(launcher),
                            "unit": "exomem.service",
                            "port": 8765,
                            "upgrade_blocker": upgrade_blocker,
                            **(
                                {"stop_reservation_protocol": stop_reservation_protocol}
                                if stop_reservation_protocol is not None else {}
                            ),
                        }
                    client.sendall((json.dumps(response) + "\n").encode())

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(2)
    return requests, thread


def test_status_uses_private_control_socket(tmp_path: Path) -> None:
    requests, thread = _control(tmp_path, phase="unavailable")
    result = _operator(tmp_path, "--status")
    thread.join(3)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["phase"] == "unavailable"
    assert requests == [{"command": "status"}]


def test_bound_launcher_receipt_blocks_mutation_but_leaves_status_available(tmp_path: Path) -> None:
    requests, thread = _control(tmp_path, count=1)
    (tmp_path / "managed" / managed_runtime.LAUNCHER_REFRESH_RECEIPT).write_text("{}", encoding="utf-8")

    for args in (("--package-version", "0.2.0"), ("--resume",)):
        refused = _operator(tmp_path, *args)
        assert refused.returncode != 0 and "--refresh-launcher --resume-stopped-transition" in refused.stderr
    assert _operator(tmp_path, "--status").returncode == 0
    thread.join(3)

    assert requests == [{"command": "status"}]
    assert not (tmp_path / "releases").exists()


def test_legacy_supervisor_requires_refresh_for_a_worker_that_reserves_stops(tmp_path: Path) -> None:
    active = tmp_path / "serving-python"
    active.write_text("#!/bin/sh\n[ \"$1\" = '-I' ] && [ \"$3\" = 'capability' ] || exit 2\nprintf 'supported\\n'\n")
    active.chmod(0o700)
    requests, thread = _control(tmp_path, count=1, active_python=str(active), stop_reservation_protocol=None)

    result = _operator(tmp_path, "--package-version", "0.2.0", "--profile", "lean")
    thread.join(3)

    assert result.returncode != 0 and "refresh the launcher" in result.stderr
    assert requests == [{"command": "status"}]
    assert not (tmp_path / "releases").exists()


def test_upgrade_stages_immutable_release_before_sending_target(tmp_path: Path) -> None:
    requests, thread = _control(tmp_path, count=3, async_upgrade=True)
    fake_uv = tmp_path / "uv"
    trace = tmp_path / "uv.trace"
    fake_uv.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_UV_TRACE\"\n"
        "if [ \"$1\" = venv ]; then\n"
        "  mkdir -p \"$4/bin\"\n"
        "  cat > \"$4/bin/python\" <<'STUB'\n"
        "#!/bin/sh\n"
        f"{_NO_RELEASE_LOCK}"
        "echo '{\"version\": \"0.2.0\", \"state_descriptors\": [\"claims-store\"]}'\n"
        "STUB\n"
        "  chmod +x \"$4/bin/python\"\n"
        "fi\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    result = _operator(
        tmp_path,
        "--package-version", "0.2.0", "--profile", "lean", "--decline-store-migration",
        env={"FAKE_UV_TRACE": str(trace), "EVERMATTER_UV": str(fake_uv)},
    )
    thread.join(3)
    assert result.returncode == 0, result.stderr
    assert [item["command"] for item in requests] == ["status", "upgrade", "status"]
    target = requests[1]["target"]
    assert target["python"].startswith(str(tmp_path / "releases"))
    assert target["version"] == "0.2.0"
    # The staged target carries its state-migration declaration, so the
    # supervisor can skip the offline migrator when nothing changed.
    assert target["state_descriptors"] == ["claims-store"]
    assert requests[1]["decline_store_migration"] is True
    assert json.loads(result.stdout)["active"] == {**target, "stop_reservation_protocol": 1}
    assert "resolved at staging" in result.stderr
    assert "pip install" in trace.read_text(encoding="utf-8")
    assert str(tmp_path / "launcher") not in trace.read_text(encoding="utf-8").splitlines()[-1]


def test_upgrade_result_carries_a_hook_refresh_report_without_failing(tmp_path: Path) -> None:
    """The promotion step refreshes wired Claude Code hooks and reports the
    outcome alongside the upgrade result; an empty home has nothing wired, so
    this also proves a clean run never touches the exit code."""
    requests, thread = _control(tmp_path)
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = venv ]; then\n"
        "  mkdir -p \"$4/bin\"\n"
        "  cat > \"$4/bin/python\" <<'STUB'\n"
        "#!/bin/sh\n"
        f"{_NO_RELEASE_LOCK}"
        "echo '{\"version\": \"0.2.0\", \"state_descriptors\": []}'\n"
        "STUB\n"
        "  chmod +x \"$4/bin/python\"\n"
        "fi\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    result = _operator(
        tmp_path,
        "--package-version", "0.2.0", "--profile", "lean",
        env={"EVERMATTER_UV": str(fake_uv), "HOME": str(empty_home)},
    )
    thread.join(3)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["hook_refresh"] == {
        "skipped": False,
        "reason": None,
        "profiles": [],
        "refreshed_profiles": 0,
        "skipped_profiles": 0,
        "success": True,
    }


def _fake_clock(monkeypatch: pytest.MonkeyPatch, module) -> list[float]:
    """One clock for the operator's monotonic deadline and the record's wall time."""
    now = [1_000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(module.time, "time", lambda: now[0])

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(module.time, "sleep", sleep)
    return now


def _migrating_status(transition: str, started_at: float, *, expected: float = 290.0, bound: float = 3600.0) -> dict:
    return {
        "ok": True,
        "phase": "upgrading",
        "pending": {
            "transition": transition,
            "phase": "migrating",
            "store_migration": {
                "expected_seconds": expected,
                "bound_seconds": bound,
                "started_at": started_at,
            },
        },
    }


def test_operator_waits_out_a_store_migration_within_its_stated_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import service_upgrade

    _fake_clock(monkeypatch, service_upgrade)
    monkeypatch.setattr(service_upgrade, "_transition_budget", lambda _status=None: 10.0)
    target = {"python": sys.executable, "version": "9.9.9"}
    transition = "store-transition"
    polls = 0

    def control(_runtime_dir, _request):
        nonlocal polls
        polls += 1
        if polls < 5:
            return _migrating_status(transition, 1_000.0, bound=30.0)
        return {
            "ok": True,
            "phase": "ready",
            "active": dict(target),
            "last_transition": {"transition": transition, "ok": True, "active": dict(target)},
        }

    monkeypatch.setattr(service_upgrade, "control", control)
    result = service_upgrade._wait_for_target(
        tmp_path, target, {"accepted": True, "transition": transition}, interval=5.0
    )

    assert result["active"] == target
    assert polls == 5


@pytest.mark.parametrize("late_polls", [0, 2])
def test_a_late_answer_to_an_accepted_upgrade_is_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_polls: int
) -> None:
    """Defect: a busy service took the upgrade and answered after the client stopped reading. The updater reported a
    failed install, and skipped the hook refresh, while the new release went live."""
    from evermatter import service_upgrade

    _fake_clock(monkeypatch, service_upgrade)
    monkeypatch.setattr(service_upgrade, "_transition_budget", lambda _status=None: 60.0)
    target = {"python": sys.executable, "version": "9.9.9"}
    old = {"python": "/old/python", "version": "9.9.8"}
    ready = {"ok": True, "phase": "ready", "active": target, "transition": "new",
             "last_transition": {"transition": "new", "ok": True, "active": target}}
    warming = {"ok": True, "phase": "upgrading", "active": old, "transition": "new", "last_transition": None}
    answers = [TimeoutError("timed out")] * late_polls + [
        {"ok": True, "phase": "ready", "active": old, "transition": "old", "last_transition": None},
        warming, warming, TimeoutError("timed out"), ready]
    sent = []

    def control(_runtime_dir, request):
        sent.append(request["command"])
        if request["command"] == "upgrade":
            raise TimeoutError("timed out")
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(service_upgrade, "control", control)
    accepted = service_upgrade._request_transition(tmp_path, {"command": "upgrade"}, previous="old")

    assert service_upgrade._wait_for_target(tmp_path, target, accepted) == ready
    assert sent.count("upgrade") == 1


def test_a_late_answer_to_an_accepted_resume_names_its_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Defect: a resume that a busy service took, and answered late, was reported as failed while it ran."""
    from evermatter import managed_runtime, service_upgrade

    _fake_clock(monkeypatch, service_upgrade)
    runtime = tmp_path / "managed"
    runtime.mkdir(mode=0o700)
    monkeypatch.setattr(managed_runtime, "launcher_recovery_required", lambda _runtime: False)
    resumed = False

    def control(_runtime_dir, request):
        nonlocal resumed
        if request["command"] == "resume":
            resumed = True
            raise TimeoutError("timed out")
        return {"ok": True, "phase": "upgrading" if resumed else "unavailable", "transition": "new" if resumed else "old"}

    monkeypatch.setattr(service_upgrade, "control", control)

    assert service_upgrade.main(["--runtime-dir", str(runtime), "--resume"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["accepted"] is True and answer["transition"] == "new"


def test_an_upgrade_that_the_service_never_took_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import service_upgrade

    _fake_clock(monkeypatch, service_upgrade)

    def control(_runtime_dir, request):
        if request["command"] == "upgrade":
            raise TimeoutError("timed out")
        return {"ok": True, "phase": "ready", "transition": "old", "last_transition": None}

    monkeypatch.setattr(service_upgrade, "control", control)
    with pytest.raises(RuntimeError, match="did not confirm that it accepted the request"):
        service_upgrade._request_transition(tmp_path, {"command": "upgrade"}, previous="old")


def test_operator_reports_store_migration_progress_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from evermatter import service_upgrade

    _fake_clock(monkeypatch, service_upgrade)
    monkeypatch.setattr(service_upgrade, "_transition_budget", lambda _status=None: 10.0)
    target = {"python": sys.executable, "version": "9.9.9"}
    transition = "store-transition"
    polls = 0

    def control(_runtime_dir, _request):
        nonlocal polls
        polls += 1
        if polls < 3:
            return _migrating_status(transition, 1_000.0, expected=290.0, bound=3600.0)
        return {
            "ok": True,
            "phase": "ready",
            "active": dict(target),
            "last_transition": {"transition": transition, "ok": True, "active": dict(target)},
        }

    monkeypatch.setattr(service_upgrade, "control", control)
    service_upgrade._wait_for_target(
        tmp_path, target, {"accepted": True, "transition": transition}, interval=5.0, progress_interval=0.0
    )

    lines = capsys.readouterr().err.splitlines()
    assert any(
        "migrating the vault to store mode" in line
        and "estimated 290" in line
        and "upper bound 3600" in line
        for line in lines
    )


def test_operator_timeout_after_the_store_migration_bound_names_status_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import service_upgrade

    _fake_clock(monkeypatch, service_upgrade)
    monkeypatch.setattr(service_upgrade, "_transition_budget", lambda _status=None: 10.0)
    monkeypatch.setattr("evermatter.service_manager.cold_start_window", lambda: 1.0)
    target = {"python": sys.executable, "version": "9.9.9"}
    transition = "store-transition"

    monkeypatch.setattr(
        service_upgrade, "control", lambda _runtime_dir, _request: _migrating_status(transition, 1_000.0, bound=12.0)
    )
    with pytest.raises(RuntimeError) as caught:
        service_upgrade._wait_for_target(
            tmp_path, target, {"accepted": True, "transition": transition}, interval=20.0
        )

    message = str(caught.value)
    assert "store migration may still be running" in message
    assert "--status" in message
    assert "--resume" in message


def test_unexpected_hook_refresh_failure_is_scrubbed_and_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import install_hook, service_upgrade

    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)

    def fail_refresh(*_args, **_kwargs):
        raise RuntimeError("api-key:hunter2hunter2 failed")

    monkeypatch.setattr(install_hook, "refresh_wired_profiles", fail_refresh)
    report = service_upgrade._refresh_hooks_after_promotion({"python": sys.executable})
    assert report["success"] is False
    assert "hunter2hunter2" not in json.dumps(report)
    assert install_hook.read_last_upgrade_refresh(home=home) == report


def test_unavailable_manager_fails_before_creating_release(tmp_path: Path) -> None:
    result = _operator(tmp_path, "--package-version", "0.2.0")
    assert result.returncode != 0
    assert not (tmp_path / "releases").exists()


def test_staging_failure_never_requests_handoff(tmp_path: Path) -> None:
    requests, thread = _control(tmp_path, count=1)
    fake_uv = tmp_path / "uv"
    fake_uv.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    fake_uv.chmod(0o700)
    result = _operator(tmp_path, "--package-version", "0.2.0", env={"EVERMATTER_UV": str(fake_uv)})
    thread.join(3)
    assert result.returncode != 0
    assert requests == [{"command": "status"}]


def _staging_uv(tmp_path: Path, *, install_exit: int = 0) -> Path:
    """A fake uv whose venv step writes a stub interpreter into the release."""
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = venv ]; then\n"
        "  mkdir -p \"$4/bin\"\n"
        "  cat > \"$4/bin/python\" <<'STUB'\n"
        "#!/bin/sh\n"
        f"{_NO_RELEASE_LOCK}"
        "echo '{\"version\": \"0.2.0\", \"state_descriptors\": []}'\n"
        "STUB\n"
        "  chmod +x \"$4/bin/python\"\n"
        "  exit 0\n"
        "fi\n"
        f"exit {install_exit}\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    return fake_uv


@pytest.mark.parametrize(
    ("sqlite", "uv_has_python", "expected"),
    [((3, 50, 4), True, ["service"]), ((3, 50, 4), False, ["service", "launcher"]),
     ((3, 53, 1), True, ["launcher"]), (None, True, ["launcher"])],
)
def test_a_release_leaves_a_launcher_python_whose_sqlite_is_too_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, sqlite, uv_has_python: bool, expected: list[str]
) -> None:
    """Staging on the launcher's Python would carry the old SQLite into every release, a download into uv's shared
    directory would change other programs' Python, and a uv that cannot download must not stop the upgrade."""
    from evermatter import service_python, service_upgrade

    requests = []

    def run_uv(command: list[str], env: dict[str, str] | None = None) -> None:
        asked = "service" if service_python.REQUEST in command else "launcher"
        assert (env or {}).get("UV_PYTHON_INSTALL_DIR") == (str(tmp_path / ".venv-python") if asked == "service" else None)
        assert ("--managed-python" in command) == (asked == "service")
        requests.append(asked)
        if asked == "service" and not uv_has_python:
            raise RuntimeError("release staging failed (uv exit 2)")

    monkeypatch.setattr(service_python, "sqlite_of", lambda _python: sqlite)
    monkeypatch.setattr(service_upgrade, "_run_uv", run_uv)
    service_upgrade._create_environment("uv", tmp_path / "launcher", tmp_path / "release", tmp_path)
    assert requests == expected
    assert ("keeps the launcher's Python" in capsys.readouterr().err) == (len(expected) == 2)


def test_a_uv_that_takes_too_long_stops_no_upgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Catches a download that hangs and ends the upgrade, or leaves a directory in which no release can be built."""
    from evermatter import service_python, service_upgrade

    uv = tmp_path / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        "for last; do :; done\n"
        "case \"$*\" in\n"
        "  *--managed-python*) mkdir -p \"$5\"; touch \"$5/half\"; exec sleep 60;;\n"
        "  venv*) rmdir \"$last\" && mkdir \"$last\";;\n"
        "  *) exec sleep 60;;\n"
        "esac\n")
    uv.chmod(0o700)
    monkeypatch.setattr(service_upgrade, "_UV_SECONDS", 1)
    monkeypatch.setattr(service_python, "sqlite_of", lambda _python: (3, 50, 4))
    service_upgrade._create_environment(str(uv), tmp_path / "launcher", tmp_path / "release", tmp_path)
    assert (tmp_path / "release").is_dir() and not (tmp_path / "release" / "half").exists()
    said = capsys.readouterr().err
    assert "keeps the launcher's Python: release staging failed (uv took more than 1 seconds)" in said


def _old_release(releases: Path) -> Path:
    release = releases / uuid.uuid4().hex
    (release / "bin").mkdir(parents=True)
    (release / "bin" / "python").write_bytes(os.urandom(8192))
    return release


def _private_record(path: Path, value: dict) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        json.dump(value, handle)


def test_verified_promotion_keeps_only_serving_rollback_and_recorded_releases(tmp_path: Path) -> None:
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o700)
    rollback = _old_release(releases)
    recorded = _old_release(releases)
    stale = {_old_release(releases).name, _old_release(releases).name}
    # uv links installed files from its cache; removing those frees nothing.
    cached = tmp_path / "uv-cache-file"
    cached.write_bytes(os.urandom(1 << 20))
    os.link(cached, releases / sorted(stale)[0] / "cached")
    # The manager recorded the rollback through a spelling that `..` only resolves physically.
    (tmp_path / "deep" / "er").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "deep" / "er", target_is_directory=True)
    spelled = tmp_path / "link" / ".." / ".." / "releases" / rollback.name / "bin" / "python"
    requests, thread = _control(tmp_path, active_python=str(spelled))
    _private_record(
        tmp_path / "managed" / "transition.json",
        {"target": {"python": str(recorded / "bin" / "python"), "version": "0.1.5"}, "phase": "failed"},
    )

    result = _operator(
        tmp_path, "--package-version", "0.2.0", "--profile", "lean",
        env={"EVERMATTER_UV": str(_staging_uv(tmp_path))},
    )
    thread.join(3)

    assert result.returncode == 0, result.stderr
    serving = Path(requests[1]["target"]["python"]).parents[1]
    assert {entry.name for entry in releases.iterdir()} == {serving.name, rollback.name, recorded.name}
    retention = json.loads(result.stdout)["release_retention"]
    assert set(retention["removed"]) == stale
    assert 2 * 8192 <= retention["bytes_freed"] < 1 << 20
    assert retention["failures"] == []


@pytest.mark.parametrize("exit_code", [0, 1])
def test_a_staged_release_fetches_its_read_engine_and_goes_on_without_it(tmp_path: Path, exit_code: int) -> None:
    """Catches a fetch that fails the upgrade, comes after the handoff, or prints into the answer of the operator."""
    uv = _staging_uv(tmp_path)
    uv.write_text(uv.read_text(encoding="utf-8").replace(
        "#!/bin/sh\n" + _NO_RELEASE_LOCK,
        "#!/bin/sh\n"
        f'case "$*" in *read_engine_install) echo fetched; echo "$*" > "{tmp_path}/fetch"; exit {exit_code};; esac\n'
        + _NO_RELEASE_LOCK), encoding="utf-8")
    requests, thread = _control(tmp_path)
    result = _operator(tmp_path, "--package-version", "0.2.0", "--profile", "lean", env={"EVERMATTER_UV": str(uv)})
    thread.join(3)

    assert result.returncode == 0, result.stderr
    assert [request["command"] for request in requests] == ["status", "upgrade"]
    assert json.loads(result.stdout)["ok"] is True and "fetched" in result.stderr
    assert (tmp_path / "fetch").read_text(encoding="utf-8") == "-I -m evermatter.read_engine_install\n"


def test_a_read_engine_step_that_hangs_ends_in_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd) -> None:
    from evermatter import service_upgrade

    python = tmp_path / "python"
    python.write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
    python.chmod(0o700)
    monkeypatch.setattr(service_upgrade, "READ_ENGINE_SECONDS", 0.2)
    service_upgrade._add_read_engine(python)
    service_upgrade._add_read_engine(tmp_path / "gone")
    assert capfd.readouterr().err.count("goes on without the read engine") == 2


def test_failed_staging_leaves_no_release_directory(tmp_path: Path) -> None:
    requests, thread = _control(tmp_path, count=1)
    result = _operator(
        tmp_path, "--package-version", "0.2.0", "--profile", "lean",
        env={"EVERMATTER_UV": str(_staging_uv(tmp_path, install_exit=2))},
    )
    thread.join(3)

    assert result.returncode != 0
    assert list((tmp_path / "releases").iterdir()) == []


def test_a_supervisor_that_reports_an_upgrade_blocker_stops_the_upgrade_before_staging(tmp_path: Path) -> None:
    blocker = "the supervisor runs Evermatter 0.1.0, older than the vault's state, which records sample-format-v9"
    requests, thread = _control(tmp_path, count=1, upgrade_blocker=blocker)
    result = _operator(
        tmp_path, "--package-version", "0.2.0", "--profile", "lean",
        env={"EVERMATTER_UV": str(_staging_uv(tmp_path))},
    )
    thread.join(3)

    assert result.returncode != 0
    assert blocker in result.stderr
    assert requests == [{"command": "status"}]
    assert not (tmp_path / "releases").exists()


def test_retention_keeps_symlinked_and_unrecognized_entries(tmp_path: Path) -> None:
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o700)
    elsewhere = _old_release(tmp_path / "elsewhere")
    linked = releases / uuid.uuid4().hex
    linked.symlink_to(elsewhere, target_is_directory=True)
    hand_made = releases / "before-upgrade-backup"
    hand_made.mkdir()
    stray_file = releases / uuid.uuid4().hex
    stray_file.write_text("not a release", encoding="utf-8")
    requests, thread = _control(tmp_path)

    result = _operator(
        tmp_path, "--package-version", "0.2.0", "--profile", "lean",
        env={"EVERMATTER_UV": str(_staging_uv(tmp_path))},
    )
    thread.join(3)

    assert result.returncode == 0, result.stderr
    assert linked.is_symlink() and (elsewhere / "bin" / "python").is_file()
    assert hand_made.is_dir() and stray_file.is_file()
    retention = json.loads(result.stdout)["release_retention"]
    assert retention["removed"] == [] and retention["failures"] == []


def test_retention_removes_nothing_while_a_manager_record_is_unreadable(tmp_path: Path) -> None:
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o700)
    stale = _old_release(releases)
    requests, thread = _control(tmp_path)
    record = tmp_path / "managed" / "transition.json"
    record.write_text("{}", encoding="utf-8")
    record.chmod(0o644)

    result = _operator(
        tmp_path, "--package-version", "0.2.0", "--profile", "lean",
        env={"EVERMATTER_UV": str(_staging_uv(tmp_path))},
    )
    thread.join(3)

    assert result.returncode == 0, result.stderr
    assert stale.is_dir()
    retention = json.loads(result.stdout)["release_retention"]
    assert retention["removed"] == [] and retention["skipped"]


def test_retention_failure_is_reported_without_failing_the_upgrade(tmp_path: Path) -> None:
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o700)
    stuck = _old_release(releases)
    (stuck / "bin").chmod(0o500)
    requests, thread = _control(tmp_path)
    try:
        result = _operator(
            tmp_path, "--package-version", "0.2.0", "--profile", "lean",
            env={"EVERMATTER_UV": str(_staging_uv(tmp_path))},
        )
        thread.join(3)
    finally:
        (stuck / "bin").chmod(0o700)

    assert result.returncode == 0, result.stderr
    assert stuck.is_dir()
    retention = json.loads(result.stdout)["release_retention"]
    assert [failure["release"] for failure in retention["failures"]] == [stuck.name]
    assert stuck.name not in retention["removed"]
    assert retention["bytes_freed_is_lower_bound"] is True


def test_interrupted_retention_still_reports_what_it_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from evermatter import service_upgrade

    runtime = tmp_path / "managed"
    runtime.mkdir(mode=0o700)
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o700)
    serving = _old_release(releases)
    first, second = sorted(
        (_old_release(releases), _old_release(releases)), key=lambda release: release.name
    )
    remove = shutil.rmtree

    def interrupted_rmtree(path: str, *args: object, **kwargs: object) -> None:
        if Path(path).name == second.name:
            raise KeyboardInterrupt
        remove(path, *args, **kwargs)

    monkeypatch.setattr(service_upgrade.shutil, "rmtree", interrupted_rmtree)
    active = {"python": str(serving / "bin" / "python"), "version": "0.2.0"}

    report = service_upgrade._retain_releases(runtime, {"active": active}, {"active": active}, active)

    assert report["skipped"] == "interrupted"
    assert report["bytes_freed_is_lower_bound"] is True
    assert {release.name for release in releases.iterdir()} == {serving.name, second.name}
    assert report["removed"] == [first.name]
    assert "removing 2 unused release directories" in capsys.readouterr().err


def test_operator_lock_refuses_symlink_without_touching_target(tmp_path: Path) -> None:
    runtime = tmp_path / "managed"
    runtime.mkdir(mode=0o700)
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched", encoding="utf-8")
    outside.chmod(0o644)
    (runtime / "operator.lock").symlink_to(outside)
    result = _operator(tmp_path, "--package-version", "0.2.0")
    assert result.returncode != 0
    assert outside.read_text(encoding="utf-8") == "untouched"
    assert outside.stat().st_mode & 0o777 == 0o644


def test_stage_failure_surfaces_diagnostic_tail_but_scrubs_credentials(tmp_path: Path) -> None:
    """uv's stderr now helps diagnose staging failures (e.g. a stale index),

    but anything credential-shaped in that output must still never reach the
    operator's own stderr.
    """
    requests, thread = _control(tmp_path, count=1)
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        "echo 'stale package index: exomem 0.2.0 not found (HTTP 404)' >&2\n"
        "echo 'retry url: https://deploy:S3cr3tTok3n9876@pypi.example.com/simple/exomem/' >&2\n"
        "exit 2\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    result = _operator(tmp_path, env={"EVERMATTER_UV": str(fake_uv)})
    thread.join(3)
    assert result.returncode != 0
    assert requests == [{"command": "status"}]
    assert "stale package index" in result.stderr
    assert "S3cr3tTok3n9876" not in result.stderr
    assert "deploy:" not in result.stderr


def test_stage_failure_truncates_large_uv_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import service_upgrade

    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        f"#!/bin/sh\n{sys.executable} -c \"import sys; sys.stderr.write(('x' * 1023 + '\\\\n') * 1024)\"\nexit 2\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    monkeypatch.setenv("EVERMATTER_UV", str(fake_uv))
    with pytest.raises(RuntimeError) as excinfo:
        service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "0.2.0")
    message = str(excinfo.value)
    tail = message.split("uv stderr: ", 1)[1]
    assert len(tail.encode("utf-8")) <= 4096


def test_stage_failure_scrubs_url_userinfo_credential(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import service_upgrade

    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        "echo 'retry url: https://deploy:S3cr3tTok3n9876@pypi.example.com/simple/exomem/' >&2\n"
        "exit 2\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    monkeypatch.setenv("EVERMATTER_UV", str(fake_uv))
    with pytest.raises(RuntimeError) as excinfo:
        service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "0.2.0")
    message = str(excinfo.value)
    assert "S3cr3tTok3n9876" not in message
    assert "deploy:" not in message
    assert "pypi.example.com" in message


def test_stage_failure_surfaces_uv_stderr_tail_from_fake_uv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import service_upgrade

    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\necho 'stale package index: exomem 0.2.0 not found (HTTP 404)' >&2\nexit 2\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    monkeypatch.setenv("EVERMATTER_UV", str(fake_uv))
    with pytest.raises(RuntimeError, match="stale package index"):
        service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "0.2.0")


def test_stage_success_is_unchanged_when_uv_writes_to_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import service_upgrade

    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = venv ]; then\n"
        "  mkdir -p \"$4/bin\"\n"
        "  cat > \"$4/bin/python\" <<'STUB'\n"
        "#!/bin/sh\n"
        f"{_NO_RELEASE_LOCK}"
        "echo '{\"version\": \"0.2.0\", \"state_descriptors\": []}'\n"
        "STUB\n"
        "  chmod +x \"$4/bin/python\"\n"
        "fi\n"
        "echo 'noise on stderr that must not affect success' >&2\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    monkeypatch.setenv("EVERMATTER_UV", str(fake_uv))
    target = service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "0.2.0")
    assert target["version"] == "0.2.0"


def test_uv_stderr_tail_never_leaks_a_password_split_by_the_byte_clip() -> None:
    """A clip landing inside `https://user:` must not strip the scheme the
    userinfo scrub depends on and then emit the password."""
    from evermatter import service_upgrade

    url = b"https://deploy:S3cr3tTok3n9876@pypi.example.com/simple/ "
    for offset in range(0, len(url)):
        data = url + b"y" * (4096 - len(url) + offset)
        tail = service_upgrade._uv_stderr_tail(data)
        assert "S3cr3tTok3n9876" not in tail, offset
        assert "ploy:" not in tail, offset


def test_uv_stderr_tail_drops_a_leading_partial_line_from_the_read_window() -> None:
    from evermatter import service_upgrade

    # The credential line straddles the start of the bounded read window, so
    # only its `ploy:S3cr3t…@host` remainder is inside it.
    url = b"https://deploy:S3cr3tTok3n9876@pypi.example.com/simple/"
    last = b"\nerror: stale package index\n"
    window = service_upgrade._UV_STDERR_READ_WINDOW_BYTES
    padding = b"y" * (window - (len(url) - 10) - 1 - len(last))
    data = b"z" * (200 * 1024) + url + b" " + padding + last
    assert data[-window:].startswith(b"ploy:S3cr3t")
    tail = service_upgrade._uv_stderr_tail(data)
    assert "S3cr3tTok3n9876" not in tail
    assert tail == "error: stale package index"


def test_uv_stderr_tail_stays_within_its_byte_bound_after_scrubbing() -> None:
    from evermatter import service_upgrade

    for data in (
        b"https://u:p@h " * 400,
        b"\n".join([b"https://a:b@h/" * 30] * 30),
    ):
        tail = service_upgrade._uv_stderr_tail(data)
        assert "u:p@" not in tail and "a:b@" not in tail
        assert len(tail.encode("utf-8")) <= 4096


def test_uv_stderr_tail_scrubs_token_only_url_userinfo() -> None:
    from evermatter import service_upgrade

    tail = service_upgrade._uv_stderr_tail(b"error: https://hunter2hunter2@pypi.example.com/simple/")
    assert "hunter2hunter2" not in tail
    assert "pypi.example.com/simple/" in tail


@pytest.mark.parametrize(
    "login", ["user:inven/ted-word", "user:inven@ted-word", "me@example.org:inven/ted-word", "inven/ted-word", "inven?ted#word"]
)
def test_uv_stderr_tail_scrubs_a_url_login_that_is_not_escaped(login: str) -> None:
    from evermatter import service_upgrade

    tail = service_upgrade._uv_stderr_tail(f"error: https://{login}@index.example/simple does not answer".encode())
    assert "inven" not in tail and "ted" not in tail and "word" not in tail
    assert tail.startswith("error: https://") and tail.endswith("@index.example/simple does not answer")


def test_uv_stderr_tail_looks_at_each_word_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a failed upgrade that hangs on one long word with many schemes and no login."""
    from evermatter import service_upgrade

    monkeypatch.setattr(service_upgrade, "scrub_text", lambda text: (text, 0))
    began = time.process_time()
    assert service_upgrade._uv_stderr_tail(b"a://" * 16_000)
    assert time.process_time() - began < 1


def test_uv_stderr_tail_keeps_a_line_without_a_login() -> None:
    from evermatter import service_upgrade

    line = "tried https://a.example/simple, then https://b.example/simple; ask help@example.org about example-pkg @ 1.0"
    assert service_upgrade._uv_stderr_tail(line.encode()) == line


def test_uv_stderr_tail_scrubs_labelled_password_assignments() -> None:
    from evermatter import service_upgrade

    tail = service_upgrade._uv_stderr_tail(b"UV_INDEX_PASSWORD=S3cr3tTok3n9876 failed")
    assert "S3cr3tTok3n9876" not in tail
    assert "failed" in tail


@pytest.mark.parametrize(
    "diagnostic",
    [
        b"api_key=hunter2hunter2",
        b"api-key: hunter2hunter2",
        b"apikey=hunter2hunter2",
        b"passwd: hunter2hunter2",
        b"Authorization: Basic dXNlcjpwYXNz",
    ],
)
def test_uv_stderr_tail_scrubs_common_low_entropy_credentials(diagnostic: bytes) -> None:
    from evermatter import service_upgrade

    tail = service_upgrade._uv_stderr_tail(b"error: package index refused " + diagnostic + b"; retry later")
    assert "hunter2hunter2" not in tail
    assert "dXNlcjpwYXNz" not in tail
    assert "package index refused" in tail
    assert "retry later" in tail
    assert len(tail.encode("utf-8")) <= service_upgrade._UV_STDERR_TAIL_MAX_BYTES


@pytest.mark.parametrize("label", [b"UV_INDEX_PASSWORD", b"api_key"])
def test_uv_stderr_tail_scrubs_semicolon_inside_credential(label: bytes) -> None:
    from evermatter import service_upgrade

    tail = service_upgrade._uv_stderr_tail(
        b"error: package index refused " + label + b"=hunter;2hunter2\nretry later"
    )
    assert "hunter" not in tail
    assert "package index refused" in tail
    assert "retry later" in tail


def test_runtime_symlink_is_refused_before_operator_lock_creation(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir(mode=0o700)
    (tmp_path / "managed").symlink_to(actual, target_is_directory=True)
    result = _operator(tmp_path)
    assert result.returncode != 0
    assert not (actual / "operator.lock").exists()


def test_help_does_not_require_a_running_manager(tmp_path: Path) -> None:
    result = _operator(tmp_path, "--help")
    assert result.returncode == 0
    assert "--status" in result.stdout and "--resume" in result.stdout


def test_a_release_without_the_descriptor_probe_still_stages(tmp_path: Path) -> None:
    """Rollback to a pre-change release must not fail at staging.

    The probe reads the target's state-migration declaration. A release that
    predates it has no `declared_descriptor_ids`, and an unguarded import made
    `_staged_identity` exit non-zero, so every downgrade failed before it began.
    An empty declaration is the right answer: the supervisor then runs the
    offline migrator.
    """
    import os
    import subprocess
    import sys

    from evermatter import service_upgrade

    legacy = tmp_path / "legacy"
    (legacy / "evermatter").mkdir(parents=True)
    (legacy / "evermatter" / "__init__.py").write_text("", encoding="utf-8")
    # The pre-change module: no `declared_descriptor_ids` to import.
    (legacy / "evermatter" / "state_migration.py").write_text("", encoding="utf-8")

    interpreter = tmp_path / "legacy-python"
    interpreter.write_text(
        f'#!/bin/sh\nPYTHONPATH="{legacy}" exec "{sys.executable}" -c "$3"\n',
        encoding="utf-8",
    )
    interpreter.chmod(0o700)

    probe = subprocess.run(
        [str(interpreter), "-I", "-c", service_upgrade._TARGET_PROBE],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={**os.environ, "PYTHONPATH": str(legacy)},
    )
    assert probe.returncode == 0, probe.stderr[-2000:]

    identity = service_upgrade._staged_identity(interpreter)
    assert identity["state_descriptors"] == []
    assert identity["supported_state_compatibility"] == []
    assert identity["version"]


def test_wheel_requires_a_full_source_revision(tmp_path: Path) -> None:
    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    result = _operator(tmp_path, "--wheel", str(wheel), "--source-revision", "deadbeef")

    assert result.returncode == 2
    assert "full hexadecimal source revision" in result.stderr


def test_wheel_and_published_version_are_mutually_exclusive(tmp_path: Path) -> None:
    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    result = _operator(
        tmp_path,
        "--wheel",
        str(wheel),
        "--source-revision",
        "a" * 40,
        "--package-version",
        "9.9.9",
    )

    assert result.returncode == 2
    assert "not allowed with argument" in result.stderr


def test_wheel_package_mismatch_refuses_staging(tmp_path: Path) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl", name="not-exomem")
    with pytest.raises(RuntimeError, match="not an evermatter or exomem wheel"):
        service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "", wheel, "a" * 40)
    assert list((tmp_path / "releases").iterdir()) == []


def test_wheel_source_mutation_refuses_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    release = tmp_path / "release"
    release.mkdir(mode=0o700)
    original_sha256 = service_upgrade._sha256_file
    calls = 0

    def mutate_after_first_hash(path: Path) -> str:
        nonlocal calls
        digest = original_sha256(path)
        if path == wheel:
            calls += 1
            if calls == 1:
                with path.open("ab") as stream:
                    stream.write(b"changed")
        return digest

    monkeypatch.setattr(service_upgrade, "_sha256_file", mutate_after_first_hash)
    with pytest.raises(RuntimeError, match="changed while staging"):
        service_upgrade._snapshot_wheel(wheel, release)


# The release builds one wheel under each distribution name; a candidate of either stages.
@pytest.mark.parametrize("name", DISTRIBUTION_NAMES)
def test_wheel_staging_snapshots_provenance_before_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "wheel source" / f"{name}-9.9.9-py3-none-any.whl", name=name, compatibility=True)
    original_mode = wheel.stat().st_mode
    revision = "a" * 40
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))

    target = service_upgrade.stage(
        tmp_path / "managed",
        sys.executable,
        "lean",
        "",
        wheel,
        revision,
    )

    staged_release = Path(target["python"]).parents[2]
    assert set(target) == {"python", "version", "state_descriptors"}
    assert service_upgrade._staged_identity(Path(target["python"]))["supported_state_compatibility"] == ["collections-store-v1"]
    from evermatter.service_manager import WorkerRuntime

    runtime = WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=8765)
    assert asyncio.run(runtime.inspect(target)) == target
    provenance = json.loads((staged_release / "provenance.json").read_text(encoding="utf-8"))
    assert provenance == {
        "artifact_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "source_revision": revision,
        "original_artifact_name": wheel.name,
        "installed_name": name,
        "installed_version": "9.9.9",
        "installed_python": target["python"],
    }
    assert stat.S_IMODE((staged_release / "provenance.json").stat().st_mode) == 0o600
    assert stat.S_IMODE(wheel.stat().st_mode) == stat.S_IMODE(original_mode)

    installed = next(staged_release.glob("**/site-packages/exomem/state_migration.py"))
    installed.write_text("def supported_state_compatibility_ids(): raise RuntimeError('broken probe')\n")
    with pytest.raises(subprocess.CalledProcessError):
        service_upgrade._staged_identity(Path(target["python"]))
    with pytest.raises(ValueError, match="cannot run"):
        asyncio.run(runtime.inspect(target))


def test_a_local_version_wheel_stages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """uv records a local version's '+' raw in direct_url.json; Path.as_uri() writes %2B.

    The byte comparison of the two URLs refused every locally built candidate
    (`9.9.9+local.1`) after its full install, with a misleading "did not record
    its wheel source".
    """
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9+local.1-py3-none-any.whl", version="9.9.9+local.1")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))

    target = service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "", wheel, "a" * 40)

    assert target["version"] == "9.9.9+local.1"
    provenance = json.loads((Path(target["python"]).parents[2] / "provenance.json").read_text(encoding="utf-8"))
    assert provenance["artifact_sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()


def test_a_release_with_a_lock_file_stages_its_locked_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A release installs the dependency set its lock pins, not what its loose bounds resolve to today.

    The wheel's metadata names a dependency no index serves, so resolving it fails;
    only staging from the release's lock file, which pins nothing here, succeeds.
    """
    from evermatter import service_upgrade

    lock = b'lock-version = "1.0"\ncreated-by = "test"\nrequires-python = ">=3.11"\npackages = []\n'
    wheel = _wheel(
        tmp_path / "exomem-9.9.9-py3-none-any.whl",
        requires="evermatter-test-unpublished-dependency>=1",
        files={"evermatter/_release_lock/pylock.lean.toml": lock},
    )
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))

    target = service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "", wheel, "a" * 40)

    dependencies = json.loads((Path(target["python"]).parents[2] / "dependencies.json").read_text(encoding="utf-8"))
    assert dependencies == {
        "profile": "lean", "source": "release lock", "lock_sha256": hashlib.sha256(lock).hexdigest(),
    }


def test_mirror_install_uses_the_hashed_export_instead_of_direct_downloads(tmp_path, monkeypatch, capsys):
    from evermatter import service_upgrade

    mirror = tmp_path / "mirror"
    dependency = _wheel(mirror / "fixture_dep-1-py3-none-any.whl", name="fixture-dep", version="1")
    digest = hashlib.sha256(dependency.read_bytes()).hexdigest()
    lock = f"fixture-dep==1 --hash=sha256:{digest}\n".encode()
    wheel = _wheel(
        tmp_path / "exomem-9.9.9-py3-none-any.whl",
        files={
            "evermatter/_release_lock/pylock.lean.toml": b"unusable direct lock",
            "evermatter/_release_lock/pylock.lean.txt": lock,
        },
    )
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    monkeypatch.setenv("UV_DEFAULT_INDEX", mirror.as_uri())
    monkeypatch.setenv("UV_NO_INDEX", "1")
    monkeypatch.setenv("UV_FIND_LINKS", str(mirror))

    target = service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "", wheel, "a" * 40)

    assert hashlib.sha256(lock).hexdigest() in capsys.readouterr().err
    subprocess.run(
        [target["python"], "-I", "-c", "from importlib.metadata import version; assert version('fixture-dep') == '1'"],
        check=True,
    )


@pytest.mark.parametrize("kind", ["path", "relative", "namespace", "finder"])
def test_rollback_refuses_a_wheel_that_imports_from_outside_the_copy(tmp_path: Path, kind: str) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "dependency.py").write_text("value = 1")
    files = {"external.pth": os.fsencode(source) + b"\n"}
    if kind == "relative":
        files = {"external.pth": b"../../../../source\n"}
    if kind == "finder":
        files = {
            "external.pth": b"import bridge\n",
            "bridge.py": (
                "import sys, importlib.util\n"
                "class Finder:\n"
                "    def find_spec(self, name, path, target=None):\n"
                "        if name == 'dependency':\n"
                f"            return importlib.util.spec_from_file_location(name, {str(source / 'dependency.py')!r})\n"
                "sys.meta_path.append(Finder())\n"
            ).encode(),
        }
    if kind == "namespace":
        files = {
            "external.pth": b"import bridge\n",
            "bridge.py": (
                "import sys, types\n"
                "pkg = sys.modules['sample_namespace'] = types.ModuleType('sample_namespace')\n"
                f"pkg.__path__ = [{str(source)!r}]\n"
            ).encode(),
        }
    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl", files=files)
    python = tmp_path / "launcher/bin/python"
    scratch = tmp_path / "runtime/scratch"
    scratch.mkdir(parents=True)
    subprocess.run(["uv", "venv", "--python", sys.executable, python.parents[1]], check=True)
    subprocess.run(["uv", "pip", "install", "--offline", "--python", python, wheel], check=True)
    statement = "from sample_namespace import dependency" if kind == "namespace" else "import dependency"
    subprocess.run([python, "-I", "-B", "-c", statement], check=True)
    result = subprocess.run(
        [sys.executable, "-I", "-S", ROOT / "scripts/launcher_rollback.py", "prepare", python,
         scratch / "image", "record", "reserve", "unattended.XXXXXX"], capture_output=True, text=True,
    )
    message = "unsupported package finder" if kind == "finder" else "external package"
    assert result.returncode and message in result.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="the launcher copy is Linux only")
def test_the_launcher_copy_reaches_the_disk_with_one_call_however_many_files_it_has(tmp_path: Path, monkeypatch) -> None:
    """One fsync per installed file held a launcher refresh up on a busy disk."""
    spec = importlib.util.spec_from_file_location("launcher_rollback", ROOT / "scripts/launcher_rollback.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "launcher"
    (root / "bin").mkdir(parents=True)
    (root / "bin/python").symlink_to(sys.executable)
    for number in range(20):
        (root / f"module_{number}.py").write_text(f"value = {number}\n")
    calls, status = [], [0]

    class Libc:
        @staticmethod
        def syncfs(fd: int) -> int:
            calls.append(os.fstat(fd).st_ino)
            return status[0]

    monkeypatch.setattr(module.ctypes, "CDLL", lambda *args, **kwargs: Libc)
    monkeypatch.setattr(module.os, "fsync", lambda fd: pytest.fail("a file was flushed on its own"))
    with module.written(root):
        module.digest(root)
        assert calls == []
    assert calls == [root.stat().st_ino]
    status[0] = -1
    with pytest.raises(OSError, match="sync failed"), module.written(root):
        pass


@pytest.mark.skipif(sys.platform != "linux", reason="the launcher copy is Linux only")
def test_the_launcher_copy_is_on_disk_before_its_proof_is_given(tmp_path: Path, monkeypatch) -> None:
    """The disk is opened before the copy writes to it, so a write error during the copy is still reported."""
    spec = importlib.util.spec_from_file_location("launcher_rollback", ROOT / "scripts/launcher_rollback.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root, image = tmp_path / "launcher", tmp_path / "scratch/image"
    (root / "bin").mkdir(parents=True)
    (root / "bin/python").symlink_to(sys.executable)
    image.parent.mkdir()
    events, run, written = [], module.subprocess.run, module.written

    def watched(command, **options):
        events.append("copy" if command[0] == "cp" else "imports")
        return run(command, **options) if command[0] == "cp" else None

    @contextlib.contextmanager
    def on_disk(directory):
        events.append("open")
        with written(directory):
            yield
        events.append("on disk")

    monkeypatch.setattr(module.subprocess, "run", watched)
    monkeypatch.setattr(module, "written", on_disk)

    assert module.snapshot(root, image).split()[2] == module.digest(image)
    assert events == ["open", "copy", "imports", "imports", "on disk"]


def test_rollback_restores_the_installed_set_after_its_mirror_disappears(tmp_path: Path) -> None:
    """A same-version replacement survives a pin-based reinstall even when the freeze matches."""
    mirror = tmp_path / "mirror"
    wheels = tmp_path / "wheels"
    _wheel(mirror / "exomem-9.9.9-py3-none-any.whl", files={"evermatter/build": b"original"})
    _wheel(mirror / "local_dep-2-py3-none-any.whl", name="local-dep", version="2",
           files={"resume_module.py": b"value = 7\n"})
    _wheel(wheels / "fixture_dep-1-py3-none-any.whl", name="fixture-dep", version="1")
    replacement = _wheel(tmp_path / "incoming/exomem-9.9.9-py3-none-any.whl",
                         files={"evermatter/build": b"replacement"})
    launcher = tmp_path / "launcher/bin/python"
    runtime = tmp_path / "runtime"
    scratch = runtime / "scratch"
    scratch.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("UV_")}
    env.update(
        UV_CACHE_DIR=str(tmp_path / "cache"), UV_CONFIG_FILE=str(mirror / "uv.toml"), UV_NO_INDEX="1",
        VENV_PYTHON=str(launcher), ACTIVE_PYTHON=sys.executable, SCRIPT_DIR=str(ROOT / "scripts"),
        RUNTIME_DIR=str(runtime), UNATT_SCRATCH=str(scratch), UNATT_ROLLBACK_VERSION="9.9.9",
        ROLLBACK_SET=str(runtime / "unattended-rollback.txt"), PROFILE="lean",
    )

    def run(*args: str | Path) -> str:
        return subprocess.check_output(args, cwd=tmp_path, env=env, text=True, timeout=30)

    def rollback(script: str) -> str:
        return run("bash", "-ec", 'set -o pipefail; source "$SCRIPT_DIR/_service-common.sh"; '
                   'source "$SCRIPT_DIR/_unattended-upgrade.sh"; ' + script)

    (mirror / "uv.toml").write_text("offline = true\n")
    run("uv", "venv", "--python", sys.executable, launcher.parents[1])
    run("uv", "pip", "install", "--python", launcher, "--find-links", mirror, "--find-links", wheels,
        "exomem", "local-dep", "fixture-dep")
    original = run("uv", "pip", "freeze", "--python", launcher)
    env["UNATT_IMAGE"] = rollback(
        'unattended_prepare_rollback; unattended_image publish "$UNATT_SCRATCH" "$RUNTIME_DIR"; echo "$UNATT_IMAGE"'
    ).strip()
    run("uv", "pip", "install", "--python", launcher, "--reinstall", "--exact", replacement)
    build = next(launcher.parents[1].glob("lib/python*/site-packages/evermatter/build"))
    assert build.read_bytes() == b"replacement"
    extra = launcher.with_name("forward-extra")
    extra.touch()
    for folder in (mirror, wheels, replacement.parent, tmp_path / "cache"):
        shutil.rmtree(folder)
    env["PROFILE"] = "standard"
    # Interrupt the run between directory exchange and the receipt. Resume must never swap back.
    rollback('unattended_image restore "$RUNTIME_DIR" "$UNATT_IMAGE"')
    assert rollback('unattended_image check "$RUNTIME_DIR" "$UNATT_IMAGE"').strip() == "restored"
    # Even initializing the forward cache now fails.
    (tmp_path / "cache").touch()
    rollback("unattended_install_rollback")
    del env["UV_CONFIG_FILE"]
    (tmp_path / "cache").unlink()
    assert run("uv", "pip", "freeze", "--python", launcher) == original
    assert build.read_bytes() == b"original" and not extra.exists()
    # An interrupted first start can leave new bytecode next to unchanged installed sources.
    run(launcher, "-I", "-c", "import resume_module")
    [cache] = build.parents[1].glob("__pycache__/resume_module.*.pyc")
    interrupted = cache.with_name(cache.name + ".123")
    interrupted.write_bytes(b"partial")
    assert rollback('unattended_image check "$RUNTIME_DIR" "$UNATT_IMAGE"').strip() == "restored"
    assert not cache.exists() and not interrupted.exists()
    run(launcher, "-I", "-B", "-c", "import resume_module; assert resume_module.value == 7")


def test_a_mirror_set_only_in_uv_toml_installs_the_hashed_export(tmp_path, monkeypatch, capsys):
    """An operator may configure the mirror in uv.toml alone, with no index variable set. Fails when staging
    then picks the lock that downloads from public URLs, which a mirror-only network cannot reach."""
    from evermatter import service_upgrade

    mirror = tmp_path / "mirror"
    dependency = _wheel(mirror / "fixture_dep-1-py3-none-any.whl", name="fixture-dep", version="1")
    digest = hashlib.sha256(dependency.read_bytes()).hexdigest()
    lock = f"fixture-dep==1 --hash=sha256:{digest}\n".encode()
    wheel = _wheel(
        tmp_path / "exomem-9.9.9-py3-none-any.whl",
        files={
            "evermatter/_release_lock/pylock.lean.toml": b"unusable direct lock",
            "evermatter/_release_lock/pylock.lean.txt": lock,
        },
    )
    config = tmp_path / "config"
    (config / "uv").mkdir(parents=True)
    (config / "uv" / "uv.toml").write_text(f"no-index = true\nfind-links = [{str(mirror)!r}]\n", encoding="utf-8")
    for name in ("UV_DEFAULT_INDEX", "UV_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "UV_NO_INDEX", "UV_FIND_LINKS",
                 "UV_CONFIG_FILE", "UV_NO_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    monkeypatch.chdir(tmp_path)

    target = service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "", wheel, "a" * 40)

    assert hashlib.sha256(lock).hexdigest() in capsys.readouterr().err
    subprocess.run(
        [target["python"], "-I", "-c", "from importlib.metadata import version; assert version('fixture-dep') == '1'"],
        check=True,
    )


def test_an_extra_source_that_cannot_serve_every_pin_keeps_the_direct_lock(tmp_path, monkeypatch, capsys):
    """PyPI may stay the default while the operator adds an extra index or find-links that serves only some
    packages. The hashed export carries no index, so it cannot reach the pinned CUDA torch. Fails when any
    non-PyPI source alone selects the export, which breaks installs that worked with the direct lock."""
    from evermatter import service_upgrade

    direct = b'lock-version = "1.0"\ncreated-by = "test"\nrequires-python = ">=3.11"\npackages = []\n'
    unservable = b"fixture-unserved==1 --hash=sha256:" + b"0" * 64 + b"\n"
    wheel = _wheel(
        tmp_path / "exomem-9.9.9-py3-none-any.whl",
        files={
            "evermatter/_release_lock/pylock.lean.toml": direct,
            "evermatter/_release_lock/pylock.lean.txt": unservable,
        },
    )
    partial_mirror = tmp_path / "partial-mirror"
    partial_mirror.mkdir()
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    monkeypatch.setenv("UV_NO_INDEX", "1")
    monkeypatch.setenv("UV_FIND_LINKS", str(partial_mirror))

    target = service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "", wheel, "a" * 40)

    dependencies = json.loads((Path(target["python"]).parents[2] / "dependencies.json").read_text(encoding="utf-8"))
    assert dependencies["lock_sha256"] == hashlib.sha256(direct).hexdigest()
    assert "does not resolve through the configured package sources" in capsys.readouterr().err, (
        "a mirror-only host must learn why the direct lock was chosen"
    )


def test_wheel_install_refuses_a_different_recorded_wheel_path(tmp_path: Path) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    digest = service_upgrade._sha256_file(wheel)
    identity = {
        "version": "9.9.9",
        "name": "exomem",
        "direct_url": {
            "url": f"{(tmp_path / 'other' / wheel.name).as_uri()}#sha256={digest}",
            "archive_info": {},
        },
        "record_hashes": service_upgrade._wheel_record_hashes(wheel),
    }

    with pytest.raises(RuntimeError, match="did not record its wheel source"):
        service_upgrade._verify_wheel_install(identity, wheel, digest, "9.9.9")


def test_wheel_snapshot_mutation_after_install_refuses_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import service_upgrade

    artifact = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    preinstall_digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = venv ]; then\n"
        "  mkdir -p \"$4/bin\"\n"
        f"  printf '#!/bin/sh\\n%s' '{_NO_RELEASE_LOCK}' > \"$4/bin/python\"\n"
        "  chmod +x \"$4/bin/python\"\n"
        "fi\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o700)
    monkeypatch.setenv("EVERMATTER_UV", str(fake_uv))

    def mutate_snapshot(target_python: Path, *, wheel: bool) -> dict[str, object]:
        assert wheel
        snapshot = target_python.parents[2] / artifact.name
        with snapshot.open("ab") as stream:
            stream.write(b"changed after install")
        return {
            "version": "9.9.9",
            "name": "exomem",
            "direct_url": {
                "url": f"{snapshot.as_uri()}#sha256={preinstall_digest}",
                "archive_info": {},
            },
            "record_hashes": service_upgrade._wheel_record_hashes(snapshot),
            "state_descriptors": [],
        }

    monkeypatch.setattr(service_upgrade, "_staged_identity", mutate_snapshot)
    with pytest.raises(RuntimeError, match="snapshot changed while staging"):
        service_upgrade.stage(tmp_path / "managed", sys.executable, "lean", "", artifact, "a" * 40)


def test_wheel_install_accepts_current_pep_610_hashes(tmp_path: Path) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    digest = service_upgrade._sha256_file(wheel)
    identity = {
        "version": "9.9.9",
        "name": "exomem",
        "direct_url": {
            "url": wheel.as_uri(),
            "archive_info": {"hashes": {"sha256": digest}},
        },
        "record_hashes": service_upgrade._wheel_record_hashes(wheel),
    }

    service_upgrade._verify_wheel_install(identity, wheel, digest, "9.9.9")
    identity["direct_url"]["archive_info"]["hashes"]["sha256"] = "mismatch"  # type: ignore[index]
    with pytest.raises(RuntimeError, match="digest does not match"):
        service_upgrade._verify_wheel_install(identity, wheel, digest, "9.9.9")


def test_wheel_install_refuses_mismatched_installed_file_hashes(tmp_path: Path) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    digest = service_upgrade._sha256_file(wheel)
    record_hashes = service_upgrade._wheel_record_hashes(wheel)
    record_hashes["evermatter/__init__.py"] = "mismatch"
    identity = {
        "version": "9.9.9",
        "name": "exomem",
        "direct_url": {
            "url": wheel.as_uri(),
            "archive_info": {"hash": f"sha256={digest}"},
        },
        "record_hashes": record_hashes,
    }

    with pytest.raises(RuntimeError, match="files do not match"):
        service_upgrade._verify_wheel_install(identity, wheel, digest, "9.9.9")


def test_published_identity_probe_does_not_hash_installed_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import service_upgrade

    commands: list[list[str]] = []

    def probe(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(
            command,
            0,
            stdout='{"version": "9.9.9", "state_descriptors": []}',
        )

    monkeypatch.setattr(service_upgrade.subprocess, "run", probe)
    assert service_upgrade._staged_identity(Path("/tmp/python"))["version"] == "9.9.9"
    assert commands[0][-1] == service_upgrade._TARGET_PROBE
    assert "RECORD" not in service_upgrade._TARGET_PROBE


def test_wheel_source_replacement_after_metadata_refuses_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl")
    replacement = _wheel(tmp_path / "replacement.whl")
    release = tmp_path / "release"
    release.mkdir(mode=0o700)
    original_metadata = service_upgrade._wheel_metadata

    def replace_after_metadata(path: Path) -> tuple[str, str]:
        metadata = original_metadata(path)
        if path == wheel:
            os.replace(replacement, wheel)
        return metadata

    monkeypatch.setattr(service_upgrade, "_wheel_metadata", replace_after_metadata)
    with pytest.raises(RuntimeError, match="changed while staging"):
        service_upgrade._snapshot_wheel(wheel, release)


@pytest.mark.parametrize("hash_algorithm", ["sha256", "sha384", "sha512"])
def test_wheel_staging_accepts_secure_record_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hash_algorithm: str
) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl", hash_algorithm=hash_algorithm)
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))

    target = service_upgrade.stage(
        tmp_path / "managed", sys.executable, "lean", "", wheel, "a" * 40
    )

    assert target["version"] == "9.9.9"


def test_wheel_record_signatures_do_not_break_content_proof(tmp_path: Path) -> None:
    from evermatter import service_upgrade

    wheel = _wheel(tmp_path / "exomem-9.9.9-py3-none-any.whl", signature=True)

    assert "evermatter/__init__.py" in service_upgrade._wheel_record_hashes(wheel)


@pytest.mark.parametrize("compatibility", [False, True])
def test_local_wheel_operator_handoff_keeps_manager_target_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compatibility: bool,
) -> None:
    wheel = _wheel(tmp_path / "wheel source" / "exomem-9.9.9-py3-none-any.whl", compatibility=compatibility)
    requests, thread = _control(tmp_path, launcher_python=sys.executable)
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    result = _operator(
        tmp_path,
        "--wheel",
        str(wheel),
        "--source-revision",
        "a" * 40,
        "--profile",
        "lean",
        env={"UV_CACHE_DIR": str(tmp_path / "uv-cache")},
    )
    thread.join(3)

    assert result.returncode == 0, result.stderr
    assert [request["command"] for request in requests] == ["status", "upgrade"]
    target = requests[1]["target"]
    assert set(target) == {"python", "version", "state_descriptors"}
    assert target["version"] == "9.9.9"


@pytest.mark.parametrize("managed", [True, False], ids=["managed-unit", "no-unit"])
def test_the_backup_command_meets_newer_state_with_one_line_naming_the_worker_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool,
) -> None:
    """Run under the launcher, the backup command cannot read state a newer worker recorded.
    It must say which interpreter can, in one line, instead of the generic offline-migration refusal."""
    from evermatter import state_migration, state_paths, vault_backup_cli
    from evermatter.service_manager import ReleaseRecords, private_directory

    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    state_migration.require_vault_state_ready(vault)
    manifest = state_migration._manifest_path(state_paths.vault_state_dir(vault))
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["descriptors"] = sorted([*payload["descriptors"], "sample-format-v9"])
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    config = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    worker_python = tmp_path / "releases" / "abc" / "bin" / "python"
    if managed:
        runtime = private_directory(tmp_path / "service" / "managed")
        ReleaseRecords(runtime)._write("active.json", {"python": str(worker_python), "version": "9.9.9"})
        unit = config / "systemd" / "user" / "exomem.service"
        unit.parent.mkdir(parents=True)
        unit.write_text(
            f'ExecStart="/launcher/bin/python" -m evermatter.service_manager serve --runtime-dir "{runtime}" --port 8765\n',
            encoding="utf-8",
        )

    with pytest.raises(SystemExit) as refused:
        vault_backup_cli.main(["status", "--vault", str(vault)])

    message = str(refused.value)
    assert "\n" not in message
    assert "sample-format-v9" in message
    assert (str(worker_python) in message) is managed


def test_the_managed_profiles_that_serve_people_install_the_link_extra_the_video_route_needs() -> None:
    """A personal server that installs without yt-dlp, so every video link silently falls back to a link-only Source."""
    import tomllib

    from evermatter import service_upgrade

    extras = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]
    for profile in ("standard", "media"):
        named = service_upgrade.PROFILES[profile].split(",")
        assert "link" in named
        assert all(extra in extras for extra in named)
