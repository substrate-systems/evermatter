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

import evermatter
from evermatter import __version__ as release
from evermatter import canary_systemd as monitor
from evermatter import doctor
from evermatter.service_upgrade import PYPI_DISTRIBUTION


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
    # The serving release and the managed service come from this test's own configuration.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("EVERMATTER_MANAGED_INSTALL_MANIFEST", str(tmp_path / "managed-install.json"))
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
        "evermatter.recall_canary",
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
        (monitor.SERVICE, "Unit"): dict(
            ActiveState="inactive", InvocationID=list(invocation), NeedDaemonReload=False
        ),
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


def test_missing_environment_file_is_unconfigured_and_the_doctor_names_why(installed, monkeypatch):
    """An unconfigured observer once gave the operator nothing to fix; the refusal is named, not its path."""
    installed.configuration["environment_file"].unlink()
    observed = monitor.status(unit_dir=installed.units, now=110)
    assert observed["state"] == "unconfigured"
    assert observed["refusal"] == "No such file or directory"
    assert str(installed.configuration["environment_file"]) not in json.dumps(observed)

    monkeypatch.setattr(monitor, "status", lambda: observed)
    assert "unconfigured (No such file or directory)" in doctor._check_recall_canary().message


def test_last_execution_with_missing_credential_remains_unconfigured(installed):
    installed.configuration["report_file"].write_text(json.dumps({"failure": "missing-token"}))
    installed.properties[(monitor.SERVICE, "Service")]["Result"] = "exit-code"
    observed = monitor.status(unit_dir=installed.units, now=110)
    assert (observed["state"], observed["refusal"]) == ("unconfigured", "the observer has no token")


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
    """Every command the adapter would run; each interpreter reports its environment's release."""
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        release = Path(command[0]).parent.parent.name
        return SimpleNamespace(
            stdout=json.dumps({"mode": "installed", "version": release, "role": "observer-only"})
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
    # The new interpreter, not the installed one, verified itself as the observer.
    assert observed["observer"]["version"] == "2.0.0"
    # A running canary is never switched off to move it.
    assert not any("disable" in command or "stop" in command for command in recorded_commands)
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


def test_a_new_observer_that_cannot_load_the_credential_leaves_the_running_canary_as_it_was(
    installed, new_observer, monkeypatch
):
    systemctl = []

    def run(command, **kwargs):
        if command[0] == "systemd-run" and str(new_observer) in command:
            raise subprocess.CalledProcessError(78, command, stderr="private env path")
        if command[0] == "systemctl":
            systemctl.append(command)
        return SimpleNamespace(
            stdout=json.dumps({"mode": "installed", "version": "2.0.0", "role": "observer-only"})
        )

    monkeypatch.setattr(monitor, "_run", run)
    before = {name: (installed.units / name).read_bytes() for name in (monitor.SERVICE, monitor.TIMER)}
    observed = monitor.refresh(observer_python=new_observer, unit_dir=installed.units)
    assert observed == {"state": "unchanged", "failure": "credential-load-failed"}
    assert "private" not in json.dumps(observed)
    for name, content in before.items():
        assert (installed.units / name).read_bytes() == content
    assert systemctl == []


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


@pytest.mark.parametrize(
    "mode, members, primary, removed",
    [
        (0o775, [], False, True),
        (0o775, ["someone-else"], False, False),
        (0o775, [], True, False),
        (0o775, None, False, False),
        (0o777, [], False, False),
    ],
    ids=["the user's own group", "a shared group", "another's main group", "an unknown group", "everyone"],
)
def test_older_environments_go_when_only_this_user_can_change_their_folder(
    mode, members, primary, removed, installed, environments, monkeypatch
):
    """Defect: a user with a group of their own has group-writable folders, and no old environment ever went."""
    import grp
    import pwd

    older = environments.create("0.1.0")
    gid = older.stat().st_gid
    user = SimpleNamespace(pw_name="this-user", pw_gid=gid)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: user)
    another = SimpleNamespace(pw_name="another", pw_gid=gid if primary else gid + 1)

    def group(wanted):
        if members is None:
            raise KeyError(wanted)
        return SimpleNamespace(gr_mem=members)

    monkeypatch.setattr(pwd, "getpwall", lambda: [user, another])
    monkeypatch.setattr(grp, "getgrgid", group)
    for path in (environments.root, older):
        path.chmod(mode)
    retention = monitor.refresh(observer_python=environments.python, unit_dir=installed.units)["retention"]
    assert (retention["removed"], older.exists()) == (["0.1.0"] if removed else [], not removed)
    assert (retention["skipped"] is None) is removed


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
    left = environments.root / ".removing-0.1.0"
    assert (older.exists(), left.is_dir()) == (False, True)


def test_the_next_update_finishes_a_removal_that_stopped_half_way(installed, environments):
    left = environments.root / ".removing-0.1.0"
    (left / "lib").mkdir(parents=True)  # Its interpreter is gone, so it can prove nothing any more.
    retention = monitor.refresh(observer_python=environments.python, unit_dir=installed.units)["retention"]
    assert (retention["removed"], left.exists()) == ([".removing-0.1.0"], False)


def test_old_environments_wait_for_the_next_update_when_the_time_is_up(
    installed, environments, monkeypatch
):
    older = environments.create("0.1.0")
    monkeypatch.setattr(monitor, "RETENTION_SECONDS", 0)
    observed = monitor.refresh(observer_python=environments.python, unit_dir=installed.units)
    assert observed["state"] == "scheduled"
    assert (observed["retention"]["later"], observed["retention"]["removed"]) == (["0.1.0"], [])
    assert older.is_dir()


def test_a_refresh_to_the_same_environment_keeps_the_one_before(installed, environments):
    unit = installed.properties[(monitor.SERVICE, "Service")]["ExecStart"][0]
    unit[0] = unit[1][0] = str(environments.python)
    observed = monitor.refresh(observer_python=environments.python, unit_dir=installed.units)
    assert observed["retention"]["skipped"] == "the unit already used this environment"
    assert environments.previous.is_dir()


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


def test_upgrade_builds_this_release_beside_the_installed_environment_and_moves_the_unit_there(
    installed, release_layout, monkeypatch
):
    environment = release_layout.parent / release
    python = str(environment / "bin" / "python")
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if "refresh" in command:
            # The new environment's refresh moves the unit to its own interpreter.
            unit = installed.properties[(monitor.SERVICE, "Service")]["ExecStart"][0]
            unit[0] = unit[1][0] = command[0]
            return SimpleNamespace(stdout=json.dumps({"state": "scheduled"}))
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(monitor, "_run", run)
    monkeypatch.setenv("EVERMATTER_UV", "uv-for-test")
    assert monitor.upgrade(unit_dir=installed.units) == {"state": "scheduled"}
    # The released package, pinned to this release, goes into a new environment beside the installed one.
    assert any("venv" in command and str(environment) in command for command in commands)
    assert any(
        "install" in command and f"{PYPI_DISTRIBUTION}=={release}" in command and python in command
        for command in commands
    )
    # The observer that will run judges itself, isolated from the worker's import path.
    refreshes = [command for command in commands if "refresh" in command]
    assert refreshes and all(command[:2] == [python, "-I"] for command in refreshes)
    assert release_layout.is_dir()


def test_failed_moves_leave_no_environment_behind(installed, tmp_path, monkeypatch):
    """A refresh that kept failing once left one full observer environment per release."""
    refused = {"state": "unconfigured", "failure": "invalid-configuration", "refusal": "stub refusal"}
    refusing = tmp_path / "refusing-python"
    refusing.write_text(f"#!/bin/sh\necho '{json.dumps(refused)}'\nexit 1\n")
    refusing.chmod(0o755)
    # Stands in for uv: `venv` builds only a new environment, whose interpreter refuses every refresh.
    uv = tmp_path / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        "for last; do :; done\n"
        'case "$1" in\n'
        '    venv) [ -e "$last" ] || { mkdir -p "$last/bin" && : > "$last/pyvenv.cfg"'
        ' && cp "$REFUSING_PYTHON" "$last/bin/python"; } ;;\n'
        '    pip) exit "${UV_PIP_EXIT:-0}" ;;\n'
        "esac\n"
    )
    uv.chmod(0o755)
    monkeypatch.setenv("EVERMATTER_UV", str(uv))
    monkeypatch.setenv("REFUSING_PYTHON", str(refusing))
    environments = tmp_path / "recall-canary"
    installed_python = environments / "0.1.0" / "bin" / "python"
    installed_python.parent.mkdir(parents=True)
    shutil.copy(refusing, installed_python)
    (environments / "0.1.0" / "pyvenv.cfg").write_text("")
    unit = installed.properties[(monitor.SERVICE, "Service")]["ExecStart"][0]
    unit[0] = unit[1][0] = str(installed_python)

    for version in ("0.2.0", "0.3.0"):
        monkeypatch.setattr(evermatter, "__version__", version)
        assert monitor.upgrade(unit_dir=installed.units) == {**refused, "new_environment": "removed"}
    # A failed install leaves a partial environment, which goes too.
    monkeypatch.setenv("UV_PIP_EXIT", "1")
    monkeypatch.setattr(evermatter, "__version__", "0.4.0")
    assert monitor.upgrade(unit_dir=installed.units) == {
        "state": "unchanged",
        "failure": "move-failed",
        "refusal": "uv exited 1",
        "new_environment": "removed",
    }
    # The environment the unit runs from stays, even when a move to its own release fails.
    monkeypatch.delenv("UV_PIP_EXIT")
    monkeypatch.setattr(evermatter, "__version__", "0.1.0")
    assert monitor.upgrade(unit_dir=installed.units) == refused
    assert sorted(path.name for path in environments.iterdir()) == ["0.1.0"]


def test_upgrade_refuses_an_observer_that_is_not_in_a_virtual_environment(installed, monkeypatch):
    built = []
    monkeypatch.setattr(monitor, "_run", lambda command, **kwargs: built.append(command))
    with pytest.raises(ValueError):
        monitor.upgrade(unit_dir=installed.units)
    assert built == []


def _identity(release):
    """What an observer installed at `release` reports; each release has its own environment."""
    return {
        "mode": "installed",
        "version": release,
        "origin": "non-editable-distribution",
        "origin_sha256": hashlib.sha256(release.encode()).hexdigest(),
        "role": "observer-only",
    }


@pytest.mark.parametrize(
    ("observer", "serving", "writer", "state", "level"),
    [
        # A move failed: the old observer keeps running against the new release.
        ("0.1.0", "0.2.0", "0.1.0", "not-measuring", "warn"),
        # The observer moved and has not run since: the last report is the old observer's.
        ("0.2.0", "0.2.0", "0.1.0", "not-measuring", "warn"),
        # The observer of the serving release failed its run: a recall failure.
        ("0.2.0", "0.2.0", "0.2.0", "failed", "fail"),
    ],
)
def test_a_failed_run_is_a_recall_failure_only_from_the_observer_of_the_serving_release(
    installed, tmp_path, monkeypatch, observer, serving, writer, state, level
):
    python = tmp_path / "recall-canary" / observer / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\necho '{json.dumps(_identity(observer))}'\n")
    python.chmod(0o755)
    unit = installed.properties[(monitor.SERVICE, "Service")]["ExecStart"][0]
    unit[0] = unit[1][0] = str(python)
    Path(os.environ["EVERMATTER_MANAGED_INSTALL_MANIFEST"]).write_text(
        json.dumps({"schema_version": 1, "service_version": serving})
    )
    report = {**installed.report, "check_verdict": "failed", "observer": _identity(writer)}
    installed.configuration["report_file"].write_text(json.dumps(report))
    installed.properties[(monitor.SERVICE, "Service")]["Result"] = "exit-code"

    observed = monitor.status(unit_dir=installed.units, now=110)
    assert observed["state"] == state
    assert (observed["observer_release"], observed["serving_release"]) == (observer, serving)

    monkeypatch.setattr(monitor, "status", lambda: observed)
    check = doctor._check_recall_canary()
    assert check.status == level
    assert ("not measuring the serving release" in check.message) == (state == "not-measuring")
    # Release boundary: the doctor's remediation command runs under the service's interpreter, which an earlier release built; the D5 removal review flips it.
    assert ("-I -m exomem.canary_systemd upgrade" in check.remediation) == (state == "not-measuring")


def test_a_failed_canary_warns_only_a_doctor_run_for_another_service(installed):
    """The default service's failed canary must not fail the doctor run for a second service."""
    units = Path(os.environ["XDG_CONFIG_HOME"]) / "systemd" / "user"
    units.parent.mkdir(parents=True)
    installed.units.rename(units)
    report = {**installed.report, "check_verdict": "failed"}
    installed.configuration["report_file"].write_text(json.dumps(report))
    installed.properties[(monitor.SERVICE, "Service")]["Result"] = "exit-code"

    other = doctor._check_recall_canary(observes_another_service=True)
    assert (other.status, other.details["state"]) == ("warn", "failed")
    assert "observes the default service" in other.message

    assert doctor._check_recall_canary().status == "fail"


def test_doctor_surfaces_the_adapter_state_without_a_probe(monkeypatch):
    monkeypatch.setattr(monitor, "status", lambda: {"state": "old-success-after-failed-execution"})
    check = doctor._check_recall_canary()
    assert check.id == "recall.canary"
    assert check.status == "fail"
    assert "old-success-after-failed-execution" in check.message


@pytest.fixture
def renamed(installed):
    """The installed observer under the names that a later release gives a first install."""
    for old, new in zip(monitor.UNITS, monitor.RENAMED_UNITS, strict=True):
        (installed.units / old).rename(installed.units / new)
        for unit, interface in [key for key in installed.properties if key[0] == old]:
            # The old key goes, so a read under the old name fails the test.
            installed.properties[new, interface] = installed.properties.pop((unit, interface))
    return installed


def test_status_reads_an_observer_under_the_new_unit_names(renamed):
    assert monitor.status(unit_dir=renamed.units, now=110)["state"] == "healthy-availability"


def test_refresh_keeps_the_new_unit_names(renamed, new_observer, recorded_commands):
    assert monitor.refresh(observer_python=new_observer, unit_dir=renamed.units)["state"] == "scheduled"

    service, timer = monitor.RENAMED_UNITS
    assert sorted(path.name for path in renamed.units.iterdir()) == [service, timer]
    assert str(new_observer) in (renamed.units / service).read_text()
    # The timer starts the service that is installed, never one under the old name.
    assert f"Unit={service}\n" in (renamed.units / timer).read_text()


def test_upgrade_and_enable_reach_an_observer_under_the_new_unit_names(renamed, recorded_commands, monkeypatch):
    monkeypatch.setattr(monitor, "unit_directory", lambda: renamed.units)

    # The adapter read the unit: it refuses the interpreter's layout instead of reporting no observer.
    with pytest.raises(ValueError, match="not in a virtual environment"):
        monitor.upgrade()
    assert monitor.enable()["state"] == "scheduled"
    assert recorded_commands[-1] == ["systemctl", "--user", "enable", "--now", monitor.RENAMED_UNITS[1]]


@pytest.mark.parametrize("old_too", [False, True], ids=["new", "both"])
def test_uninstall_removes_an_observer_under_the_new_unit_names(renamed, recorded_commands, old_too):
    """An earlier release can have installed the old pair beside the renamed one; neither may keep running."""
    expected = [monitor.RENAMED_UNITS]
    if old_too:
        expected.insert(0, monitor.UNITS)
        for name in monitor.UNITS:
            (renamed.units / name).touch()

    assert monitor.uninstall(unit_dir=renamed.units) == {"state": "absent"}

    assert list(renamed.units.iterdir()) == []
    assert recorded_commands == [
        command for service, timer in expected for command in (
            ["systemctl", "--user", "disable", "--now", timer], ["systemctl", "--user", "stop", service])
    ] + [["systemctl", "--user", "daemon-reload"]]


def test_a_first_install_keeps_todays_unit_names(tmp_path, configuration, recorded_commands):
    units = tmp_path / "units"

    monitor.install(unit_dir=units, **configuration)

    assert sorted(path.name for path in units.iterdir()) == sorted(monitor.UNITS)
    assert f"Unit={monitor.SERVICE}\n" in (units / monitor.TIMER).read_text()


def test_the_old_units_win_while_either_exists(renamed):
    (renamed.units / monitor.TIMER).touch()

    assert monitor._unit_names(renamed.units) == monitor.UNITS
