"""The observer's user units and offline evidence never mutate the runtime."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from exomem import __version__ as release
from exomem import canary_systemd as monitor
from exomem import doctor
from exomem.install_info import DISTRIBUTION_NAMES


@pytest.fixture
def configuration(tmp_path):
    environment = tmp_path / 'private $token% "env".conf'
    environment.write_text("TEST_TOKEN=hidden\n")
    environment.chmod(0o600)
    cases = tmp_path / "cases with spaces.json"
    cases.write_text(
        json.dumps(
            [
                {
                    "id": "case-01",
                    "tool": "search_memory",
                    "arguments": {},
                    "expected": {
                        "state_path": ["ok"],
                        "state": True,
                        "outcome": "ok",
                        "references": [{"path": ["hits", 0, "ref"], "value": "ref-01"}],
                        "material_paths": [["hits", 0, "text"]],
                    },
                }
            ]
        )
    )
    cases.chmod(0o600)
    observer = tmp_path / "observer $token% ;python"
    observer.symlink_to(sys.executable)
    return dict(
        observer_python=observer,
        environment_file=environment,
        cases=cases,
        mcp_url="https://memory.invalid/mcp?x=$literal%25",
        report_file=tmp_path / "latest with spaces.json",
        token_env="TEST_TOKEN",
    )


def test_systemd_verifies_rendered_units_with_literal_metacharacters(tmp_path, configuration):
    if not shutil.which("systemd-analyze"):
        pytest.skip("systemd-analyze is unavailable")
    units = monitor.render_units(**configuration)
    for name, text in units.items():
        (tmp_path / name).write_text(text)
    with tempfile.TemporaryDirectory(prefix="ec-") as runtime:
        verified = subprocess.run(
            [
                "systemd-analyze",
                "--user",
                "verify",
                "--recursive-errors=no",
                str(tmp_path / monitor.SERVICE),
                str(tmp_path / monitor.TIMER),
            ],
            capture_output=True,
            text=True,
            env={**os.environ, "XDG_RUNTIME_DIR": runtime},
        )
    assert verified.returncode == 0, verified.stderr
    assert "TEST_TOKEN=hidden" not in units[monitor.SERVICE]


@pytest.fixture
def installed(tmp_path, configuration, monkeypatch):
    units = tmp_path / "units"
    units.mkdir()
    for name in (monitor.SERVICE, monitor.TIMER):
        (units / name).touch(mode=0o600)
    invocation = bytes.fromhex("1" * 32)
    report = dict(
        check="availability",
        check_verdict="passed",
        ended_at=100,
        execution_id_sha256=hashlib.sha256(invocation.hex().encode()).hexdigest(),
        target_sha256=hashlib.sha256(configuration["mcp_url"].encode()).hexdigest(),
        cases_sha256=hashlib.sha256(configuration["cases"].read_bytes()).hexdigest(),
    )
    configuration["report_file"].write_text(json.dumps(report))
    configuration["report_file"].chmod(0o600)
    arguments = [
        str(configuration["observer_python"]),
        "-I",
        "-m",
        "exomem.recall_canary",
        "--check",
        "availability",
        "--mcp-url",
        configuration["mcp_url"],
        "--cases",
        str(configuration["cases"]),
        "--report-file",
        str(configuration["report_file"]),
        "--token-env",
        "TEST_TOKEN",
    ]
    properties = {
        (monitor.SERVICE, "Unit"): dict(ActiveState="inactive", InvocationID=list(invocation)),
        (monitor.SERVICE, "Service"): dict(
            ExecStart=[[str(configuration["observer_python"]), arguments]],
            EnvironmentFiles=[[str(configuration["environment_file"]), False]],
            Result="success",
            ExecMainStartTimestamp=99_000_000,
            TimeoutStartUSec=120_000_000,
        ),
        (monitor.TIMER, "Unit"): dict(UnitFileState="enabled", ActiveState="active"),
        (monitor.TIMER, "Timer"): dict(TimersMonotonic=[["OnUnitInactiveUSec", 300_000_000, 0]]),
    }
    monkeypatch.setattr(
        monitor, "_properties", lambda unit, interface: properties[(unit, interface)]
    )
    return SimpleNamespace(
        units=units, configuration=configuration, properties=properties, report=report
    )


@pytest.mark.parametrize(
    "state",
    ["disabled", "failed", "stale", "old-success-after-failed-execution", "healthy-availability"],
)
def test_offline_status_distinguishes_execution_from_latest_report(installed, state):
    properties = installed.properties
    if state == "disabled":
        properties[(monitor.TIMER, "Unit")]["UnitFileState"] = "disabled"
    elif state in ("failed", "old-success-after-failed-execution"):
        properties[(monitor.SERVICE, "Service")]["Result"] = "exit-code"
        if state == "old-success-after-failed-execution":
            properties[(monitor.SERVICE, "Unit")]["InvocationID"] = [2] * 16
    now = 600 if state == "stale" else 110
    observed = monitor.status(unit_dir=installed.units, now=now)
    assert observed["state"] == state
    if state == "old-success-after-failed-execution":
        assert observed["report_age_seconds"] == 10
    assert "private" not in json.dumps(observed)
    assert "latest with spaces" not in json.dumps(observed)


def test_absent_units_and_unavailable_manager_have_distinct_states(tmp_path, monkeypatch):
    assert monitor.status(unit_dir=tmp_path)["state"] == "absent"
    (tmp_path / monitor.SERVICE).touch()
    monkeypatch.setattr(
        monitor, "_properties", lambda *args: (_ for _ in ()).throw(FileNotFoundError())
    )
    assert monitor.status(unit_dir=tmp_path)["state"] == "unavailable"


def test_native_configuration_load_inspects_a_never_started_unit(monkeypatch):
    loaded = False

    def run(arguments):
        nonlocal loaded
        if "GetUnit" in arguments:
            raise subprocess.CalledProcessError(1, arguments, stderr="unit is not loaded")
        if "LoadUnit" in arguments:
            loaded = True
            return SimpleNamespace(stdout=json.dumps({"type": "o", "data": ["/unit/path"]}))
        assert "GetAll" in arguments and loaded
        return SimpleNamespace(
            stdout=json.dumps(
                {
                    "type": "a{sv}",
                    "data": [
                        {
                            "EnvironmentFiles": {
                                "type": "a(sb)",
                                "data": [["/private/with spaces.env", False]],
                            },
                            "Result": {"type": "s", "data": "success"},
                        }
                    ],
                }
            )
        )

    monkeypatch.setattr(monitor, "_run", run)
    properties = monitor._properties(monitor.SERVICE, "Service")
    assert properties["EnvironmentFiles"] == [["/private/with spaces.env", False]]
    assert properties["Result"] == "success"


def test_changed_case_truth_invalidates_a_prior_success(installed):
    installed.configuration["cases"].write_text(installed.configuration["cases"].read_text() + "\n")
    assert monitor.status(unit_dir=installed.units, now=110)["state"] == "stale"


def test_missing_environment_file_is_unconfigured(installed):
    installed.configuration["environment_file"].unlink()
    assert monitor.status(unit_dir=installed.units, now=110)["state"] == "unconfigured"


def test_last_execution_with_missing_credential_remains_unconfigured(installed):
    installed.configuration["report_file"].write_text(json.dumps({"failure": "missing-token"}))
    installed.properties[(monitor.SERVICE, "Service")]["Result"] = "exit-code"
    assert monitor.status(unit_dir=installed.units, now=110)["state"] == "unconfigured"


def test_an_installed_canary_whose_cases_name_retired_tools_fails_the_doctor_and_names_the_tools(
    installed, monkeypatch
):
    """A case file written for retired tool names once read as an unconfigured warning, not a failure."""
    installed.configuration["cases"].write_text(json.dumps([{
        "id": "old", "tool": "ask_memory", "arguments": {"query": "x"},
        "expected": {"outcome": "ok", "state_path": ["state"], "state": "ok"},
    }]))
    installed.configuration["report_file"].write_text(json.dumps({"failure": "invalid-cases"}))
    installed.properties[(monitor.SERVICE, "Service")]["Result"] = "exit-code"
    observed = monitor.status(unit_dir=installed.units, now=110)
    assert observed["state"] == "invalid-cases"

    monkeypatch.setattr(monitor, "status", lambda: observed)
    check = doctor._check_recall_canary()
    assert check.status == "fail"
    assert "search_memory" in check.remediation


def test_enable_checks_loaded_credential_and_keeps_target_failures_scheduled(
    installed, monkeypatch
):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if command[0] == "systemd-run":
            field = next(
                value for value in command if value.startswith("--property=EnvironmentFile=")
            )
            path = field.removeprefix("--property=EnvironmentFile=")
            with open(path) as environment:
                assert environment.read() == "TEST_TOKEN=hidden\n"

    monkeypatch.setattr(monitor, "_run", run)
    installed.properties[(monitor.SERVICE, "Service")]["Result"] = "exit-code"
    assert monitor.enable()["state"] == "scheduled"
    assert any(command[0] == "systemd-run" and "TEST_TOKEN" in command for command in commands)
    assert ["systemctl", "--user", "enable", "--now", monitor.TIMER] in commands


def test_missing_loaded_credential_leaves_timer_unconfigured(installed, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        raise subprocess.CalledProcessError(78, command, stderr="private env path")

    monkeypatch.setattr(monitor, "_run", run)
    observed = monitor.enable()
    assert observed["state"] == "unconfigured"
    assert not any("enable" in command for command in commands)
    assert "private" not in json.dumps(observed)


def test_install_leaves_owned_units_private_and_observer_independently_pinned(
    tmp_path, configuration, monkeypatch
):
    def run(command, **kwargs):
        return SimpleNamespace(
            stdout=json.dumps({"mode": "installed", "version": "9.0.0", "role": "observer-only"})
        )

    monkeypatch.setattr(monitor, "_run", run)
    units = tmp_path / "units"
    observed = monitor.install(unit_dir=units, **configuration)
    assert observed["state"] == "disabled"
    assert observed["observer"]["version"] == "9.0.0"
    assert all(
        (units / name).stat().st_mode & 0o777 == 0o600 for name in (monitor.SERVICE, monitor.TIMER)
    )
    configuration["environment_file"].chmod(0o644)
    with pytest.raises(ValueError):
        monitor.install(unit_dir=units, **configuration)


@pytest.fixture
def recorded_commands(monkeypatch):
    """Every command the adapter would run; the observer identity probe answers like a real one."""
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(
            stdout=json.dumps({"mode": "installed", "version": "9.0.0", "role": "observer-only"})
        )

    monkeypatch.setattr(monitor, "_run", run)
    return commands


@pytest.fixture
def new_observer(tmp_path):
    python = tmp_path / "observers" / "2.0.0" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    return python


def test_refresh_keeps_the_installed_configuration_and_swaps_only_the_interpreter(
    installed, new_observer, recorded_commands
):
    observed = monitor.refresh(observer_python=new_observer, unit_dir=installed.units)
    assert observed["state"] == "scheduled"
    assert observed["observer"]["version"] == "9.0.0"
    # The new interpreter, not the installed one, verifies itself as the observer.
    assert recorded_commands[0][0] == str(new_observer)
    assert ["systemctl", "--user", "enable", "--now", monitor.TIMER] in recorded_commands
    expected = monitor.render_units(
        **{
            **installed.configuration,
            "observer_python": new_observer,
            "interval": 300.0,
            "call_timeout": 30.0,
            "execution_timeout": 120.0,
        }
    )
    for name, text in expected.items():
        assert (installed.units / name).read_text() == text


def test_refresh_with_no_installed_unit_does_nothing(tmp_path, new_observer, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("an absent observer must not reach systemd")

    monkeypatch.setattr(monitor, "_run", refuse)
    monkeypatch.setattr(monitor, "_properties", refuse)
    assert monitor.refresh(observer_python=new_observer, unit_dir=tmp_path) == {"state": "absent"}
    assert not any((tmp_path / name).exists() for name in (monitor.SERVICE, monitor.TIMER))


def test_refresh_leaves_a_disabled_timer_disabled(installed, new_observer, recorded_commands):
    installed.properties[(monitor.TIMER, "Unit")]["UnitFileState"] = "disabled"
    observed = monitor.refresh(observer_python=new_observer, unit_dir=installed.units)
    assert observed["state"] == "disabled"
    assert str(new_observer) in (installed.units / monitor.SERVICE).read_text()
    assert not any(
        "enable" in command or command[0] == "systemd-run" for command in recorded_commands
    )


def test_refresh_puts_the_previous_interpreter_back_when_the_new_observer_cannot_be_scheduled(
    installed, new_observer, monkeypatch
):
    probes = []

    def run(command, **kwargs):
        if command[0] == "systemd-run":
            probes.append(command)
            if len(probes) == 1:
                raise subprocess.CalledProcessError(78, command, stderr="private env path")
        return SimpleNamespace(
            stdout=json.dumps({"mode": "installed", "version": "9.0.0", "role": "observer-only"})
        )

    monkeypatch.setattr(monitor, "_run", run)
    observed = monitor.refresh(observer_python=new_observer, unit_dir=installed.units)
    assert observed == {"state": "unchanged", "failure": "refresh-failed"}
    unchanged = monitor.render_units(
        **{
            **installed.configuration,
            "interval": 300.0,
            "call_timeout": 30.0,
            "execution_timeout": 120.0,
        }
    )
    for name, text in unchanged.items():
        assert (installed.units / name).read_text() == text


@pytest.fixture
def environments(installed, tmp_path, monkeypatch):
    """Release-named observer environments side by side: the unit runs 0.2.0 and moves to 0.3.0."""
    root = tmp_path / "recall-canary"
    root.mkdir()
    versions = {}  # a release directory whose installed package reports another version

    def create(release, parent=root):
        python = parent / release / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        (parent / release / "pyvenv.cfg").write_text("")
        return parent / release

    def run(command, **kwargs):
        if command[1:3] == ["-I", "-c"]:
            name = Path(command[0]).parent.parent.name
            identity = {
                "mode": "installed",
                "origin": "non-editable-distribution",
                "role": "observer-only",
                "version": versions.get(name, name),
            }
            return SimpleNamespace(stdout=json.dumps(identity))
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(monitor, "_run", run)
    previous = create("0.2.0")
    unit = installed.properties[(monitor.SERVICE, "Service")]["ExecStart"][0]
    unit[0] = unit[1][0] = str(previous / "bin" / "python")
    current = create("0.3.0")
    return SimpleNamespace(
        root=root,
        create=create,
        versions=versions,
        previous=previous,
        current=current,
        python=current / "bin" / "python",
    )


def test_refresh_removes_older_observer_environments_and_keeps_the_current_and_previous(
    installed, environments
):
    older = environments.create("0.1.0")
    (environments.root / "cases").mkdir()
    observed = monitor.refresh(observer_python=environments.python, unit_dir=installed.units)
    assert observed["state"] == "scheduled"
    assert observed["retention"]["removed"] == ["0.1.0"]
    assert observed["retention"]["kept"] == {"0.2.0": "previous", "0.3.0": "current"}
    assert not older.exists()
    assert environments.previous.is_dir()
    assert environments.current.is_dir()
    assert (environments.root / "cases").is_dir()


def test_refresh_keeps_and_names_a_release_directory_it_cannot_prove_is_an_observer(
    installed, environments, tmp_path
):
    unconfigured = environments.root / "0.0.7"
    unconfigured.mkdir()
    outside = environments.create("0.0.6", parent=tmp_path / "elsewhere")
    (environments.root / "0.0.8").symlink_to(outside, target_is_directory=True)
    mislabelled = environments.create("0.0.9")
    environments.versions["0.0.9"] = "0.0.1"
    observed = monitor.refresh(observer_python=environments.python, unit_dir=installed.units)
    assert observed["retention"]["removed"] == []
    assert observed["retention"]["kept"] == {
        "0.0.7": "not proved an observer environment",
        "0.0.8": "not an owned directory",
        "0.0.9": "not proved an observer environment",
        "0.2.0": "previous",
        "0.3.0": "current",
    }
    assert all(path.exists() for path in (unconfigured, outside, mislabelled))


def test_a_failed_removal_is_reported_and_never_fails_the_refresh(
    installed, environments, monkeypatch
):
    older = environments.create("0.1.0")

    def refuse(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(monitor, "shutil", SimpleNamespace(rmtree=refuse))
    observed = monitor.refresh(observer_python=environments.python, unit_dir=installed.units)
    assert observed["state"] == "scheduled"
    assert observed["retention"]["failures"] == [
        {"environment": "0.1.0", "error": "Permission denied"}
    ]
    assert older.is_dir()


@pytest.fixture
def release_layout(installed, tmp_path):
    """The installed observer lives in a release-named virtual environment."""
    python = tmp_path / "recall-canary" / "0.1.0" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    (python.parent.parent / "pyvenv.cfg").write_text("")
    command = installed.properties[(monitor.SERVICE, "Service")]["ExecStart"][0]
    command[0] = command[1][0] = str(python)
    return python.parent.parent


def test_upgrade_builds_this_release_beside_the_installed_environment_and_runs_its_refresh(
    installed, release_layout, monkeypatch
):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(stdout=json.dumps({"state": "scheduled"}))

    monkeypatch.setattr(monitor, "_run", run)
    monkeypatch.setenv("EXOMEM_UV", "uv-for-test")
    assert monitor.upgrade(unit_dir=installed.units) == {"state": "scheduled"}
    environment = release_layout.parent / release
    python = str(environment / "bin" / "python")
    venv = ["uv-for-test", "venv", "--allow-existing", "--python", sys.executable]
    assert [*venv, str(environment)] in commands
    pinned = f"{DISTRIBUTION_NAMES[-1]}=={release}"
    assert any(
        command[:3] == ["uv-for-test", "pip", "install"] and pinned in command and python in command
        for command in commands
    )
    # The observer that will run judges itself, isolated from the worker's import path.
    refresh = [python, "-I", "-m", "exomem.canary_systemd", "refresh", "--observer-python", python]
    assert refresh in commands
    assert release_layout.is_dir()


def test_upgrade_refuses_an_observer_that_is_not_in_a_virtual_environment(installed, monkeypatch):
    built = []
    monkeypatch.setattr(monitor, "_run", lambda command, **kwargs: built.append(command))
    with pytest.raises(ValueError):
        monitor.upgrade(unit_dir=installed.units)
    assert built == []


def test_doctor_surfaces_the_adapter_state_without_a_probe(monkeypatch):
    monkeypatch.setattr(monitor, "status", lambda: {"state": "old-success-after-failed-execution"})
    check = doctor._check_recall_canary()
    assert check.id == "recall.canary"
    assert check.status == "fail"
    assert "old-success-after-failed-execution" in check.message
