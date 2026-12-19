"""Explicit installer-name moves use fake service managers only."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from evermatter import install_names

ROOT = Path(__file__).resolve().parents[1]


def _write_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def linux_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home = tmp_path / "home"
    config = tmp_path / "config"
    data = tmp_path / "data"
    state = tmp_path / "systemd-state"
    bin_dir = tmp_path / "bin"
    for path in (home, config, data, state, bin_dir):
        path.mkdir(parents=True)
    log = tmp_path / "systemctl.log"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("FAKE_SYSTEMD_STATE", str(state))
    monkeypatch.setenv("FAKE_SYSTEMCTL_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(install_names, "SETTLE_SECONDS", 0.01)
    _write_executable(
        bin_dir / "systemctl",
        """#!/bin/sh
printf 'systemctl %s\n' "$*" >> "$FAKE_SYSTEMCTL_LOG"
service="$3"
state="$FAKE_SYSTEMD_STATE/$service.state"
enabled="$FAKE_SYSTEMD_STATE/$service.enabled"
pidfile="$FAKE_SYSTEMD_STATE/$service.pid"
if [ "$2" = show ]; then
  case "$5" in
    ActiveState) cat "$state" 2>/dev/null || echo inactive ;;
    MainPID) cat "$pidfile" 2>/dev/null || echo 0 ;;
  esac
  exit 0
fi
if [ "$2" = is-enabled ]; then
  if [ -f "$enabled" ]; then kind=$(cat "$enabled"); echo "${kind:-enabled}"; exit 0; fi
  echo disabled; exit 1
fi
if [ "$2" = enable ]; then
  if [ "${4:-}" = --runtime ]; then echo enabled-runtime > "$enabled"; else : > "$enabled"; fi; exit 0
fi
if [ "$2" = disable ]; then rm -f "$enabled"; exit 0; fi
if [ "$2" = daemon-reload ]; then exit 0; fi
if [ "$2" = is-active ]; then [ "$(cat "$state" 2>/dev/null)" = active ]; exit $?; fi
if [ "$2" = start ]; then
  case " ${FAKE_FAIL_START:-} " in *" $service "*) echo failed > "$state"; exit 0 ;; esac
  echo active > "$state"; echo 4242 > "$pidfile"; exit 0
fi
if [ "$2" = stop ]; then echo inactive > "$state"; rm -f "$pidfile"; exit 0; fi
exit 0
""",
    )
    return {
        "home": home,
        "config": config,
        "data": data,
        "state": state,
        "log": log,
        "bin": bin_dir,
    }


def _old_linux_layout(
    env: dict[str, Path], *, custom_root: bool = False
) -> dict[str, bytes | Path]:
    old = install_names.posix_install("Linux", install_names.OLD, env["home"], os.environ)
    service_root = env["data"] / "custom-service" if custom_root else old.default_service_root
    python = service_root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n", encoding="utf-8")
    old.unit_path.parent.mkdir(parents=True)
    old.config_root.mkdir(parents=True, exist_ok=True)
    env_text = f'EVERMATTER_LOG_DIR="{service_root}/logs"\nOTHER=yes\n'
    (old.config_root / "service.env").write_text(env_text, encoding="utf-8")
    (old.config_root / "unrelated.txt").write_text("kept\n", encoding="utf-8")
    unit_text = (
        "[Service]\n"
        f"EnvironmentFile={old.config_root}/service.env\n"
        f'ExecStart="{python}" -m exomem --transport streamable-http\n'
        f"WorkingDirectory={service_root}\n"
    )
    old.unit_path.write_text(unit_text, encoding="utf-8")
    (env["state"] / "exomem.state").write_text("active\n", encoding="utf-8")
    (env["state"] / "exomem.pid").write_text("4242\n", encoding="utf-8")
    (env["state"] / "exomem.enabled").touch()
    return {
        "unit": old.unit_path.read_bytes(),
        "env": (old.config_root / "service.env").read_bytes(),
        "unrelated": (old.config_root / "unrelated.txt").read_bytes(),
        "service_root": service_root,
    }


def test_linux_move_and_undo_restore_the_original_layout(linux_env: dict[str, Path]) -> None:
    original = _old_linux_layout(linux_env)
    config, data = linux_env["config"], linux_env["data"]

    assert install_names.main(["move", "--platform", "Linux"]) == 0

    new_unit = config / "systemd" / "user" / "evermatter.service"
    old_unit = config / "systemd" / "user" / "exomem.service"
    assert new_unit.is_file() and not old_unit.exists()
    assert (config / "exomem").is_symlink()
    assert (config / "exomem").resolve() == config / "evermatter"
    assert (data / "exomem" / "service").is_symlink()
    assert (data / "exomem" / "service").resolve() == data / "evermatter" / "service"
    assert 'EVERMATTER_LOG_DIR="' in (config / "evermatter" / "service.env").read_text(
        encoding="utf-8"
    )
    assert str(data / "evermatter" / "service") in (
        config / "evermatter" / "service.env"
    ).read_text(encoding="utf-8")
    assert (config / "exomem" / "unrelated.txt").read_bytes() == original["unrelated"]
    calls = linux_env["log"].read_text(encoding="utf-8").splitlines()
    wanted = [
        "systemctl --user stop exomem",
        "systemctl --user disable exomem",
        "systemctl --user daemon-reload",
        "systemctl --user enable evermatter",
        "systemctl --user start evermatter",
    ]
    positions = [calls.index(item) for item in wanted]
    assert positions == sorted(positions)
    assert install_names.posix_name("Linux", linux_env["home"], os.environ) == install_names.NEW
    shell = subprocess.run(
        [
            "bash",
            "-c",
            '. "$1"; evermatter_installer_name',
            "bash",
            str(ROOT / "scripts" / "_service-common.sh"),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert shell.stdout.strip() == "evermatter"

    assert install_names.main(["undo", "--platform", "Linux"]) == 0

    assert old_unit.read_bytes() == original["unit"]
    assert not new_unit.exists()
    assert not (config / "exomem").is_symlink()
    assert (config / "exomem" / "service.env").read_bytes() == original["env"]
    assert (config / "exomem" / "unrelated.txt").read_bytes() == original["unrelated"]
    assert not (data / "exomem" / "service").is_symlink()
    assert not (data / "evermatter").exists()
    assert install_names.posix_name("Linux", linux_env["home"], os.environ) == install_names.OLD


def test_linux_failed_start_rolls_everything_back(
    linux_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = _old_linux_layout(linux_env)
    monkeypatch.setenv("FAKE_FAIL_START", "evermatter")

    assert install_names.main(["move", "--platform", "Linux"]) == 1

    old_unit = linux_env["config"] / "systemd" / "user" / "exomem.service"
    assert old_unit.read_bytes() == original["unit"]
    assert (linux_env["config"] / "exomem" / "service.env").read_bytes() == original["env"]
    assert not (linux_env["config"] / "systemd" / "user" / "evermatter.service").exists()
    assert not (linux_env["config"] / "evermatter").exists()
    calls = linux_env["log"].read_text(encoding="utf-8")
    assert "systemctl --user start exomem" in calls


@pytest.mark.parametrize(("receipt", "occupied"), [(True, False), (False, True)])
def test_move_refusals_change_nothing(
    linux_env: dict[str, Path], receipt: bool, occupied: bool
) -> None:
    original = _old_linux_layout(linux_env)
    old_unit = linux_env["config"] / "systemd" / "user" / "exomem.service"
    args = ["move", "--platform", "Linux"]
    if receipt:
        pending = (
            linux_env["home"] / ".local" / "state" / "evermatter" / "transitions" / "exomem.json"
        )
        pending.parent.mkdir(parents=True)
        pending.write_text("{}", encoding="utf-8")
        args += ["--transition-receipt", str(pending)]
    if occupied:
        (linux_env["config"] / "evermatter").mkdir()

    assert install_names.main(args) == 1

    assert not (linux_env["config"] / "systemd" / "user" / "evermatter.service").exists()
    assert old_unit.read_bytes() == original["unit"]
    log = linux_env["log"].read_text(encoding="utf-8") if linux_env["log"].exists() else ""
    assert "systemctl --user stop" not in log


def _stop_dropin(runtime: Path, python: Path, service_id: str) -> bytes:
    """The stop drop-in as the installer's `install-helper` writes it, and the only form it accepts again."""
    words = [
        str(python),
        "-I",
        f"{runtime}/stop-reservation-helper.py",
        "grace",
        str(runtime),
        service_id,
    ]
    quoted = " ".join(f'"{word}"' for word in words)
    return f"[Service]\nExecStop=:{quoted}\nTimeoutStopSec=19s\n".encode()


def _managed_linux_layout(env: dict[str, Path]) -> dict[str, bytes | Path]:
    """A default managed (`--seamless`) install: the rendered unit, its runtime records and its stop drop-in."""
    original = _old_linux_layout(env)
    old = install_names.posix_install("Linux", install_names.OLD, env["home"], os.environ)
    root = old.default_service_root
    launcher = root / ".venv" / "bin" / "python"
    runtime = root / "managed"
    runtime.mkdir(mode=0o700)
    release = root / "releases" / ("a" * 32) / "bin" / "python"
    release.parent.mkdir(parents=True)
    release.write_text("#!/bin/sh\n", encoding="utf-8")
    active = runtime / "active.json"
    active.write_text(
        json.dumps({"python": str(release), "version": "0.215.0"}, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    active.chmod(0o600)
    unit = (ROOT / "scripts" / "exomem-managed.service").read_text(encoding="utf-8")
    for marker, value in {
        "__SERVICE_ENV_FILE__": str(old.config_root / "service.env"),
        "__WORKING_DIRECTORY__": str(root),
        "__VENV_PYTHON__": str(launcher),
        "__MANAGED_RUNTIME_DIR__": str(runtime),
        "__BIND_HOST__": "127.0.0.1",
        "__PORT__": "8765",
        "__UNIT_NAME__": "exomem.service",
        "__CPU_QUOTA__": "200%",
    }.items():
        unit = unit.replace(marker, value)
    old.unit_path.write_text(unit, encoding="utf-8")
    dropin = old.unit_path.with_name("exomem.service.d") / "40-evermatter-stop-reservation.conf"
    dropin.parent.mkdir()
    dropin.write_bytes(_stop_dropin(runtime, launcher, "exomem"))
    return {
        **original,
        "unit": old.unit_path.read_bytes(),
        "active": active.read_bytes(),
        "dropin": dropin.read_bytes(),
        "runtime": runtime,
    }


def test_a_managed_install_moves_with_its_unit_name_and_release_record_and_back(
    linux_env: dict[str, Path],
) -> None:
    original = _managed_linux_layout(linux_env)
    old = install_names.posix_install("Linux", install_names.OLD, linux_env["home"], os.environ)
    new = install_names.posix_install("Linux", install_names.NEW, linux_env["home"], os.environ)
    root = new.default_service_root

    assert install_names.main(["move", "--platform", "Linux"]) == 0

    unit = new.unit_path.read_text(encoding="utf-8")
    assert f'--runtime-dir "{root / "managed"}"' in unit
    assert f'--worker-python "{root / ".venv" / "bin" / "python"}"' in unit
    assert "--unit-name evermatter.service" in unit
    assert "-m exomem.service_manager serve" in unit, "module names stay for older releases"
    dropin = new.unit_path.with_name("evermatter.service.d") / "40-evermatter-stop-reservation.conf"
    assert dropin.read_bytes() == _stop_dropin(
        root / "managed", root / ".venv" / "bin" / "python", "evermatter"
    )
    active = root / "managed" / "active.json"
    assert json.loads(active.read_text(encoding="utf-8"))["python"] == str(
        root / "releases" / ("a" * 32) / "bin" / "python"
    )
    assert stat.S_IMODE(active.stat().st_mode) == 0o600
    assert old.default_service_root.is_symlink()
    calls = linux_env["log"].read_text(encoding="utf-8")
    assert "systemctl --user start evermatter" in calls
    assert "systemctl --user reset-failed exomem-unattended-upgrade-exomem.service" in calls, (
        "a failed run under the old names would stay in the failed-units list"
    )

    assert install_names.main(["undo", "--platform", "Linux"]) == 0

    assert old.unit_path.read_bytes() == original["unit"]
    assert (original["runtime"] / "active.json").read_bytes() == original["active"]
    assert (
        old.unit_path.with_name("exomem.service.d") / "40-evermatter-stop-reservation.conf"
    ).read_bytes() == original["dropin"]
    assert (old.config_root / "service.env").read_bytes() == original["env"]
    assert not new.unit_path.exists()


@pytest.mark.parametrize(
    ("blocker", "advice"),
    [
        ("open transition", "upgrade.sh --resume"),
        ("upgrade running", "Let it finish"),
        (
            "unattended run from before the move",
            "running as exomem-unattended-upgrade-exomem.service. Wait for it to finish",
        ),
        (
            "shared operator lock",
            "operator.lock is not a regular file that this account owns with mode 0600",
        ),
    ],
)
def test_a_managed_move_waits_for_an_open_transition_or_a_running_upgrade(
    linux_env: dict[str, Path], blocker: str, advice: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fcntl = pytest.importorskip("fcntl")  # POSIX-only; a module-scope import breaks collection on Windows
    original = _managed_linux_layout(linux_env)
    runtime = original["runtime"]
    held = None
    if blocker == "open transition":
        (runtime / "transition.json").write_text("{}", encoding="utf-8")
    elif blocker == "upgrade running":
        held = os.open(runtime / "operator.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    elif blocker == "shared operator lock":
        (runtime / "operator.lock").touch(mode=0o644)
        (runtime / "operator.lock").chmod(0o644)
    else:
        # Only the exact unit of a run that this install's names started is active; the new names' unit is not.
        (linux_env["state"] / "exomem-unattended-upgrade-exomem.service.state").write_text(
            "active\n", encoding="utf-8"
        )
    try:
        assert install_names.main(["move", "--platform", "Linux"]) == 1
    finally:
        if held is not None:
            os.close(held)

    assert advice in capsys.readouterr().out
    assert (linux_env["config"] / "systemd" / "user" / "exomem.service").read_bytes() == original[
        "unit"
    ]
    assert (runtime / "active.json").read_bytes() == original["active"]
    assert not (linux_env["config"] / "evermatter").exists()
    log = linux_env["log"].read_text(encoding="utf-8") if linux_env["log"].exists() else ""
    assert "systemctl --user stop" not in log


def test_a_custom_service_root_stays_in_place(linux_env: dict[str, Path]) -> None:
    original = _old_linux_layout(linux_env, custom_root=True)

    assert install_names.main(["move", "--platform", "Linux"]) == 0

    custom = original["service_root"]
    assert (custom / ".venv" / "bin" / "python").is_file()
    unit = (linux_env["config"] / "systemd" / "user" / "evermatter.service").read_text(
        encoding="utf-8"
    )
    assert str(custom) in unit
    assert not (linux_env["data"] / "exomem" / "service").exists()
    assert (linux_env["config"] / "exomem").is_symlink()


def test_installer_wiring_and_option_refusal(linux_env: dict[str, Path], tmp_path: Path) -> None:
    _old_linux_layout(linux_env)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "install-service.sh"), "--move-to-new-names"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "Moved this install to the new names."
    refused = subprocess.run(
        ["bash", str(ROOT / "scripts" / "install-service.sh"), "--move-to-new-names", "--release"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert refused.returncode != 0
    assert "cannot be combined" in refused.stderr


def test_an_upgrade_without_the_request_keeps_the_old_names(linux_env: dict[str, Path]) -> None:
    """The fakes end the upgrade after it stops the service; until then it touches only the old unit."""
    original = _old_linux_layout(linux_env)
    _write_executable(original["service_root"] / ".venv" / "bin" / "python", "#!/bin/sh\nexit 0\n")
    vault = linux_env["home"] / "vault"
    vault.mkdir()

    subprocess.run(
        [
            "bash",
            str(ROOT / "scripts" / "upgrade.sh"),
            "--profile",
            "lean",
            "--cli-sync",
            "never",
            "--vault",
            str(vault),
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert "systemctl --user stop exomem" in linux_env["log"].read_text(encoding="utf-8")
    old_unit = linux_env["config"] / "systemd" / "user" / "exomem.service"
    assert old_unit.read_bytes() == original["unit"]
    assert (linux_env["config"] / "exomem" / "service.env").read_bytes() == original["env"]
    assert not (linux_env["config"] / "systemd" / "user" / "evermatter.service").exists()
    assert not (linux_env["config"] / "evermatter").exists()
    log = linux_env["log"].read_text(encoding="utf-8") if linux_env["log"].exists() else ""
    assert "evermatter" not in log


def test_macos_move_and_undo_skip_journals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    state = tmp_path / "launchd-state"
    for path in (home, bin_dir, state):
        path.mkdir(parents=True)
    log = tmp_path / "launchctl.log"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FAKE_LAUNCHD_STATE", str(state))
    monkeypatch.setenv("FAKE_LAUNCHCTL_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(install_names, "SETTLE_SECONDS", 0.01)
    launcher = r"""#!/bin/sh
printf 'launchctl %s\n' "$*" >> "$FAKE_LAUNCHCTL_LOG"
case "$1" in
  print)
    label="${2##*/}"
    [ -f "$FAKE_LAUNCHD_STATE/$label.running" ] || exit 1
    printf '{\n pid = 4242\n state = running\n}\n'
    ;;
  bootstrap)
    plist="$3"
    label=$(sed -n 's:.*<string>\(com\.[^<]*\)</string>.*:\1:p' "$plist" | head -n1)
    : > "$FAKE_LAUNCHD_STATE/$label.running"
    ;;
  bootout)
    label="${2##*/}"
    rm -f "$FAKE_LAUNCHD_STATE/$label.running"
    ;;
esac
exit 0
"""
    _write_executable(bin_dir / "launchctl", launcher)
    old = install_names.posix_install("Darwin", install_names.OLD, home, os.environ)
    new = install_names.posix_install("Darwin", install_names.NEW, home, os.environ)
    service_python = old.default_service_root / ".venv" / "bin" / "python"
    service_python.parent.mkdir(parents=True)
    service_python.write_text("#!/bin/sh\n", encoding="utf-8")
    old.unit_path.parent.mkdir(parents=True)
    old.config_root.mkdir(parents=True, exist_ok=True)
    (old.config_root / "local-imports").mkdir()
    (old.config_root / "local-imports" / "journal").write_text("journal\n", encoding="utf-8")
    env_bytes = f'EVERMATTER_LOG_DIR="{old.default_service_root}/logs"\n'.encode()
    (old.config_root / "service.env").write_bytes(env_bytes)
    plist_bytes = (
        "<plist><dict><key>Label</key><string>com.exomem</string>"
        f"<key>ProgramArguments</key><array><string>{service_python}</string></array></dict></plist>"
    ).encode()
    old.unit_path.write_bytes(plist_bytes)
    (state / "com.exomem.running").touch()

    assert install_names.main(["move", "--platform", "Darwin"]) == 0

    assert new.unit_path.is_file() and not old.unit_path.exists()
    assert "<string>com.evermatter</string>" in new.unit_path.read_text(encoding="utf-8")
    assert (new.config_root / "service.env").is_file()
    assert str(new.default_service_root) in (new.config_root / "service.env").read_text(
        encoding="utf-8"
    )
    assert (old.config_root / "service.env").is_symlink()
    assert (old.config_root / "local-imports" / "journal").read_text(
        encoding="utf-8"
    ) == "journal\n"
    assert not (old.config_root / "local-imports").is_symlink()
    assert install_names.posix_name("Darwin", home, os.environ) == install_names.NEW

    assert install_names.main(["undo", "--platform", "Darwin"]) == 0

    assert old.unit_path.read_bytes() == plist_bytes
    assert (old.config_root / "service.env").read_bytes() == env_bytes
    assert not (old.config_root / "service.env").is_symlink()
    assert (old.config_root / "local-imports" / "journal").is_file()
    assert not new.unit_path.exists()
    assert install_names.posix_name("Darwin", home, os.environ) == install_names.OLD
    assert not new.config_root.exists()
    assert not any(entry.is_symlink() for entry in old.config_root.iterdir())
    assert service_python.is_file() and not old.default_service_root.is_symlink()

    assert install_names.main(["move", "--platform", "Darwin"]) == 0
    assert (new.config_root / "service" / ".venv" / "bin" / "python").is_file()


def _windows_fake_tools(tmp_path: Path) -> tuple[Path, Path, Path]:
    bin_dir = tmp_path / "winbin"
    state = tmp_path / "winstate"
    programdata = tmp_path / "ProgramData"
    for path in (bin_dir, state, programdata / "exomem"):
        path.mkdir(parents=True)
    nssm = bin_dir / "nssm"
    _write_executable(
        nssm,
        """#!/bin/sh
printf 'nssm %s\n' "$*" >> "$FAKE_NSSM_LOG"
name="$2"
svc="$FAKE_WIN_SERVICE_STATE/$name"
case "$1" in
  status) [ -d "$svc" ] && cat "$svc/status" || exit 1 ;;
  stop)
    if [ "${FAKE_NSSM_FAIL_COMMAND:-}" = "stop:$name" ]; then exit 1; fi
    [ -d "$svc" ] && echo SERVICE_STOPPED > "$svc/status" ;;
  start)
    case ",${FAKE_NSSM_FAIL_START:-}," in
      *",$name,"*) echo SERVICE_STOPPED > "$svc/status" ;;
      *) echo SERVICE_RUNNING > "$svc/status" ;;
    esac ;;
  install)
    if [ "${FAKE_NSSM_FAIL_COMMAND:-}" = "install:$name" ]; then exit 1; fi
    svc="$FAKE_WIN_SERVICE_STATE/$2"; mkdir -p "$svc"; echo SERVICE_STOPPED > "$svc/status"; printf '%s' "$3" > "$svc/app" ;;
  remove)
    if [ "${FAKE_NSSM_FAIL_COMMAND:-}" = "remove:$name" ]; then exit 1; fi
    rm -rf "$FAKE_WIN_SERVICE_STATE/$2" ;;
  get)
    case "$3" in
      ObjectName) echo LocalSystem ;;
      Application) cat "$svc/app" ;;
      *) cat "$svc/$3" 2>/dev/null || true ;;
    esac ;;
  set)
    if [ "${FAKE_NSSM_FAIL_COMMAND:-}" = "set:$name" ]; then exit 1; fi
    printf '%s' "$4" > "$svc/$3" ;;
esac
exit 0
""",
    )
    sc = bin_dir / "sc.exe"
    _write_executable(
        sc,
        """#!/bin/sh
printf 'sc %s\n' "$*" >> "$FAKE_NSSM_LOG"
svc="$FAKE_WIN_SERVICE_STATE/$2"
if [ "$1" = sdshow ]; then cat "$svc/acl" 2>/dev/null || echo 'D:acl'; fi
if [ "$1" = sdset ]; then
  if [ "${FAKE_SC_FAIL_COMMAND:-}" = "sdset:$2" ]; then exit 1; fi
  printf '%s' "$3" > "$svc/acl"
fi
exit 0
""",
    )
    services = state / "services"
    (services / "exomem").mkdir(parents=True)
    (services / "exomem" / "status").write_text("SERVICE_RUNNING", encoding="utf-8")
    (services / "exomem" / "app").write_text("python.exe", encoding="utf-8")
    (services / "exomem" / "acl").write_text("D:acl", encoding="utf-8")
    (services / "exomem" / "Start").write_text("SERVICE_AUTO_START", encoding="utf-8")
    return nssm, state, programdata


def _windows_move_script(nssm: Path, state: Path, programdata: Path) -> str:
    services = state / "services"
    return f'''
$ErrorActionPreference = "Stop"
. "{ROOT / "scripts" / "_service-common.ps1"}"
function Get-Service {{
    param([string]$Name, $ErrorAction)
    if (-not (Test-Path "{services}/$Name")) {{ return }}
    $raw = (Get-Content -Raw -LiteralPath "{services}/$Name/status").Trim()
    $status = @{{ SERVICE_RUNNING = "Running"; SERVICE_STOPPED = "Stopped" }}[$raw]
    return [pscustomobject]@{{ Name = $Name; Status = $status }}
}}
function Wait-EvermatterNssmServiceState {{ param([string]$Name, [string]$Target, [int]$TimeoutSec = 30) return ((Get-EvermatterServiceStatus -Name $Name) -eq $Target) }}
function Get-EvermatterServiceParameterValues {{ param([string]$ServiceName) return @{{
    Entries=@{{
        AppEnvironmentExtra=@{{Value=[string[]]@("EVERMATTER_LOG_DIR={programdata / "exomem"}\\logs","OTHER=1"); Kind="MultiString"}}
        AppStdout=@{{Value="{programdata / "exomem"}\\logs\\service.log"; Kind="ExpandString"}}
        AppParameters=@{{Value="--root {programdata / "exomem"} --verbose"; Kind="ExpandString"}}
    }}
    Subkeys=@{{
        AppExit=@{{
            Entries=@{{
                "0"=@{{Value="{programdata / "exomem"}\\logs\\exit.log"; Kind="ExpandString"}}
            }}
            Subkeys=@{{}}
        }}
    }}
}} }}
function Set-EvermatterServiceParameterValues {{ param([string]$ServiceName, [hashtable]$Node)
    $lines = @()
    foreach ($entry in $Node["Entries"].GetEnumerator()) {{
        $lines += "entry $($entry.Key)=$($entry.Value.Value -join ';') kind $($entry.Value.Kind)"
    }}
    foreach ($subkey in $Node["Subkeys"].GetEnumerator()) {{
        foreach ($entry in $subkey.Value["Entries"].GetEnumerator()) {{
            $lines += "subkey $($subkey.Key) $($entry.Key)=$($entry.Value.Value -join ';') kind $($entry.Value.Kind)"
        }}
    }}
    $lines | Set-Content "{state}/$ServiceName.params" }}
function New-FakeRegistryKey {{ param([hashtable]$Values, [hashtable]$Subkeys)
    $key = [pscustomobject]@{{ Values=$Values; Subkeys=$Subkeys }}
    $key | Add-Member -MemberType ScriptMethod -Name GetValueNames -Value {{ return @($this.Values.Keys) }}
    $key | Add-Member -MemberType ScriptMethod -Name GetValue -Value {{ param($name, $default, $options) return $this.Values[$name].Value }}
    $key | Add-Member -MemberType ScriptMethod -Name GetValueKind -Value {{ param($name) return $this.Values[$name].Kind }}
    $key | Add-Member -MemberType ScriptMethod -Name GetSubKeyNames -Value {{ return @($this.Subkeys.Keys) }}
    $key | Add-Member -MemberType ScriptMethod -Name OpenSubKey -Value {{ param($name, $writable) return $this.Subkeys[$name] }}
    $key | Add-Member -MemberType ScriptMethod -Name Close -Value {{ }}
    return $key
}}
$fakeAppExit = New-FakeRegistryKey -Values @{{ "0"=@{{Value="restart"; Kind="String"}} }} -Subkeys @{{}}
$fakeParameters = New-FakeRegistryKey -Values @{{ Application=@{{Value="python.exe"; Kind="String"}} }} -Subkeys @{{ AppExit=$fakeAppExit }}
$registryNode = Get-EvermatterRegistryKeyNode -Key $fakeParameters
if ($registryNode["Subkeys"]["AppExit"]["Entries"]["0"].Kind -ne "String") {{ throw "registry subkey copy lost its value kind" }}
$script:EvermatterInstallNameMoveSettleMs = 1
$code = Invoke-EvermatterInstallNameMove -NssmPath "{nssm}" -Root "{programdata}"
exit $code
'''


def _windows_env(
    nssm: Path, services: Path, log: Path, extra: dict[str, str] | None = None
) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "FAKE_WIN_SERVICE_STATE": str(services),
            "FAKE_NSSM_LOG": str(log),
            "PATH": f"{nssm.parent}{os.pathsep}{env['PATH']}",
            "EVERMATTER_TRANSITION_RECEIPT_ROOT": str(services.parent / "transitions"),
        }
    )
    if extra:
        env.update(extra)
    return env


def _windows_case(case: Path) -> tuple[Path, Path, Path, Path, Path]:
    nssm, state, programdata = _windows_fake_tools(case)
    services = state / "services"
    script = case / "move.ps1"
    script.write_text(_windows_move_script(nssm, state, programdata), encoding="utf-8")
    return nssm, state, programdata, services, script


def test_windows_move_undo_and_rollback(tmp_path: Path) -> None:
    if not shutil.which("pwsh"):
        pytest.skip("pwsh is not installed")
    nssm, state, programdata = _windows_fake_tools(tmp_path)
    log = tmp_path / "nssm.log"
    services = state / "services"
    runner = tmp_path / "move.ps1"
    runner.write_text(_windows_move_script(nssm, state, programdata), encoding="utf-8")
    env = _windows_env(nssm, services, log)
    moved = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(runner)],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert moved.returncode == 0, moved.stderr + moved.stdout
    assert (programdata / "exomem").is_symlink()
    assert (programdata / "evermatter").is_dir()
    assert (services / "evermatter").is_dir() and not (services / "exomem").exists()
    params = (state / "evermatter.params").read_text(encoding="utf-8")
    assert f"EVERMATTER_LOG_DIR={programdata / 'evermatter'}\\logs" in params
    assert f"{programdata / 'evermatter'}\\logs\\service.log" in params
    assert "MultiString" in params
    assert "D:acl" in (services / "evermatter" / "acl").read_text(encoding="utf-8")
    assert (services / "evermatter" / "Start").read_text(encoding="utf-8") == "SERVICE_AUTO_START"
    assert f"subkey AppExit 0={programdata / 'evermatter'}\\logs\\exit.log" in params
    assert f"--root {programdata / 'evermatter'} --verbose" in params

    undo_runner = tmp_path / "undo.ps1"
    undo_runner.write_text(
        runner.read_text(encoding="utf-8").replace(
            "Invoke-EvermatterInstallNameMove -NssmPath", "Invoke-EvermatterInstallNameMove -Undo -NssmPath"
        ),
        encoding="utf-8",
    )
    undone = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(undo_runner)],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert undone.returncode == 0, undone.stderr + undone.stdout
    assert (services / "exomem").is_dir() and not (services / "evermatter").exists()
    assert (programdata / "exomem").is_dir() and not (programdata / "exomem").is_symlink()
    assert not os.path.lexists(programdata / "evermatter")

    failing = tmp_path / "failcase"
    failing.mkdir()
    fail_nssm, fail_state, fail_pd = _windows_fake_tools(failing)
    fail_runner = tmp_path / "fail.ps1"
    fail_runner.write_text(
        runner.read_text(encoding="utf-8")
        .replace(str(nssm), str(fail_nssm))
        .replace(str(programdata), str(fail_pd))
        .replace(str(state), str(fail_state)),
        encoding="utf-8",
    )
    fail_env = env.copy()
    fail_env.update(
        {
            "FAKE_WIN_SERVICE_STATE": str(fail_state / "services"),
            "FAKE_NSSM_FAIL_START": "evermatter",
        }
    )
    failed = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(fail_runner)],
        text=True,
        capture_output=True,
        env=fail_env,
        check=False,
    )
    assert failed.returncode == 1
    assert (fail_state / "services" / "exomem").is_dir()
    assert not (fail_state / "services" / "evermatter").exists()
    assert (fail_pd / "exomem").is_dir() and not (fail_pd / "exomem").is_symlink()
    assert (fail_state / "services" / "exomem" / "status").read_text(
        encoding="utf-8"
    ).strip() == "SERVICE_RUNNING"
    never_moved = tmp_path / "undo-unmoved.ps1"
    never_moved.write_text(
        fail_runner.read_text(encoding="utf-8").replace(
            "Invoke-EvermatterInstallNameMove -NssmPath", "Invoke-EvermatterInstallNameMove -Undo -NssmPath"
        ),
        encoding="utf-8",
    )
    refused = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(never_moved)],
        text=True,
        capture_output=True,
        env=fail_env,
        check=False,
    )
    assert refused.returncode == 1
    assert (fail_state / "services" / "exomem").is_dir()


def test_windows_torn_move_refuses_in_both_directions(tmp_path: Path) -> None:
    if not shutil.which("pwsh"):
        pytest.skip("pwsh is not installed")
    case = tmp_path / "torn"
    case.mkdir()
    nssm, state, programdata, services, script = _windows_case(case)
    (services / "evermatter").mkdir()
    (services / "evermatter" / "status").write_text("SERVICE_STOPPED", encoding="utf-8")
    env = _windows_env(nssm, services, case / "nssm.log")

    moved = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(script)],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )

    assert moved.returncode == 1
    assert "Both the exomem and evermatter services are registered" in moved.stdout
    assert "nssm remove exomem confirm" in moved.stdout
    assert "nssm remove evermatter confirm" in moved.stdout

    undo_script = case / "undo.ps1"
    undo_script.write_text(
        script.read_text(encoding="utf-8").replace(
            "Invoke-EvermatterInstallNameMove -NssmPath", "Invoke-EvermatterInstallNameMove -Undo -NssmPath"
        ),
        encoding="utf-8",
    )
    undone = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(undo_script)],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )

    assert undone.returncode == 1
    assert "Both the exomem and evermatter services are registered" in undone.stdout


def test_windows_move_waits_for_a_failed_install_transition(tmp_path: Path) -> None:
    if not shutil.which("pwsh"):
        pytest.skip("pwsh is not installed")
    nssm, state, programdata, services, script = _windows_case(tmp_path)
    receipt = state / "transitions" / "exomem.json"
    receipt.parent.mkdir()
    receipt.write_text("{}", encoding="utf-8")
    log = tmp_path / "nssm.log"

    moved = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(script)],
        text=True,
        capture_output=True,
        env=_windows_env(nssm, services, log),
        check=False,
    )

    assert moved.returncode == 1, moved.stderr + moved.stdout
    assert "-ResumeStoppedTransition" in moved.stdout
    assert (services / "exomem").is_dir() and not (services / "evermatter").exists()
    assert (programdata / "exomem").is_dir() and not (programdata / "exomem").is_symlink()
    assert not log.exists() or "stop" not in log.read_text(encoding="utf-8")


def test_windows_rollback_is_honest_when_the_old_service_does_not_restart(tmp_path: Path) -> None:
    if not shutil.which("pwsh"):
        pytest.skip("pwsh is not installed")
    case = tmp_path / "restart-failure"
    case.mkdir()
    nssm, state, programdata, services, script = _windows_case(case)
    env = _windows_env(
        nssm, services, case / "nssm.log", {"FAKE_NSSM_FAIL_START": "evermatter,exomem"}
    )

    failed = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(script)],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )

    assert failed.returncode == 2
    assert "rollback also failed" in failed.stdout
    assert "The service is stopped." in failed.stdout
    assert "runs under its old names" not in failed.stdout
    assert (services / "exomem" / "status").read_text(encoding="utf-8").strip() == "SERVICE_STOPPED"


def test_windows_a_failed_nssm_set_exit_code_rolls_back(tmp_path: Path) -> None:
    if not shutil.which("pwsh"):
        pytest.skip("pwsh is not installed")
    case = tmp_path / "set-failure"
    case.mkdir()
    nssm, state, programdata, services, script = _windows_case(case)
    env = _windows_env(
        nssm, services, case / "nssm.log", {"FAKE_NSSM_FAIL_COMMAND": "set:evermatter"}
    )

    failed = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(script)],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )

    assert failed.returncode == 1
    assert "could not copy service setting Start" in failed.stdout
    assert "runs under its old names" in failed.stdout
    assert (services / "exomem").is_dir()
    assert not (services / "evermatter").exists()
    assert (services / "exomem" / "status").read_text(encoding="utf-8").strip() == "SERVICE_RUNNING"


def test_rollback_restores_owner_only_modes(
    linux_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_linux_layout(linux_env)
    env_file = linux_env["config"] / "exomem" / "service.env"
    env_file.chmod(0o600)
    monkeypatch.setenv("FAKE_FAIL_START", "evermatter")
    os.umask(0o022)

    assert install_names.main(["move", "--platform", "Linux"]) == 1

    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_a_failed_restart_in_rollback_reports_the_service_stopped(
    linux_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _old_linux_layout(linux_env)
    monkeypatch.setenv("FAKE_FAIL_START", "evermatter exomem")

    assert install_names.main(["move", "--platform", "Linux"]) == 2

    out = capsys.readouterr().out
    assert "The service is stopped." in out and "runs under its old names" not in out
    calls = linux_env["log"].read_text(encoding="utf-8").splitlines()
    assert calls.index("systemctl --user start exomem") > max(
        index for index, call in enumerate(calls) if call == "systemctl --user daemon-reload"
    )


def test_a_torn_move_is_refused_with_its_repair(
    linux_env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    original = _old_linux_layout(linux_env)
    units = linux_env["config"] / "systemd" / "user"
    (units / "evermatter.service").write_bytes(original["unit"])

    for direction in ("move", "undo"):
        assert install_names.main([direction, "--platform", "Linux"]) == 1
        out = capsys.readouterr().out
        assert str(units / "exomem.service") in out and str(units / "evermatter.service") in out
        assert "finish the undo by removing the evermatter unit" in out
    assert (units / "exomem.service").read_bytes() == original["unit"]
    assert not linux_env["log"].exists() or "stop" not in linux_env["log"].read_text(
        encoding="utf-8"
    )


def test_dropins_move_with_the_unit_and_back(linux_env: dict[str, Path]) -> None:
    _old_linux_layout(linux_env)
    units = linux_env["config"] / "systemd" / "user"
    conf = units / "exomem.service.d" / "affinity.conf"
    conf.parent.mkdir()
    conf_bytes = (
        f"[Service]\nCPUAffinity=0\nEnvironment=X={linux_env['config'] / 'exomem'}/x\n".encode()
    )
    conf.write_bytes(conf_bytes)

    assert install_names.main(["move", "--platform", "Linux"]) == 0

    moved = units / "evermatter.service.d" / "affinity.conf"
    assert not conf.parent.exists()
    assert str(linux_env["config"] / "evermatter") + "/x" in moved.read_text(encoding="utf-8")

    assert install_names.main(["undo", "--platform", "Linux"]) == 0

    assert conf.read_bytes() == conf_bytes and not moved.parent.exists()


def test_dropins_come_back_when_the_move_fails(
    linux_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_linux_layout(linux_env)
    conf = linux_env["config"] / "systemd" / "user" / "exomem.service.d" / "affinity.conf"
    conf.parent.mkdir()
    conf.write_text(f"Environment=X={linux_env['config'] / 'exomem'}\n", encoding="utf-8")
    conf_bytes = conf.read_bytes()
    monkeypatch.setenv("FAKE_FAIL_START", "evermatter")

    assert install_names.main(["move", "--platform", "Linux"]) == 1

    assert conf.read_bytes() == conf_bytes
    assert not (linux_env["config"] / "systemd" / "user" / "evermatter.service.d").exists()


def test_runtime_enablement_carries_over_and_indirect_is_refused(
    linux_env: dict[str, Path],
) -> None:
    _old_linux_layout(linux_env)
    (linux_env["state"] / "exomem.enabled").write_text("enabled-runtime\n", encoding="utf-8")

    assert install_names.main(["move", "--platform", "Linux"]) == 0

    assert (linux_env["state"] / "evermatter.enabled").read_text(
        encoding="utf-8"
    ).strip() == "enabled-runtime"
    assert "systemctl --user enable evermatter --runtime" in linux_env["log"].read_text(
        encoding="utf-8"
    )

    (linux_env["state"] / "evermatter.enabled").write_text("indirect\n", encoding="utf-8")
    assert install_names.main(["undo", "--platform", "Linux"]) == 1
    assert (linux_env["config"] / "systemd" / "user" / "evermatter.service").is_file()


def test_a_unit_only_install_is_refused_up_front(
    linux_env: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    original = _old_linux_layout(linux_env)
    shutil.rmtree(linux_env["config"] / "exomem")

    assert install_names.main(["move", "--platform", "Linux"]) == 1

    assert "is missing" in capsys.readouterr().out
    assert (linux_env["config"] / "systemd" / "user" / "exomem.service").read_bytes() == original[
        "unit"
    ]
    assert not linux_env["log"].exists() or "stop" not in linux_env["log"].read_text(
        encoding="utf-8"
    )


def test_a_symlinked_lock_is_refused(linux_env: dict[str, Path], tmp_path: Path) -> None:
    _old_linux_layout(linux_env)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("keep\n", encoding="utf-8")
    (linux_env["config"] / "systemd" / "user" / "evermatter.service.install.lock").symlink_to(
        elsewhere
    )

    assert install_names.main(["move", "--platform", "Linux"]) == 1

    assert elsewhere.read_text(encoding="utf-8") == "keep\n"
    assert (linux_env["config"] / "systemd" / "user" / "exomem.service").is_file()
