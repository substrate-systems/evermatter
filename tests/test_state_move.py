"""`evermatter move-state`: the one command that renames the machine-local state to the new product name.

Every test builds the machine layout in a temporary HOME and state tree and runs the real command, so no
test reaches the real state home, the real config file or the real service. The Windows layout runs on
any host by replacing `machine_paths.system` and standing `sc.exe` and `cmd` up on PATH; the registry
read is stubbed behind `_windows_service_parameters`.
"""

from __future__ import annotations

import fcntl
import importlib.util
import os
import plistlib
import pwd
import re
import shutil
import signal
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from evermatter import __main__ as cli
from evermatter import (
    durable_write,
    env_compat,
    local_import,
    logging_config,
    machine_paths,
    mode,
    service_state_binding,
    state_move,
    state_paths,
)
from evermatter.governance import authorization_custody

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the POSIX layout; Windows needs its own host")

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which("pwsh")


@dataclass
class Machine:
    home: Path
    state_home_base: Path

    def old(self) -> dict[str, Path]:
        return {
            "state": self.state_home_base / "exomem" / "state",
            "journals": self.state_home_base / "exomem" / "local-imports",
            "config": self.home / ".exomem" / "config.json",
        }

    def new(self) -> dict[str, Path]:
        return {
            "state": self.state_home_base / "evermatter" / "state",
            "journals": self.state_home_base / "evermatter" / "local-imports",
            "config": self.home / ".evermatter" / "config.json",
        }


@pytest.fixture(autouse=True)
def _no_real_service_manager(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    # A test that forgets its own stand-in must fail, not stop or restart the developer's live service.
    guard = tmp_path_factory.mktemp("service-manager-guard")
    for name in ("systemctl", "systemd-analyze", "launchctl", "sc.exe"):
        stub = guard / name
        stub.write_text("#!/bin/sh\necho 'test reached the real service manager' >&2\nexit 97\n")
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{guard}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    home = tmp_path / "home"
    base = home / ".local" / "state"  # the default place, which the custody root also uses
    base.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(base))
    # An empty config home: the command finds no service unit, so it never reaches a service manager.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    # Keep discovery inside this test's tree even when the host has vendor user units installed.
    monkeypatch.setenv("SYSTEMD_UNIT_PATH", str(tmp_path / "xdg-config" / "systemd" / "user"))
    monkeypatch.delenv("EVERMATTER_CONFIG_PATH", raising=False)
    monkeypatch.delenv("EVERMATTER_VAULT_PATH", raising=False)
    monkeypatch.setattr(machine_paths, "system", lambda: "linux")
    return Machine(home, base)


def _install_old_layout(machine: Machine, *, journals: bool = True) -> None:
    layout = machine.old()
    (layout["state"] / "mutation-locks").mkdir(parents=True)
    (layout["state"] / "marker").write_text("index data", encoding="utf-8")
    if journals:
        layout["journals"].mkdir()
        (layout["journals"] / "import.jsonl").write_text("journal", encoding="utf-8")
    layout["config"].parent.mkdir()
    layout["config"].write_text('{"mode": "quiet"}', encoding="utf-8")


def _readers() -> dict[str, Path]:
    """Where each reader looks right now: the state root, the import journals and the mode config."""
    return {
        "state": state_paths.platform_default_state_root(),
        "journals": machine_paths.resolved_journal_folder(machine_paths.LOCAL_IMPORT_JOURNALS),
        "config": mode.config_path(),
    }


def test_move_leaves_links_that_reach_the_moved_data_and_undo_restores_the_old_layout(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """Readers follow the move; a stale path such as an old service pin reaches the same data; `--undo` reverses it."""
    _install_old_layout(machine)
    assert _readers() == machine.old()

    assert cli.main(["move-state"]) == 0
    assert capsys.readouterr().out.startswith("Moved 2 location(s)")
    assert _readers() == machine.new()
    assert mode.read_config() == {"mode": "quiet"}
    # The old state root path, which a service pin or an older release still names, reaches the moved store.
    assert (machine.old()["state"] / "marker").read_text(encoding="utf-8") == "index data"
    assert os.path.realpath(machine.old()["state"]) == os.path.realpath(machine.new()["state"])
    mode.write_mode("performance")  # an atomic replace through the link lands in the moved folder
    assert (machine.old()["config"]).read_text(encoding="utf-8") == machine.new()["config"].read_text(encoding="utf-8")

    assert cli.main(["move-state"]) == 0
    assert capsys.readouterr().out.startswith("Nothing to move")

    assert cli.main(["move-state", "--undo"]) == 0
    capsys.readouterr()
    assert _readers() == machine.old()
    assert mode.read_config()["mode"] == "performance"
    for name in (machine.state_home_base / "exomem", machine.home / ".exomem"):
        assert name.is_dir() and not name.is_symlink()
    # `--undo` leaves a link at each new path back to the restored one.
    for new_name, old_name in (
        (machine.state_home_base / "evermatter", machine.state_home_base / "exomem"),
        (machine.home / ".evermatter", machine.home / ".exomem"),
    ):
        assert new_name.is_symlink()
        assert os.path.realpath(new_name) == os.path.realpath(old_name)


def test_an_old_name_export_of_the_state_root_is_told_to_change_to_the_new_name(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Setting only EVERMATTER_STATE_ROOT would leave the old export holding a different value, which the next run refuses."""
    _install_old_layout(machine)
    old_state = str(machine.old()["state"])
    # Package import already renamed the shell's EXOMEM_STATE_ROOT into the new name and kept the original.
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", old_state)
    monkeypatch.setattr(env_compat, "_inherited", {**os.environ, "EXOMEM_STATE_ROOT": old_state})
    monkeypatch.delitem(env_compat._inherited, "EVERMATTER_STATE_ROOT")

    assert cli.main(["move-state"]) == 0

    out = capsys.readouterr().out
    assert (
        f"EXOMEM_STATE_ROOT in this environment names {old_state}; replace it with "
        f"EVERMATTER_STATE_ROOT={machine.new()['state']} and unset EXOMEM_STATE_ROOT"
    ) in out
    assert "EVERMATTER_STATE_ROOT in this environment" not in out


def test_an_unmoved_machine_keeps_every_old_location_when_an_import_creates_its_journal_folder(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Creating a folder under one name never flips the others: the store, the logs and the custody root stay put."""
    _install_old_layout(machine, journals=False)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: type("Account", (), {"pw_dir": str(machine.home)})())
    before = (
        state_paths.platform_default_state_root(),
        logging_config._user_log_dir(),
        authorization_custody._standalone_host_control_root(),
    )

    journals = local_import._journal_dir()

    assert journals == machine.old()["journals"]
    assert before == (machine.old()["state"], machine.state_home_base / "exomem" / "logs",
                      machine.state_home_base / "exomem" / "standalone-host-control-v1")
    assert (
        state_paths.platform_default_state_root(),
        logging_config._user_log_dir(),
        authorization_custody._standalone_host_control_root(),
    ) == before
    assert not os.path.lexists(machine.state_home_base / "evermatter")


def test_an_old_state_home_that_is_a_link_moves_as_a_link_and_back(
    machine: Machine, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A state home kept on another disk through a link: the link is renamed, the data stays where it is."""
    elsewhere = tmp_path / "other-disk" / "exomem-state"
    (elsewhere / "state").mkdir(parents=True)
    (elsewhere / "state" / "marker").write_text("index data", encoding="utf-8")
    (machine.state_home_base / "exomem").symlink_to(elsewhere)

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()
    assert _readers()["state"] == machine.new()["state"]
    assert os.path.realpath(machine.new()["state"]) == str(elsewhere / "state")
    assert (machine.old()["state"] / "marker").read_text(encoding="utf-8") == "index data"

    assert cli.main(["move-state", "--undo"]) == 0
    assert _readers()["state"] == machine.old()["state"]
    assert os.readlink(machine.state_home_base / "exomem") == str(elsewhere)
    # The new path keeps the reverse link `--undo` leaves, which still resolves to the data.
    assert (machine.state_home_base / "evermatter").is_symlink()
    assert os.path.realpath(machine.state_home_base / "evermatter") == os.path.realpath(elsewhere)


def test_dry_run_lists_the_moves_and_the_service_action_and_changes_nothing(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_old_layout(machine)

    assert cli.main(["move-state", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Would move 2 location(s)" in out
    assert str(machine.old()["state"].parent) in out
    assert "service: none installed" in out
    assert _readers() == machine.old()


def test_it_refuses_and_shows_what_each_name_holds_when_both_exist(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_old_layout(machine)
    machine.new()["state"].mkdir(parents=True)

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert refusal.startswith("Nothing moved.")
    assert f"{machine.old()['state'].parent}: a folder with 5 entries" in refusal
    assert f"{machine.new()['state'].parent}: a folder with 1 entries" in refusal
    assert (machine.old()["state"] / "marker").exists()
    assert not machine.new()["config"].exists()


def test_a_link_that_cannot_be_made_rolls_every_location_back(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without its link an old path would reach nothing, so the second location's failure undoes the first."""
    _install_old_layout(machine)
    real_symlink, calls = os.symlink, []

    def symlink(target: str, link: str) -> None:
        calls.append(link)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        real_symlink(target, link)

    with monkeypatch.context() as patched:
        patched.setattr(os, "symlink", symlink)
        assert cli.main(["move-state"]) == 1
    report = capsys.readouterr().err
    assert report.startswith("Rolled back, nothing is moved:")
    assert "rolled back" in report and "FAILED" in report
    assert _readers() == machine.old()
    for name in (machine.state_home_base / "exomem", machine.home / ".exomem"):
        assert name.is_dir() and not name.is_symlink()
    assert not os.path.lexists(machine.state_home_base / "evermatter")
    assert (machine.old()["state"] / "marker").read_text(encoding="utf-8") == "index data"


def test_it_refuses_while_another_process_holds_a_lock_in_the_state_directory(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_old_layout(machine)
    lock = machine.old()["state"] / "mutation-locks" / "writer.lock"
    with lock.open("a+b") as held:
        held.write(b"\0")
        held.flush()
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        assert cli.main(["move-state"]) == 2
        assert str(lock) in capsys.readouterr().err
    assert _readers() == machine.old()


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="the process check reads /proc on Linux")
def test_it_refuses_while_a_process_works_inside_a_location(machine: Machine, capsys: pytest.CaptureFixture[str]) -> None:
    _install_old_layout(machine)
    worker = subprocess.Popen(["sleep", "60"], cwd=machine.old()["state"])
    try:
        assert cli.main(["move-state"]) == 2
        assert f"pid {worker.pid} (sleep)" in capsys.readouterr().err
    finally:
        worker.kill()
        worker.wait()
    assert _readers() == machine.old()


def test_readers_use_the_new_paths_on_a_fresh_machine(machine: Machine) -> None:
    assert _readers() == machine.new()


def test_the_windows_layout_moves_the_state_home_and_then_its_nested_journals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """platformdirs nests the journals under the product name twice; the machine-wide config folder never moves."""
    local = tmp_path / "AppData" / "Local"
    programdata = tmp_path / "ProgramData"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(programdata))
    monkeypatch.delenv("EVERMATTER_CONFIG_PATH", raising=False)
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")

    forward = {move.key: (move.found, move.src, move.dst) for move in state_move.plan()}
    undo = [move.key for move in state_move.plan(undo=True)]

    assert list(forward) == ["state-home", "journals:local-imports", "journals:cloud-imports"]
    assert forward["state-home"] == (local / "exomem", local / "exomem", local / "evermatter")
    assert forward["journals:local-imports"] == (
        local / "exomem" / "exomem" / "local-imports",
        local / "evermatter" / "exomem" / "local-imports",  # reached under the new name once the state home moved
        local / "evermatter" / "evermatter" / "local-imports",
    )
    assert undo == ["journals:cloud-imports", "journals:local-imports", "state-home"]
    # The machine-wide folder has its own installer decision: no move-state move touches it or the mode config it holds.
    assert mode.config_path() == programdata / "evermatter" / "config.json"
    assert not any(
        programdata == path or programdata in path.parents
        for move in (*state_move.plan(), *state_move.plan(undo=True))
        for path in (move.found, move.src, move.dst)
    )


def _load_hook(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "src" / "evermatter" / "_hooks" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIRROR_STATES = ["fresh", "old", "new", "both", "moved", "old-config-only", "undone-linked"]


def _build(machine: Machine, state: str) -> None:
    base = machine.state_home_base
    if state in ("old", "both"):
        (base / "exomem").mkdir()
    if state in ("new", "both", "moved"):
        (base / "evermatter").mkdir()
    if state == "moved":
        (base / "exomem").symlink_to("evermatter")
    if state == "undone-linked":
        # The layout `--undo` leaves for a state home that was itself a link: the name stays `exomem`.
        elsewhere = base / "elsewhere"
        elsewhere.mkdir()
        (base / "exomem").symlink_to(elsewhere)
        (base / "evermatter").symlink_to("exomem")
    if state == "old-config-only":
        (machine.home / ".exomem").mkdir()
        (machine.home / ".exomem" / "config.json").write_text("{}", encoding="utf-8")


@pytest.mark.parametrize("state", MIRROR_STATES)
def test_the_script_mirrors_pick_the_same_name_as_the_package(machine: Machine, state: str) -> None:
    """The service scripts and the hooks cannot import the package, so each repeats the name decision."""
    _build(machine, state)

    shell = subprocess.run(
        ["bash", "-c", '. "$1/_service-common.sh"; evermatter_state_home', "bash", str(ROOT / "scripts")],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    assert Path(shell) == machine_paths.resolved_state_home()
    for hook in ("evermatter_capture_nudge", "evermatter_retrieve_nudge"):
        assert _load_hook(hook)._config_path() == mode.config_path(), hook


@pytest.mark.skipif(PWSH is None, reason="pwsh is not available")
def test_the_powershell_mirror_picks_the_same_name_as_the_package(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """One pwsh run over every state; the Windows layout keeps its state home under LOCALAPPDATA."""
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    expected, rows = [], []
    for state in MIRROR_STATES:
        local = machine.home / state
        local.mkdir()
        _build(Machine(local, local), state)
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        expected.append(str(machine_paths.resolved_state_home()))
        rows.append(str(local))
    script = (
        f". '{ROOT / 'scripts' / '_service-common.ps1'}'\n"
        "foreach ($local in @(" + ", ".join(f"'{row}'" for row in rows) + ")) {\n"
        "    $env:LOCALAPPDATA = $local\n"
        "    Get-EvermatterStateHome\n"
        "}\n"
    )

    out = subprocess.run(
        [PWSH, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=300, check=True,
    ).stdout.split()

    assert out == expected


def _fake_systemctl(directory: Path, worker_file: Path, log: Path) -> Path:
    """A `systemctl` that keeps a worker process alive between `start` and `stop` and logs each call."""
    shim = directory / "systemctl"
    shim.write_text(
        f"""#!/bin/bash
echo "$*" >> '{log}'
pid="$(cat '{worker_file}' 2>/dev/null || echo 0)"
case "$*" in
  *" show "*) [[ "$pid" == 0 ]] && printf 'ActiveState=inactive\\nMainPID=0\\n' || printf 'ActiveState=active\\nMainPID=%s\\n' "$pid" ;;
  *" stop "*) kill "$pid" 2>/dev/null; while kill -0 "$pid" 2>/dev/null; do sleep 0.05; done; echo 0 > '{worker_file}' ;;
  *" start "*) setsid sleep 300 >/dev/null 2>&1 & echo $! > '{worker_file}' ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


def test_a_running_service_is_stopped_repinned_and_started_around_the_move(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The unit's pinned state root follows the data, and the service runs again whatever the move did."""
    _install_old_layout(machine)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true --port 59871\n", encoding="utf-8")
    worker_file, log = tmp_path / "worker.pid", tmp_path / "systemctl.log"
    # Detached, so init reaps it once killed: a zombie child of this process would look alive to the stop proof.
    worker_pid = int(
        subprocess.run(
            ["bash", "-c", "setsid sleep 300 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True, check=True
        ).stdout
    )
    worker_file.write_text(str(worker_pid), encoding="utf-8")
    shim = _fake_systemctl(tmp_path, worker_file, log)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    try:
        assert cli.main(["move-state"]) == 0
        out = capsys.readouterr().out
        calls = log.read_text(encoding="utf-8").splitlines()
        restarted = int(worker_file.read_text(encoding="utf-8"))
    finally:
        for pid in {worker_pid, int(worker_file.read_text(encoding="utf-8"))} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    stop, start = (next(i for i, call in enumerate(calls) if f" {verb} " in f" {call} ") for verb in ("stop", "start"))
    assert stop < start
    assert restarted not in (0, worker_pid)
    assert "service: started again" in out
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert _readers()["state"] == machine.new()["state"]


def test_undo_reverses_the_service_pin_and_stops_the_service_in_both_directions(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """After the forward move the pin names the new state root: undo rewrites it back and still stops the service."""
    _install_old_layout(machine)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    worker_pid = _spawn_worker()
    (tmp_path / "worker-exomem.pid").write_text(str(worker_pid), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    try:
        assert cli.main(["move-state"]) == 0
        capsys.readouterr()
        forward_calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()
        assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'

        assert cli.main(["move-state", "--undo"]) == 0
        capsys.readouterr()
        undo_calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()[len(forward_calls):]
        final_pid = int((tmp_path / "worker-exomem.pid").read_text(encoding="utf-8"))
    finally:
        running = int((tmp_path / "worker-exomem.pid").read_text(encoding="utf-8") or 0)
        for pid in {worker_pid, running} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    for calls in (forward_calls, undo_calls):
        stop = next(i for i, call in enumerate(calls) if call.split() == ["--user", "stop", "exomem"])
        start = next(i for i, call in enumerate(calls) if call.split() == ["--user", "start", "exomem"])
        assert stop < start
    assert final_pid not in (0, worker_pid)
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n'
    assert _readers()["state"] == machine.old()["state"]


def test_an_unreadable_service_setting_refuses_before_anything_moves(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A setting the command cannot read never counts as no setting: the service could start on an empty store."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")  # no EnvironmentFile line
    monkeypatch.setattr(state_move, "_unit_show", lambda service_id: {})  # no merged view needed here

    assert cli.main(["move-state"]) == 2
    assert "Could not read the service unit" in capsys.readouterr().err
    assert _readers() == machine.old()


def _fake_service_manager(directory: Path, log: Path) -> Path:
    """An `sc.exe` stand-in: the service state lives in a file and each call is logged."""
    sc = directory / "sc.exe"
    sc.write_text(
        f"""#!/bin/bash
echo "$*" >> '{log}'
verb="$1"; name="$2"; state_file='{directory}'/"sc-$name.state"
case "$verb" in
  query) [[ -f "$state_file" ]] && state="$(cat "$state_file")" || state=STOPPED
         [[ "$state" == RUNNING ]] && printf '        STATE              : 4  RUNNING\\n' || printf '        STATE              : 1  STOPPED\\n' ;;
  stop)  echo STOPPED > "$state_file" ;;
  start) echo RUNNING > "$state_file" ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    sc.chmod(sc.stat().st_mode | stat.S_IXUSR)
    return sc


def _fake_junction(monkeypatch: pytest.MonkeyPatch) -> None:
    """`CreateJunction` does not exist off Windows; a symlink stands in, like the tests' link reads."""
    monkeypatch.setattr(state_move, "_junction", lambda link, target: os.symlink(str(target), str(link)))


def test_the_windows_move_stops_repins_and_starts_the_service(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The managed service's `.env` pin follows the data; the junctions and %ProgramData% name are right."""
    local = machine.state_home_base
    programdata = tmp_path / "ProgramData"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(programdata))
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    old_home, new_home = local / "exomem", local / "evermatter"
    (old_home / "state").mkdir(parents=True)
    (old_home / "state" / "marker").write_text("index data", encoding="utf-8")
    for folder in machine_paths.JOURNAL_FOLDERS:
        (old_home / "exomem" / folder).mkdir(parents=True)
    (programdata / "exomem").mkdir(parents=True)
    (programdata / "exomem" / "config.json").write_text('{"mode": "quiet"}', encoding="utf-8")
    app_dir = tmp_path / "service-app"
    app_dir.mkdir()
    env_file = app_dir / ".env"
    env_file.write_text(
        f"EVERMATTER_VAULT_PATH={tmp_path / 'vault'}\nEVERMATTER_STATE_ROOT={old_home / 'state'}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(state_move, "_windows_service_names", lambda: ["exomem"])
    monkeypatch.setattr(
        state_move,
        "_windows_service_parameters",
        lambda name: {
            "exomem": {
                "Application": str(tmp_path / "venv" / "bin" / "python.exe"),
                "AppParameters": "-m exomem --transport streamable-http",
                "AppDirectory": str(app_dir),
            }
        }.get(name),
    )
    (tmp_path / "sc-exomem.state").write_text("RUNNING", encoding="utf-8")
    sc, log = _fake_service_manager(tmp_path, tmp_path / "sc.log"), tmp_path / "sc.log"
    _fake_junction(monkeypatch)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("sc.exe") == str(sc)  # the shim, never the real service manager

    assert cli.main(["move-state"]) == 0
    out = capsys.readouterr().out

    assert (new_home / "state" / "marker").read_text(encoding="utf-8") == "index data"
    assert (new_home / "evermatter" / "local-imports").is_dir()
    # The junction stand-in at the old state home reaches the moved data; ProgramData keeps its name.
    assert machine_paths.links_to(old_home, new_home)
    assert (programdata / "exomem" / "config.json").read_text(encoding="utf-8") == '{"mode": "quiet"}'
    assert not os.path.lexists(machine.home / ".exomem") and not os.path.lexists(machine.home / ".evermatter")
    # The .env pin is rewritten unquoted, the way python-dotenv and the PowerShell writer leave it.
    assert f"EVERMATTER_STATE_ROOT={new_home / 'state'}\n" in env_file.read_text(encoding="utf-8")
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls.index("stop exomem") < calls.index("start exomem")
    assert "service: exomem state root setting now" in out


def test_the_windows_dotenv_pin_rewrite_keeps_other_lines_and_stays_unquoted(tmp_path: Path) -> None:
    """python-dotenv reads the pin as written: a quoted rewrite or a lost line would break the service."""
    env = tmp_path / ".env"
    env.write_text(
        "EVERMATTER_VAULT_PATH=/vault\nEVERMATTER_STATE_ROOT=/old/exomem/state\n# kept comment\nOTHER=yes\n",
        encoding="utf-8",
    )
    binding = service_state_binding.read(env, "Windows")
    assert binding.existing == "/old/exomem/state"

    service_state_binding.write(binding, "/new/evermatter/state")

    assert env.read_text(encoding="utf-8") == (
        "EVERMATTER_VAULT_PATH=/vault\nEVERMATTER_STATE_ROOT=/new/evermatter/state\n# kept comment\nOTHER=yes\n"
    )
    assert service_state_binding.read(env, "Windows").existing == "/new/evermatter/state"


def test_the_windows_service_calls_and_state_code_parse() -> None:
    """sc.exe goes out as an argv list, and its STATE line is read by the numeric code, not the text."""
    assert state_move._sc_exe_argv("stop", "exomem") == ["sc.exe", "stop", "exomem"]
    assert state_move._sc_state("        STATE              : 4  RUNNING\n") is True
    assert state_move._sc_state("        STATE              : 2  START_PENDING\n") is True
    assert state_move._sc_state("        STATE              : 1  STOPPED\n") is False
    assert state_move._sc_state("SERVICE_NAME: exomem\n") is None
    assert state_move._sc_state("        STATE              :    RUNNING\n") is None


def _fake_systemctl_units(directory: Path, log: Path) -> Path:
    """A `systemctl` that keeps one worker per unit alive between `start` and `stop` and logs each call."""
    shim = directory / "systemctl"
    shim.write_text(
        f"""#!/bin/bash
echo "$*" >> '{log}'
unit=""; prev=""
for arg in "$@"; do case "$prev" in show|stop|start) unit="$arg" ;; esac; prev="$arg"; done
pid_file='{directory}'/"worker-$unit.pid"
pid="$(cat "$pid_file" 2>/dev/null || echo 0)"
case "$*" in
  *" show "*) [[ "$pid" == 0 ]] && printf 'ActiveState=inactive\\nMainPID=0\\n' || printf 'ActiveState=active\\nMainPID=%s\\n' "$pid" ;;
  *" stop "*) kill "$pid" 2>/dev/null; while kill -0 "$pid" 2>/dev/null; do sleep 0.05; done; echo 0 > "$pid_file" ;;
  *" start "*) setsid sleep 300 >/dev/null 2>&1 & echo $! > "$pid_file" ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


def _spawn_worker() -> int:
    """A detached `sleep` standing in for a service's worker; init reaps it once killed."""
    return int(
        subprocess.run(
            ["bash", "-c", "setsid sleep 300 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True, check=True
        ).stdout
    )


def _fake_systemd_analyze(directory: Path, unit_paths: list[Path]) -> Path:
    """A `systemd-analyze` that answers only `--user unit-paths` with the given load path."""
    shim = directory / "systemd-analyze"
    shim.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        f"paths = {[str(path) for path in unit_paths]!r}\n"
        "if sys.argv[1:] == ['--user', 'unit-paths']:\n"
        "    sys.stdout.write('\\n'.join(paths) + '\\n')\n"
        "    raise SystemExit(0)\n"
        "print('unsupported systemd-analyze call', file=sys.stderr)\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


def _systemctl_cat_only(directory: Path, outputs: dict[str, str]) -> Path:
    """A `systemctl` whose user bus cannot answer, except that `cat` prints the given merged unit text."""
    shim = directory / "systemctl"
    shim.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        f"outputs = {outputs!r}\n"
        "if 'cat' in sys.argv:\n"
        "    text = outputs.get(sys.argv[-1].removesuffix('.service'))\n"
        "    if text is not None:\n"
        "        sys.stdout.write(text)\n"
        "        raise SystemExit(0)\n"
        "print('Failed to connect to bus', file=sys.stderr)\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


def test_every_unit_that_uses_the_state_is_stopped_repinned_and_started(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second unit with its own EnvironmentFile pins the same store and moves with it, not just the default."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_one, env_two = tmp_path / "one.env", tmp_path / "two.env"
    env_one.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    env_two.write_text(f'EXOMEM_STATE_ROOT="{machine.old()["state"]}"\nOTHER_SETTING=kept\n', encoding="utf-8")
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_one}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    (unit_dir / "exomem-lease-coordinator.service").write_text(
        f"[Service]\nEnvironmentFile={env_two}\n"
        f"ExecStart=/venv/bin/python -m exomem.lease_coordinator --database {tmp_path}/leases.sqlite\n",
        encoding="utf-8",
    )
    worker_pids = {}
    for name in ("exomem", "exomem-lease-coordinator"):
        worker_pids[name] = _spawn_worker()
        (tmp_path / f"worker-{name}.pid").write_text(str(worker_pids[name]), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    restarted: dict[str, int] = {}
    try:
        assert cli.main(["move-state"]) == 0
        out = capsys.readouterr().out
        calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()
        restarted = {
            name: int((tmp_path / f"worker-{name}.pid").read_text(encoding="utf-8"))
            for name in worker_pids
        }
    finally:
        for pid in {*worker_pids.values(), *restarted.values()} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    for name in ("exomem", "exomem-lease-coordinator"):
        verbs = {verb: next(i for i, c in enumerate(calls) if c.split() == ["--user", verb, name]) for verb in ("stop", "start")}
        assert verbs["stop"] < verbs["start"], name
        assert restarted[name] not in (0, worker_pids[name]), name
    assert env_one.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert env_two.read_text(encoding="utf-8") == (
        f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\nOTHER_SETTING=kept\n'
    )
    assert out.count("service: started again") == 2


def test_a_unit_that_names_a_moving_path_where_it_cannot_be_rewritten_refuses(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An ExecStart path inside the state home can only be a stale name after the move: refuse and name it."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_file = tmp_path / "lease.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    database = machine.old()["state"] / "leases.sqlite"
    (unit_dir / "exomem-lease-coordinator.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\n"
        f"ExecStart=/venv/bin/python -m exomem.lease_coordinator --database {database}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(state_move, "_unit_show", lambda service_id: {})  # the unit file's own words suffice

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert refusal.startswith("Nothing moved.")
    assert "exomem-lease-coordinator" in refusal
    assert str(database) in refusal
    assert _readers() == machine.old()
    assert not os.path.lexists(machine.state_home_base / "evermatter")


def test_a_failed_pin_rewrite_rolls_the_move_back(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stale pin does not keep working through the link — secure opens refuse it — so the move is undone."""
    _install_old_layout(machine)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true\n", encoding="utf-8")
    # A `systemctl` that always reports a stopped unit keeps the service manager out of the test.
    shim = tmp_path / "systemctl"
    shim.write_text('#!/bin/bash\nprintf "ActiveState=inactive\\nMainPID=0\\n"\n', encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    def fail(binding: object, value: str) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(service_state_binding, "write", fail)

    assert cli.main(["move-state", "--service-stopped"]) == 1
    report = capsys.readouterr().err
    assert report.startswith("Rolled back, nothing is moved:")
    assert "could not set the exomem service's state root" in report
    assert _readers() == machine.old()
    for name in (machine.state_home_base / "exomem", machine.home / ".exomem"):
        assert name.is_dir() and not name.is_symlink()
    assert not os.path.lexists(machine.state_home_base / "evermatter")
    assert not os.path.lexists(machine.home / ".evermatter")
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n'


def test_a_failed_second_pin_write_restores_the_first(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pins change all together: a half-written set would strand a unit on a store that rolled back."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_one, env_two = tmp_path / "one.env", tmp_path / "two.env"
    env_one.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    env_two.write_text(f'EXOMEM_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    # `exomem2` sorts after `exomem.service`, so the first pin is already rewritten when the second fails.
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_one}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    (unit_dir / "exomem2.service").write_text(
        f"[Service]\nEnvironmentFile={env_two}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    shim = tmp_path / "systemctl"
    shim.write_text('#!/bin/bash\nprintf "ActiveState=inactive\\nMainPID=0\\n"\n', encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    real_write = service_state_binding.write

    def fail_second(binding: service_state_binding.Binding, value: str) -> None:
        if binding.path == env_two:
            raise OSError(13, "Permission denied")
        real_write(binding, value)

    monkeypatch.setattr(service_state_binding, "write", fail_second)

    assert cli.main(["move-state", "--service-stopped"]) == 1
    report = capsys.readouterr().err
    assert report.startswith("Rolled back, nothing is moved:")
    assert "could not set the exomem2 service's state root" in report
    assert "state root setting back on" in report  # the first pin's original bytes are put back
    assert _readers() == machine.old()
    assert env_one.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n'
    assert env_two.read_text(encoding="utf-8") == f'EXOMEM_STATE_ROOT="{machine.old()["state"]}"\n'
    for name in (machine.state_home_base / "exomem", machine.home / ".exomem"):
        assert name.is_dir() and not name.is_symlink()
    assert not os.path.lexists(machine.state_home_base / "evermatter")
    assert not os.path.lexists(machine.home / ".evermatter")


def test_a_unit_that_is_not_the_product_and_pins_nothing_is_left_alone(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A backup-style unit that wears the name but launches no product holds no pin: listed, never stopped."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    (unit_dir / "exomem-snapshots.service").write_text(
        "[Service]\nExecStart=/usr/bin/env bash /usr/local/bin/nightly-snapshot.sh\n", encoding="utf-8"
    )
    worker_pid = _spawn_worker()
    (tmp_path / "worker-exomem.pid").write_text(str(worker_pid), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    restarted = 0
    try:
        assert cli.main(["move-state"]) == 0
        out = capsys.readouterr().out
        calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()
        restarted = int((tmp_path / "worker-exomem.pid").read_text(encoding="utf-8"))
    finally:
        for pid in {worker_pid, restarted} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    # It is shown (the merged-environment read looks at every unit) but never stopped or started.
    assert all(call.split()[1:2] not in (["stop"], ["start"]) or "exomem-snapshots" not in call for call in calls)
    assert "service: exomem-snapshots is left alone" in out
    verbs = {verb: next(i for i, c in enumerate(calls) if c.split() == ["--user", verb, "exomem"]) for verb in ("stop", "start")}
    assert verbs["stop"] < verbs["start"]
    assert restarted not in (0, worker_pid)
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'


def test_a_running_product_unit_without_a_pin_is_stopped_and_started(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No pin means the state home itself is the store: it moves, so the unit stops and starts like a pinned one."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "watch-exomem.service").write_text(
        "[Service]\nExecStart=/venv/bin/python -m exomem.lease_coordinator --quiet\n", encoding="utf-8"
    )
    worker_pid = _spawn_worker()
    (tmp_path / "worker-watch-exomem.pid").write_text(str(worker_pid), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    restarted = 0
    try:
        assert cli.main(["move-state"]) == 0
        out = capsys.readouterr().out
        calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()
        restarted = int((tmp_path / "worker-watch-exomem.pid").read_text(encoding="utf-8"))
    finally:
        for pid in {worker_pid, restarted} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    verbs = {
        verb: next(i for i, c in enumerate(calls) if c.split() == ["--user", verb, "watch-exomem"])
        for verb in ("stop", "start")
    }
    assert verbs["stop"] < verbs["start"]
    assert restarted not in (0, worker_pid)
    assert "is left alone" not in out
    assert "started again (watch-exomem" in out


def test_a_pin_that_cannot_be_put_back_reports_partly_moved_and_stays_down(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stranded pin names a store the rollback emptied: the unit is not started and the report says so."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_one, env_two = tmp_path / "one.env", tmp_path / "two.env"
    env_one.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    env_two.write_text(f'EXOMEM_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    # `exomem2` sorts after `exomem.service`, so the first pin is already rewritten when the second fails.
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_one}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    (unit_dir / "exomem2.service").write_text(
        f"[Service]\nEnvironmentFile={env_two}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    worker_pids = {}
    for name in ("exomem", "exomem2"):
        worker_pids[name] = _spawn_worker()
        (tmp_path / f"worker-{name}.pid").write_text(str(worker_pids[name]), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager

    real_write = service_state_binding.write

    def fail_second(binding: service_state_binding.Binding, value: str) -> None:
        if binding.path == env_two:
            raise OSError(13, "Permission denied")
        real_write(binding, value)

    def fail_restore(binding: service_state_binding.Binding, original: bytes) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(service_state_binding, "write", fail_second)
    monkeypatch.setattr(service_state_binding, "restore", fail_restore)

    restarted: dict[str, int] = {}
    try:
        assert cli.main(["move-state"]) == 1
        report = capsys.readouterr().err
        calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()
        restarted = {
            name: int((tmp_path / f"worker-{name}.pid").read_text(encoding="utf-8")) for name in worker_pids
        }
    finally:
        for pid in {*worker_pids.values(), *restarted.values()} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    assert report.startswith("Partly moved:")
    assert "could not be put back" in report
    assert "was NOT started again" in report
    assert _readers() == machine.old()  # the renames still rolled back
    # The stranded pin keeps the rewrite that could not be undone; the untouched one still names the old store.
    assert env_one.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert env_two.read_text(encoding="utf-8") == f'EXOMEM_STATE_ROOT="{machine.old()["state"]}"\n'
    assert all(call.split() != ["--user", "start", "exomem"] for call in calls)
    verbs = {verb: next(i for i, c in enumerate(calls) if c.split() == ["--user", verb, "exomem2"]) for verb in ("stop", "start")}
    assert verbs["stop"] < verbs["start"]
    assert restarted["exomem2"] not in (0, worker_pids["exomem2"])


def test_the_windows_move_finds_a_service_by_what_it_runs_not_its_name(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A service called anything is found through the registry enumeration — the product check is on its arguments."""
    local = machine.state_home_base
    programdata = tmp_path / "ProgramData"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(programdata))
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    old_home, new_home = local / "exomem", local / "evermatter"
    (old_home / "state").mkdir(parents=True)
    (old_home / "state" / "marker").write_text("index data", encoding="utf-8")
    for folder in machine_paths.JOURNAL_FOLDERS:
        (old_home / "exomem" / folder).mkdir(parents=True)
    app_dir = tmp_path / "svc-app"
    app_dir.mkdir()
    env_file = app_dir / ".env"
    env_file.write_text(f"EVERMATTER_STATE_ROOT={old_home / 'state'}\n", encoding="utf-8")
    params = {
        "my-helper-svc": {
            "Application": str(tmp_path / "venv" / "bin" / "python.exe"),
            "AppParameters": "-m exomem --transport streamable-http",
            "AppDirectory": str(app_dir),
        },
        "print-thing": {
            "Application": "notepad.exe",
            "AppParameters": "--flag",
            "AppDirectory": str(tmp_path / "other-app"),
        },
        "plain-svc": None,
        # A Parameters key without an Application value is not NSSM: it earns no line at all.
        "not-really-nssm": {"AppDirectory": str(tmp_path / "other-app"), "Description": "something else"},
    }
    monkeypatch.setattr(state_move, "_windows_service_names", lambda: list(params))
    monkeypatch.setattr(state_move, "_windows_service_parameters", params.get)
    (tmp_path / "sc-my-helper-svc.state").write_text("RUNNING", encoding="utf-8")
    sc, log = _fake_service_manager(tmp_path, tmp_path / "sc.log"), tmp_path / "sc.log"
    _fake_junction(monkeypatch)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("sc.exe") == str(sc)  # the shim, never the real service manager

    assert cli.main(["move-state"]) == 0
    out = capsys.readouterr().out

    assert (new_home / "state" / "marker").read_text(encoding="utf-8") == "index data"
    assert f"EVERMATTER_STATE_ROOT={new_home / 'state'}\n" in env_file.read_text(encoding="utf-8")
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls.index("stop my-helper-svc") < calls.index("start my-helper-svc")
    assert all("print-thing" not in call and "plain-svc" not in call for call in calls)
    assert all("not-really-nssm" not in call for call in calls)
    assert "service: print-thing is left alone" in out
    assert "not-really-nssm" not in out
    assert "service: my-helper-svc state root setting now" in out


def test_undo_leaves_a_link_at_each_new_path_and_the_name_stays_old(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """The link `--undo` leaves at the `evermatter` path keeps a missed writer in the restored store."""
    _install_old_layout(machine)
    assert cli.main(["move-state"]) == 0
    capsys.readouterr()

    assert cli.main(["move-state", "--undo"]) == 0
    capsys.readouterr()

    for new_name, old_name in (
        (machine.state_home_base / "evermatter", machine.state_home_base / "exomem"),
        (machine.home / ".evermatter", machine.home / ".exomem"),
    ):
        assert new_name.is_symlink()
        assert os.path.realpath(new_name) == os.path.realpath(old_name)
        assert old_name.is_dir() and not old_name.is_symlink()
    # A link under the new name never flips the decision: the restored layout keeps the old name.
    assert machine_paths.resolved_state_home() == machine.state_home_base / "exomem"
    written = machine.new()["state"] / "late-writer"
    written.write_text("through the link", encoding="utf-8")
    assert (machine.old()["state"] / "late-writer").read_text(encoding="utf-8") == "through the link"


def test_the_name_decision_still_runs_when_no_home_directory_resolves(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Path.home()` raises when no home resolves; the state home alone still decides the name."""

    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", no_home)
    assert machine_paths.name() == machine_paths.NAME
    _install_old_layout(machine)
    assert machine_paths.name() == machine_paths.LEGACY_NAME
    assert state_paths.platform_default_state_root() == machine.old()["state"]


def test_it_refuses_when_systemd_can_neither_show_nor_cat_the_unit(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no merged systemd record the command refuses: a partial unit-file read is not evidence."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8")
    shim = tmp_path / "systemctl"
    shim.write_text("#!/bin/bash\necho 'Failed to connect to bus' >&2\nexit 1\n", encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "Could not read the merged unit for exomem" in refusal
    assert "systemctl --user cat failed" in refusal
    assert "Start the systemd user manager" in refusal
    assert _readers() == machine.old()


def test_the_cat_fallback_parses_the_merged_unit_and_an_environment_reset(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`systemctl cat` supplies unit and drop-ins in load order: an empty Environment= resets the pin."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/usr/bin/other\n", encoding="utf-8")
    pin = machine.old()["state"]
    cat_output = (
        "# /user-units/exomem.service\n"
        "[Service]\n"
        f"Environment=EVERMATTER_STATE_ROOT={pin}\n"
        "ExecStart=/venv/bin/exomem serve\n"
        "# /run/systemd/user/exomem.service.d/reset.conf\n"
        "[Service]\n"
        "Environment=\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "service: exomem is not running and stays stopped" in out
    assert "environment pins" not in out
    assert _readers() == machine.old()

    assert cli.main(["move-state", "--service-stopped"]) == 0
    capsys.readouterr()
    assert _readers() == machine.new()


def test_the_user_unit_search_path_falls_back_to_systemds_documented_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When `systemd-analyze` cannot answer, discovery uses systemd.unit(5)'s user load path in order."""
    home, config, runtime, data = (tmp_path / name for name in ("home", "config", "runtime", "data"))
    config_extra, data_extra = tmp_path / "config-extra", tmp_path / "data-extra"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(config_extra))
    monkeypatch.setenv("XDG_DATA_DIRS", str(data_extra))
    monkeypatch.delenv("SYSTEMD_UNIT_PATH", raising=False)

    assert state_move._user_unit_search_paths() == [
        config / "systemd" / "user.control",
        runtime / "systemd" / "user.control",
        runtime / "systemd" / "transient",
        runtime / "systemd" / "generator.early",
        config / "systemd" / "user",
        config_extra / "systemd" / "user",
        Path("/etc/systemd/user"),
        runtime / "systemd" / "user",
        Path("/run/systemd/user"),
        runtime / "systemd" / "generator",
        data / "systemd" / "user",
        data_extra / "systemd" / "user",
        Path("/usr/local/lib/systemd/user"),
        Path("/usr/lib/systemd/user"),
        runtime / "systemd" / "generator.late",
    ]


def test_systemd_unit_path_overrides_the_fallback_and_a_trailing_colon_appends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`SYSTEMD_UNIT_PATH` follows systemd.unit(5): replace the path, or append the usual path after a trailing colon."""
    one, two = tmp_path / "one", tmp_path / "two"
    monkeypatch.setenv("SYSTEMD_UNIT_PATH", f"{one}:{two}")

    assert state_move._fallback_user_unit_search_paths() == [one, two]

    monkeypatch.setenv("SYSTEMD_UNIT_PATH", f"{one}:")
    assert state_move._fallback_user_unit_search_paths()[0] == one
    assert len(state_move._fallback_user_unit_search_paths()) > 1


def test_units_are_discovered_across_the_user_unit_search_path(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A service unit outside the installer's config directory is still discovered when systemd's path includes it."""
    _install_old_layout(machine)
    config_units = tmp_path / "xdg-config" / "systemd" / "user"
    vendor_units = tmp_path / "vendor" / "systemd" / "user"
    vendor_units.mkdir(parents=True)
    outside_pin = tmp_path / "outside-state"
    env_file = tmp_path / "vendor.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{outside_pin}"\n', encoding="utf-8")
    unit_text = f"[Service]\nEnvironmentFile={env_file}\nExecStart=/venv/bin/exomem serve\n"
    (vendor_units / "vendor.service").write_text(unit_text, encoding="utf-8")
    _systemctl_cat_only(tmp_path, {"vendor": f"# /vendor-units/vendor.service\n{unit_text}"})
    _fake_systemd_analyze(tmp_path, [config_units, vendor_units])
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "service: vendor is left alone (its state root setting does not move)" in out
    assert "service: none installed" not in out
    assert _readers() == machine.old()


def test_a_vendor_unit_with_a_moving_pin_refuses_and_names_its_file(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A moving pin discovered in a vendor or system unit refuses there: the command cannot rewrite that unit file."""
    _install_old_layout(machine)
    config_units = tmp_path / "xdg-config" / "systemd" / "user"
    vendor_units = tmp_path / "vendor" / "systemd" / "user"
    vendor_units.mkdir(parents=True)
    env_file = tmp_path / "vendor.env"
    original = f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n'
    env_file.write_text(original, encoding="utf-8")
    unit = vendor_units / "vendor.service"
    unit_text = f"[Service]\nEnvironmentFile={env_file}\nExecStart=/venv/bin/exomem serve\n"
    unit.write_text(unit_text, encoding="utf-8")
    _systemctl_cat_only(tmp_path, {"vendor": f"# /vendor-units/vendor.service\n{unit_text}"})
    _fake_systemd_analyze(tmp_path, [config_units, vendor_units])
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "vendor" in refusal
    assert str(unit) in refusal
    assert "outside the user unit configuration directory" in refusal
    assert env_file.read_text(encoding="utf-8") == original
    assert _readers() == machine.old()


def test_a_continued_environment_line_exposes_the_pin_in_the_cat_fallback(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """systemd joins a continued directive before reading it, with comment lines inside the block ignored."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8")
    pin = machine.old()["state"]
    cat_output = (
        "# /user-units/exomem.service\n"
        "[Service]\n"
        "Environment=OTHER=1 \\\n"
        "# a comment inside the continuation\n"
        f"    EVERMATTER_STATE_ROOT={pin}\n"
        "ExecStart=/venv/bin/exomem serve\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "exomem" in refusal
    assert "environment pins the state root" in refusal
    assert str(pin) in refusal
    assert _readers() == machine.old()


def test_a_continued_execstart_line_still_identifies_the_product(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A module launch split onto a continuation line still counts as the product in the cat fallback."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "helper.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/usr/bin/other\n", encoding="utf-8")
    cat_output = (
        "# /user-units/helper.service\n"
        "[Service]\n"
        "ExecStart=/venv/bin/python \\\n"
        "    -m exomem serve\n"
    )
    _systemctl_cat_only(tmp_path, {"helper": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "service: helper is not running and stays stopped" in out
    assert "service: helper is left alone" not in out
    assert _readers() == machine.old()


def test_environment_values_expand_specifiers_before_the_pin_is_compared(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`%h` in a unit's `Environment=` expands before the state-root pin is compared with the move."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8")
    pin = machine.old()["state"]
    cat_output = (
        "# /user-units/exomem.service\n"
        "[Service]\n"
        "Environment=EVERMATTER_STATE_ROOT=%h/.local/state/exomem/state\n"
        "ExecStart=/venv/bin/exomem serve\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "environment pins the state root" in refusal
    assert str(pin) in refusal
    assert "%h" not in refusal
    assert _readers() == machine.old()


def test_execstart_values_expand_specifiers_before_moving_paths_are_compared(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`%h` in an `ExecStart=` argument expands before the moving-path scan reads it."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "helper.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/usr/bin/other\n", encoding="utf-8")
    cat_output = (
        "# /user-units/helper.service\n"
        "[Service]\n"
        "ExecStart=/opt/tool --state-dir=%h/.local/state/exomem/state\n"
    )
    _systemctl_cat_only(tmp_path, {"helper": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "helper" in refusal
    assert f"--state-dir={machine.old()['state']}" in refusal
    assert _readers() == machine.old()


def test_an_unsupported_execstart_specifier_refuses_with_the_unit(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A specifier this command cannot resolve in `ExecStart=` refuses loudly and names the unit."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "helper.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/usr/bin/other\n", encoding="utf-8")
    cat_output = (
        "# /user-units/helper.service\n"
        "[Service]\n"
        "ExecStart=/opt/tool --state-dir=%z/state\n"
    )
    _systemctl_cat_only(tmp_path, {"helper": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "unsupported systemd specifier %z" in refusal
    assert "ExecStart" in refusal
    assert "unit helper" in refusal
    assert _readers() == machine.old()


def test_a_drop_in_decides_what_the_unit_runs(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """systemd applies a drop-in's ExecStart over the unit file's: repointed at the product the unit
    moves with it; cleared of it, it is left alone — the unit file alone gets both wrong."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    (unit_dir / "repointed.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/usr/bin/other\n", encoding="utf-8"
    )
    drop_in = unit_dir / "repointed.service.d" / "run.conf"
    drop_in.parent.mkdir()
    drop_in.write_text("[Service]\nExecStart=\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8")
    cleared_env = tmp_path / "cleared.env"
    cleared_env.write_text("OTHER=yes\n", encoding="utf-8")
    (unit_dir / "cleared.service").write_text(
        f"[Service]\nEnvironmentFile={cleared_env}\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8"
    )
    drop_in = unit_dir / "cleared.service.d" / "run.conf"
    drop_in.parent.mkdir()
    # systemd: an empty `ExecStart=` clears the earlier values, and the next value is what runs.
    drop_in.write_text("[Service]\nExecStart=\nExecStart=/usr/bin/other\n", encoding="utf-8")
    repointed_cat = (
        "# /user-units/repointed.service\n"
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/usr/bin/other\n"
        "# /run/systemd/user/repointed.service.d/run.conf\n"
        "[Service]\nExecStart=\nExecStart=/venv/bin/exomem serve\n"
    )
    cleared_cat = (
        "# /user-units/cleared.service\n"
        f"[Service]\nEnvironmentFile={cleared_env}\nExecStart=/venv/bin/exomem serve\n"
        "# /run/systemd/user/cleared.service.d/run.conf\n"
        "[Service]\nExecStart=\nExecStart=/usr/bin/other\n"
    )
    _systemctl_cat_only(tmp_path, {"repointed": repointed_cat, "cleared": cleared_cat})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 0
    out = capsys.readouterr().out
    assert "repointed is left alone" not in out  # the drop-in's ExecStart makes it the product
    assert "service: cleared is left alone" in out
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert _readers() == machine.new()


def test_a_drop_in_pin_outside_the_move_is_reported_as_pinned_not_unset(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Under --service-stopped a drop-in's `Environment=` pin outside the moving locations is the
    unit's pin: the report must not claim the unit holds no state root setting."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8")
    drop_in = unit.with_name("exomem.service.d") / "pin.conf"
    drop_in.parent.mkdir()
    elsewhere = tmp_path / "elsewhere" / "state"
    drop_in.write_text(f"[Service]\nEnvironment=EVERMATTER_STATE_ROOT={elsewhere}\n", encoding="utf-8")
    cat_output = (
        "# /user-units/exomem.service\n"
        "[Service]\nExecStart=/venv/bin/exomem serve\n"
        "# /run/systemd/user/exomem.service.d/pin.conf\n"
        f"[Service]\nEnvironment=EVERMATTER_STATE_ROOT={elsewhere}\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "service: exomem is left alone (its state root setting does not move)" in out
    assert f"service: exomem state root setting {elsewhere} is not in a location that moves; it stays" in out
    assert "no state root setting" not in out
    assert "could not read what systemd runs" not in out
    assert _readers() == machine.old()


def test_a_leftover_config_write_temporary_does_not_block_the_move(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """An interrupted config write leaves its temporary beside the config; it is not a vault's tree."""
    _install_old_layout(machine)
    leftover = machine.old()["config"].with_name(durable_write.temporary_name(machine.old()["config"].name))
    leftover.write_text("{}", encoding="utf-8")

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()
    assert _readers() == machine.new()


def test_an_editor_backup_of_the_mode_config_moves_with_it(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """An editor's `config.json~` backup beside the config is the config's own, not a vault's tree."""
    _install_old_layout(machine)
    (machine.old()["config"].parent / "config.json~").write_text('{"mode": "quiet"}', encoding="utf-8")

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()
    assert _readers() == machine.new()
    assert (machine.new()["config"].parent / "config.json~").read_text(encoding="utf-8") == '{"mode": "quiet"}'


def test_a_config_backup_name_on_a_directory_does_not_move_with_the_config(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a regular editor-backup file is the config's own; a directory with that name may be vault data."""
    _install_old_layout(machine)
    (machine.home / ".exomem" / "config.json~").mkdir()

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert "config.json~" in refusal and "infrastructure tree" in refusal
    assert _readers() == machine.old()


def test_it_refuses_when_the_mode_config_directory_holds_more_than_the_config_file(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `~/.exomem` that holds anything but `config.json` may be a home-rooted vault's `.exomem` tree."""
    _install_old_layout(machine)
    (machine.home / ".exomem" / "schema").mkdir()  # a vault rooted at `~` keeps its schema dir here

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert ".exomem" in refusal and "infrastructure tree" in refusal
    assert _readers() == machine.old()
    assert not os.path.lexists(machine.state_home_base / "evermatter")


def test_a_state_root_pin_in_a_drop_in_refuses_and_names_the_unit(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A drop-in's `Environment=` pin is what the service uses: rewriting the env file leaves it stale."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_file = tmp_path / "service.env"
    env_file.write_text("OTHER=yes\n", encoding="utf-8")
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    pin = str(machine.old()["state"])
    # What systemd merges, drop-ins included: the pin lives in an Environment= the env file does not hold.
    monkeypatch.setattr(
        state_move,
        "_unit_show",
        lambda service_id: {
            "Environment": [f"EXOMEM_STATE_ROOT={pin} OTHER=yes"],
            "EnvironmentFiles": [str(env_file)],
            "ExecStart": ["{ path=/bin/true ; argv[]=/bin/true ; ignore_errors=no ; }"],
            "WorkingDirectory": [""],
        },
    )

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert refusal.startswith("Nothing moved.")
    assert "exomem" in refusal and "drop-in" in refusal and pin in refusal
    assert _readers() == machine.old()


def test_the_kb_console_script_and_kb_mcp_module_count_as_the_product(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`kb` (a console script) and `-m kb_mcp` (the legacy module) are the product: their units move too."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    kb_env, mcp_env = tmp_path / "kb.env", tmp_path / "mcp.env"
    kb_env.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    mcp_env.write_text(f'EXOMEM_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    (unit_dir / "kb-tool.service").write_text(
        f"[Service]\nEnvironmentFile={kb_env}\nExecStart=/venv/bin/kb serve\n", encoding="utf-8"
    )
    (unit_dir / "legacy-mcp.service").write_text(
        f"[Service]\nEnvironmentFile={mcp_env}\nExecStart=/venv/bin/python -m kb_mcp\n", encoding="utf-8"
    )
    worker_pids = {}
    for name in ("kb-tool", "legacy-mcp"):
        worker_pids[name] = _spawn_worker()
        (tmp_path / f"worker-{name}.pid").write_text(str(worker_pids[name]), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    restarted: dict[str, int] = {}
    try:
        assert cli.main(["move-state"]) == 0
        calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()
        restarted = {
            name: int((tmp_path / f"worker-{name}.pid").read_text(encoding="utf-8"))
            for name in worker_pids
        }
    finally:
        for pid in {*worker_pids.values(), *restarted.values()} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    for name in ("kb-tool", "legacy-mcp"):
        verbs = {verb: next(i for i, c in enumerate(calls) if c.split() == ["--user", verb, name]) for verb in ("stop", "start")}
        assert verbs["stop"] < verbs["start"], name
        assert restarted[name] not in (0, worker_pids[name]), name
    assert kb_env.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert mcp_env.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'


def test_a_dev_tool_pointed_at_a_checkout_named_exomem_is_not_the_product(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only argv[0]'s basename or `-m` count: `git -C <checkout>` handed a path named exomem is a tool."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "exomem-dev-checks.service").write_text(
        "[Service]\nExecStart=/usr/bin/git -C /src/exomem status --short\n", encoding="utf-8"
    )
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager

    assert cli.main(["move-state"]) == 0
    out = capsys.readouterr().out
    calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()

    assert "service: exomem-dev-checks is left alone" in out
    assert all(call.split()[1:2] not in (["stop"], ["start"]) for call in calls)


def test_a_unit_that_does_not_stay_up_after_the_start_fails_the_move(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A service that dies right after `start` is not 'started again': the run reports it and exits 1."""
    _install_old_layout(machine)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    worker_pid = _spawn_worker()
    worker_file = tmp_path / "worker.pid"
    worker_file.write_text(str(worker_pid), encoding="utf-8")
    # `start` never brings the worker up: `show` keeps reporting inactive, like a unit that crashes out.
    shim = tmp_path / "systemctl"
    shim.write_text(
        f"""#!/bin/bash
pid="$(cat '{worker_file}' 2>/dev/null || echo 0)"
case "$*" in
  *" show "*) [[ "$pid" == 0 ]] && printf 'ActiveState=inactive\\nMainPID=0\\n' || printf 'ActiveState=active\\nMainPID=%s\\n' "$pid" ;;
  *" stop "*) kill "$pid" 2>/dev/null; while kill -0 "$pid" 2>/dev/null; do sleep 0.05; done; echo 0 > '{worker_file}' ;;
  *" start "*) : ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(state_move, "_START_STABLE_SECONDS", 0.05)
    monkeypatch.setattr(state_move, "_START_DEADLINE_SECONDS", 0.3)
    try:
        assert cli.main(["move-state"]) == 1
        report = capsys.readouterr().out
    finally:
        try:
            os.kill(worker_pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass

    assert "did NOT start again" in report and "did not stay up" in report
    assert _readers() == machine.new()  # the move itself landed; only the restart failed


def test_sc_output_it_cannot_parse_is_an_unknown_state_and_refuses(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `sc query` answer with no numeric STATE code is an unknown state: refuse before anything moves."""
    local = machine.state_home_base
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    old_home = local / "exomem"
    (old_home / "state").mkdir(parents=True)
    app_dir = tmp_path / "service-app"
    app_dir.mkdir()
    env_file = app_dir / ".env"
    env_file.write_text(f"EVERMATTER_STATE_ROOT={old_home / 'state'}\n", encoding="utf-8")
    monkeypatch.setattr(state_move, "_windows_service_names", lambda: ["exomem"])
    monkeypatch.setattr(
        state_move,
        "_windows_service_parameters",
        lambda name: {
            "Application": str(tmp_path / "venv" / "bin" / "python.exe"),
            "AppParameters": "-m exomem",
            "AppDirectory": str(app_dir),
        },
    )
    sc = tmp_path / "sc.exe"
    sc.write_text('#!/bin/bash\nprintf "[SC] EnumQueryServicesStatus:OpenService FAILED\\n"\nexit 0\n', encoding="utf-8")
    sc.chmod(sc.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("sc.exe") == str(sc)  # the shim, never the real service manager

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert "Could not read whether the service exomem runs" in refusal
    assert _readers()["state"] == machine.old()["state"]
    assert not os.path.lexists(local / "evermatter")


def test_a_registry_only_pin_is_written_into_the_env(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pin only in NSSM's AppEnvironmentExtra is effective until `.env` holds one: the move writes it."""
    local = machine.state_home_base
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    old_home, new_home = local / "exomem", local / "evermatter"
    (old_home / "state").mkdir(parents=True)
    for folder in machine_paths.JOURNAL_FOLDERS:
        (old_home / "exomem" / folder).mkdir(parents=True)
    app_dir = tmp_path / "svc-app"
    app_dir.mkdir()  # no .env yet: the pin lives only in the registry's extra environment
    monkeypatch.setattr(state_move, "_windows_service_names", lambda: ["legacy-kb"])
    monkeypatch.setattr(
        state_move,
        "_windows_service_parameters",
        lambda name: {
            "Application": str(tmp_path / "venv" / "bin" / "python.exe"),
            "AppParameters": "-m kb_mcp",
            "AppDirectory": str(app_dir),
            "AppEnvironmentExtra": f"EVERMATTER_STATE_ROOT={old_home / 'state'}\nOTHER=yes",
        },
    )
    (tmp_path / "sc-legacy-kb.state").write_text("RUNNING", encoding="utf-8")
    sc, log = _fake_service_manager(tmp_path, tmp_path / "sc.log"), tmp_path / "sc.log"
    _fake_junction(monkeypatch)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("sc.exe") == str(sc)  # the shim, never the real service manager

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()

    env = (app_dir / ".env").read_text(encoding="utf-8")
    assert f"EVERMATTER_STATE_ROOT={new_home / 'state'}\n" in env
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls.index("stop legacy-kb") < calls.index("start legacy-kb")


def test_a_pinless_windows_service_runs_as_local_system_and_is_left_alone(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No `.env` pin and no AppEnvironmentExtra pin: a LocalSystem service does not follow this user's store."""
    local = machine.state_home_base
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    old_home = local / "exomem"
    (old_home / "state").mkdir(parents=True)
    for folder in machine_paths.JOURNAL_FOLDERS:
        (old_home / "exomem" / folder).mkdir(parents=True)
    monkeypatch.setattr(state_move, "_windows_service_names", lambda: ["watcher-svc"])
    monkeypatch.setattr(
        state_move,
        "_windows_service_parameters",
        lambda name: {
            "Application": str(tmp_path / "venv" / "bin" / "python.exe"),
            "AppParameters": "-m exomem --watch",
            "AppDirectory": str(tmp_path / "svc-app"),
        },
    )
    sc, log = _fake_service_manager(tmp_path, tmp_path / "sc.log"), tmp_path / "sc.log"
    _fake_junction(monkeypatch)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("sc.exe") == str(sc)  # the shim, never the real service manager

    assert cli.main(["move-state"]) == 0
    out = capsys.readouterr().out

    assert "service: watcher-svc is left alone" in out and "LocalSystem" in out
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    assert all("watcher-svc" not in call for call in calls)  # never queried, stopped or started
    assert (local / "evermatter" / "state").is_dir()


def test_a_unit_stuck_on_a_restart_delay_never_counts_as_started(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`ActiveState=activating` with `auto-restart` and no pid is a crash loop between tries, not 'started again'."""
    _install_old_layout(machine)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    # `show` reports `active` before the move and `activating`/`auto-restart` with no pid after the start.
    state_file = tmp_path / "exomem.state"
    state_file.write_text("active", encoding="utf-8")
    shim = tmp_path / "systemctl"
    shim.write_text(
        f"""#!/bin/bash
state="$(cat '{state_file}' 2>/dev/null || echo inactive)"
case "$*" in
  *" show "*) printf 'ActiveState=%s\\nMainPID=0\\nSubState=auto-restart\\n' "$state" ;;
  *" stop "*) echo inactive > '{state_file}' ;;
  *" start "*) echo activating > '{state_file}' ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    monkeypatch.setattr(state_move, "_START_STABLE_SECONDS", 0.05)
    monkeypatch.setattr(state_move, "_START_DEADLINE_SECONDS", 0.3)

    assert cli.main(["move-state"]) == 1
    report = capsys.readouterr().out

    assert "did NOT start again" in report and "did not stay up" in report
    assert _readers() == machine.new()  # the move itself landed; only the restart failed


def test_an_environment_file_wildcard_reads_each_match_in_order(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """systemd expands an EnvironmentFile wildcard: its matches apply sorted, so the later pin is the service's."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_dir = tmp_path / "service.env.d"
    env_dir.mkdir()
    elsewhere = tmp_path / "elsewhere" / "state"
    early = env_dir / "10.env"
    later = env_dir / "20.env"
    early.write_text(f"EVERMATTER_STATE_ROOT={elsewhere}\n", encoding="utf-8")
    later.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_dir}/*.env\nExecStart=/bin/true\n", encoding="utf-8"
    )
    monkeypatch.setattr(state_move, "_unit_show", lambda service_id: {})
    monkeypatch.setattr(state_move, "_service_state", lambda service_id, platform: (False, 0))

    assert cli.main(["move-state", "--service-stopped"]) == 0
    capsys.readouterr()

    assert early.read_text(encoding="utf-8") == f"EVERMATTER_STATE_ROOT={elsewhere}\n"
    assert later.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert _readers() == machine.new()


def test_the_env_file_pin_wins_over_a_different_environment_pin(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """systemd's `EnvironmentFile=` overrides `Environment=`: the file's pin is the one the service uses."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_file = tmp_path / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/bin/true\n", encoding="utf-8"
    )
    # The merged `Environment=` pins another path entirely; at run time the env file wins, so the unit's store moves.
    monkeypatch.setattr(
        state_move,
        "_unit_show",
        lambda service_id: {
            "Environment": [f"EXOMEM_STATE_ROOT={tmp_path / 'elsewhere' / 'state'}"],
            "EnvironmentFiles": [f"{env_file} (ignore_errors=no)"],
            "ExecStart": ["{ path=/bin/true ; argv[]=/bin/true ; }"],
        },
    )
    worker_pid = _spawn_worker()
    (tmp_path / "worker-exomem.pid").write_text(str(worker_pid), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    restarted = 0
    try:
        assert cli.main(["move-state"]) == 0
        out = capsys.readouterr().out
        calls = (tmp_path / "systemctl.log").read_text(encoding="utf-8").splitlines()
        restarted = int((tmp_path / "worker-exomem.pid").read_text(encoding="utf-8"))
    finally:
        for pid in {worker_pid, restarted} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    # The file pin moves, so the service is stopped for it — the stale `Environment=` pin never decides.
    verbs = {
        verb: next(i for i, c in enumerate(calls) if c.split() == ["--user", verb, "exomem"])
        for verb in ("stop", "start")
    }
    assert verbs["stop"] < verbs["start"]
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert "is left alone" not in out


def test_an_unrelated_unit_with_an_unreadable_env_file_is_left_alone(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A foreign unit's unreadable env file proves nothing: it is left alone, and the report says so."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_dir = tmp_path / "syncthing.env"
    env_dir.mkdir()  # a directory fails any read, like an env file nobody can read
    (unit_dir / "syncthing.service").write_text(
        f"[Service]\nEnvironmentFile={env_dir}\nExecStart=/usr/bin/syncthing serve\n", encoding="utf-8"
    )
    monkeypatch.setattr(state_move, "_unit_show", lambda service_id: {})  # the merged view adds nothing

    assert cli.main(["move-state"]) == 0
    out = capsys.readouterr().out
    assert "service: syncthing is left alone" in out and str(env_dir) in out
    assert _readers() == machine.new()


def test_a_dash_prefixed_missing_environment_file_is_reported_as_skipped(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`-` marks ignore-errors: systemd skips an absent EnvironmentFile, and the report says that."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    absent = tmp_path / "absent.env"
    (unit_dir / "syncthing.service").write_text(
        f"[Service]\nEnvironmentFile=-{absent}\nExecStart=/usr/bin/syncthing serve\n", encoding="utf-8"
    )
    monkeypatch.setattr(state_move, "_unit_show", lambda service_id: {})  # the merged view adds nothing

    assert cli.main(["move-state"]) == 0
    out = capsys.readouterr().out
    assert "service: syncthing is left alone" in out
    assert f"{absent} is absent and skipped" in out
    assert "could not read" not in out
    assert _readers() == machine.new()


def test_the_supported_user_manager_specifiers_expand_with_their_xdg_meanings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The closed specifier set follows systemd.unit(5): XDG paths, runtime, user name, uid, home and `%`."""
    home = tmp_path / "home"
    state, config, cache, runtime = tmp_path / "state", tmp_path / "config", tmp_path / "cache", tmp_path / "runtime"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("USER", "not-the-account")

    expanded = state_move._expand_unit_specifiers("%h|%S|%E|%C|%L|%t|%u|%U|%%", unit="example")

    account = pwd.getpwuid(os.getuid()).pw_name
    assert expanded == f"{home}|{state}|{config}|{cache}|{state / 'log'}|{runtime}|{account}|{os.getuid()}|%"


def test_the_xdg_specifiers_fall_back_to_their_default_locations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without XDG variables, `%S`, `%E`, `%C` and `%L` use the user's default basedir locations."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)

    expanded = state_move._expand_unit_specifiers("%S|%E|%C|%L")

    state = home / ".local" / "state"
    assert expanded == f"{state}|{home / '.config'}|{home / '.cache'}|{state / 'log'}"


def test_an_unsupported_numeric_specifier_is_named_in_the_refusal() -> None:
    """Digits belong to systemd's closed specifier grammar too, so an unknown one is named rather than misread."""

    with pytest.raises(service_state_binding.BindingError, match="unsupported systemd specifier %1"):
        state_move._expand_unit_specifiers("%1/state", unit="helper")


def test_the_runtime_directory_specifier_refuses_when_it_has_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`%t` has no fallback in a user manager, so an unset runtime directory is a loud refusal."""
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)

    with pytest.raises(service_state_binding.BindingError, match="systemd specifier %t.*unit helper"):
        state_move._expand_unit_specifiers("%t/state", unit="helper")


def test_the_state_home_specifier_expands_before_the_pin_is_compared(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`%S` in `Environment=` expands to the user state home before the pin is compared with the move."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8")
    pin = machine.old()["state"]
    cat_output = (
        "# /user-units/exomem.service\n"
        "[Service]\n"
        "Environment=EVERMATTER_STATE_ROOT=%S/exomem/state\n"
        "ExecStart=/venv/bin/exomem serve\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "environment pins the state root" in refusal
    assert str(pin) in refusal
    assert _readers() == machine.old()


def test_systemctl_show_environment_file_paths_keep_a_literal_percent(tmp_path: Path) -> None:
    """systemd has already expanded specifiers in the `show` view: `%h` there is a filename, not a specifier."""
    literal = tmp_path / "literal%h.env"
    entries = state_move._env_file_entries({"EnvironmentFiles": [f"{literal} (ignore_errors=no)"]}, "")

    assert entries == [(literal, False)]


def test_an_unsupported_environment_file_specifier_refuses(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A specifier this command cannot resolve is never passed through: the unit refuses with the fix to make."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8")
    cat_output = (
        "# /user-units/exomem.service\n"
        "[Service]\nEnvironmentFile=%z/service.env\nExecStart=/venv/bin/exomem serve\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 2
    refusal = capsys.readouterr().err
    assert "unsupported systemd specifier %z" in refusal
    assert "write the path without it" in refusal
    assert _readers() == machine.old()


def test_an_environment_file_path_expands_the_home_specifier(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """systemd expands `%h` in an EnvironmentFile path to the unit owner's home: the pin there counts."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_file = machine.home / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    (unit_dir / "exomem.service").write_text(
        "[Service]\nEnvironmentFile=%h/service.env\nExecStart=/venv/bin/exomem serve\n", encoding="utf-8"
    )
    cat_output = (
        "# /user-units/exomem.service\n"
        "[Service]\nEnvironmentFile=%h/service.env\nExecStart=/venv/bin/exomem serve\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 0
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert _readers() == machine.new()


def test_an_earlier_environment_files_pin_is_rewritten_when_a_later_one_is_silent(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """systemd applies each EnvironmentFile in order, later values overriding: a pin in the first of
    two files is the service's pin and is the one rewritten — reading only the last file misses it."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    first, second = tmp_path / "first.env", tmp_path / "second.env"
    first.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    second.write_text("OTHER=yes\n", encoding="utf-8")
    (unit_dir / "exomem.service").write_text(
        f"[Service]\nEnvironmentFile={first}\nEnvironmentFile={second}\nExecStart=/bin/true\n",
        encoding="utf-8",
    )
    cat_output = (
        "# /user-units/exomem.service\n"
        f"[Service]\nEnvironmentFile={first}\nEnvironmentFile={second}\nExecStart=/bin/true\n"
    )
    _systemctl_cat_only(tmp_path, {"exomem": cat_output})
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["move-state", "--service-stopped"]) == 0
    out = capsys.readouterr().out
    assert f"service: exomem state root setting now {machine.new()['state']}" in out
    assert first.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert second.read_text(encoding="utf-8") == "OTHER=yes\n"
    assert _readers() == machine.new()


def test_the_product_names_come_from_the_installed_distribution(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Console scripts are read from the distribution: `kb` and `kb_mcp` count; `kb-mcp` counts only while an installed entry point defines it."""
    names = state_move._product_entry_names()
    assert {"evermatter", "exomem", "kb", "kb_mcp"} <= set(names)
    assert "kb-mcp" not in names

    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    env_file = tmp_path / "legacy.env"
    env_file.write_text("OTHER=yes\n", encoding="utf-8")
    (unit_dir / "legacy-kb.service").write_text(
        f"[Service]\nEnvironmentFile={env_file}\nExecStart=/venv/bin/kb-mcp serve\n", encoding="utf-8"
    )
    monkeypatch.setattr(state_move, "_unit_show", lambda service_id: {})

    assert cli.main(["move-state"]) == 0
    out = capsys.readouterr().out
    assert "service: legacy-kb is left alone" in out
    assert _readers() == machine.new()


def test_nssm_app_parameters_split_like_a_windows_command_line() -> None:
    """`AppParameters` is one command line: a quoted path with spaces stays a single argument."""
    split = state_move._windows_args
    assert split('--database "state store\\leases.sqlite" --quiet') == [
        "--database",
        "state store\\leases.sqlite",
        "--quiet",
    ]
    assert split("-m kb_mcp") == ["-m", "kb_mcp"]
    assert split('"a path" "b"') == ["a path", "b"]
    assert split('say \\"hi\\"') == ["say", '"hi"']
    assert split("trail\\") == ["trail\\"]
    assert split("") == []


def test_a_quoted_service_parameter_path_with_spaces_that_moves_refuses(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Split on whitespace, a quoted log path under a profile folder with a space escapes the moving-path check."""
    local = tmp_path / "App Data" / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    old_home = local / "exomem"
    (old_home / "state").mkdir(parents=True)
    app_dir = tmp_path / "svc-app"
    app_dir.mkdir()
    (app_dir / ".env").write_text(f"EVERMATTER_STATE_ROOT={old_home / 'state'}\n", encoding="utf-8")
    log_file = old_home / "logs" / "server.log"
    monkeypatch.setattr(state_move, "_windows_service_names", lambda: ["exomem"])
    monkeypatch.setattr(
        state_move,
        "_windows_service_parameters",
        lambda name: {
            "Application": str(tmp_path / "venv" / "bin" / "python.exe"),
            "AppParameters": f'-m exomem --log-file "{log_file}"',
            "AppDirectory": str(app_dir),
        },
    )
    (tmp_path / "sc-exomem.state").write_text("RUNNING", encoding="utf-8")
    sc = _fake_service_manager(tmp_path, tmp_path / "sc.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("sc.exe") == str(sc)  # the shim, never the real service manager

    assert cli.main(["move-state", "--dry-run"]) == 2
    refusal = capsys.readouterr().err
    assert f"{log_file} (service parameter) names a path that moves" in refusal


def test_an_environment_file_under_a_path_with_spaces_is_read(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`EnvironmentFiles=` marks each entry with ` (ignore_errors=...)`: a space in the path is not a cut."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    spaced = tmp_path / "dir with space"
    spaced.mkdir()
    env_file = spaced / "service.env"
    env_file.write_text(f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n', encoding="utf-8")
    # A drop-in provides the env file, so only the merged EnvironmentFiles names it.
    (unit_dir / "exomem.service").write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")
    monkeypatch.setattr(
        state_move,
        "_unit_show",
        lambda service_id: {
            "EnvironmentFiles": [f"{env_file} (ignore_errors=no)"],
            "ExecStart": ["{ path=/bin/true ; argv[]=/bin/true ; }"],
        },
    )
    worker_pid = _spawn_worker()
    (tmp_path / "worker-exomem.pid").write_text(str(worker_pid), encoding="utf-8")
    shim = _fake_systemctl_units(tmp_path, tmp_path / "systemctl.log")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("systemctl") == str(shim)  # the shim, never the real service manager
    restarted = 0
    try:
        assert cli.main(["move-state"]) == 0
        restarted = int((tmp_path / "worker-exomem.pid").read_text(encoding="utf-8"))
    finally:
        for pid in {worker_pid, restarted} - {0}:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass

    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.new()["state"]}"\n'
    assert restarted not in (0, worker_pid)


def test_a_unit_with_only_an_environment_pin_refuses_once(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The env-pin refusal already says it all: having no EnvironmentFile adds no second line."""
    _install_old_layout(machine)
    unit_dir = tmp_path / "xdg-config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "custom-pin.service").write_text("[Service]\nExecStart=/usr/bin/other\n", encoding="utf-8")
    pin = str(machine.old()["state"])
    monkeypatch.setattr(
        state_move,
        "_unit_show",
        lambda service_id: {
            "Environment": [f"EXOMEM_STATE_ROOT={pin}"],
            "ExecStart": ["{ path=/usr/bin/other ; argv[]=/usr/bin/other ; }"],
        },
    )

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert refusal.startswith("Nothing moved.")
    lines = [line for line in refusal.splitlines() if "custom-pin" in line]
    assert len(lines) == 1 and "environment pins" in lines[0]
    assert _readers() == machine.old()


def test_a_loaded_launchd_job_with_no_pid_is_reloaded_onto_the_moved_state_root(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A loaded KeepAlive job without a pid has crashed and launchd restarts it from the environment it
    loaded, so the move boots it out and loads the rewritten plist instead of leaving the old pin live."""
    monkeypatch.setattr(machine_paths, "system", lambda: "macos")
    monkeypatch.setattr(state_move, "_users", lambda moves: [])
    _install_old_layout(machine)
    agents = machine.home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / "com.exomem.test.plist"
    plist.write_bytes(
        plistlib.dumps(
            {
                "Label": "com.exomem.test",
                "ProgramArguments": ["/venv/bin/exomem", "--serve"],
                "EnvironmentVariables": {"EVERMATTER_STATE_ROOT": str(machine.old()["state"])},
                "KeepAlive": True,
            }
        )
    )
    log = tmp_path / "launchctl.log"
    loaded = tmp_path / "loaded"
    started = tmp_path / "started"
    loaded.touch()  # loaded, crashed: launchd shows the job with no pid
    launchctl = tmp_path / "launchctl"
    launchctl.write_text(
        f"""#!/bin/bash
echo "$*" >> '{log}'
case "$*" in
  bootout\\ *) rm -f '{loaded}' ;;
  bootstrap\\ *) touch '{loaded}' '{started}' ;;
  print\\ *)
    [ -e '{loaded}' ] || exit 113
    if [ -e '{started}' ]; then printf '%s\\n' 'com.exomem.test = {{' ' pid = 4242' '}}'
    else printf '%s\\n' 'com.exomem.test = {{' ' state = not running' '}}'; fi ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    launchctl.chmod(launchctl.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(state_move, "_START_STABLE_SECONDS", 0.0)
    assert shutil.which("launchctl") == str(launchctl)  # the shim, never the real service manager

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()

    actions = [call.split()[0] for call in log.read_text(encoding="utf-8").splitlines() if not call.startswith("print ")]
    assert actions == ["bootout", "bootstrap", "kickstart"]
    payload = plistlib.loads(plist.read_bytes())
    assert payload["EnvironmentVariables"]["EVERMATTER_STATE_ROOT"] == str(machine.new()["state"])


def _helper_folder(machine: Machine) -> dict[str, str]:
    """What the Cloud upload and download helper keeps under the new name, before any move."""
    folder = machine.home / ".evermatter"
    (folder / "originals").mkdir(parents=True, mode=0o700)
    (folder / "downloads").mkdir(mode=0o700)
    files = {
        "upload-block-a1b2.sh": "#!/bin/sh\n",
        "upload-block-a1b2.sh.4242": "a partial copy",
        "originals/0f": "downloaded bytes",
        "downloads/report.pdf": "an earlier release's download",
    }
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return files


def _kept(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        assert (folder / name).read_text(encoding="utf-8") == text


def test_the_helpers_own_folder_under_the_new_name_does_not_block_the_move(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """The Cloud upload helper makes `~/.evermatter` on a machine that still runs from `~/.exomem`."""
    _install_old_layout(machine)
    files = _helper_folder(machine)

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()
    assert _readers() == machine.new()
    assert mode.config_path().read_text(encoding="utf-8") == '{"mode": "quiet"}'
    _kept(machine.home / ".evermatter", files)
    assert machine_paths.links_to(machine.home / ".exomem", machine.home / ".evermatter")


def test_undo_and_a_second_move_keep_the_helpers_files(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """A helper may add its files after a move; that stops neither the way back nor the next move."""
    _install_old_layout(machine)
    assert cli.main(["move-state"]) == 0
    files = _helper_folder(machine)

    assert cli.main(["move-state", "--undo"]) == 0
    assert _readers() == machine.old()
    _kept(machine.home / ".evermatter", files)
    assert cli.main(["move-state"]) == 0
    capsys.readouterr()
    assert _readers() == machine.new()
    _kept(machine.home / ".evermatter", files)


@pytest.mark.parametrize("name", ["config.json", "notes.txt"])
def test_anything_but_the_helpers_files_under_the_new_name_still_conflicts(
    machine: Machine, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    _install_old_layout(machine)
    files = _helper_folder(machine)
    (machine.home / ".evermatter" / name).write_text('{"mode": "normal"}', encoding="utf-8")

    assert cli.main(["move-state"]) == 2
    assert "Keep the one you need" in capsys.readouterr().err
    assert _readers() == machine.old()
    _kept(machine.home / ".evermatter", files)
    assert not (machine.home / ".exomem" / "originals").exists()


def test_a_helper_file_name_in_both_folders_still_conflicts(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_old_layout(machine)
    files = _helper_folder(machine)
    (machine.home / ".exomem" / "originals").mkdir()

    assert cli.main(["move-state"]) == 2
    assert "Keep the one you need" in capsys.readouterr().err
    assert _readers() == machine.old()
    _kept(machine.home / ".evermatter", files)


def test_a_move_that_is_put_back_returns_the_helpers_files_to_the_new_name(machine: Machine) -> None:
    _install_old_layout(machine)
    files = _helper_folder(machine)
    moves = state_move.plan()
    statuses = {move.key: state_move.classify(move) for move in moves}

    assert statuses["mode-config"] == state_move.MOVE

    outcome = state_move._transact(moves, statuses, lambda: "the service setting could not be changed")

    assert not outcome.left_moved and outcome.failure
    assert _readers() == machine.old()
    _kept(machine.home / ".evermatter", files)
    assert sorted(os.listdir(machine.home / ".exomem")) == ["config.json"]


def test_every_file_the_upload_helper_keeps_in_its_folder_is_known_to_the_move(tmp_path: Path) -> None:
    """A name the helper adds and the move does not know would block the move again."""
    block = (
        Path(state_move.__file__).parent / "_scaffold" / "_Schema" / "references" / "upload-block.md"
    ).read_text(encoding="utf-8")
    files = {name.replace("@@UPLOAD_BLOCK_NAME@@", "a1b2") for name in re.findall(r'\$HOME/\.evermatter/([\w@.-]+)', block)}
    folders = set(re.findall(r'enter "\$HOME/\.evermatter" ([\w.-]+)', block))
    assert files and folders
    for name in folders:
        (tmp_path / name).mkdir()
    for name in files - folders:
        (tmp_path / name).write_text("x", encoding="utf-8")
    with os.scandir(tmp_path) as entries:
        assert [entry.name for entry in entries if not state_move._is_helper_file(entry)] == []
