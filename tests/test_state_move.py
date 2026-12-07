"""`evermatter move-state`: the one command that renames the machine-local state to the new product name.

Every test builds the machine layout in a temporary HOME and state tree and runs the real command, so no
test reaches the real state home, the real config file or the real service. The Windows layout is planned
on any host by replacing `machine_paths.system`; the command itself refuses on Windows.
"""

from __future__ import annotations

import fcntl
import importlib.util
import os
import pwd
import shutil
import signal
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from exomem import __main__ as cli
from exomem import local_import, logging_config, machine_paths, mode, service_state_binding, state_move, state_paths
from exomem.governance import authorization_custody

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


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    home = tmp_path / "home"
    base = home / ".local" / "state"  # the default place, which the custody root also uses
    base.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(base))
    # An empty config home: the command finds no service unit, so it never reaches a service manager.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.delenv("EXOMEM_CONFIG_PATH", raising=False)
    monkeypatch.delenv("EXOMEM_VAULT_PATH", raising=False)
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
    monkeypatch.setenv("LOCALAPPDATA", str(local))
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


def _load_hook(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "src" / "exomem" / "_hooks" / f"{name}.py")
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
        ["bash", "-c", '. "$1/_service-common.sh"; exomem_state_home', "bash", str(ROOT / "scripts")],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    assert Path(shell) == machine_paths.resolved_state_home()
    for hook in ("exomem_capture_nudge", "exomem_retrieve_nudge"):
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
        "    Get-ExomemStateHome\n"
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


def test_an_unreadable_service_setting_refuses_before_anything_moves(
    machine: Machine, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A setting the command cannot read never counts as no setting: the service could start on an empty store."""
    _install_old_layout(machine)
    unit = tmp_path / "xdg-config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")  # no EnvironmentFile line

    assert cli.main(["move-state"]) == 2
    assert "Could not read the service unit" in capsys.readouterr().err
    assert _readers() == machine.old()


def test_the_command_refuses_on_windows_without_changing_anything(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The managed service pins its state root in the app `.env`, which no link can carry, so the move is refused."""
    _install_old_layout(machine)
    monkeypatch.setenv("LOCALAPPDATA", str(machine.state_home_base))
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")

    for argv in (["move-state"], ["move-state", "--dry-run"], ["move-state", "--undo"]):
        assert cli.main(argv) == 2, argv
    refusal = capsys.readouterr().err
    assert refusal.count("not available on Windows yet") == 3
    assert "keeps working on its current paths" in refusal
    for name in (machine.state_home_base / "exomem", machine.home / ".exomem"):
        assert name.is_dir() and not name.is_symlink()
    assert not os.path.lexists(machine.state_home_base / "evermatter")
    assert not os.path.lexists(machine.home / ".evermatter")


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
    assert "could not set the service's state root" in report
    assert _readers() == machine.old()
    for name in (machine.state_home_base / "exomem", machine.home / ".exomem"):
        assert name.is_dir() and not name.is_symlink()
    assert not os.path.lexists(machine.state_home_base / "evermatter")
    assert not os.path.lexists(machine.home / ".evermatter")
    assert env_file.read_text(encoding="utf-8") == f'EVERMATTER_STATE_ROOT="{machine.old()["state"]}"\n'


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


def test_it_refuses_when_the_mode_config_is_a_home_rooted_vaults_infrastructure_tree(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A vault rooted at `~` keeps its `.exomem` infrastructure tree at `~/.exomem`: the mode config cannot move."""
    _install_old_layout(machine)
    monkeypatch.setenv("EXOMEM_VAULT_PATH", str(machine.home))

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert str(machine.home) in refusal
    assert ".exomem" in refusal and "infrastructure tree" in refusal
    assert _readers() == machine.old()
    assert not os.path.lexists(machine.state_home_base / "evermatter")
