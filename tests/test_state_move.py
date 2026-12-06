"""`evermatter move-state`: the one command that renames the machine-local state to the new product name.

Every test builds the machine layout in a temporary HOME and XDG tree and runs the real command, so no
test reaches the real state home, the real config file or the real service. The Windows layout has no
test here: it needs a Windows host.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import signal
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from exomem import __main__ as cli
from exomem import local_import, machine_paths, mode, state_paths

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the POSIX layout; Windows needs its own host")

REPO_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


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
    base = tmp_path / "xdg-state"
    home.mkdir()
    base.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(base))
    # An empty config home: the command finds no service unit, so it never reaches a service manager.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.delenv("EXOMEM_CONFIG_PATH", raising=False)
    return Machine(home, base)


def _install_old_layout(machine: Machine) -> None:
    layout = machine.old()
    (layout["state"] / "mutation-locks").mkdir(parents=True)
    (layout["state"] / "marker").write_text("index data", encoding="utf-8")
    layout["journals"].mkdir()
    (layout["journals"] / "import.jsonl").write_text("journal", encoding="utf-8")
    layout["config"].parent.mkdir()
    layout["config"].write_text('{"mode": "quiet"}', encoding="utf-8")


def _readers() -> dict[str, Path]:
    """Where each reader looks right now: the state root, the import journals and the mode config."""
    return {
        "state": state_paths.platform_default_state_root(),
        "journals": local_import._journal_dir(),
        "config": mode.config_path(),
    }


def test_move_then_undo_sends_every_reader_to_the_new_then_the_old_paths(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command renames the state home, the journals and the mode config; readers follow, and `--undo` reverses it."""
    _install_old_layout(machine)
    assert _readers() == machine.old()

    assert cli.main(["move-state"]) == 0
    moved = capsys.readouterr().out
    assert moved.startswith("Moved 2 location(s)")
    assert _readers() == machine.new()
    assert (machine.new()["state"] / "marker").read_text(encoding="utf-8") == "index data"
    assert (machine.new()["journals"] / "import.jsonl").read_text(encoding="utf-8") == "journal"
    assert mode.read_config() == {"mode": "quiet"}
    assert not (machine.home / ".exomem").exists()  # the emptied config folder goes with the move

    assert cli.main(["move-state"]) == 0
    assert capsys.readouterr().out.startswith("Nothing to move")

    assert cli.main(["move-state", "--undo"]) == 0
    capsys.readouterr()
    assert _readers() == machine.old()
    assert mode.read_config() == {"mode": "quiet"}


def test_dry_run_lists_the_moves_and_changes_nothing(machine: Machine, capsys: pytest.CaptureFixture[str]) -> None:
    _install_old_layout(machine)

    assert cli.main(["move-state", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Would move 2 location(s)" in out
    assert str(machine.old()["state"].parent) in out
    assert _readers() == machine.old()


def test_it_refuses_and_moves_nothing_when_the_old_and_new_names_both_exist(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_old_layout(machine)
    machine.new()["state"].mkdir(parents=True)

    assert cli.main(["move-state"]) == 2
    refusal = capsys.readouterr().err
    assert refusal.startswith("Nothing moved.")
    assert str(machine.old()["state"].parent) in refusal
    assert str(machine.new()["state"].parent) in refusal
    assert (machine.old()["state"] / "marker").exists()
    assert machine.old()["config"].exists()
    assert not machine.new()["config"].exists()


def test_a_failure_after_the_first_rename_puts_that_location_back(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    """A file where the new config folder must go fails the second rename; the state home is not left half-moved."""
    _install_old_layout(machine)
    (machine.home / ".evermatter").write_text("in the way", encoding="utf-8")

    assert cli.main(["move-state"]) == 1
    report = capsys.readouterr().err
    assert report.startswith("Not moved:")
    assert "rolled back" in report and "state directory" in report
    assert "FAILED" in report and "mode config" in report
    assert _readers() == machine.old()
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

        assert cli.main(["move-state"]) == 1
        assert str(lock) in capsys.readouterr().err
    assert _readers() == machine.old()


def test_readers_keep_the_old_paths_while_only_the_old_names_exist(machine: Machine) -> None:
    _install_old_layout(machine)

    assert _readers() == machine.old()
    assert mode.read_config() == {"mode": "quiet"}
    assert state_paths.state_store_root() == Path(os.environ["EXOMEM_STATE_ROOT"])  # the explicit setting still wins


def test_readers_use_the_new_paths_on_a_fresh_machine(machine: Machine) -> None:
    assert _readers() == machine.new()


@pytest.mark.parametrize("existing", ["neither", "old", "new", "both"])
def test_the_shell_state_home_agrees_with_the_package_resolver(machine: Machine, existing: str) -> None:
    """`exomem_state_home` is a shell mirror of `machine_paths.resolve`; the two must pick the same directory."""
    for name in {"old": ["exomem"], "new": ["evermatter"], "both": ["exomem", "evermatter"]}.get(existing, []):
        (machine.state_home_base / name).mkdir()

    shell = subprocess.run(
        ["bash", "-c", '. "$1/_service-common.sh"; exomem_state_home', "bash", str(REPO_SCRIPTS)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    assert Path(shell) == machine_paths.resolved_state_home()


def _fake_systemctl(directory: Path, worker_file: Path, log: Path) -> Path:
    """A `systemctl` that keeps a worker process alive between `start` and `stop` and logs each call."""
    shim = directory / "systemctl"
    shim.write_text(
        f"""#!/bin/bash
echo "$*" >> '{log}'
case "$*" in
  *"--property MainPID"*) cat '{worker_file}' 2>/dev/null || echo 0 ;;
  *"--property ActiveState"*) [[ "$(cat '{worker_file}' 2>/dev/null || echo 0)" == 0 ]] && echo inactive || echo active ;;
  *" stop "*) pid="$(cat '{worker_file}')"; kill "$pid" 2>/dev/null; while kill -0 "$pid" 2>/dev/null; do sleep 0.05; done; echo 0 > '{worker_file}' ;;
  *" start "*) setsid sleep 300 >/dev/null 2>&1 & echo $! > '{worker_file}' ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


@pytest.mark.skipif(shutil.which("ss") is None and shutil.which("lsof") is None, reason="the stop proof needs a port probe")
def test_a_running_managed_service_is_stopped_rebound_and_started_around_the_move(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The unit's pinned state root follows the data, so the service starts on the moved store and not an empty one."""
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
