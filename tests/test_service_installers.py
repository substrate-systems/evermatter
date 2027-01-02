"""Contract tests for native one-command service installation."""

# Release boundary: every module string here stays `exomem`; its stubs and assertions name the modules that the operator scripts keep as `exomem`; the D5 removal review flips it.
from __future__ import annotations

import ast
import json
import os
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from benchmark_capabilities import require_posix_executable_scripts

from evermatter.service_python import REQUEST

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = ROOT / "scripts" / "install-service.sh"
COMMON_SH = ROOT / "scripts" / "_service-common.sh"
TRANSITION_TOOL = ROOT / "scripts" / "service-transition-receipt.py"


def _write_executable(path: Path, body: str) -> None:
    path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _fake_python(path: Path) -> None:
    _write_executable(
        path,
        r'''
        #!/usr/bin/python3
        import html
        import os
        import plistlib
        import re
        import runpy
        import shlex
        import stat
        import sys
        from pathlib import Path

        trace = Path(os.environ["TRACE_FILE"])

        def log(message):
            with trace.open("a", encoding="utf-8") as handle:
                handle.write(message + "\n")

        if len(sys.argv) >= 4 and sys.argv[1] == "-I" and Path(sys.argv[2]).name == "managed_stop.py":
            action = sys.argv[3]
            if action == "capability":
                print(os.environ.get("FAKE_MANAGED_STOP_CAPABILITY", "legacy"))
                raise SystemExit(0)
            if action in ("preflight-helper", "install-helper"):
                log(action)
                raise SystemExit(int(os.environ.get("FAKE_MANAGED_STOP_FAILURE") == action))

        if len(sys.argv) == 3 and Path(sys.argv[2]).name == "service_python.py":
            raise SystemExit(3 if Path(os.environ["FAKE_OLD_SQLITE_FILE"]).exists() else 0)

        if len(sys.argv) == 8 and sys.argv[1] == "-I" and sys.argv[3] == "verify-unit-runtime":
            assert Path(sys.argv[2]).name == "managed_stop.py"
            log("verify loaded runtime")
            raise SystemExit(0)

        if len(sys.argv) > 1 and Path(sys.argv[1]).name == "service-transition-receipt.py":
            script = sys.argv[1]
            sys.argv = sys.argv[1:]
            runpy.run_path(script, run_name="__main__")

        if len(sys.argv) == 3 and sys.argv[1] == "-" and Path(sys.argv[2]).suffix == ".service":
            program = sys.stdin.read()
            sys.argv = sys.argv[1:]
            exec(compile(program, "<managed_runtime>", "exec"), {"__name__": "__main__"})
            raise SystemExit(0)

        if len(sys.argv) == 4 and sys.argv[1] == "-":
            program = sys.stdin.read()
            sys.argv = sys.argv[1:]
            exec(compile(program, "<managed_bootstrap_record>", "exec"), {"__name__": "__main__"})
            raise SystemExit(0)

        if len(sys.argv) >= 3 and sys.argv[1] == "-" and Path(sys.argv[2]).name == "managed-install.json":
            program = sys.stdin.read()
            sys.argv = sys.argv[1:]
            exec(compile(program, "<managed_install_manifest>", "exec"), {"__name__": "__main__"})
            raise SystemExit(0)

        if len(sys.argv) == 5 and sys.argv[1] == "-":
            # Run the installer's real publisher rather than a paraphrase of
            # it. This program is plain stdlib and it owns the invariants that
            # matter here -- atomic replacement, owner-only permissions, and
            # retaining the configuration it is about to destroy -- so a
            # stand-in that reimplements it tests the stand-in instead.
            program = sys.stdin.read()
            sys.argv = sys.argv[1:]
            log("durably publish service env")
            exec(compile(program, "<durable_publish_service_env>", "exec"), {"__name__": "__main__"})
            raise SystemExit(0)

        if len(sys.argv) == 6 and sys.argv[1] == "-":
            _, _, unit_raw, platform, preferred, mode = sys.argv
            unit = Path(unit_raw)
            existing = ""
            if platform == "Darwin":
                binding_path = unit
                payload = plistlib.loads(unit.read_bytes())
                existing = str(
                    payload.get("EnvironmentVariables", {}).get(
                        "EVERMATTER_STATE_ROOT", ""
                    )
                ).strip()
            else:
                unit_text = unit.read_text(encoding="utf-8")
                match = re.search(r"(?m)^EnvironmentFile=([^\n]+)$", unit_text)
                assert match is not None
                encoded = match.group(1).strip().lstrip("-")
                env_path = Path(
                    re.sub(
                        r"\\x([0-9A-Fa-f]{2})",
                        lambda item: chr(int(item.group(1), 16)),
                        encoded,
                    )
                )
                binding_path = env_path
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    if line.startswith("EVERMATTER_STATE_ROOT="):
                        existing = line.split("=", 1)[1].strip().strip('"')
            if mode == "binding-path":
                print(binding_path.resolve())
                raise SystemExit(0)
            selected = str(Path(existing or preferred.strip()).resolve())
            assert Path(selected).is_absolute()
            if mode == "bind":
                if existing and str(Path(existing).resolve()) != str(Path(preferred).resolve()):
                    raise SystemExit("state root mismatch")
                log("bind state root")
            print(selected)
            raise SystemExit(0)

        if len(sys.argv) > 1 and sys.argv[1] == "-" and len(sys.argv) == 7:
            _, _, env_path, systemd_path, process_path, xml_path, log_dir = sys.argv
            assert Path(systemd_path) != Path(os.environ["FAKE_SERVICE_ENV_FILE"])
            values = {}
            for raw in Path(env_path).read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("\"'")
            values.setdefault("EVERMATTER_LOG_DIR", log_dir)
            values["EVERMATTER_STATE_ROOT"] = os.environ["EXOMEM_MANAGED_STATE_ROOT_DEFAULT"]
            values.setdefault("PATH", os.environ["PATH"])
            Path(systemd_path).write_text(
                "".join(f'{key}="{value}"\n' for key, value in values.items()),
                encoding="utf-8",
            )
            Path(process_path).write_text(
                "".join(f"export {key}={shlex.quote(value)}\n" for key, value in values.items()),
                encoding="utf-8",
            )
            xml = ["    <key>EnvironmentVariables</key>", "    <dict>"]
            for key, value in values.items():
                xml += [f"        <key>{html.escape(key)}</key>", f"        <string>{html.escape(value)}</string>"]
            xml.append("    </dict>")
            Path(xml_path).write_text("\n".join(xml) + "\n", encoding="utf-8")
            for output in (systemd_path, process_path, xml_path):
                Path(output).chmod(stat.S_IRUSR | stat.S_IWUSR)
            log("render environment")
            raise SystemExit(0)

        if len(sys.argv) > 1 and sys.argv[1] == "-" and len(sys.argv) == 11:
            _, _, src, dest, env_xml, python, working_dir, host, port, log_dir, label = sys.argv
            text = Path(src).read_text(encoding="utf-8")
            replacements = {
                "__VENV_PYTHON__": python,
                "__WORKING_DIRECTORY__": working_dir,
                "__BIND_HOST__": host,
                "__PORT__": port,
                "__LOG_DIR__": log_dir,
                "__LABEL__": label,
            }
            for marker, value in replacements.items():
                text = text.replace(marker, html.escape(value))
            text = text.replace("    __ENVIRONMENT_VARIABLES__\n", Path(env_xml).read_text(encoding="utf-8"))
            Path(dest).write_text(text, encoding="utf-8")
            log("render launchd")
            raise SystemExit(0)

        if len(sys.argv) > 1 and sys.argv[1] == "-" and len(sys.argv) == 10:
            _, _, src, dest, python, working_dir, env_file, host, port, unit_name = sys.argv
            text = Path(src).read_text(encoding="utf-8")
            try:
                online_cpus = len(os.sched_getaffinity(0))
            except (AttributeError, OSError):
                online_cpus = os.cpu_count() or 1
            def scalar_path(value):
                escaped = {" ": "\\x20", "\t": "\\x09", "\n": "\\x0a", "\r": "\\x0d", "\\": "\\x5c"}
                return "".join(escaped.get(char, char) for char in value)
            replacements = {
                "__VENV_PYTHON__": python.replace("\\", "\\\\").replace('"', '\\"'),
                "__WORKING_DIRECTORY__": scalar_path(working_dir),
                "__MANAGED_RUNTIME_DIR__": str(Path(working_dir) / "managed").replace("\\", "\\\\").replace('"', '\\"'),
                "__SERVICE_ENV_FILE__": scalar_path(env_file),
                "__BIND_HOST__": host,
                "__PORT__": port,
                "__CPU_QUOTA__": f"{min(400, 50 * max(1, online_cpus))}%",
                "__UNIT_NAME__": unit_name,
            }
            for marker, value in replacements.items():
                text = text.replace(marker, value)
            Path(dest).write_text(text, encoding="utf-8")
            log("render systemd")
            raise SystemExit(0)

        if sys.argv[1:4] == ["-I", "-m", "evermatter.read_engine_install"]:
            log("fetch read engine")
            raise SystemExit(int(os.environ.get("FAKE_READ_ENGINE_EXIT", "0")))

        if sys.argv[1:4] == ["-I", "-m", "exomem.canary_systemd"]:
            log("canary " + " ".join(sys.argv[4:]))
            raise SystemExit(int(os.environ.get("FAKE_CANARY_EXIT", "0")))

        if sys.argv[1:3] == ["-m", "exomem"] and "maintain" in sys.argv:
            assert "--migrate-state" in sys.argv
            assert "--offline" in sys.argv
            log("migrate state offline")
            raise SystemExit(0)

        if sys.argv[1:3] == ["-m", "exomem"] and "doctor" in sys.argv:
            if "--help" in sys.argv:
                print("  --canary-observes-another-service")
                raise SystemExit(0)
            profile = sys.argv[sys.argv.index("--profile") + 1]
            another = " canary-observes-another-service" if "--canary-observes-another-service" in sys.argv else ""
            log(f"doctor {profile}{another}")
            if os.environ.get("FAKE_DOCTOR_FAIL_PROFILE") == profile:
                raise SystemExit(1)
            raise SystemExit(0)

        if len(sys.argv) > 2 and sys.argv[1] == "-c" and "importlib.metadata" in sys.argv[2]:
            print(os.environ.get("FAKE_INSTALLED_VERSION", "9.9.9"))
            raise SystemExit(0)

        raise SystemExit(0)
        ''',
    )


def _fixture(tmp_path: Path, *, os_name: str = "Linux", arch: str = "x86_64") -> tuple[dict[str, str], Path, Path]:
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    service_root = tmp_path / "service root"
    trace = tmp_path / "trace.log"
    env_file = tmp_path / ".env"
    service_state = tmp_path / "service.state"
    worker_pid = tmp_path / "worker.pid"
    next_pid = tmp_path / "next.pid"
    listener = tmp_path / "listener.pid"
    home.mkdir()
    bin_dir.mkdir()
    (service_root / ".venv" / "bin").mkdir(parents=True)
    trace.touch()
    next_pid.write_text("4201\n", encoding="ascii")
    env_file.write_text(
        "\n".join(
            [
                f"EVERMATTER_VAULT_PATH={tmp_path / 'vault'}",
                "EVERMATTER_BASE_URL=https://memory.example.test",
                "EVERMATTER_GITHUB_USERNAME=test-user",
                "GITHUB_CLIENT_ID=test-client",
                "GITHUB_CLIENT_SECRET=secret&value",
                "EVERMATTER_JWT_SECRET=test-jwt-secret",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _fake_python(service_root / ".venv" / "bin" / "python")

    _write_executable(
        bin_dir / "uname",
        f'''
        #!/bin/sh
        if [ "$1" = "-m" ]; then
            printf '%s\n' "{arch}"
        else
            printf '%s\n' "{os_name}"
        fi
        ''',
    )
    _write_executable(
        bin_dir / "uv",
        '''
        #!/bin/sh
        if [ -n "${FAKE_EXPECT_STATE_ROOT:-}" ]; then
            expected="EVERMATTER_STATE_ROOT=\\\"${FAKE_EXPECT_STATE_ROOT}\\\""
            grep -Fx "$expected" "$FAKE_SERVICE_ENV_FILE" >/dev/null || exit 1
        fi
        printf 'uv %s\n' "$*" >> "$TRACE_FILE"
        case "$*" in
            *--managed-python*)
                [ -z "${FAKE_UV_LACKS_PYTHON:-}" ] || exit 2
                # In its shared directory, uv moves the link that every other environment starts through.
                case "${UV_PYTHON_INSTALL_DIR:-}" in
                    */.venv-python) ;;
                    *) echo "uv changed the shared Python" >> "$TRACE_FILE" ;;
                esac
                case "$*" in *--allow-existing*) rm -f "$FAKE_OLD_SQLITE_FILE" ;; esac
                ;;
        esac
        if [ "$1" = "venv" ]; then
            venv=""
            shift
            while [ $# -gt 0 ]; do
                case "$1" in
                    --python) shift 2 ;;
                    -*) shift ;;
                    *) venv="$1"; shift ;;
                esac
            done
            if [ -n "${FAKE_NEW_VENV_PYTHON:-}" ]; then
                mkdir -p "$venv/bin"
                cp "$FAKE_NEW_VENV_PYTHON" "$venv/bin/python"
            elif [ "$(basename "$venv")" = "lock-probe" ]; then
                # The managed install reads the release's lock from a scratch venv. The probe prints
                # FAKE_RELEASE_LOCK; printing nothing is a release without locks, so the install resolves.
                mkdir -p "$venv/bin"
                printf '#!/bin/sh\nprintf "%%s" "${FAKE_RELEASE_LOCK:-}"\n' > "$venv/bin/python"
                chmod +x "$venv/bin/python"
            fi
        fi
        if [ -n "${FAKE_UV_FAIL_ONCE_MARKER:-}" ] \
            && [ ! -e "$FAKE_UV_FAIL_ONCE_MARKER" ]; then
            : > "$FAKE_UV_FAIL_ONCE_MARKER"
            exit 1
        fi
        exit 0
        ''',
    )
    _write_executable(
        bin_dir / "systemctl",
        '''
        #!/bin/sh
        printf 'systemctl %s\n' "$*" >> "$TRACE_FILE"
        if [ "$1" = "--user" ] && [ "$2" = "show" ]; then
            case "${5:-}" in
                MainPID)
                    if [ "$(cat "$FAKE_SERVICE_STATE_FILE" 2>/dev/null)" = "running" ] \
                        && [ -f "$FAKE_WORKER_PID_FILE" ]; then
                        cat "$FAKE_WORKER_PID_FILE"
                    else
                        printf '0\n'
                    fi
                    ;;
                ActiveState)
                    cat "$FAKE_SERVICE_STATE_FILE" 2>/dev/null || printf 'inactive\n'
                    ;;
            esac
            exit 0
        fi
        if [ "$1" = "--user" ] && [ "$2" = "stop" ]; then
            printf 'inactive\n' > "$FAKE_SERVICE_STATE_FILE"
            rm -f "$FAKE_WORKER_PID_FILE" "$FAKE_LISTENER_FILE"
            exit 0
        fi
        if [ "$1" = "--user" ] && [ "$2" = "start" ]; then
            pid=$(( $(cat "$FAKE_NEXT_PID_FILE") + 1 ))
            printf '%s\n' "$pid" > "$FAKE_NEXT_PID_FILE"
            printf '%s\n' "$pid" > "$FAKE_WORKER_PID_FILE"
            printf '%s\n' "$pid" > "$FAKE_LISTENER_FILE"
            printf 'running\n' > "$FAKE_SERVICE_STATE_FILE"
            exit 0
        fi
        exit 0
        ''',
    )
    _write_executable(
        bin_dir / "launchctl",
        '''
        #!/bin/sh
        printf 'launchctl %s\n' "$*" >> "$TRACE_FILE"
        if [ "$1" = "print" ]; then
            if [ "$(cat "$FAKE_SERVICE_STATE_FILE" 2>/dev/null)" != "running" ] \
                || [ ! -f "$FAKE_WORKER_PID_FILE" ]; then
                exit 1
            fi
            printf '{\n    pid = %s\n}\n' "$(cat "$FAKE_WORKER_PID_FILE")"
            exit 0
        fi
        if [ "$1" = "bootout" ]; then
            printf 'inactive\n' > "$FAKE_SERVICE_STATE_FILE"
            rm -f "$FAKE_WORKER_PID_FILE" "$FAKE_LISTENER_FILE"
            exit 0
        fi
        if [ "$1" = "kickstart" ]; then
            pid=$(( $(cat "$FAKE_NEXT_PID_FILE") + 1 ))
            printf '%s\n' "$pid" > "$FAKE_NEXT_PID_FILE"
            printf '%s\n' "$pid" > "$FAKE_WORKER_PID_FILE"
            printf '%s\n' "$pid" > "$FAKE_LISTENER_FILE"
            printf 'running\n' > "$FAKE_SERVICE_STATE_FILE"
            exit 0
        fi
        exit 0
        ''',
    )
    _write_executable(
        bin_dir / "ps",
        '''
        #!/bin/sh
        if [ "$1" = "-p" ] \
            && [ "$(cat "$FAKE_SERVICE_STATE_FILE" 2>/dev/null)" = "running" ] \
            && [ "${2:-}" = "$(cat "$FAKE_WORKER_PID_FILE" 2>/dev/null)" ]; then
            printf '%s\n' "$2"
        fi
        exit 0
        ''',
    )
    _write_executable(
        bin_dir / "lsof",
        '''
        #!/bin/sh
        if [ -f "$FAKE_LISTENER_FILE" ]; then
            cat "$FAKE_LISTENER_FILE"
            exit 0
        fi
        exit 1
        ''',
    )
    _write_executable(
        bin_dir / "plutil",
        '''
        #!/bin/sh
        for file do :; done
        sed -n 's:.*<string>\\(com\\.[^<]*\\)</string>.*:\\1:p' "$file" | head -n1
        ''',
    )
    _write_executable(
        bin_dir / "loginctl",
        '''
        #!/bin/sh
        printf 'loginctl %s\n' "$*" >> "$TRACE_FILE"
        if [ "$1" = "show-user" ]; then
            printf 'yes\n'
        fi
        exit 0
        ''',
    )
    _write_executable(
        bin_dir / "curl",
        '''
        #!/bin/sh
        printf 'curl %s\n' "$*" >> "$TRACE_FILE"
        case "${*}" in
            *"/health") printf '{"version":"%s"}' "${FAKE_LIVE_VERSION:-9.9.9}" ;;
            *) printf '%s' "${FAKE_HTTP_STATUS:-401}" ;;
        esac
        exit 0
        ''',
    )

    env = os.environ.copy()
    env.pop("EVERMATTER_STATE_ROOT", None)
    env.pop("XDG_STATE_HOME", None)
    env.update(
        {
            "HOME": str(home),
            "USER": "test-user",
            "PATH": f"{bin_dir}:{env['PATH']}",
            "TRACE_FILE": str(trace),
            "FAKE_SERVICE_STATE_FILE": str(service_state),
            "FAKE_WORKER_PID_FILE": str(worker_pid),
            "FAKE_NEXT_PID_FILE": str(next_pid),
            "FAKE_LISTENER_FILE": str(listener),
            "FAKE_OLD_SQLITE_FILE": str(tmp_path / "old-sqlite"),
            "FAKE_INSTALLED_VERSION": "9.9.9",
            "FAKE_LIVE_VERSION": "9.9.9",
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "FAKE_SERVICE_ENV_FILE": str(tmp_path / "config" / "evermatter" / "service.env"),
        }
    )
    return env, service_root, env_file


def _invoke(
    env: dict[str, str],
    service_root: Path,
    env_file: Path,
    *args: str,
    creation_umask: int = -1,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--release",
            "--service-root",
            str(service_root),
            "--env-file",
            str(env_file),
            *args,
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        umask=creation_umask,
    )


def _run(
    tmp_path: Path,
    *args: str,
    os_name: str = "Linux",
    arch: str = "x86_64",
) -> tuple[subprocess.CompletedProcess[str], Path, Path, dict[str, str]]:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path, os_name=os_name, arch=arch)
    result = _invoke(env, service_root, env_file, *args)
    return result, service_root, Path(env["TRACE_FILE"]), env


def test_linux_release_install_renders_env_gates_then_verifies(tmp_path: Path) -> None:
    result, service_root, trace_path, env = _run(tmp_path, "--profile", "hybrid")

    assert result.returncode == 0, result.stderr
    trace = trace_path.read_text(encoding="utf-8")
    assert "uv pip install --upgrade --python" in trace
    assert "exomem[embeddings]" in trace
    assert trace.index("uv pip install") < trace.index("migrate state offline")
    assert trace.index("migrate state offline") < trace.index("doctor hybrid")
    assert trace.index("doctor hybrid") < trace.index("doctor remote")
    assert trace.index("doctor remote") < trace.index("systemctl --user daemon-reload")
    assert trace.index("systemctl --user enable evermatter") < trace.index(
        "systemctl --user start evermatter"
    )
    assert trace.index("systemctl --user start evermatter") < trace.index("curl ")

    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "evermatter.service"
    unit_text = unit.read_text(encoding="utf-8")
    assert str(service_root / ".venv" / "bin" / "python") in unit_text
    assert "EnvironmentFile=" in unit_text
    assert "CPUWeight=20" in unit_text
    assert f"CPUQuota={min(400, 50 * max(1, len(os.sched_getaffinity(0))))}%" in unit_text
    assert "__" not in unit_text

    if shutil.which("systemd-analyze"):
        verified = subprocess.run(
            ["systemd-analyze", "verify", str(unit)],
            text=True,
            capture_output=True,
            check=False,
        )
        assert verified.returncode == 0, verified.stderr

    service_env = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "service.env"
    service_env_text = service_env.read_text(encoding="utf-8")
    assert "GITHUB_CLIENT_SECRET=" in service_env_text
    expected_state_root = Path(env["HOME"]) / ".local" / "state" / "evermatter" / "state"
    assert f'EVERMATTER_STATE_ROOT="{expected_state_root}"' in service_env_text
    assert stat.S_IMODE(service_env.stat().st_mode) == 0o600
    assert "-> 401 (healthy, OAuth enforced)" in result.stdout
    assert "version:    9.9.9" in result.stdout


def test_an_existing_old_install_keeps_its_names_on_a_rerun(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr

    config_base = Path(env["XDG_CONFIG_HOME"])
    new_unit = config_base / "systemd" / "user" / "evermatter.service"
    old_unit = new_unit.with_name("exomem.service")
    old_unit.write_text(
        new_unit.read_text(encoding="utf-8").replace(
            str(config_base / "evermatter" / "service.env"),
            str(config_base / "exomem" / "service.env"),
        ),
        encoding="utf-8",
    )
    new_unit.unlink()
    (config_base / "exomem").mkdir()
    (config_base / "evermatter" / "service.env").rename(config_base / "exomem" / "service.env")
    trace_path = Path(env["TRACE_FILE"])
    trace_path.write_text("", encoding="utf-8")

    second = _invoke(env, service_root, env_file, "--profile", "lean")

    assert second.returncode == 0, second.stderr
    assert old_unit.is_file()
    assert (config_base / "exomem" / "service.env").is_file()
    assert not new_unit.exists()
    assert not (config_base / "evermatter" / "service.env").exists()
    trace = trace_path.read_text(encoding="utf-8")
    assert "systemctl --user start exomem" in trace
    assert "systemctl --user start evermatter" not in trace


def test_release_install_creates_private_ancestors_under_a_permissive_umask(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, template_root, env_file = _fixture(tmp_path)
    env["FAKE_NEW_VENV_PYTHON"] = str(template_root / ".venv" / "bin" / "python")
    application_root = tmp_path / "application"
    service_root = application_root / "service"

    result = _invoke(env, service_root, env_file, "--profile", "lean", creation_umask=0o002)

    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(application_root.stat().st_mode) == 0o700
    assert stat.S_IMODE(service_root.stat().st_mode) == 0o700


def test_release_install_preserves_permissions_on_an_existing_service_root(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    service_root.chmod(0o775)

    result = _invoke(env, service_root, env_file, "--profile", "lean", creation_umask=0o002)

    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(service_root.stat().st_mode) == 0o775


def test_linux_fresh_install_persists_the_state_root_before_target_install(
    tmp_path: Path,
) -> None:
    env, service_root, env_file = _fixture(tmp_path)
    expected_state_root = tmp_path / "home" / ".local" / "state" / "evermatter" / "state"
    env["FAKE_EXPECT_STATE_ROOT"] = str(expected_state_root)

    result = _invoke(env, service_root, env_file, "--profile", "lean")

    assert result.returncode == 0, result.stderr
    service_env = Path(env["FAKE_SERVICE_ENV_FILE"])
    assert f'EVERMATTER_STATE_ROOT="{expected_state_root}"' in service_env.read_text(
        encoding="utf-8"
    )


def test_linux_fresh_install_retry_keeps_its_persisted_state_root(tmp_path: Path) -> None:
    env, service_root, env_file = _fixture(tmp_path)
    initial_state_root = tmp_path / "first-state-root"
    env["EVERMATTER_STATE_ROOT"] = str(initial_state_root)
    env["FAKE_EXPECT_STATE_ROOT"] = str(initial_state_root)
    failure_marker = tmp_path / "uv-failed-once"
    env["FAKE_UV_FAIL_ONCE_MARKER"] = str(failure_marker)
    service_env = Path(env["FAKE_SERVICE_ENV_FILE"])

    def diagnostics(result: subprocess.CompletedProcess[str]) -> str:
        trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
        service_env_text = (
            service_env.read_text(encoding="utf-8") if service_env.is_file() else "<missing>"
        )
        return (
            f"returncode={result.returncode}\n"
            f"stderr:\n{result.stderr}\n"
            f"trace:\n{trace}\n"
            f"service.env:\n{service_env_text}"
        )

    failed = _invoke(env, service_root, env_file, "--profile", "lean")

    assert failed.returncode != 0, failed.stderr + failed.stdout
    assert failure_marker.is_file(), diagnostics(failed)
    service_env_text = (
        service_env.read_text(encoding="utf-8") if service_env.is_file() else ""
    )
    service_env_entries = [
        line
        for line in service_env_text.splitlines()
        if line.startswith("EVERMATTER_STATE_ROOT=")
    ]
    assert service_env_entries == [f'EVERMATTER_STATE_ROOT="{initial_state_root}"'], (
        diagnostics(failed)
    )
    env["EVERMATTER_STATE_ROOT"] = str(tmp_path / "different-state-root")
    resumed = _invoke(env, service_root, env_file, "--profile", "lean")

    assert resumed.returncode == 0, diagnostics(resumed)
    assert f'EVERMATTER_STATE_ROOT="{initial_state_root}"' in service_env.read_text(
        encoding="utf-8"
    )


def test_posix_service_env_publication_flushes_and_replaces_a_staged_file() -> None:
    text = INSTALL_SH.read_text(encoding="utf-8")

    assert 'durable_publish_service_env "$SERVICE_ENV_STAGING_FILE"' in text
    assert "os.fsync(handle.fileno())" in text
    assert "os.replace(temporary, destination)" in text
    assert "os.fsync(directory_fd)" in text
    assert "Path(systemd_path).write_text" not in text


def test_default_release_profile_is_standard_multimodal(tmp_path: Path) -> None:
    result, _, trace_path, _ = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    trace = trace_path.read_text(encoding="utf-8")
    assert "exomem[embeddings,media,link]" in trace
    assert "doctor standard" in trace


def test_macos_arm64_standard_adds_mlx(tmp_path: Path) -> None:
    result, _, trace_path, _ = _run(tmp_path, os_name="Darwin", arch="arm64")

    assert result.returncode == 0, result.stderr
    assert "exomem[embeddings,media,link,media-mlx]" in trace_path.read_text(encoding="utf-8")


def test_macos_arm64_media_adds_mlx_and_launchd_environment(tmp_path: Path) -> None:
    result, _, trace_path, env = _run(
        tmp_path,
        "--profile",
        "media",
        os_name="Darwin",
        arch="arm64",
    )

    assert result.returncode == 0, result.stderr
    trace = trace_path.read_text(encoding="utf-8")
    assert "exomem[embeddings,media,vision,diarization,ocr-second-reader,link,media-mlx]" in trace
    assert trace.index("doctor remote") < trace.index("launchctl bootstrap")
    assert trace.index("launchctl kickstart") < trace.index("curl ")

    plist = Path(env["HOME"]) / "Library" / "LaunchAgents" / "com.evermatter.plist"
    plist_text = plist.read_text(encoding="utf-8")
    assert "<string>com.evermatter</string>" in plist_text
    assert "<key>EnvironmentVariables</key>" in plist_text
    assert "<key>PATH</key>" in plist_text
    assert "secret&amp;value" in plist_text
    assert "__" not in plist_text
    assert stat.S_IMODE(plist.stat().st_mode) == 0o600


def test_doctor_failure_leaves_the_service_stopped(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    env["FAKE_DOCTOR_FAIL_PROFILE"] = "hybrid"
    result = subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--release",
            "--profile",
            "hybrid",
            "--service-root",
            str(service_root),
            "--env-file",
            str(env_file),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    assert trace.index("migrate state offline") < trace.index("doctor hybrid")
    assert "doctor hybrid" in trace
    assert "systemctl --user start evermatter" not in trace
    assert "systemctl --user stop evermatter" in trace
    assert "launchctl" not in trace
    assert Path(env["FAKE_SERVICE_STATE_FILE"]).read_text(encoding="ascii").strip() == "inactive"


def test_http_200_stops_service_and_fails_closed(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    env["FAKE_HTTP_STATUS"] = "200"
    result = subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--release",
            "--profile",
            "lean",
            "--service-root",
            str(service_root),
            "--env-file",
            str(env_file),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert "OAuth is not enforced" in result.stderr
    trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    assert "curl " in trace
    assert "systemctl --user stop evermatter" in trace


def test_live_version_mismatch_stops_service_and_fails_closed(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    env["FAKE_LIVE_VERSION"] = "9.9.8"

    result = _invoke(env, service_root, env_file, "--profile", "lean")

    assert result.returncode != 0
    assert "live service version '9.9.8' differs" in result.stderr
    trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    assert "curl -fsS --max-time 5 http://127.0.0.1:8765/health" in trace
    assert "systemctl --user stop evermatter" in trace
    assert Path(env["FAKE_SERVICE_STATE_FILE"]).read_text(
        encoding="ascii"
    ).strip() == "inactive"


def test_ss_socket_without_visible_pid_is_not_reported_unbound(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "ss",
        '''
        #!/bin/sh
        printf 'LISTEN 0 128 127.0.0.1:8765 0.0.0.0:*\n'
        ''',
    )
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    result = subprocess.run(
        [
            "bash",
            "-c",
            '''
            command() {
                if [[ "$1" == "-v" && "$2" == "lsof" ]]; then
                    return 1
                fi
                builtin command "$@"
            }
            . "$1"
            evermatter_assert_listener_unbound 8765
            ''',
            "listener-proof",
            str(COMMON_SH),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert "cannot prove listener port 8765 is unbound" in result.stderr


def test_ss_mixed_visible_and_hidden_listeners_are_not_a_complete_pid_proof(
    tmp_path: Path,
) -> None:
    require_posix_executable_scripts()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "ss",
        '''
        #!/bin/sh
        printf '%s\n' \
          'LISTEN 0 128 127.0.0.1:8765 0.0.0.0:* users:(("python",pid=4312,fd=3))' \
          'LISTEN 0 128 0.0.0.0:8765 0.0.0.0:*'
        ''',
    )
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    result = subprocess.run(
        [
            "bash",
            "-c",
            '''
            command() {
                if [[ "$1" == "-v" && "$2" == "lsof" ]]; then
                    return 1
                fi
                builtin command "$@"
            }
            . "$1"
            evermatter_listener_pids 8765
            ''',
            "ambiguous-listener-proof",
            str(COMMON_SH),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0


def test_posix_resume_refuses_a_detached_non_listening_writer_until_it_exits(
    tmp_path: Path,
) -> None:
    require_posix_executable_scripts()
    database = tmp_path / "legacy.sqlite"
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); "
                "db.execute('create table writes(value text)'); "
                "db.execute(\"insert into writes values ('before')\"); db.commit(); "
                "print('READY', flush=True); assert sys.stdin.readline().strip()=='commit'; "
                "db.execute(\"insert into writes values ('after')\"); db.commit(); "
                "print('COMMITTED', flush=True); db.close()"
            ),
            str(database),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert child.stdin is not None and child.stdout is not None
    assert child.stdout.readline().strip() == "READY"
    receipt = tmp_path / "receipts" / "evermatter.json"
    binding = tmp_path / "service.env"
    state_root = tmp_path / "state"
    vault = tmp_path / "vault"
    identity = [
        "--path",
        str(receipt),
        "--service-id",
        "exomem",
        "--binding-path",
        str(binding),
        "--state-root",
        str(state_root),
        "--vault",
        str(vault),
        "--target-port",
        "8765",
    ]
    created = subprocess.run(
        [
            sys.executable,
            str(TRANSITION_TOOL),
            "create",
            *identity,
            "--port",
            "8765",
            "--worker-pid",
            str(child.pid),
            "--listener-pid",
            str(child.pid),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert created.returncode == 0, created.stderr
    driver = """
        . "$1"
        evermatter_service_is_stopped() { return 0; }
        evermatter_listener_pids() { return 0; }
        evermatter_assert_stopped_resume_authority \
            "$2" "$3" exomem "$4" "$5" "$6" 8765
    """

    def resume() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash",
                "-c",
                driver,
                "posix-receipt-driver",
                str(COMMON_SH),
                sys.executable,
                str(receipt),
                str(binding),
                str(state_root),
                str(vault),
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    try:
        refused = resume()
        assert refused.returncode != 0
        assert f"captured transition pid {child.pid} is still alive" in refused.stderr
        child.stdin.write("commit\n")
        child.stdin.flush()
        assert child.stdout.readline().strip() == "COMMITTED"
        _, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, stderr
        accepted = resume()
        assert accepted.returncode == 0, accepted.stderr
        with sqlite3.connect(database) as reader:
            assert reader.execute("select value from writes order by rowid").fetchall() == [
                ("before",),
                ("after",),
            ]
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


@pytest.mark.parametrize("receipt_phase", ("starting", "started"))
def test_posix_failed_start_publishes_new_listener_before_resume_can_be_authorized(
    tmp_path: Path, receipt_phase: str,
) -> None:
    require_posix_executable_scripts()
    database = tmp_path / "failed-start.sqlite"
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); "
                "db.execute('create table writes(value text)'); "
                "db.execute(\"insert into writes values ('before')\"); db.commit(); "
                "print('LISTENING', flush=True); "
                "assert sys.stdin.readline().strip()=='close'; print('CLOSED', flush=True); "
                "assert sys.stdin.readline().strip()=='commit'; "
                "db.execute(\"insert into writes values ('after')\"); db.commit(); "
                "print('COMMITTED', flush=True); db.close()"
            ),
            str(database),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert child.stdin is not None and child.stdout is not None
    assert child.stdout.readline().strip() == "LISTENING"
    receipt = tmp_path / "receipts" / "evermatter.json"
    binding = tmp_path / "service.env"
    state_root = tmp_path / "state"
    vault = tmp_path / "vault"
    target_worker_pid = 2147482999
    identity = [
        "--path",
        str(receipt),
        "--service-id",
        "exomem",
        "--binding-path",
        str(binding),
        "--state-root",
        str(state_root),
        "--vault",
        str(vault),
        "--target-port",
        "8765",
    ]
    created = subprocess.run(
        [
            sys.executable,
            str(TRANSITION_TOOL),
            "create",
            *identity,
            "--port",
            "8764",
            "--worker-pid",
            "2147483000",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert created.returncode == 0, created.stderr
    transitioned = subprocess.run(
        [sys.executable, str(TRANSITION_TOOL), "phase", *identity, "--phase", receipt_phase],
        text=True,
        capture_output=True,
        check=False,
    )
    assert transitioned.returncode == 0, transitioned.stderr
    publish_driver = r'''
        . "$1"
        evermatter_listener_pids() {
            [[ "$1" == 8765 ]] && printf '%s\n' "$LISTENER_PID"
            return 0
        }
        evermatter_publish_failed_transition_receipt \
            "$2" "$3" exomem "$4" "$5" "$6" 8765 "$TARGET_WORKER_PID"
    '''
    env = os.environ.copy()
    env["LISTENER_PID"] = str(child.pid)
    env["TARGET_WORKER_PID"] = str(target_worker_pid)
    published = subprocess.run(
        [
            "bash",
            "-c",
            publish_driver,
            "posix-failed-start-publisher",
            str(COMMON_SH),
            sys.executable,
            str(receipt),
            str(binding),
            str(state_root),
            str(vault),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert published.returncode == 0, published.stderr
    verified = subprocess.run(
        [sys.executable, str(TRANSITION_TOOL), "verify", *identity, "--json"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert verified.returncode == 0, verified.stderr
    proof_pids = json.loads(verified.stdout)["proof_pids"]
    assert child.pid in proof_pids
    assert target_worker_pid in proof_pids

    resume_driver = r'''
        . "$1"
        evermatter_service_is_stopped() { return 0; }
        evermatter_listener_pids() { return 0; }
        evermatter_assert_stopped_resume_authority \
            "$2" "$3" exomem "$4" "$5" "$6" 8765
    '''

    def resume() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash",
                "-c",
                resume_driver,
                "posix-failed-start-resume",
                str(COMMON_SH),
                sys.executable,
                str(receipt),
                str(binding),
                str(state_root),
                str(vault),
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    try:
        child.stdin.write("close\n")
        child.stdin.flush()
        assert child.stdout.readline().strip() == "CLOSED"
        refused = resume()
        assert refused.returncode != 0
        assert f"captured transition pid {child.pid} is still alive" in refused.stderr
        child.stdin.write("commit\n")
        child.stdin.flush()
        assert child.stdout.readline().strip() == "COMMITTED"
        _, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, stderr
        accepted = resume()
        assert accepted.returncode == 0, accepted.stderr
        with sqlite3.connect(database) as reader:
            assert reader.execute("select value from writes order by rowid").fetchall() == [
                ("before",),
                ("after",),
            ]
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


@pytest.mark.parametrize("receipt_phase", ("starting", "started"))
def test_posix_failed_start_proof_failure_retains_preaccepted_phase(
    tmp_path: Path, receipt_phase: str,
) -> None:
    require_posix_executable_scripts()
    for mode in ("unavailable", "unattributable", "write-failure"):
        case = tmp_path / receipt_phase / mode
        receipt = case / "receipts" / "evermatter.json"
        binding = case / "service.env"
        state_root = case / "state"
        vault = case / "vault"
        identity = [
            "--path",
            str(receipt),
            "--service-id",
            "exomem",
            "--binding-path",
            str(binding),
            "--state-root",
            str(state_root),
            "--vault",
            str(vault),
            "--target-port",
            "8765",
        ]
        created = subprocess.run(
            [
                sys.executable,
                str(TRANSITION_TOOL),
                "create",
                *identity,
                "--port",
                "8764",
                "--worker-pid",
                "2147483000",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        assert created.returncode == 0, created.stderr
        transitioned = subprocess.run(
            [sys.executable, str(TRANSITION_TOOL), "phase", *identity, "--phase", receipt_phase],
            text=True,
            capture_output=True,
            check=False,
        )
        assert transitioned.returncode == 0, transitioned.stderr
        driver = r'''
            . "$1"
            if [[ "$FAILURE_MODE" == unavailable ]]; then
                evermatter_listener_pids() { return 2; }
            elif [[ "$FAILURE_MODE" == unattributable ]]; then
                evermatter_listener_pids() { printf 'hidden\n'; return 0; }
            else
                evermatter_listener_pids() { return 0; }
                evermatter_update_transition_receipt() { return 1; }
            fi
            evermatter_publish_failed_transition_receipt \
                "$2" "$3" exomem "$4" "$5" "$6" 8765 2147482999
        '''
        env = os.environ.copy()
        env["FAILURE_MODE"] = mode
        result = subprocess.run(
            [
                "bash",
                "-c",
                driver,
                "posix-failed-start-failure",
                str(COMMON_SH),
                sys.executable,
                str(receipt),
                str(binding),
                str(state_root),
                str(vault),
            ],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0
        assert json.loads(receipt.read_text(encoding="utf-8"))["phase"] == receipt_phase
        resume = subprocess.run(
            [
                "bash",
                "-c",
                r'''
                . "$1"
                evermatter_service_is_stopped() { return 0; }
                evermatter_listener_pids() { return 0; }
                evermatter_assert_stopped_resume_authority \
                    "$2" "$3" exomem "$4" "$5" "$6" 8765
                ''',
                "posix-failed-start-resume-refusal",
                str(COMMON_SH),
                sys.executable,
                str(receipt),
                str(binding),
                str(state_root),
                str(vault),
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        assert resume.returncode != 0
        assert "incomplete start" in resume.stderr


def test_existing_install_stops_binds_then_rolls_forward(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr
    first_pid = Path(env["FAKE_WORKER_PID_FILE"]).read_text(encoding="ascii").strip()

    # An ambient change cannot silently relocate an existing service. The
    # rendered binding remains the authority until a separate offline move.
    env["EXOMEM_STATE_ROOT"] = str(tmp_path / "different-state-root")
    trace_path = Path(env["TRACE_FILE"])
    trace_path.write_text("", encoding="utf-8")
    second = _invoke(env, service_root, env_file, "--profile", "lean")

    assert second.returncode == 0, second.stderr
    second_pid = Path(env["FAKE_WORKER_PID_FILE"]).read_text(encoding="ascii").strip()
    assert second_pid != first_pid
    trace = trace_path.read_text(encoding="utf-8")
    stop = trace.index("systemctl --user stop evermatter")
    prove = trace.index("systemctl --user show evermatter --property ActiveState --value")
    bind = trace.index("bind state root")
    install = trace.index("uv pip install")
    migrate = trace.index("migrate state offline")
    doctor = trace.index("doctor lean")
    start = trace.index("systemctl --user start evermatter")
    assert stop < prove < bind < install < migrate < doctor < start

    service_env = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "service.env"
    original_state_root = Path(env["HOME"]) / ".local" / "state" / "evermatter" / "state"
    assert f'EVERMATTER_STATE_ROOT="{original_state_root}"' in service_env.read_text(
        encoding="utf-8"
    )


def test_seamless_bootstrap_keeps_installed_environment_authoritative(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr
    service_env = Path(env["FAKE_SERVICE_ENV_FILE"])
    original = service_env.read_bytes() + b'FASTMCP_HOME="/isolated/issuer"\nEVERMATTER_AUTO_QUIET="1"\n'
    service_env.write_bytes(original)
    env_file.write_text("EVERMATTER_VAULT_PATH=/stale/checkout/vault\n", encoding="utf-8")

    enabled = subprocess.run(
        ["bash", str(INSTALL_SH), "--release", "--seamless", "--profile", "lean", "--service-root", str(service_root)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert enabled.returncode == 0, enabled.stderr
    assert service_env.read_bytes() == original
    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "evermatter.service"
    unit_text = unit.read_text(encoding="utf-8")
    assert "-I -m exomem.service_manager serve" in unit_text
    assert "--unit-name evermatter.service" in unit_text
    assert "KillMode=control-group" in unit_text
    assert "SendSIGKILL=yes" in unit_text
    assert "TimeoutStopSec=30" in unit_text
    if shutil.which("systemd-analyze"):
        verified = subprocess.run(["systemd-analyze", "verify", str(unit)], capture_output=True, text=True, check=False)
        assert verified.returncode == 0, verified.stderr

    trace = Path(env["TRACE_FILE"])
    trace.write_text("", encoding="utf-8")
    rejected = _invoke(env, service_root, env_file, "--profile", "lean")
    assert rejected.returncode != 0
    assert "managed" in rejected.stderr.lower()
    assert trace.read_text(encoding="utf-8") == ""


def test_seamless_install_installs_the_lock_its_release_carries(tmp_path: Path) -> None:
    """A managed install that resolved dependencies afresh could run other pins than the release was built with."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr
    env["FAKE_RELEASE_LOCK"] = str(tmp_path / "release" / "pylock.lean.toml")
    trace = Path(env["TRACE_FILE"])
    trace.write_text("", encoding="utf-8")

    seamless = subprocess.run(
        ["bash", str(INSTALL_SH), "--release", "--seamless", "--profile", "lean", "--service-root", str(service_root)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert seamless.returncode == 0, seamless.stderr
    steps = trace.read_text(encoding="utf-8").splitlines()
    installs = [line for line in steps if line.startswith("uv pip install")]
    assert any("--no-deps exomem" in line for line in installs), installs
    assert any(f"--requirements {env['FAKE_RELEASE_LOCK']}" in line for line in installs), installs
    # The lock is read while the old service still serves: the stopped unit waits on no probe.
    probe = next(i for i, line in enumerate(steps) if line.startswith("uv venv") and "lock-probe" in line)
    assert probe < steps.index("systemctl --user stop evermatter"), steps


@pytest.mark.parametrize("failure", ["preflight-helper", "install-helper"])
def test_fresh_seamless_install_can_retry_after_stop_helper_failure(tmp_path: Path, failure: str) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    env["FAKE_MANAGED_STOP_CAPABILITY"] = "supported"
    env["FAKE_MANAGED_STOP_FAILURE"] = failure
    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "evermatter.service"
    trace = Path(env["TRACE_FILE"])

    failed = _invoke(env, service_root, env_file, "--seamless", "--profile", "lean")

    assert failed.returncode != 0, failed.stderr
    assert not unit.exists()
    steps = trace.read_text(encoding="utf-8").splitlines()
    assert "systemctl --user start evermatter" not in steps
    assert "systemctl --user enable evermatter" not in steps
    assert "systemctl --user stop evermatter" not in steps
    if failure == "preflight-helper":
        assert "render systemd" not in steps
    else:
        assert steps.index("preflight-helper") < steps.index("render systemd") < steps.index("install-helper")
        assert steps[-1] == "systemctl --user daemon-reload"

    del env["FAKE_MANAGED_STOP_FAILURE"]
    retried = _invoke(env, service_root, env_file, "--seamless", "--profile", "lean")

    assert retried.returncode == 0, retried.stderr + retried.stdout
    assert unit.is_file()
    assert "systemctl --user start evermatter" in trace.read_text(encoding="utf-8").splitlines()


def test_installers_with_different_service_roots_share_the_unit_lock(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    import fcntl

    env, service_root, env_file = _fixture(tmp_path)
    unit_dir = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    lock = unit_dir / "evermatter.service.install.lock"

    with lock.open("w") as first_installer:
        fcntl.flock(first_installer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refused = _invoke(env, service_root.with_name("another-root"), env_file, "--seamless", "--profile", "lean")

    assert refused.returncode != 0 and "another installer, upgrade or name move holds" in refused.stderr
    assert not (unit_dir / "evermatter.service").exists()
    assert not Path(env["TRACE_FILE"]).read_text(encoding="utf-8")


def test_failed_seamless_bootstrap_resumes_only_with_stopped_receipt(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr
    service_env = Path(env["FAKE_SERVICE_ENV_FILE"])
    original = service_env.read_bytes()
    env["FAKE_HTTP_STATUS"] = "200"
    command = ["bash", str(INSTALL_SH), "--release", "--seamless", "--profile", "lean", "--service-root", str(service_root)]
    failed = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
    assert failed.returncode != 0
    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "evermatter.service"
    assert "-I -m exomem.service_manager serve" in unit.read_text(encoding="utf-8")
    assert Path(env["FAKE_SERVICE_STATE_FILE"]).read_text(encoding="ascii").strip() == "inactive"
    assert service_env.read_bytes() == original
    runtime = service_root / "managed"
    runtime.mkdir(mode=0o700, exist_ok=True)
    active = runtime / "active.json"
    serving = {
        "python": str(service_root / ".venv" / "bin" / "python"),
        "version": "9.9.9",
        "state_descriptors": [],
        "stop_reservation_protocol": 1,
    }
    active.write_text(json.dumps(serving), encoding="utf-8")
    active.chmod(0o600)

    trace = Path(env["TRACE_FILE"])
    trace.write_text("", encoding="utf-8")
    refused = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
    assert refused.returncode != 0
    assert "uv pip install" not in trace.read_text(encoding="utf-8")

    trace.write_text("", encoding="utf-8")
    mismatched = subprocess.run(
        [*command, "--resume-stopped-transition", "--package-version", "9.9.8"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert mismatched.returncode != 0
    assert "uv pip install" not in trace.read_text(encoding="utf-8")

    pending = runtime / "transition.json"
    pending.write_text(json.dumps({"target": {"python": str(active), "version": "9.9.9"}}), encoding="utf-8")
    pending.chmod(0o600)
    trace.write_text("", encoding="utf-8")
    mixed = subprocess.run(
        [*command, "--resume-stopped-transition"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert mixed.returncode != 0
    assert "uv pip install" not in trace.read_text(encoding="utf-8")
    pending.unlink()

    active.write_text(
        json.dumps({"python": str(service_root / "releases" / "other" / "bin" / "python"), "version": "9.9.9"}),
        encoding="utf-8",
    )
    trace.write_text("", encoding="utf-8")
    misbound = subprocess.run(
        [*command, "--resume-stopped-transition"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert misbound.returncode != 0
    assert "uv pip install" not in trace.read_text(encoding="utf-8")
    active.write_text(json.dumps(serving), encoding="utf-8")

    active.chmod(0o644)
    trace.write_text("", encoding="utf-8")
    exposed = subprocess.run(
        [*command, "--resume-stopped-transition"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert exposed.returncode != 0
    assert "uv pip install" not in trace.read_text(encoding="utf-8")
    active.chmod(0o600)

    env.pop("FAKE_HTTP_STATUS")
    trace.write_text("", encoding="utf-8")
    resumed = subprocess.run(
        [*command, "--resume-stopped-transition"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert resumed.returncode == 0, resumed.stderr
    assert service_env.read_bytes() == original
    assert "exomem==9.9.9" in trace.read_text(encoding="utf-8")


def test_managed_resume_refuses_a_running_unit_before_mutation(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    assert _invoke(env, service_root, env_file, "--profile", "lean").returncode == 0
    command = ["bash", str(INSTALL_SH), "--release", "--seamless", "--profile", "lean", "--service-root", str(service_root)]
    enabled = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
    assert enabled.returncode == 0, enabled.stderr
    trace = Path(env["TRACE_FILE"])
    trace.write_text("", encoding="utf-8")
    refused = subprocess.run(
        [*command, "--resume-stopped-transition"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert refused.returncode != 0
    assert "systemctl --user stop" not in trace.read_text(encoding="utf-8")
    assert "uv pip install" not in trace.read_text(encoding="utf-8")


def test_managed_resume_refuses_stopped_unit_without_bootstrap_receipt(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    assert _invoke(env, service_root, env_file, "--profile", "lean").returncode == 0
    command = ["bash", str(INSTALL_SH), "--release", "--seamless", "--profile", "lean", "--service-root", str(service_root)]
    enabled = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
    assert enabled.returncode == 0, enabled.stderr
    subprocess.run(["systemctl", "--user", "stop", "exomem"], env=env, check=True, capture_output=True)
    trace = Path(env["TRACE_FILE"])
    trace.write_text("", encoding="utf-8")
    refused = subprocess.run(
        [*command, "--resume-stopped-transition"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert refused.returncode != 0
    assert "receipt" in refused.stderr.lower()
    assert "uv pip install" not in trace.read_text(encoding="utf-8")


def test_legacy_upgrade_refuses_managed_unit_before_stop(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, _, _ = _fixture(tmp_path)
    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text('ExecStart="/fake/bin/python" -m exomem.service_manager serve --runtime-dir /tmp/managed --port 8765\n', encoding="utf-8")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--resume-stopped-transition"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert "managed" in result.stderr.lower()
    assert "systemctl --user stop" not in Path(env["TRACE_FILE"]).read_text(encoding="utf-8")


def test_managed_upgrade_routes_without_stopping_or_mutating_launcher(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, _ = _fixture(tmp_path)
    python = service_root / ".venv" / "bin" / "python"
    _write_executable(
        python,
        f'''\
        #!/bin/sh
        if [ "$1" = -m ] && [ "$2" = exomem.service_upgrade ]; then
            echo "managed operator $*" >> "$TRACE_FILE"
            printf '%s\\n' '{{"ok":true,"phase":"ready","active":{{"python":"/candidate/bin/python","version":"0.80.0"}}}}'
            exit 0
        fi
        if [ "$1" = -I ] && [ "${{3:-}}" = capability ]; then
            echo supported
            exit 0
        fi
        exec "{sys.executable}" "$@"
        ''',
    )
    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(
        f'ExecStart="{python}" -m exomem.service_manager serve --runtime-dir "{service_root / "managed"}" '
        '--worker-python "/candidate/bin/python" --host 127.0.0.1 --port 8765 --unit-name exomem.service\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--profile", "lean", "--cli-sync", "never"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    assert "managed operator -m exomem.service_upgrade" in trace
    assert "systemctl --user stop" not in trace
    assert "uv pip install" not in trace
    assert "Managed serving version: 0.80.0" in result.stdout


def _managed_install(tmp_path: Path, operator: str) -> tuple[dict[str, str], Path]:
    """A managed unit whose launcher answers the private operator with ``operator``, a sh fragment.

    Every other launcher call runs this interpreter, so the post-switch steps run for real.
    """
    env, service_root, _ = _fixture(tmp_path)
    python = service_root / ".venv" / "bin" / "python"
    _write_executable(
        python,
        "#!/bin/sh\n"
        'if [ "$1" = -m ] && [ "$2" = exomem.service_upgrade ]; then\n'
        '    echo "managed operator $*" >> "$TRACE_FILE"\n'
        + textwrap.indent(textwrap.dedent(operator).strip(), "    ")
        + "\nfi\n"
        + 'if [ "$1" = -I ] && [ "${3:-}" = capability ]; then echo supported; exit 0; fi\n'
        + f'exec "{sys.executable}" "$@"\n',
    )
    unit = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(
        f'ExecStart="{python}" -m exomem.service_manager serve --runtime-dir "{service_root / "managed"}" '
        '--worker-python "/candidate/bin/python" --host 127.0.0.1 --port 8765 --unit-name exomem.service\n',
        encoding="utf-8",
    )
    return env, unit


@pytest.mark.parametrize(
    ("status", "advice"),
    [
        (
            {
                "ok": True,
                "phase": "ready",
                "pending": None,
                "last_transition": {
                    "transition": "t1",
                    "ok": False,
                    "error": "active requests exceeded the drain budget; current worker is still serving",
                    "handoff": {"drain": {"attempts": 3, "holders": [{"call": "POST /mcp search", "age_s": 52}]}},
                },
            },
            "the current worker is still serving; retry the upgrade (the drain was held by POST /mcp search for 52s)",
        ),
        (
            {
                "ok": True,
                "phase": "recovery-required",
                "worker_pid": 0,
                "pending": {"phase": "failed", "failed_step": "migrating", "owned_exit_proven": True},
                "last_transition": {"transition": "t1", "ok": False, "error": "upgrade failed after shutdown"},
            },
            "the old worker is stopped after the migrating step failed; fix the cause, "
            "then run: bash scripts/upgrade.sh --resume --profile lean --cli-sync never",
        ),
    ],
)
def test_a_failed_managed_upgrade_says_whether_the_service_still_serves(
    tmp_path: Path, status: dict, advice: str
) -> None:
    """An operator told to resume a service that still serves meets "no transition to resume",
    and one told to retry a stopped service waits on an upgrade that is refused until a resume."""
    require_posix_executable_scripts()
    env, _ = _managed_install(
        tmp_path,
        f"""
        case "$*" in *--status*) printf '%s\\n' {shlex.quote(json.dumps(status))}; exit 0 ;; esac
        echo "managed upgrade: the transition failed" >&2
        exit 1
        """,
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--profile", "lean", "--cli-sync", "never"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert f"upgrade: managed worker upgrade failed; {advice}\n" in result.stderr
    assert "systemctl --user stop" not in Path(env["TRACE_FILE"]).read_text(encoding="utf-8")


def _managed_upgrade_with_recall_canary(
    tmp_path: Path, *, canary_installed: bool, second_unit: bool = False, product: str = "exomem"
) -> tuple[subprocess.CompletedProcess, str]:
    """Run a managed upgrade whose new release's interpreter fails any canary_systemd call.

    With ``second_unit``, the upgrade names a second managed service beside the default one.
    """
    active = tmp_path / "candidate-python"
    _write_executable(
        active,
        """\
        #!/bin/sh
        echo "active python $*" >> "$TRACE_FILE"
        case "$*" in *canary_systemd*) exit 1 ;; esac
        """,
    )
    served = {
        "ok": True,
        "phase": "ready",
        "active": {"python": str(active), "version": "0.80.0"},
    }
    env, unit = _managed_install(tmp_path, f"printf '%s\\n' {shlex.quote(json.dumps(served))}; exit 0")
    env["EXOMEM_UV"] = "/own folder/uv"
    if canary_installed:
        (unit.parent / f"{product}-recall-canary.service").touch()
    arguments = []
    if second_unit:
        second = unit.with_name("exomem-second.service")
        second.write_text(
            unit.read_text(encoding="utf-8")
            .replace("--port 8765", "--port 8766")
            .replace("--unit-name exomem.service", "--unit-name exomem-second.service"),
            encoding="utf-8",
        )
        arguments = ["--unit-file", str(second)]
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--profile", "lean", "--cli-sync", "never", *arguments],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    return result, Path(env["TRACE_FILE"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("product", ["exomem", "evermatter"])
def test_a_recall_canary_that_cannot_move_warns_and_never_fails_the_managed_upgrade(
    tmp_path: Path, product: str,
) -> None:
    require_posix_executable_scripts()
    result, trace = _managed_upgrade_with_recall_canary(tmp_path, canary_installed=True, product=product)
    assert result.returncode == 0, result.stderr
    assert "active python -I -m exomem.canary_systemd upgrade" in trace
    assert "upgrade: the recall canary was not moved to 0.80.0; retry with: cd " in result.stderr
    assert "&& EVERMATTER_UV=/own\\ folder/uv " in result.stderr
    assert "-I -m exomem.canary_systemd upgrade" in result.stderr
    assert "Managed serving version: 0.80.0" in result.stdout


def test_a_managed_upgrade_without_a_recall_canary_never_calls_its_adapter(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    result, trace = _managed_upgrade_with_recall_canary(tmp_path, canary_installed=False)
    assert result.returncode == 0, result.stderr
    assert "canary_systemd" not in trace
    assert "recall canary" not in result.stderr.lower()


def test_upgrading_a_second_service_leaves_the_hosts_recall_canary_alone(tmp_path: Path) -> None:
    """The one canary observes the default service; a second service's release once moved it."""
    require_posix_executable_scripts()
    result, trace = _managed_upgrade_with_recall_canary(
        tmp_path, canary_installed=True, second_unit=True
    )
    assert result.returncode == 0, result.stderr
    assert "canary_systemd" not in trace
    assert "is not the default unit; leaving the recall canary alone" in result.stdout


def test_an_unmanaged_upgrade_moves_the_recall_canary_after_the_new_release_serves(
    tmp_path: Path,
) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    installed = _invoke(env, service_root, env_file, "--profile", "lean")
    assert installed.returncode == 0, installed.stderr
    unit_dir = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user"
    (unit_dir / "exomem-recall-canary.service").touch()
    trace_path = Path(env["TRACE_FILE"])
    trace_path.write_text("", encoding="utf-8")
    env["FAKE_CANARY_EXIT"] = "1"

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--profile", "lean", "--cli-sync", "never"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    trace = trace_path.read_text(encoding="utf-8")
    assert trace.index("curl -fsS --max-time 5 http://127.0.0.1:8765/health") < trace.index("canary upgrade")
    assert "upgrade: the recall canary was not moved to 9.9.9; retry with: cd " in result.stderr
    # The canary observes the default service, so its doctor judges the canary in full.
    assert "doctor lean\n" in trace


@pytest.mark.parametrize("script", ["upgrade.sh", "install-service.sh"])
@pytest.mark.parametrize(
    ("built_on", "uv_has_python", "advice"),
    [("3.13", True, ""), ("3.13.12", True, ""), ("3.13", False, "uv self update"),
     ("3.12.9", True, "would lose its packages")],
)
def test_an_upgrade_leaves_an_old_sqlite_without_a_manual_step(
    tmp_path: Path, built_on: str, uv_has_python: bool, advice: str, script: str
) -> None:
    """The download must change no other program's Python and must not lengthen the stop, a serving interpreter must
    not be replaced, and an upgrade that worked before must not break or lose packages. uv writes a version without a
    patch number when the environment starts through its shared link."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    installed = _invoke(env, service_root, env_file, "--profile", "lean")
    assert installed.returncode == 0, installed.stderr
    (service_root / ".venv" / "pyvenv.cfg").write_text(f"home = /uv\nversion_info = {built_on}\n", encoding="utf-8")
    old_sqlite = Path(env["FAKE_OLD_SQLITE_FILE"])
    old_sqlite.touch()
    if not uv_has_python:
        env["FAKE_UV_LACKS_PYTHON"] = "1"
    trace = Path(env["TRACE_FILE"])
    trace.write_text("", encoding="utf-8")

    if script == "upgrade.sh":
        result = subprocess.run(
            ["bash", str(ROOT / "scripts" / script), "--profile", "lean", "--cli-sync", "never"],
            cwd=ROOT, env=env, text=True, capture_output=True, check=False,
        )
    else:
        result = _invoke(env, service_root, env_file, "--profile", "lean")

    assert result.returncode == 0, result.stderr
    steps = trace.read_text(encoding="utf-8").splitlines()
    stop = steps.index("systemctl --user stop evermatter")
    install = next(i for i, step in enumerate(steps) if step.startswith("uv pip install") and "--dry-run" not in step)
    requests = [i for i, step in enumerate(steps) if f"--managed-python --python {REQUEST}" in step]
    moves = [i for i in requests if "--allow-existing" in steps[i]]
    assert "uv changed the shared Python" not in steps
    assert all(stop < i < install and steps[i].endswith("/.venv") for i in moves)
    assert all(i < stop for i in set(requests) - set(moves))
    assert (len(requests), len(moves)) == {"": (2, 1), "uv self update": (1, 0)}.get(advice, (0, 0))
    assert old_sqlite.exists() == bool(advice)
    assert advice in result.stderr and ("warning: the service keeps" in result.stderr) == bool(advice)


@pytest.mark.parametrize("lacks_python", [False, True])
def test_a_fresh_install_asks_uv_for_the_python_with_a_fixed_sqlite(tmp_path: Path, lacks_python: bool) -> None:
    """Asking for any 3.13 takes one that is already on the machine, with the old SQLite."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    python = service_root / ".venv" / "bin" / "python"
    env["FAKE_NEW_VENV_PYTHON"] = str(python.rename(tmp_path / "new-python"))
    if lacks_python:
        env["FAKE_UV_LACKS_PYTHON"] = "1"

    result = _invoke(env, service_root, env_file, "--profile", "lean")

    assert result.returncode == 0, result.stderr
    venvs = [line for line in Path(env["TRACE_FILE"]).read_text(encoding="utf-8").splitlines() if "uv venv" in line]
    assert "uv changed the shared Python" not in Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    expected = [f"uv venv --managed-python --python {REQUEST} {python.parents[1]}"]
    assert venvs == expected + [f"uv venv {python.parents[1]} --python 3.13"] * lacks_python
    assert ("uv self update" in result.stderr) == lacks_python


@pytest.mark.parametrize("predates", [False, True])
def test_an_installed_operator_that_predates_a_staging_step_does_not_stage(tmp_path: Path, predates: bool) -> None:
    """An older installed operator would leave the release without its engine, or on a Python with the old SQLite."""
    require_posix_executable_scripts()
    env, _unit = _managed_install(tmp_path, "exit 0")
    launcher = tmp_path / "service root" / ".venv" / "bin" / "python"
    _write_executable(launcher, launcher.read_text(encoding="utf-8").replace(
        'if [ "$1" = -I ] &&',
        'case "$*" in\n'
        f'    *"import exomem.read_engine_install"*) exit {int(predates)} ;;\n'
        '    *runpy*) echo "checkout operator" >> "$TRACE_FILE"; exit 1 ;;\n'
        'esac\n'
        'if [ "$1" = -I ] &&',
        1,
    ))

    subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--profile", "lean", "--cli-sync", "never"],
        cwd=ROOT, env=env, text=True, capture_output=True, check=False,
    )

    trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    staged_by_installed = any("managed operator" in line and "--profile" in line for line in trace.splitlines())
    assert (staged_by_installed, "checkout operator" in trace) == (not predates, predates), trace


@pytest.mark.parametrize("exit_code", ["0", "1"])
@pytest.mark.parametrize("path", ["install", "seamless", "upgrade"])
def test_every_release_path_fetches_the_read_engine_and_ends_well_without_it(
    tmp_path: Path, path: str, exit_code: str
) -> None:
    """The fetch comes after the start on every path, because it can take minutes, and until the start the service is
    stopped."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    if path != "install":
        assert _invoke(env, service_root, env_file, "--profile", "lean").returncode == 0
    env["FAKE_READ_ENGINE_EXIT"] = exit_code
    trace = Path(env["TRACE_FILE"])
    trace.write_text("", encoding="utf-8")
    command = {
        "install": [str(INSTALL_SH), "--release", "--service-root", str(service_root), "--env-file", str(env_file)],
        "seamless": [str(INSTALL_SH), "--release", "--seamless", "--service-root", str(service_root)],
        "upgrade": [str(ROOT / "scripts" / "upgrade.sh"), "--cli-sync", "never"],
    }[path]

    result = subprocess.run(
        ["bash", *command, "--profile", "lean"], cwd=ROOT, env=env, text=True, capture_output=True, check=False
    )

    assert result.returncode == 0, result.stderr
    steps = trace.read_text(encoding="utf-8").splitlines()
    fetch = steps.index("fetch read engine")
    installed = max(i for i, line in enumerate(steps) if line.startswith("uv pip install"))
    started = max(i for i, line in enumerate(steps) if line.startswith("systemctl --user start"))
    assert installed < started < fetch, steps
    assert ("The read engine was not added" in result.stderr) == (exit_code == "1")


@pytest.mark.parametrize("has_timeout", [True, False])
def test_an_installer_limits_the_read_engine_step_as_the_operator_does(tmp_path: Path, has_timeout: bool) -> None:
    """Catches an install that waits without end for an index that sends its answer drop by drop."""
    require_posix_executable_scripts()
    from evermatter.service_upgrade import READ_ENGINE_SECONDS

    python, tools = tmp_path / "release python", tmp_path / "tools"
    tools.mkdir()
    _write_executable(python, f'#!/bin/sh\necho "step $*" >> "{tmp_path}/trace"\nexit 1\n')
    if has_timeout:
        _write_executable(tools / "timeout", f'#!/bin/sh\necho "limit $1" >> "{tmp_path}/trace"\nshift\nexec "$@"\n')

    result = subprocess.run(
        [shutil.which("bash"), "-c", 'set -euo pipefail; source "$1"; PATH="$2"; evermatter_add_read_engine "$3"', "-",
         str(COMMON_SH), str(tools), str(python)],
        text=True, capture_output=True, check=False,
    )

    assert result.returncode == 0 and "The read engine was not added" in result.stderr, result.stderr
    assert (tmp_path / "trace").read_text(encoding="utf-8").splitlines() == [
        *[f"limit {READ_ENGINE_SECONDS}"] * has_timeout, "step -I -m evermatter.read_engine_install"]


def test_an_unmanaged_upgrade_of_a_second_unit_tells_doctor_the_canary_observes_another_service(
    tmp_path: Path,
) -> None:
    """A second unit's preflight doctor once failed on the default service's canary."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    installed = _invoke(env, service_root, env_file, "--profile", "lean")
    assert installed.returncode == 0, installed.stderr
    unit_dir = Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user"
    (unit_dir / "exomem-recall-canary.service").touch()
    second = unit_dir / "exomem-second.service"
    second.write_text((unit_dir / "evermatter.service").read_text(encoding="utf-8"), encoding="utf-8")
    trace_path = Path(env["TRACE_FILE"])
    trace_path.write_text("", encoding="utf-8")

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--profile", "lean", "--cli-sync", "never",
         "--unit-file", str(second)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "doctor lean canary-observes-another-service\n" in trace_path.read_text(encoding="utf-8")


def test_a_managed_resume_finishes_the_post_switch_steps_once(tmp_path: Path) -> None:
    """A resume that only promoted the target would leave the install manifest, the CLI
    and the diarizer sidecar on the release that failed to hand off."""
    require_posix_executable_scripts()
    active = tmp_path / "candidate-python"
    _write_executable(
        active,
        """\
        #!/bin/sh
        echo "active python $*" >> "$TRACE_FILE"
        """,
    )
    running = {"ok": True, "phase": "upgrading", "transition": "t2", "last_transition": None}
    finished = {
        "ok": True,
        "phase": "ready",
        "pending": None,
        "active": {"python": str(active), "version": "0.80.0"},
        "transition": "t2",
        "last_transition": {"transition": "t2", "ok": True, "handoff": {"standby": "promoted_retained"}},
    }
    polls = tmp_path / "polls"
    env, _ = _managed_install(
        tmp_path,
        f"""
        case "$*" in
            *--resume*)
                printf '%s\\n' '{{"ok": true, "accepted": true, "transition": "t2", "phase": "recovery-required"}}'
                exit 0 ;;
            *--status*)
                # The first read finds the resume still running.
                if [ -e {shlex.quote(str(polls))} ]; then
                    printf '%s\\n' {shlex.quote(json.dumps(finished))}
                else
                    : > {shlex.quote(str(polls))}
                    printf '%s\\n' {shlex.quote(json.dumps(running))}
                fi
                exit 0 ;;
        esac
        exit 1
        """,
    )
    bin_dir = tmp_path / "bin"
    _write_executable(
        bin_dir / "evermatter",
        """\
        #!/bin/sh
        printf '%s\\n' '{"version": "0.80.0"}'
        """,
    )
    # Only the fakes: a CLI installed on this machine would answer the verification instead.
    env["PATH"] = f"{bin_dir}:/usr/bin:/bin"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "upgrade.sh"), "--resume", "--cli-sync", "always"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    assert trace.count("--resume") == 1
    assert "systemctl --user stop" not in trace
    manifest = json.loads(
        (Path(env["XDG_CONFIG_HOME"]) / "exomem" / "managed-install.json").read_text(encoding="utf-8")
    )
    assert manifest["service_version"] == "0.80.0"
    assert result.stdout.count("Managed install manifest:") == 1
    assert trace.count("uv tool install --force evermatter==0.80.0") == 1
    assert trace.count("active python -m exomem.diarizer_sidecar --if-enabled") == 1
    assert "Handoff: standby=promoted_retained" in result.stdout
    assert "Managed serving version: 0.80.0" in result.stdout


@pytest.mark.parametrize("isolation_flag", ["", "-I "])
def test_managed_runtime_dir_decodes_unit_quoting(tmp_path: Path, isolation_flag: str) -> None:
    from evermatter import managed_runtime

    unit = tmp_path / "exomem.service"
    unit.write_text(
        f'ExecStart="/venv/bin/python" {isolation_flag}-m exomem.service_manager serve '
        '--runtime-dir "/tmp/a\\"b/managed"\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        ["bash", "-c", '. "$1"; evermatter_managed_runtime_dir "$2" "$3"', "bash", str(COMMON_SH), str(unit), sys.executable],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '/tmp/a"b/managed'
    assert managed_runtime.runtime_dir(unit) == Path('/tmp/a"b/managed')


def test_stopped_existing_install_requires_the_exact_failed_transition_receipt(
    tmp_path: Path,
) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr

    trace_path = Path(env["TRACE_FILE"])
    trace_path.write_text("", encoding="utf-8")

    env["FAKE_DOCTOR_FAIL_PROFILE"] = "lean"
    failed = _invoke(env, service_root, env_file, "--profile", "lean")
    assert failed.returncode != 0
    receipt = (
        Path(env["HOME"])
        / ".local"
        / "state"
        / "evermatter"
        / "transitions"
        / "evermatter.json"
    )
    assert receipt.is_file()

    refused = _invoke(env, service_root, env_file, "--profile", "lean")
    assert refused.returncode != 0
    assert "existing service must be running with a capturable worker" in refused.stderr

    trace_path.write_text("", encoding="utf-8")
    env.pop("FAKE_DOCTOR_FAIL_PROFILE")
    resumed = _invoke(
        env,
        service_root,
        env_file,
        "--profile",
        "lean",
        "--resume-stopped-transition",
    )
    assert resumed.returncode == 0, resumed.stderr
    assert not receipt.exists()
    trace = trace_path.read_text(encoding="utf-8")
    assert trace.index("systemctl --user show evermatter --property ActiveState --value") < trace.index(
        "bind state root"
    )
    assert trace.index("bind state root") < trace.index("uv pip install")
    assert trace.index("migrate state offline") < trace.index(
        "systemctl --user start evermatter"
    )


def test_fresh_install_refuses_an_occupied_listener_before_install(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    Path(env["FAKE_LISTENER_FILE"]).write_text("4999\n", encoding="ascii")

    result = _invoke(env, service_root, env_file, "--profile", "lean")

    assert result.returncode != 0
    assert "fresh install cannot prove its listener is unbound" in result.stderr
    assert "uv pip install" not in Path(env["TRACE_FILE"]).read_text(encoding="utf-8")


def test_help_and_invalid_profile_are_non_mutating() -> None:
    require_posix_executable_scripts()
    help_result = subprocess.run(
        ["bash", str(INSTALL_SH), "--help"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    invalid_result = subprocess.run(
        ["bash", str(INSTALL_SH), "--profile", "invalid"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert help_result.returncode == 0
    assert "--release" in help_result.stdout
    assert "--repo-dev" in help_result.stdout
    assert 'MODE="repo-dev"' in INSTALL_SH.read_text(encoding="utf-8")
    assert invalid_result.returncode != 0
    assert "lean, onnx, hybrid, standard, or media" in invalid_result.stderr


def test_onnx_profile_installs_the_cpu_lane_and_preflights_as_hybrid(tmp_path: Path) -> None:
    """#481: a GPU-less host had no way to get vectors without a CUDA torch wheel.

    `torch` is pinned to the CUDA index for Linux, so `--profile hybrid` pulled
    multi-GB of wheel that can never be used, and `lean` gave no vectors at all.
    `onnx` is an install lane rather than a doctor profile — it expects exactly
    the vector lane `hybrid` expects, so the preflight maps onto that.
    """
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    subprocess.run(
        [
            "bash",
            str(INSTALL_SH),
            "--release",
            "--profile",
            "onnx",
            "--service-root",
            str(service_root),
            "--env-file",
            str(env_file),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    trace = Path(env["TRACE_FILE"]).read_text(encoding="utf-8")
    assert "exomem[embeddings-onnx]" in trace
    assert "exomem[embeddings]\n" not in trace, "must not pull the CUDA torch lane"
    assert "doctor hybrid" in trace


def test_windows_installer_gates_remote_and_verifies_before_success() -> None:
    text = (ROOT / "scripts" / "install-service.ps1").read_text(encoding="utf-8")
    # Package install and profile->extras mapping moved into the shared helper so
    # upgrade.ps1 performs them identically instead of duplicating them.
    common = (ROOT / "scripts" / "_service-common.ps1").read_text(encoding="utf-8")

    assert "Install-EvermatterPackage" in text
    assert '[string]$Profile = "standard"' in text
    assert '"uv", "pip", "install", "--upgrade", "--refresh-package", "exomem", "--python", $Python, $pkg' in common
    assert '"[embeddings,media,link]"' in common
    # #578: installing is not deploying. The installer shares this helper, so a
    # fresh venv that ends up with nothing in it has to fail here too.
    assert "Assert-EvermatterInstallApplied" in common
    assert "function Test-McpEndpoint" in text
    assert "-SkipHttpErrorCheck" in text
    assert "OAuth is not enforced" in text
    assert "CHATGPT_PLUGIN_REFRESH_REQUIRED" in text
    assert "connector rollout is incomplete" in text
    assert text.index("& $python @remoteDoctorArgs") < text.index("& $NssmPath install")
    assert text.index("Test-McpEndpoint -HostName") < text.index("Granted no-UAC")
    assert text.index("Test-McpEndpoint -HostName") < text.index("CHATGPT_PLUGIN_REFRESH_REQUIRED")


def test_the_embedded_toolchain_stand_ins_are_valid_python() -> None:
    """The shims are Python source in a string, so nothing type-checks them.

    An edit that inserted a module-level import into this file matched inside
    one of these bodies too, putting an unindented line inside an indented
    block. Nothing here failed -- the shim was written out fine and every
    installer run then died with `IndentationError` from the generated file,
    which reads as the installer being broken.
    """
    module = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    bodies = [
        node.value
        for node in ast.walk(module)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.lstrip().startswith("#!/usr/bin/python3")
    ]
    assert bodies, "no embedded Python stand-in found to check"
    for body in bodies:
        ast.parse(textwrap.dedent(body).lstrip())


def test_publishing_over_an_existing_service_env_retains_the_predecessor(
    tmp_path: Path,
) -> None:
    """A rewrite of a live cell's configuration must stay recoverable.

    The publish replaces the managed file atomically, so without a retained
    predecessor a stale dotenv silently destroys a drifted live configuration.
    """
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr

    service_env = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "service.env"
    original = service_env.read_text(encoding="utf-8")

    env_file.write_text(
        env_file.read_text(encoding="utf-8").replace(
            "GITHUB_CLIENT_SECRET=secret&value",
            "GITHUB_CLIENT_SECRET=rotated&value",
        ),
        encoding="utf-8",
    )
    second = _invoke(env, service_root, env_file, "--profile", "lean")
    assert second.returncode == 0, second.stderr

    assert "rotated&value" in service_env.read_text(encoding="utf-8")
    retained = sorted(service_env.parent.glob("service.env.previous*"))
    assert retained, "the replaced configuration was not retained"
    assert retained[-1].read_text(encoding="utf-8") == original
    assert stat.S_IMODE(retained[-1].stat().st_mode) == 0o600
    assert str(retained[-1]) in second.stdout


def test_existing_service_refuses_a_differing_vault_render(tmp_path: Path) -> None:
    """A vault change during a re-render is never a benign upgrade.

    The state root, index and graph all derive from the vault path, so a stale
    dotenv must not rebind a running cell to a different knowledge base.
    """
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr

    service_env = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "service.env"
    before = service_env.read_text(encoding="utf-8")
    original_vault = tmp_path / "vault"
    other_vault = tmp_path / "other-vault"
    other_vault.mkdir()
    env_file.write_text(
        env_file.read_text(encoding="utf-8").replace(
            f"EVERMATTER_VAULT_PATH={original_vault}",
            f"EVERMATTER_VAULT_PATH={other_vault}",
        ),
        encoding="utf-8",
    )

    refused = _invoke(env, service_root, env_file, "--profile", "lean")

    assert refused.returncode != 0
    assert str(original_vault) in refused.stderr
    assert str(other_vault) in refused.stderr
    assert "--rebind-vault" in refused.stderr
    assert service_env.read_text(encoding="utf-8") == before


def test_existing_service_rebinds_the_vault_when_opted_in(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    first = _invoke(env, service_root, env_file, "--profile", "lean")
    assert first.returncode == 0, first.stderr

    other_vault = tmp_path / "other-vault"
    other_vault.mkdir()
    env_file.write_text(
        env_file.read_text(encoding="utf-8").replace(
            f"EVERMATTER_VAULT_PATH={tmp_path / 'vault'}",
            f"EVERMATTER_VAULT_PATH={other_vault}",
        ),
        encoding="utf-8",
    )

    manifest = _manifest_naming(env, tmp_path / "vault")
    before = json.loads(manifest.read_text(encoding="utf-8"))

    moved = _invoke(env, service_root, env_file, "--profile", "lean", "--rebind-vault")

    assert moved.returncode == 0, moved.stderr
    service_env = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "service.env"
    assert f'EVERMATTER_VAULT_PATH="{other_vault}"' in service_env.read_text(encoding="utf-8")
    # `evermatter intake` and the CLI writers' read-only fallback follow the manifest's vault; the CLI's
    # route and version are upgrade.sh's to write, so the installer leaves every other field as it was.
    assert json.loads(manifest.read_text(encoding="utf-8")) == {**before, "vault_root": str(other_vault)}


def _manifest_naming(env: dict[str, str], vault: Path) -> Path:
    """The default service's manifest, as upgrade.sh writes it, naming `vault`."""
    manifest = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "managed-install.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps({"schema_version": 1, "service_target": "http://127.0.0.1:8765", "vault_root": str(vault)}),
        encoding="utf-8",
    )
    return manifest


def test_a_rebind_from_a_crlf_dotenv_names_the_vault_the_service_serves(tmp_path: Path) -> None:
    """Defect this prevents: the shell's read of a CRLF dotenv put a carriage return into the manifest's vault."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    assert _invoke(env, service_root, env_file, "--profile", "lean").returncode == 0
    other_vault = tmp_path / "other-vault"
    other_vault.mkdir()
    text = env_file.read_text(encoding="utf-8").replace(
        f"EVERMATTER_VAULT_PATH={tmp_path / 'vault'}", f"EVERMATTER_VAULT_PATH={other_vault}"
    )
    env_file.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    manifest = _manifest_naming(env, tmp_path / "vault")

    moved = _invoke(env, service_root, env_file, "--profile", "lean", "--rebind-vault")

    assert moved.returncode == 0, moved.stderr
    assert json.loads(manifest.read_text(encoding="utf-8"))["vault_root"] == str(other_vault)


def test_an_install_leaves_the_manifest_of_another_service(tmp_path: Path) -> None:
    """Defect this prevents: the manifest named a second service's address beside the default service's vault."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    manifest = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "managed-install.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps({"schema_version": 1, "service_target": "http://127.0.0.1:8766", "vault_root": "/vaults/client"})
    manifest.write_text(original, encoding="utf-8")

    installed = _invoke(env, service_root, env_file, "--profile", "lean")

    assert installed.returncode == 0, installed.stderr
    assert manifest.read_text(encoding="utf-8") == original


def test_a_resumed_rebind_moves_the_manifest(tmp_path: Path) -> None:
    """Defect this prevents: a rebind that failed once rewrote service.env, so its resume never moved the manifest."""
    require_posix_executable_scripts()
    env, service_root, env_file = _fixture(tmp_path)
    assert _invoke(env, service_root, env_file, "--profile", "lean").returncode == 0
    other_vault = tmp_path / "other-vault"
    other_vault.mkdir()
    env_file.write_text(
        env_file.read_text(encoding="utf-8").replace(
            f"EVERMATTER_VAULT_PATH={tmp_path / 'vault'}", f"EVERMATTER_VAULT_PATH={other_vault}"
        ),
        encoding="utf-8",
    )
    manifest = _manifest_naming(env, tmp_path / "vault")
    env["FAKE_DOCTOR_FAIL_PROFILE"] = "lean"
    assert _invoke(env, service_root, env_file, "--profile", "lean", "--rebind-vault").returncode != 0
    assert json.loads(manifest.read_text(encoding="utf-8"))["vault_root"] == str(tmp_path / "vault")
    del env["FAKE_DOCTOR_FAIL_PROFILE"]

    resumed = _invoke(
        env, service_root, env_file, "--profile", "lean", "--rebind-vault", "--resume-stopped-transition"
    )

    assert resumed.returncode == 0, resumed.stderr
    assert json.loads(manifest.read_text(encoding="utf-8"))["vault_root"] == str(other_vault)


def test_fresh_install_is_unaffected_by_the_vault_rebinding_refusal(
    tmp_path: Path,
) -> None:
    require_posix_executable_scripts()
    result, _service_root, _trace, env = _run(tmp_path, "--profile", "lean")

    assert result.returncode == 0, result.stderr
    service_env = Path(env["XDG_CONFIG_HOME"]) / "evermatter" / "service.env"
    assert f'EVERMATTER_VAULT_PATH="{tmp_path / "vault"}"' in service_env.read_text(
        encoding="utf-8"
    )
    assert not sorted(service_env.parent.glob("service.env.previous*"))
