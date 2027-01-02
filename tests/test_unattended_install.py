"""End-to-end tests of `scripts/upgrade.sh --unattended` and `--refresh-launcher`.

The script runs for real against a fake host: `systemctl`, `systemd-run`, `uv`, `curl`, `ps` and `lsof`
are shims on PATH that share one small state machine (`_WORLD`), and the launcher and active worker
interpreters are shims that answer the supervisor's `--status`, the backup commands and the version probe.
The state machine models what these tests need from systemd: a failed transient unit blocks `systemd-run`
until `reset-failed`, and a transient unit starts with only the environment it was given. Nothing here touches a
real unit, `~/.local/share/exomem` or `~/.config/exomem`.
"""

# Release boundary: every module string here stays `exomem`; its stubs and assertions name the modules that the operator scripts keep as `exomem`; the D5 removal review flips it.
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from benchmark_capabilities import require_posix_executable_scripts

from evermatter import doctor as doctor_module
from evermatter import managed_runtime, runtime_readiness

ROOT = Path(__file__).resolve().parents[1]
UPGRADE_SH = ROOT / "scripts" / "upgrade.sh"
SUPERVISOR_MODULES = (
    "service_manager.py",
    "service_ingress.py",
    "service_upgrade.py",
    "local_ingress.py",
    "artifact_lifecycle.py",
)
LAUNCHER_VERSION = "0.213.0"
SERVING_VERSION = "0.215.0"
UNIT_NAME = "exomem-unattended-upgrade-exomem.service"
# What a stopped refresh tells the operator to run. `World.run` passes `--cli-sync never`, and the report repeats it.
RESUME_COMMAND = "bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition --cli-sync never"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the managed service runs on Linux and WSL")

# One state machine behind every shim. Each shim is `exec python world.py <tool> "$@"`; state lives in
# state.json beside config.json, which each test sets before the run.
_WORLD = r'''
import datetime
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ["WORLD_DIR"])
CONFIG = json.loads((ROOT / "config.json").read_text())
STATE_FILE = ROOT / "state.json"
TRACE = Path(os.environ["TRACE_FILE"])
TRANSIENT_PREFIXES = ("exomem-unattended-upgrade-", "evermatter-unattended-upgrade-")
LAUNCHER_VERSION = CONFIG["launcher_version"]


def load():
    return json.loads(STATE_FILE.read_text())


def save(state):
    STATE_FILE.write_text(json.dumps(state))


def trace(line):
    with TRACE.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def serving(state):
    return state["service"]["state"] == "active" and state["service"]["alive"]


def systemctl(args):
    state = load()
    service = state["service"]
    trace("systemctl " + " ".join(args))
    if args[:1] == ["--user"]:
        args = args[1:]
    verb = args[0]
    if verb == "show":
        unit, prop = args[1], args[3]
        if unit.startswith(TRANSIENT_PREFIXES):
            print(state["transient"])
        elif prop == "ActiveState":
            if CONFIG.get("state_unavailable"):
                return 1
            print("active" if service["state"] == "active" else "inactive")
        elif prop == "MainPID":
            print(service["pid"] if service["alive"] else 0)
        elif prop == "ControlGroup":
            print(CONFIG.get("control_group", "/user.slice/app.slice/exomem.service"))
        return 0
    if verb == "is-active":
        if CONFIG.get("running_transient"):
            return 0 if args[-1] == CONFIG["running_transient"] else 3
        return 0 if state["transient"] == "active" else 3
    if verb == "reset-failed":
        if state["transient"] == "failed":
            state["transient"] = "inactive"
        save(state)
        return 0
    if verb == "stop":
        service.update(state="inactive", alive=False, restart_at=None, exit_at=None)
        save(state)
        return 0
    if verb == "start":
        if CONFIG.get("start_fails"):
            return 1
        state["next_pid"] += 1
        service.update(pid=state["next_pid"], alive=True, state="active")
        state["starts"] += 1
        state["started_at"] = time.time()
        save(state)
        return 0
    return 0


def ps(args):
    state = load()
    pid = args[1] if args[:1] == ["-p"] else ""
    if (state["service"]["alive"] and pid == str(state["service"]["pid"])) or pid in CONFIG.get("reused_pids", []):
        print(pid)
    return 0


def lsof(_args):
    state = load()
    pids = ([state["service"]["pid"]] if state["service"]["alive"] else []) + CONFIG.get("extra_listeners", [])
    for pid in pids:
        print(pid)
    return 0 if pids else 1


def worker_generation(state):
    return state.get("probe_replacement", [CONFIG["status"]["worker_pid"], 10])


def curl(args):
    state = load()
    trace("curl " + " ".join(args))
    url = next(argument for argument in args if argument.startswith("http"))
    if not serving(state):
        return 7
    if url.endswith("/mcp"):
        if CONFIG.get("replace_worker_during_probe") and "probe_replacement" not in state:
            state["probe_replacement"] = CONFIG["replace_worker_during_probe"]
            save(state)
        sys.stdout.write(str(CONFIG.get("mcp_code", "401")))
        return 0
    if url.endswith("/health"):
        print(json.dumps({"version": CONFIG["active_version"]}))
        return 0
    ready = CONFIG.get("post_switch_ready", CONFIG["ready"]) if state.get("handed_off") else CONFIG["ready"]
    if isinstance(ready, list):
        ready = ready[min(state["ready_calls"], len(ready) - 1)]
    state["ready_calls"] += 1
    save(state)
    print(json.dumps(ready))
    return 0


def uv(args):
    trace("uv " + " ".join(args))
    if "UV_DEFAULT_INDEX" in os.environ:
        trace("uv reads UV_DEFAULT_INDEX=" + os.environ["UV_DEFAULT_INDEX"])
    state = load()
    if args[:2] == ["pip", "freeze"]:
        python = Path(args[args.index("--python") + 1])
        if "launcher-rollback" in python.parts and CONFIG.get("offline_proof_fails"):
            return 1
        print(f"exomem=={state['launcher_version']}\nanyio==4.0")
        if python.with_name("forward-extra").exists() or (state.get("failed_install") and CONFIG.get("retain_extra")):
            print("new-dependency==1.0")
        return 0
    if args[:1] == ["venv"]:
        target = Path(args[-1])
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "python").write_text(f'#!/bin/sh\nexec "{ROOT / "world.py"}" probe "$@"\n')
        (target / "bin" / "python").chmod(0o755)
        return 0
    if args[:1] == ["tool"]:
        return 1 if args[1] == "install" and CONFIG.get("cli_sync_fails") else 0
    if "--dry-run" in args:
        return 1 if CONFIG.get("dry_run_fails") else 0
    python = args[args.index("--python") + 1]
    if "--no-deps" in args and python != CONFIG["launcher_python"]:
        return 0  # The release alone, into a scratch venv that reads its lock.
    if "--requirements" in args:
        return 0 if args[args.index("--requirements") + 1] == CONFIG["release_lock"] else 1
    if CONFIG.get("install_fails"):
        Path(python).with_name("forward-extra").touch()
        if CONFIG.get("profile_too_large"):
            reserve = ROOT.parent / "managed/launcher-recovery-space/blocks"
            if reserve.stat().st_blocks:
                trace("install out of space")
            raise OSError(28, os.strerror(28))
        state["failed_install"] = True
        save(state)
        return 1
    if CONFIG.get("install_signals_the_run"):
        # The run is this command's parent. The install itself then succeeds and exits 0.
        os.kill(os.getppid(), signal.SIGTERM)
    state["launcher_version"] = args[args.index("--compile-bytecode") - 1].split("==")[1]
    state["refreshed"] = True
    save(state)
    if CONFIG.get("install_writes_launcher"):
        # A real install replaces package files, so the launcher's installed digest changes.
        Path(python).parents[1].joinpath("installed-release").write_text(state["launcher_version"])
    return 0


def systemd_run(args):
    trace("systemd-run " + " ".join(args))
    state = load()
    if state["transient"] == "failed":
        print("Failed to start transient service unit: Unit already exists.", file=sys.stderr)
        return 1
    environment = {"WORLD_DIR": os.environ["WORLD_DIR"], "TRACE_FILE": os.environ["TRACE_FILE"]}
    if CONFIG.get("stale_cache"):
        environment["PYTHONPATH"] = str(Path(CONFIG["stale_cache"]).parents[1])
    cwd = None
    for argument in args[: args.index("--")]:
        if argument.startswith("--setenv="):
            key, _, value = argument[len("--setenv="):].partition("=")
            environment[key] = value
        if argument.startswith("--working-directory="):
            cwd = argument.partition("=")[2]
    succeeded = {0}
    for argument in args[: args.index("--")]:
        if argument.startswith("--property=SuccessExitStatus="):
            succeeded.update(int(status) for status in argument.partition("SuccessExitStatus=")[2].split())
    state["transient"] = "active"
    save(state)
    status = subprocess.run(args[args.index("--") + 1:], env=environment, cwd=cwd, check=False).returncode
    state = load()
    state["transient"] = "inactive" if status in succeeded else "failed"
    save(state)
    return 0


def launcher_or_active(which, args):
    state = load()
    if which == "active" and CONFIG.get("stale_cache"):
        if str(Path(CONFIG["stale_cache"]).parents[1]) in sys.path:
            trace("stale launcher startup through the worker")
    if which == "launcher" and CONFIG.get("stale_cache") and "-S" not in args:
        if Path(CONFIG["stale_cache"]).exists():
            trace("stale launcher startup")
            raise RuntimeError("the stopped launcher loaded stale bytecode before checking its source")
    if args[:3] == ["-I", "-B", "-S"] and args[-1:] == ["imports"]:
        return 0  # The shell fixture has no site directory. The wheel test runs the real interpreter.
    if which == "launcher" and CONFIG.get("broken_launcher") and args[:1] == ["-c"]:
        if "cold_start_window" in args[1] or "PROFILES" in args[1]:
            raise ModuleNotFoundError("exomem")
    if CONFIG.get("install_signals_the_run") and state["refreshed"] and (ROOT.parent / "managed/launcher-recovery-space/blocks").exists():
        raise OSError(28, os.strerror(28))
    if args[1:2] == ["phase"] and args[0].endswith("service-transition-receipt.py"):
        phase = args[args.index("--phase") + 1]
        if phase == CONFIG.get("kill_before_receipt_phase"):
            os.kill(os.getppid(), signal.SIGKILL)
            return 1
        if phase == CONFIG.get("kill_after_receipt_phase"):
            result = subprocess.run([sys.executable, *args], check=False)
            if result.returncode == 0:
                os.kill(os.getppid(), signal.SIGKILL)
            return result.returncode
    if args[:1] == ["-I"] and args[1].endswith("install_info.py"):
        # The serving worker can carry another lock than the artifact a refresh installs.
        print(CONFIG.get(f"{which}_release_lock", CONFIG.get("release_lock", "")))
        return 0
    if args[:1] == ["-I"] and args[1].endswith("service_python.py"):
        return 0  # The SQLite of the Python that runs these tests must not decide the trace.
    if args[:1] == ["-I"] and args[1].endswith("managed_stop.py"):
        action, *values = args[2:]
        if action == "assert-cgroup-empty":
            if CONFIG.get("cgroup_not_empty"):
                return 1
            return subprocess.run([sys.executable, *args], check=False).returncode
        if action == "capability":
            # The world's managed operator answers as a module, so only the serving worker's support varies.
            print("supported" if which == "launcher" or CONFIG.get("protected_stop") else "legacy")
            return 0
        if action == "binding-digest":
            print("test-binding")
            return 0
        record = Path(values[0]) / "stop-intent.json"
        if action == "status":
            print(record.read_text() if record.exists() else "null")
            return 0
        if action == "install-helper":
            (Path(values[0]) / "stop-reservation.lock").touch(mode=0o600)
            return 0
        if action == "verify-unit-stop":
            if "--prior-boot" in values and serving(state):
                return 2
            return 2 if CONFIG.get("loaded_stop_binding_changed") else 0
        if action == "verify-unit-replacement":
            return 0 if serving(state) and not CONFIG.get("loaded_stop_binding_changed") else 2
        if action == "verify-unit-runtime":
            return 0
        if action == "verify-unit-launcher":
            trace("verify launcher import binding")
            if CONFIG.get("unsafe_launcher_imports") or (
                state["starts"] and CONFIG.get("replacement_launcher_imports_changed")
            ):
                return 2
            return 0
        if action == "verify-unit-binding":
            trace("verify held cleanup binding" if "--held-cleanup" in values else "verify managed vault binding")
            if which == "launcher" and state["launcher_version"] == LAUNCHER_VERSION:
                # The world's launcher predates the placement rules that the proof imports.
                print("managed stop: cannot import name 'canonical_settings' from 'exomem.env_compat'", file=sys.stderr)
                return 2
            if int(values[values.index("--worker-pid") + 1]) and not CONFIG.get("protected_stop"):
                # As in the real check, a worker from before stop reservation records no placement.
                print("managed stop: the worker does not prove its running binding", file=sys.stderr)
                return 2
            changed = CONFIG.get("loaded_environment_changed") or (
                state["starts"] and CONFIG.get("replacement_environment_changed")
            )
            if changed:
                return 2
            if "--worker-generation" in values:
                pid, started = worker_generation(state)
                if int(values[values.index("--worker-pid") + 1]) != pid:
                    return 2
                print(pid, started)
            return 0
        if action == "drain-unit":
            os.fstat(int(values[1]))
            if CONFIG.get("background_work_busy"):
                print("managed stop: the serving worker has background work in progress (example-job)", file=sys.stderr)
                return 3
            return 0
        if action == "prepare-unit":
            _, unit, binding, fd, worker_pid, group, _, *flags = values
            os.fstat(int(fd))
            exact = "--exact-worker-start" in flags
            if exact:
                trace("protected cleanup prepare")
                if CONFIG.get("cleanup_preparation_fails"):
                    return 2
                pid, started = worker_generation(state)
                expected_start = int(flags[flags.index("--exact-worker-start") + 1])
                if (int(worker_pid), expected_start) != (pid, started):
                    return 2
            attempt = ("b" if exact else "a") * 32
            record.write_text(json.dumps({
                "unit": unit, "binding": binding, "attempt": attempt, "phase": "prepared",
                "control_group": group, "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "exact_worker": exact, "worker": {"pid": int(worker_pid)},
            }))
            print(attempt)
            return 0
        _, unit, binding, fd, attempt, *flags = values
        os.fstat(int(fd))
        intent = json.loads(record.read_text())
        assert (unit, binding, attempt) == (intent["unit"], intent["binding"], intent["attempt"])
        if action == "arm-unit":
            record.write_text(json.dumps({**intent, "phase": "dispatch-possible"}))
        elif action == "dispatch-unit":
            if "--observe-only" in flags:
                if CONFIG.get("pending_bound_stop"):
                    trace("protected stop observed")
                    state["service"].update(state="inactive", alive=False, restart_at=None, exit_at=None)
                    save(state)
                    return 0
                if serving(state) and CONFIG.get("stop_worker_exited"):
                    return 4
                return 3 if serving(state) else 0
            trace("protected stop dispatch")
            if CONFIG.get("stop_job_reply_lost") or (intent["exact_worker"] and CONFIG.get("cleanup_reply_lost")):
                return 2
            if CONFIG.get("stop_job_conflict"):
                if not flags:
                    record.write_text(json.dumps({**intent, "phase": "prepared"}))
                return 3
            state["service"].update(state="inactive", alive=False, restart_at=None, exit_at=None)
            save(state)
            if CONFIG.get("kill_after_protected_dispatch"):
                os.kill(os.getppid(), signal.SIGKILL)
        elif action == "clear-unit":
            if CONFIG.get("kill_before_clearing_stop_intent"):
                os.kill(os.getppid(), signal.SIGKILL)
                return 1
            record.unlink()
            if CONFIG.get("kill_after_clearing_stop_intent"):
                os.kill(os.getppid(), signal.SIGKILL)
        return 0
    if args[:3] == ["-m", "exomem", "doctor"]:
        return 0
    if args[:2] == ["-m", "exomem.service_upgrade"]:
        if "--status" in args:
            if not serving(state):
                print("the supervisor is not running", file=sys.stderr)
                return 1
            status = json.loads(json.dumps(CONFIG["status"]))
            if state.get("stage_failed") and CONFIG.get("status_after_failed_stage"):
                status = CONFIG["status_after_failed_stage"]
            if state.get("stage_failed") and CONFIG.get("status_unreadable_after_failed_stage"):
                print("the control socket did not answer", file=sys.stderr)
                return 1
            if "probe_replacement" in state:
                status["worker_pid"], _ = worker_generation(state)
            warming = time.time() < state.get("started_at", 0) + CONFIG.get("ready_delay", 0)
            if state["starts"] and (CONFIG.get("never_ready") or warming):
                status["phase"] = "starting"
            if CONFIG.get("cleanup_held") and (Path(args[args.index("--runtime-dir") + 1]) / "stop-intent.json").exists():
                status.update(phase="cleanup-held", worker_pid=0)
            if state["refreshed"] and not CONFIG.get("blocker_survives_refresh"):
                status["upgrade_blocker"] = None
            print(json.dumps(status))
            return 0
        trace("managed operator " + " ".join(args))
        if CONFIG.get("stage_fails"):
            state["stage_failed"] = True
            save(state)
            print("managed upgrade: the transition failed", file=sys.stderr)
            return 1
        if CONFIG.get("move_during_switch"):
            # The owner asks for the move to the new names while the switch runs.
            moved = subprocess.run([sys.executable, CONFIG["move_during_switch"], "move", "--platform", "Linux"], stdout=sys.stderr, check=False)
            state = load()
            state["move_returncode"] = moved.returncode
        state["handed_off"] = True
        save(state)
        print(json.dumps({"ok": True, "phase": "ready", "active": CONFIG["status"]["active"], "handoff": {"standby": "promoted", **CONFIG.get("handoff", {})}}))
        return 0
    if args and args[0].endswith("supervisor-revision.py"):
        environment = dict(os.environ, PYTHONPATH=CONFIG["trees"][which])
        return subprocess.run([sys.executable, *args], env=environment, check=False).returncode
    if args[:1] == ["-I"] and args[1].endswith("supervisor-revision.py"):
        probe = "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_path(sys.argv.pop(1),run_name='__main__')"
        return subprocess.run([sys.executable, "-I", "-c", probe, CONFIG["trees"][which], *args[1:]], check=False).returncode
    if args[:2] == ["-I", "-S"] and args[2].endswith("launcher_rollback.py") and args[3] == "restore":
        trace("restore launcher")
        if CONFIG.get("rollback_install_fails"):
            return 1
        restored = subprocess.run([sys.executable, *args], check=False).returncode
        if restored == 0:
            # The saved copy holds the release that the fixture's launcher started with.
            state = load()
            state["launcher_version"] = LAUNCHER_VERSION
            save(state)
        return restored
    version_probe = [arg for arg in args if arg not in ("-I", "-B")]
    if version_probe[:1] == ["-c"] and "importlib.metadata" in version_probe[1]:
        print(state["launcher_version"] if which == "launcher" else CONFIG["active_version"])
        return 0
    if args[:1] == ["-c"] and "cold_start_window" in args[1]:
        # The supervisor's rule runs as shipped; only its floor shrinks, so that a wait test takes seconds.
        floor = f"import exomem.service_manager as m; m.COLD_START_FLOOR_SECONDS = {float(CONFIG['cold_start_floor'])}; "
        os.execv(sys.executable, [sys.executable, "-c", floor + args[1], *args[2:]])
    if which == "active" and args[:4] == ["-I", "-m", "exomem", "backup"]:
        action = args[4]
        vault = os.environ["EVERMATTER_VAULT_PATH"]
        if action == "run" and CONFIG.get("replace_backup_config"):
            Path(CONFIG["replace_backup_config"]).write_text(json.dumps({
                "vaults": {vault: {"repository": f"local:{vault}/replacement"}},
            }))
        config = Path(os.environ["EVERMATTER_VAULT_BACKUP_CONFIG"])
        repository = json.loads(config.read_text())["vaults"][vault]["repository"]
        trace(f"backup {action} vault={vault} state={os.environ['EVERMATTER_STATE_ROOT']}")
        trace(f"backup repository {action} {repository}")
        trace(f"backup cwd {action} {os.getcwd()}")
        if action == "run":
            return CONFIG.get("backup_run_status", 0)
        finished = "2020-01-01T00:00:00+00:00" if CONFIG.get("backup_is_stale") else (
            datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"))
        print(json.dumps({"state": "configured", "last_backup": {"state": "complete", "last_success": finished}, "findings": []}))
        return 0
    if args[:2] == ["-m", "exomem.diarizer_sidecar"]:
        trace("active python " + " ".join(args))
        return 0
    if args[:1] == ["-"] and CONFIG.get("move_after_name_read") and not state.get("moved"):
        code = sys.stdin.read()
        result = subprocess.run([sys.executable, *args], input=code, encoding="utf-8", check=False)
        if "--runtime-dir" in code:
            # The owner's move lands once the upgrade has read the unit's runtime and before it locks the names.
            subprocess.run([sys.executable, CONFIG["move_after_name_read"], "move", "--platform", "Linux"], stdout=sys.stderr, check=True)
            state["moved"] = True
            save(state)
        return result.returncode
    os.execv(sys.executable, [sys.executable, *args])


def main():
    tool, args = sys.argv[1], sys.argv[2:]
    if tool in ("launcher", "active", "probe"):
        return launcher_or_active(tool, args)
    handlers = {"systemctl": systemctl, "ps": ps, "lsof": lsof, "curl": curl, "uv": uv, "systemd-run": systemd_run}
    return handlers[tool](args)


sys.exit(main())
'''


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _supervisor_tree(directory: Path, **changed: str) -> Path:
    """A directory that imports as `evermatter` with the five supervisor modules, one or more of them changed or added."""
    package = directory / "evermatter"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    for name in {*SUPERVISOR_MODULES, *changed}:
        (package / name).write_text(changed.get(name, "# supervisor module\n"), encoding="utf-8")
    return directory


@dataclass
class World:
    root: Path
    env: dict[str, str]
    runtime: Path
    unit: Path
    service_env: Path
    receipts: Path
    config: dict

    def set(self, **options: object) -> None:
        self.config.update(options)
        (self.root / "world" / "config.json").write_text(json.dumps(self.config), encoding="utf-8")

    def state(self) -> dict:
        return json.loads((self.root / "world" / "state.json").read_text(encoding="utf-8"))

    def update_state(self, **values: object) -> None:
        state = self.state()
        state.update(values)
        (self.root / "world" / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def trace(self) -> str:
        return (self.root / "trace.log").read_text(encoding="utf-8")

    def lines(self, prefix: str) -> list[str]:
        return [line for line in self.trace().splitlines() if line.startswith(prefix)]

    def stops(self) -> list[str]:
        """Every stop that the run sent to the unit: a protected stop job or a plain `systemctl stop`."""
        return [*self.lines("protected stop dispatch"), *self.lines("systemctl --user stop")]

    def run(
        self, *args: str, env: dict[str, str] | None = None, cwd: Path = ROOT,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(UPGRADE_SH), "--cli-sync", "never", *args],
            cwd=cwd,
            env={**self.env, **(env or {})},
            text=True,
            capture_output=True,
            check=False,
        )

    def report(self) -> dict:
        """The report the run left, read by the product's own reader so that its safety checks apply."""
        report = managed_runtime.read_unattended_report(self.runtime)
        assert report is not None, "the run left no report"
        return report

    @property
    def receipt_path(self) -> Path:
        return self.runtime / managed_runtime.LAUNCHER_REFRESH_RECEIPT

    def receipt(self) -> dict | None:
        path = self.receipt_path
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def stopped(self) -> bool:
        return self.state()["service"]["state"] == "inactive"


def _world(tmp_path: Path, *, backup_configured: bool = True, **options: object) -> World:
    root = tmp_path
    world_dir = root / "world"
    bin_dir = root / "bin"
    home = root / "home"
    runtime = root / "managed"
    for directory in (world_dir, bin_dir, home, root / "vault", root / "state", root / "config" / "exomem"):
        directory.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    (root / "trace.log").touch()

    launcher = root / "launcher" / "bin" / "python"
    active = root / "releases" / "r1" / "bin" / "python"
    (root / "releases" / "r1" / "pyvenv.cfg").parent.mkdir(parents=True, exist_ok=True)
    (root / "releases" / "r1" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    world = str(world_dir / "world.py")
    _executable(Path(world), f"#!{sys.executable}\n" + _WORLD)
    for name in ("systemctl", "systemd-run", "ps", "lsof", "curl", "uv"):
        _executable(bin_dir / name, f'#!/bin/sh\nexec "{world}" {name} "$@"\n')
    _executable(launcher, f'#!/bin/sh\nexec "{world}" launcher "$@"\n')
    (launcher.parents[1] / "pyvenv.cfg").write_text("home = /usr/bin\n")
    # Give the fixture interpreter the worker's actual isolation setting.
    _executable(active, f'''#!/bin/sh
if [ "$1" = -I ]; then
    if [ "$2" = -B ]; then shift 2; fi
    exec "{sys.executable}" -I "{world}" active "$@"
fi
exec "{world}" active "$@"
''')

    service_env = root / "config" / "exomem" / "service.env"
    lines = [
        f"EVERMATTER_VAULT_PATH={root / 'vault'}",
        f'EVERMATTER_STATE_ROOT="{root / "state"}"',
        "EVERMATTER_COLD_START_SECONDS=3",
    ]
    if backup_configured:
        config = root / "backup.json"
        config.write_text(json.dumps({"vaults": {str(root / "vault"): {"repository": str(root / "repository")}}}))
        lines.append(f"EVERMATTER_VAULT_BACKUP_CONFIG={config}")
    service_env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    unit = root / "config" / "systemd" / "user" / "exomem.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(
        "[Service]\nRestart=always\nRestartSec=5\n"
        f"EnvironmentFile={service_env}\n"
        f'ExecStart="{launcher}" -m exomem.service_manager serve --runtime-dir "{runtime}" '
        f'--worker-python "{active}" --host 127.0.0.1 --port 8765 --unit-name exomem.service\n',
        encoding="utf-8",
    )

    status = {
        "ok": True,
        "phase": "ready",
        "pending": None,
        "worker_pid": 501,
        "launcher_python": str(launcher),
        "transition": None,
        "active": {"python": str(active), "version": SERVING_VERSION},
        "upgrade_blocker": "the supervisor runs an older release than the vault's state",
        "ingress": {"active": 0, "queued": 0, "queued_bytes": 0, "streams": 0},
        "last_transition": None,
    }
    config = {
        "protected_stop": True,
        "cold_start_floor": 3,
        "launcher_python": str(launcher),
        "launcher_version": LAUNCHER_VERSION,
        "active_version": SERVING_VERSION,
        "status": status,
        "ready": {
            "status": "ready",
            "retrieval": {"state": "ready", "repair": {"phase": "idle"}},
            "matrix_warm": {"state": "finished"},
        },
        "trees": {
            "launcher": str(_supervisor_tree(root / "launcher-tree")),
            "active": str(_supervisor_tree(root / "active-tree")),
        },
    }
    (world_dir / "state.json").write_text(
        json.dumps(
            {
                "service": {"state": "active", "pid": 4200, "alive": True, "exit_at": None, "restart_at": None},
                "transient": "inactive",
                "launcher_version": LAUNCHER_VERSION,
                "next_pid": 4200,
                "starts": 0,
                "refreshed": False,
                "ready_calls": 0,
            }
        ),
        encoding="utf-8",
    )
    (runtime / "active.json").write_text(
        json.dumps({"python": str(active), "version": SERVING_VERSION}), encoding="utf-8"
    )
    (runtime / "active.json").chmod(0o600)

    env = {key: value for key, value in os.environ.items() if not key.startswith(("EXOMEM_", "EVERMATTER_", "KB_MCP_"))}
    env.pop("XDG_STATE_HOME", None)
    env.update(
        {
            "HOME": str(home),
            "PATH": f"{bin_dir}:{env['PATH']}",
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "UV_CACHE_DIR": str(root / "uv-cache"),
            "WORLD_DIR": str(world_dir),
            "TRACE_FILE": str(root / "trace.log"),
            "EVERMATTER_TRANSITION_RECEIPT_ROOT": str(root / "receipts"),
            # The waits shrink so that a test runs in seconds; the logic they bound is unchanged.
            "EVERMATTER_UNATTENDED_POLL": "0.1",
            "EVERMATTER_UNATTENDED_QUIET_READS": "2",
            "EVERMATTER_UNATTENDED_QUIET_INTERVAL": "0.1",
            "EVERMATTER_UNATTENDED_QUIET_WINDOW": "1",
            "EVERMATTER_UNATTENDED_TERM_WAIT": "2",
            "EVERMATTER_UNATTENDED_SETTLE": "0",
        }
    )
    result = World(root, env, runtime, unit, service_env, root / "receipts", config)
    result.set(**options)
    return result


def _install_requirement(version: str = SERVING_VERSION) -> str:
    # The standard profile's extras come from service_upgrade.PROFILES, so adding an extra changes no test.
    from evermatter.service_upgrade import PROFILES

    return f"exomem[{PROFILES['standard']}]=={version}"


def _launcher_installs(world: World) -> list[str]:
    return [line for line in world.lines("uv pip install") if "--refresh-package" in line]


# --- The whole workflow ------------------------------------------------------------------------------------


def test_a_launcher_that_blocks_the_vaults_state_is_refreshed_and_the_upgrade_handed_off(tmp_path: Path) -> None:
    """The operator's one command refreshes the launcher through a stop and a start, then stages the target.

    Fails when the run stops the unit without a way back, refreshes without the serving release's profile, or
    hands off before the refreshed supervisor serves."""
    require_posix_executable_scripts()
    world = _world(tmp_path, release_lock=str(tmp_path / "pylock.standard.toml"))
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert "Launcher refresh due: upgrade_blocker" in result.stdout
    installs = _launcher_installs(world)
    assert len(installs) == 1 and _install_requirement() in installs[0]
    assert any(
        "--dry-run" not in line and world.config["release_lock"] in line for line in world.lines("uv pip install")
    )
    trace = world.trace()
    assert trace.index("systemctl --user start exomem") < trace.index("managed operator")
    assert world.state()["launcher_version"] == SERVING_VERSION
    report = world.report()
    assert report["outcome"] == "completed"
    assert report["refreshed"] is True and report["triggers"] == ["upgrade_blocker"]
    assert report["unit_state"] == "serving" and report["warm_state"] == "finished"
    assert world.receipt() is None, "an accepted transition leaves no receipt that blocks the next run"
    assert Path(str(world.service_env) + ".before-maintenance").exists()
    assert Path(str(world.unit) + ".before-maintenance").exists()
    assert not list(world.runtime.glob("unattended.*")), "the run's scratch directory, with its throwaway venv, is gone"
    assert not (world.runtime / "unattended-rollback.txt").exists(), "a finished run keeps no rollback set"


def test_a_refresh_installs_the_lock_of_the_artifact_it_installs(tmp_path: Path) -> None:
    """The serving worker may run a locally staged wheel that shares the published version and pins other
    dependencies. Fails when the preflight or the install takes the serving worker's lock."""
    require_posix_executable_scripts()
    artifact_lock = str(tmp_path / "pylock.standard.toml")
    serving_lock = str(tmp_path / "serving" / "pylock.standard.toml")
    world = _world(tmp_path, release_lock=artifact_lock, active_release_lock=serving_lock)
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    installs = world.lines("uv pip install")
    assert any("--dry-run" in line and artifact_lock in line for line in installs)
    assert any("--dry-run" not in line and artifact_lock in line for line in installs)
    assert not any(serving_lock in line for line in installs)


def test_a_refresh_reads_the_launcher_lock_once_before_the_stop(tmp_path: Path) -> None:
    """The preflight reads the artifact's lock while the unit still serves. Fails when the install probes the
    artifact again after the stop, which adds a venv, a download and a resolution to the downtime."""
    require_posix_executable_scripts()
    world = _world(tmp_path, release_lock=str(tmp_path / "pylock.standard.toml"))
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    probes = [line for line in world.lines("uv venv") if "lock-probe" in line]
    assert len(probes) == 1
    trace = world.trace()
    assert world.stops() and trace.index(probes[0]) < trace.index(world.stops()[0])


def test_the_run_gets_the_package_index_without_it_reaching_the_unit_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mirror URL can carry credentials. Fails when the URL appears in the systemd-run arguments, which the
    process list and the unit's properties show, or when the run no longer installs through that mirror."""
    require_posix_executable_scripts()
    mirror = "https://operator:secret-token@mirror.example.invalid/simple"
    monkeypatch.setenv("UV_DEFAULT_INDEX", mirror)
    world = _world(tmp_path, release_lock=str(tmp_path / "pylock.standard.toml"))
    user_runtime = tmp_path / "user-runtime"
    user_runtime.mkdir(mode=0o700)
    result = world.run("--unattended", env={"XDG_RUNTIME_DIR": str(user_runtime)})

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.lines("systemd-run") and not any("secret-token" in line for line in world.lines("systemd-run"))
    assert f"uv reads UV_DEFAULT_INDEX={mirror}" in world.trace()
    assert not list(user_runtime.iterdir()), "the run deletes the settings file"


def test_a_supervisor_that_finished_a_handoff_is_refreshed(tmp_path: Path) -> None:
    """A supervisor keeps the id of its last accepted transition after the transition ends. Fails when that id
    alone reads as a transition in flight, which would refuse every refresh after the first handoff."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(status=dict(world.config["status"], transition="t1", last_transition={"transition": "t1", "ok": True}))
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert len(_launcher_installs(world)) == 1
    assert world.report()["outcome"] == "completed"


def test_a_refresh_with_no_trigger_stops_nothing(tmp_path: Path) -> None:
    """A healthy supervisor is upgraded without a restart. Fails when every run restarts the unit."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    status = dict(world.config["status"], upgrade_blocker=None)
    world.set(status=status)
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr
    assert "No launcher refresh is due" in result.stdout
    assert world.stops() == []
    assert world.report()["refreshed"] is False and world.report()["outcome"] == "completed"
    assert len(world.lines("managed operator")) == 1


def test_an_explicit_refresh_runs_with_no_trigger_and_stages_no_release(tmp_path: Path) -> None:
    """`--refresh-launcher` is the operator's own decision and needs no trigger. After a worker rollback it moves
    the launcher back, so it must not hand off a release nobody named. Fails when it waits for a trigger, or
    stages the latest release, which is the one the operator just rolled back."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(status=dict(world.config["status"], upgrade_blocker=None))
    result = world.run("--refresh-launcher")

    assert result.returncode == 0, result.stderr + result.stdout
    report = world.report()
    assert report["outcome"] == "completed" and report["triggers"] == ["requested"] and report["refreshed"] is True
    assert len(_launcher_installs(world)) == 1 and world.state()["launcher_version"] == SERVING_VERSION
    assert world.lines("managed operator") == [], "a refresh that names no release stages none"
    assert "no release was staged" in report["detail"]


def test_an_explicit_refresh_that_names_a_release_stages_it_after_the_refresh(tmp_path: Path) -> None:
    """The operator who wants both in one command names the release. Fails when the named release is dropped, or
    staged before the refreshed supervisor serves."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(status=dict(world.config["status"], upgrade_blocker=None))
    result = world.run("--refresh-launcher", "--package-version", "0.216.0")

    assert result.returncode == 0, result.stderr + result.stdout
    (stage,) = world.lines("managed operator")
    assert "--package-version 0.216.0" in stage
    trace = world.trace()
    assert trace.index("systemctl --user start exomem") < trace.index("managed operator")


def test_declining_the_store_migration_reaches_the_managed_operator(tmp_path: Path) -> None:
    """Defect: the documented command refused the option, so a person could not keep their files with it."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    result = world.run("--unattended", "--decline-store-migration")
    assert result.returncode == 0, result.stderr + result.stdout
    (stage,) = world.lines("managed operator")
    assert "--decline-store-migration" in stage.split()

    refused = world.run("--resume", "--decline-store-migration")
    assert refused.returncode != 0 and "keeps the choice of the failed run" in refused.stderr
    assert len(world.lines("managed operator")) == 1


def test_the_upgrade_without_the_opt_in_names_the_option_and_stops_nothing(tmp_path: Path) -> None:
    """A plain upgrade against a launcher older than the vault's state is refused, so it must say how to proceed.

    Fails when the operator meets a bare refusal and a restart nobody asked for."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(stage_fails=True)
    result = world.run()

    assert result.returncode != 0
    assert "bash scripts/upgrade.sh --unattended" in result.stderr
    assert world.stops() == []


def test_the_handoff_names_a_launcher_that_still_blocks(tmp_path: Path) -> None:
    """A refresh that leaves the supervisor older than the vault's state is told to the operator.

    Fails when the next upgrade is the first the operator hears of it."""
    require_posix_executable_scripts()
    world = _world(tmp_path, blocker_survives_refresh=True)
    result = world.run("--refresh-launcher")

    assert result.returncode == 0, result.stderr
    assert "the next unattended install restarts the unit once" in result.stdout
    assert "restarts the unit once" in world.report()["detail"]


# --- The transient unit ----------------------------------------------------------------------------------------


def test_the_transient_unit_is_named_from_the_service_id_and_reset_before_each_run(tmp_path: Path) -> None:
    """A transient unit that failed last time blocks `systemd-run` until it is reset, and `--collect` would erase
    the failure the operator is told to read. Fails when a second run cannot start, or the failure leaves no trace."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.update_state(transient="failed")
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    trace = world.trace()
    assert trace.index(f"systemctl --user reset-failed {UNIT_NAME}") < trace.index("systemd-run")
    (invocation,) = world.lines("systemd-run")
    assert f"--unit={UNIT_NAME}" in invocation and "--collect" not in invocation


def test_a_failed_run_leaves_its_transient_unit_failed_and_the_next_run_still_starts(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path, dry_run_fails=True)

    failed = world.run("--unattended")
    assert failed.returncode != 0
    assert world.state()["transient"] == "failed", "the failure stays on the unit until the next run"

    world.set(dry_run_fails=False)
    assert world.run("--unattended").returncode == 0
    assert world.report()["outcome"] == "completed", "a later success replaces the old failure"


def test_a_run_already_in_progress_is_refused(tmp_path: Path) -> None:
    """Two runs would stop the unit twice. Fails when the second proceeds."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.update_state(transient="active")
    result = world.run("--unattended")

    assert result.returncode != 0 and "already running" in result.stderr
    assert world.lines("systemd-run") == []


# --- Preconditions: a failed one stops nothing ---------------------------------------------------------------------


def _busy(world: World) -> None:
    world.set(status=dict(world.config["status"], ingress={"active": 1, "queued": 0, "queued_bytes": 0, "streams": 0}))


def _repairing(world: World) -> None:
    world.set(ready={"retrieval": {"state": "ready", "repair": {"phase": "building"}}})


def _repairing_in_a_later_phase(world: World) -> None:
    # A phase this script does not know counts as a running repair.
    world.set(ready={"retrieval": {"state": "ready", "repair": {"phase": "reindexing"}}})


def _in_flight(world: World) -> None:
    world.set(status=dict(world.config["status"], transition="t2", last_transition={"transition": "t1", "ok": True}))


def _second_listener(world: World) -> None:
    world.set(extra_listeners=[4999])


def _pending(world: World) -> None:
    world.set(status=dict(world.config["status"], pending={"phase": "failed"}))


def _launcher_serves(world: World) -> None:
    world.set(status=dict(world.config["status"], active={"python": world.config["launcher_python"], "version": SERVING_VERSION}))


def _leftover_receipt(world: World) -> None:
    world.receipts.mkdir()
    (world.receipts / "exomem.json").write_text("{}", encoding="utf-8")


@pytest.mark.parametrize(
    ("break_world", "step"),
    [
        (lambda world: world.set(backup_is_stale=True), "precondition:backup"),
        (lambda world: world.set(offline_proof_fails=True), "precondition:offline_rollback_install"),
        (lambda world: world.set(dry_run_fails=True), "precondition:launcher_install_resolves"),
        (_busy, "precondition:quiet_ingress"),
        (_repairing, "precondition:no_full_repair"),
        (_repairing_in_a_later_phase, "precondition:no_full_repair"),
        (_in_flight, "precondition:supervisor_ready"),
        (_second_listener, "precondition:sole_listener"),
        (_pending, "precondition:supervisor_ready"),
        (_launcher_serves, "precondition:active_interpreter"),
        (_leftover_receipt, "precondition:supervisor_ready"),
    ],
    ids=[
        "stale_backup",
        "offline_install_of_the_frozen_set_fails",
        "serving_release_does_not_resolve",
        "ingress_stays_busy",
        "full_repair_running",
        "a_repair_phase_added_later",
        "a_transition_in_flight",
        "a_second_listener",
        "a_transition_is_pending",
        "launcher_owns_the_active_worker",
        "an_earlier_receipt_exists",
    ],
)
def test_a_failed_precondition_stops_nothing_and_names_itself(tmp_path: Path, break_world, step: str) -> None:
    """Every precondition guards the stop. Fails when the unit is stopped, or the report leaves the operator to
    guess which check refused."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    break_world(world)
    result = world.run("--unattended")

    assert result.returncode != 0
    assert world.stops() == []
    assert _launcher_installs(world) == []
    report = world.report()
    assert report["outcome"] == "failed" and report["step"] == step
    assert report["unit_state"] == "unchanged" and report["detail"] and report["next_step"]
    assert world.state()["service"]["state"] == "active"
    assert world.state()["transient"] == "failed"


def test_an_unconfigured_backup_stops_nothing(tmp_path: Path) -> None:
    """Without a backup there is nothing to restore from if the refresh corrupts state. Fails when the run
    proceeds, or asks the active worker for a backup that cannot run."""
    require_posix_executable_scripts()
    world = _world(tmp_path, backup_configured=False)
    result = world.run("--unattended")

    assert result.returncode != 0
    assert world.lines("backup ") == [] and world.stops() == []
    assert world.report()["step"] == "precondition:backup"
    assert "not configured" in world.report()["detail"]


def test_the_backup_prefers_the_services_own_settings(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    result = world.run("--unattended", env={
        "EVERMATTER_VAULT_PATH": "/operator/shell/vault",
        "EVERMATTER_STATE_ROOT": "/operator/shell/state",
        "EVERMATTER_VAULT_BACKUP_CONFIG": "/operator/shell/backup.json",
    })

    assert result.returncode == 0, result.stderr + result.stdout
    runs = world.lines("backup run")
    assert runs == [f"backup run vault={tmp_path / 'vault'} state={tmp_path / 'state'}"]
    assert world.lines("backup repository run ") == [f"backup repository run local:{tmp_path / 'repository'}"]


def test_the_invoking_shell_can_supply_a_missing_service_backup_config(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path, backup_configured=False)
    config = tmp_path / "invocation backup.json"
    config.write_text(json.dumps({"vaults": {str(tmp_path / "vault"): {"repository": "external-repository"}}}))

    result = world.run(
        "--unattended", env={
            "EVERMATTER_VAULT_BACKUP_CONFIG": config.name,
            "EVERMATTER_UNATTENDED_BACKUP_CWD": str(tmp_path / "stale-directory"),
        }, cwd=tmp_path,
    )

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.lines("backup run") == [
        f"backup run vault={tmp_path / 'vault'} state={tmp_path / 'state'}"
    ]
    assert world.lines("backup repository ") == [
        f"backup repository {action} local:{tmp_path / 'external-repository'}" for action in ("run", "status")
    ]
    assert world.lines("backup cwd ") == [f"backup cwd run {tmp_path}", f"backup cwd status {tmp_path}"]


def test_the_backup_uses_the_checked_settings_after_the_config_changes(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    config = tmp_path / "backup.json"
    world.set(replace_backup_config=str(config))

    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert "replacement" in config.read_text()
    assert world.lines("backup repository ") == [
        f"backup repository {action} local:{tmp_path / 'repository'}" for action in ("run", "status")
    ]


def test_a_shell_backup_inside_the_vault_stops_nothing(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path, backup_configured=False)
    config = tmp_path / "backup.json"
    config.write_text(json.dumps({"vaults": {str(tmp_path / "vault"): {"repository": "vault/repository"}}}))

    result = world.run("--unattended", env={"EVERMATTER_VAULT_BACKUP_CONFIG": config.name}, cwd=tmp_path)

    assert result.returncode != 0
    assert world.report()["step"] == "precondition:backup"
    assert world.report()["unit_state"] == "unchanged"
    assert world.lines("backup run") == []
    assert world.stops() == []


def test_a_failed_offline_proof_removes_the_private_copy(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path, offline_proof_fails=True)
    world.run("--unattended")
    assert not list(world.runtime.glob("unattended.*"))
    assert not (world.runtime / "launcher-rollback").exists()
    assert world.report()["next_step"] and world.stops() == []


# --- The trigger: a newer release whose supervisor modules differ -------------------------------------------------


@pytest.mark.parametrize(
    ("serving_tree_changes", "serving_version", "triggers"),
    [
        ({}, "0.215.0", None),
        ({"service_ingress.py": "# a changed supervisor module\n"}, "0.215.0", ["supervisor_revision"]),
        ({"service_ingress.py": "# a changed supervisor module\n"}, "0.212.0", None),
        ({"read_door_ingress.py": "# the first release with a read door\n"}, "0.215.0", ["supervisor_revision"]),
        ({"read_engine_defaults.py": "# other defaults of the engine\n"}, "0.215.0", ["supervisor_revision"]),
    ],
    ids=["matching_modules", "a_changed_module_in_a_newer_release", "a_worker_rollback_to_an_older_release",
         "a_read_door_that_the_launcher_lacks", "defaults_that_the_manager_sets_for_the_engine"],
)
def test_the_supervisor_revision_triggers_only_in_a_newer_release(
    tmp_path: Path, serving_tree_changes: dict[str, str], serving_version: str, triggers: list[str] | None
) -> None:
    """A rollback to an older worker must never refresh the launcher downward, and matching modules need no restart.

    Fails when a rollback replaces a newer launcher, or a changed supervisor goes unrefreshed."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    status = dict(
        world.config["status"],
        upgrade_blocker=None,
        active={"python": world.config["status"]["active"]["python"], "version": serving_version},
    )
    trees = dict(world.config["trees"], active=str(_supervisor_tree(tmp_path / "other-tree", **serving_tree_changes)))
    world.set(status=status, trees=trees, active_version=serving_version)
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.report().get("triggers") == triggers
    assert bool(world.stops()) == bool(triggers)


def test_a_launcher_that_cannot_prove_original_storage_triggers_a_refresh(tmp_path: Path) -> None:
    """The worker's own readiness says its original-storage pool needs a newer launcher. Fails when the run reads
    only the supervisor's status and misses it."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(
        status=dict(world.config["status"], upgrade_blocker=None),
        ready={
            "retrieval": {"state": "ready", "repair": {"phase": "idle"}},
            "matrix_warm": {"state": "finished"},
            "original_storage": {"state": "held", "reason": "launcher_support_unproven"},
        },
    )
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.report()["triggers"] == ["launcher_support_unproven"]


# --- A serving worker from before stop reservation ----------------------------------------------------------------


def test_a_worker_from_before_stop_reservation_keeps_serving_and_the_release_is_staged(tmp_path: Path) -> None:
    """Such a worker records no placement, so the refresh cannot prove what it would stop. Fails when the first
    unattended install after an upgrade refuses on every such host, or stops a worker that it cannot prove."""
    require_posix_executable_scripts()
    world = _world(tmp_path, protected_stop=False)
    world.set(
        status=dict(world.config["status"], upgrade_blocker=None),
        ready={
            "retrieval": {"state": "ready", "repair": {"phase": "idle"}},
            "matrix_warm": {"state": "finished"},
            "original_storage": {"state": "held", "reason": "launcher_support_unproven"},
        },
    )
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.stops() == [] and _launcher_installs(world) == [] and world.lines("backup ") == []
    assert len(world.lines("managed operator")) == 1, "the release is staged through the ordinary handoff"
    report = world.report()
    assert report["outcome"] == "completed" and report["refreshed"] is False
    assert report["triggers"] == ["launcher_support_unproven"]
    assert "predates stop reservation" in report["detail"] and "waits for a later run" in report["detail"]


@pytest.mark.parametrize(
    ("arguments", "blocker", "next_step"),
    [
        (("--unattended",), "the supervisor runs an older release than the vault's state",
         "A supervisor older than the vault's state"),
        (("--refresh-launcher",), None, "stage this release with bash scripts/upgrade.sh --unattended"),
    ],
    ids=["upgrade_blocker", "requested_refresh"],
)
def test_a_worker_from_before_stop_reservation_refuses_a_refresh_it_cannot_defer(
    tmp_path: Path, arguments: tuple[str, ...], blocker: str | None, next_step: str,
) -> None:
    """A blocker refuses the ordinary handoff, and an explicit refresh asks for the refresh itself. Fails when the
    run stops the worker anyway, or names a check of the unit binding instead of the real cause."""
    require_posix_executable_scripts()
    world = _world(tmp_path, protected_stop=False)
    world.set(status=dict(world.config["status"], upgrade_blocker=blocker))
    result = world.run(*arguments)

    assert result.returncode != 0
    assert world.stops() == [] and _launcher_installs(world) == [] and world.lines("managed operator") == []
    report = world.report()
    assert report["step"] == "precondition:stop_reservation_support" and report["unit_state"] == "unchanged"
    assert "predates stop reservation" in report["detail"] and next_step in report["next_step"]


# --- The stop ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("refused_at", ["launcher_refresh", "handoff"])
def test_background_work_that_does_not_pause_defers_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused_at: str,
) -> None:
    """A busy service is not a broken install. Fails when the run reports `failed`, exits 1 or leaves its unit
    failed, so a scheduled caller treats a refusal that changed nothing as an install it has to repair, or when
    deferrals that go on for a day stay green in doctor."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    if refused_at == "launcher_refresh":
        world.set(background_work_busy=True)
    else:
        refused = {"transition": "t1", "ok": False, "error": "the serving worker has background work in progress",
                   "handoff": {"background_work": {"waited_s": 60, "holders": ["example-warm"]}}}
        world.set(status=dict(world.config["status"], upgrade_blocker=None), stage_fails=True,
                  status_after_failed_stage=dict(world.config["status"], upgrade_blocker=None, last_transition=refused))
    result = world.run("--unattended")

    assert result.returncode == 75, result.stderr + result.stdout
    report = world.report()
    assert report["outcome"] == "deferred" and report["deferred_since"] == report["started_at"]
    assert world.state()["transient"] == "inactive"
    assert world.stops() == [] and world.state()["service"]["state"] == "active"
    if refused_at == "handoff":
        assert report["unit_state"] == "serving" and "example-warm" in report["detail"]
    else:
        assert report["unit_state"] == "unchanged" and world.receipt() is None
        assert "example-job" in report["detail"]
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert doctor_module._check_unattended_upgrade().status == "pass"

    # The next deferral keeps the start of the run of deferrals, so doctor can age it.
    first = world.runtime / managed_runtime.UNATTENDED_REPORT
    first.write_text(json.dumps(dict(report, started_at="2000-01-01T00:00:00Z", deferred_since=None)), encoding="utf-8")
    assert world.run("--unattended").returncode == 75
    assert world.report()["deferred_since"] == "2000-01-01T00:00:00Z"
    assert doctor_module._check_unattended_upgrade().status == "warn"


def test_a_control_group_that_cannot_be_read_stops_nothing(tmp_path: Path) -> None:
    """The cgroup proves that the stopped unit left no process, and it can be read only before the stop. Fails
    when the run stops the unit first and finds out afterwards that it cannot prove the stop."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(control_group="")
    result = world.run("--unattended")

    assert result.returncode != 0
    assert world.stops() == []
    assert world.state()["service"]["state"] == "active" and world.receipt() is None
    report = world.report()
    assert report["step"] == "precondition:control_group" and report["unit_state"] == "unchanged"


@pytest.mark.parametrize("failure", ["enumeration", "process list"])
def test_cgroup_exit_proof_rejects_filesystem_errors(tmp_path: Path, failure: str) -> None:
    require_posix_executable_scripts()
    group = tmp_path / "slice" / "unit"
    if failure == "enumeration":
        group.parent.touch()  # The cgroup path resolves through a file (ENOTDIR).
    else:
        nested = group / "nested"
        nested.mkdir(parents=True)
        (group / "cgroup.procs").touch()
        (nested / "cgroup.procs").mkdir()  # Reading the nested process file fails.

    result = subprocess.run(
        [
            "bash", "-c",
            'source "$1"; fixture_python() { "$TEST_PYTHON" "$1" "$2" "$3" "$TEST_CGROUP"; }; '
            'VENV_PYTHON=fixture_python evermatter_assert_cgroup_empty /slice/unit',
            "bash", str(ROOT / "scripts" / "_service-common.sh"),
        ],
        env={**os.environ, "TEST_PYTHON": sys.executable, "TEST_CGROUP": str(group)},
        capture_output=True, text=True, check=False,
    )

    assert result.returncode != 0
    assert "could not verify" in result.stderr


# --- The handoff fails after the old worker stopped ------------------------------------------------------------------

HANDOFF_RESUME = "bash scripts/upgrade.sh --resume --cli-sync never"


def _recovery_required(
    world: World, failed_step: str, collections: dict | None, *, exit_proven: bool = True,
) -> None:
    """The stage fails, and the supervisor then waits in `recovery-required` with the record of that handoff."""
    handoff: dict = {"standby": "retained"}
    if collections is not None:
        handoff["migration"] = {"state": "skipped", "reason": "declared_none", "collections": collections}
    waiting = dict(
        world.config["status"],
        phase="recovery-required",
        worker_pid=0,
        pending={"phase": "failed", "failed_step": failed_step, "owned_exit_proven": exit_proven},
        last_transition={"transition": "t1", "ok": False, "error": "upgrade failed after shutdown", "handoff": handoff},
    )
    world.set(status=dict(world.config["status"], upgrade_blocker=None), stage_fails=True, status_after_failed_stage=waiting)


@pytest.mark.parametrize(
    ("record", "said"),
    [
        ({"state": "migrated", "migration": {"status": "migrated", "in_store": {"pages": True, "collections": 0}}},
         "The vault moved into the store. In the store: the pages, and no collections."),
        ({"state": "migrated", "reason": "late failure", "in_store": {"pages": True, "collections": 3}},
         "The vault moved into the store, but the move also reported: late failure. "
         "In the store: the pages and 3 collections."),
        ({"state": "already-store"}, "The vault was in the store already."),
        ({"state": "declined"},
         "The vault stays in files, because this upgrade was told not to move it. The next upgrade moves it, unless "
         "you decline again or the service environment sets EVERMATTER_KEEP_VAULT_IN_FILES=1."),
        ({"state": "refused", "reason": "not_configured"},
         "The vault stays in files. Reason: not_configured. The next upgrade tries again, unless the service "
         "environment sets EVERMATTER_KEEP_VAULT_IN_FILES=1."),
        ({"state": "refused", "reason": "VAULT_STORE_KEPT_IN_FILES: the owner said no"},
         "The vault stays in files. Reason: VAULT_STORE_KEPT_IN_FILES: the owner said no."),
        ({"state": "refused", "reason": "VAULT_STORE_ROLLED_BACK: it went back"},
         "The vault stays in files. Reason: VAULT_STORE_ROLLED_BACK: it went back."),
        ({"state": "refused", "reason": "no space", "in_store": {"pages": False, "collections": 1}},
         "1 collection is already in the store. The pages are still in files. Reason: no space. "
         "The next upgrade tries again, unless the service environment sets EVERMATTER_KEEP_VAULT_IN_FILES=1."),
        ({"state": "refused", "reason": "no space",
          "in_store": {"pages": False, "collections": 0, "collections_unfinished": True}},
         "The vault stays in files. Reason: no space. The step that moves the collections did not finish, and "
         "until it does, collections can refuse to be read or saved. "
         "Stop the service and run `evermatter collections migrate --apply` with the operator credential. "
         'See "A pending migration" in docs/managed-service-upgrades.md. The next upgrade tries again, unless the '
         "service environment sets EVERMATTER_KEEP_VAULT_IN_FILES=1."),
        ({"state": "refused", "reason": "no space",
          "in_store": {"pages": False, "collections": 2, "collections_unfinished": False, "collections_set_aside": True}},
         "The vault stays in files. Reason: no space. The vault has 2 collections that it cannot reach. The state directory of "
         "the vault holds no collections.sqlite, so no collection can be read or saved. Stop the service, rename the "
         "most recently modified collections.sqlite.superseded-<suffix> there back to collections.sqlite, as "
         "docs/managed-service-upgrades.md describes under \"A migrator that timed out or left the store unsafe\", "
         "start the service, then upgrade again. The next upgrade tries again, unless the service environment sets "
         "EVERMATTER_KEEP_VAULT_IN_FILES=1."),
        ({"state": "unknown", "in_store": None, "reason": "no answer"},
         "It is unknown whether the vault is in the store. Reason: no answer. "
         "`evermatter store-mode status` shows what is in the store."),
        (None, None),
    ],
    ids=["moved", "moved_and_failed", "already", "declined", "refused", "kept", "rolled_back", "part_moved", "unfinished", "set_aside", "unknown", "no_default"],
)
def test_the_upgrade_says_what_happened_to_the_vault(tmp_path: Path, record: dict | None, said: str | None) -> None:
    """Defect: the move, the largest change that an upgrade makes, appeared only in a JSON record."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(status=dict(world.config["status"], upgrade_blocker=None),
              handoff={} if record is None else {"vault_store": record})
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    line = next((line for line in result.stdout.splitlines() if line.startswith("Vault: ")), None)
    assert line == (None if said is None else f"Vault: {said}")
    assert world.report().get("vault_store") == said


@pytest.mark.parametrize(
    ("record", "way_out"),
    [
        ({"state": "migrated", "migration": {"in_store": {"pages": True, "collections": 2}}}, True),
        ({"state": "requested"}, True),
        (None, True),
        ({"state": "refused", "reason": "no space", "in_store": {"pages": False, "collections": 0}}, False),
    ],
    ids=["moved", "interrupted", "the_supervisor_died", "stayed"],
)
def test_a_handoff_that_failed_after_the_move_names_the_way_back(
    tmp_path: Path, record: dict | None, way_out: bool
) -> None:
    """The pages are in the store and nothing serves, so a bare resume repeats the failure. Fails when the report
    leaves out the rollback, or names it for a vault that stayed in files."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    _recovery_required(world, "starting", None)
    waiting = world.config["status_after_failed_stage"]
    waiting["pending"]["store_migration"] = {"expected_seconds": 40.0}
    if record is None:
        waiting["last_transition"] = None
    else:
        waiting["last_transition"]["handoff"]["vault_store"] = record
    waiting["pending"]["target"] = {"python": "/releases/new/bin/python"}
    world.set(status_after_failed_stage=waiting)
    world.run("--unattended")

    next_step = world.report()["next_step"]
    assert ("/releases/new/bin/python -m evermatter store-mode rollback --apply" in next_step) is way_out
    assert next_step.rfind(HANDOFF_RESUME) > next_step.find("store-mode rollback")


@pytest.mark.parametrize(
    ("failed_step", "collections", "before_the_resume"),
    [
        ("migrating", {"state": "ran", "outcome": "timed_out"}, "Wait for the writer lease time-to-live"),
        ("migrating", {"state": "ran", "outcome": "unsafe"}, "collections.sqlite.superseded-<suffix> there back to collections.sqlite"),
        ("promoting", None, "after the promoting step failed; fix the cause"),
    ],
    ids=["the_migrator_timed_out", "the_migrator_left_the_store_unsafe", "another_step_failed"],
)
def test_a_handoff_that_failed_past_the_stop_reports_the_step_to_take_before_the_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_step: str, collections: dict | None, before_the_resume: str
) -> None:
    """Past the stop nothing resumes on its own, and the operator reads only the report. A resume inside the
    migrator's lease is refused, and a resume over a store that was set aside fails again. Fails when the report
    names a bare `--resume` for those causes, hides the failed step, or the run resumes by itself."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    _recovery_required(world, failed_step, collections)
    result = world.run("--unattended")

    assert result.returncode != 0
    report = world.report()
    assert report["outcome"] == "failed" and report["step"] == "stage_and_handoff"
    assert report["unit_state"] == "stopped"
    next_step = report["next_step"]
    assert f"after the {failed_step} step failed" in next_step
    assert next_step.index(before_the_resume) < next_step.index(HANDOFF_RESUME)
    (stage,) = world.lines("managed operator")
    assert "--resume" not in stage, "the run stages once and never resumes"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    check = doctor_module._check_unattended_upgrade()
    assert check.status == "fail" and check.remediation == next_step


def test_a_later_run_that_meets_a_waiting_handoff_reports_it_again_and_stages_nothing(tmp_path: Path) -> None:
    """A standing rule runs again while the handoff still waits, here with a launcher refresh due. Fails when
    that run stops the unit for a refresh, stages over the waiting transition, or reports that it changed nothing,
    which doctor shows as a warning while the worker is down."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    _recovery_required(world, "migrating", {"state": "ran", "outcome": "timed_out"})
    world.set(status_after_failed_stage=dict(world.config["status_after_failed_stage"], upgrade_blocker="older launcher"))
    assert world.run("--unattended").returncode != 0
    first = world.report()

    again = world.run("--unattended")

    assert again.returncode != 0
    report = world.report()
    assert report["unit_state"] == "stopped" and report["step"] == "pending_handoff"
    assert report["next_step"] == first["next_step"] and "Wait for the writer lease time-to-live" in report["next_step"]
    assert len(world.lines("managed operator")) == 1, "the waiting transition is not staged over"
    assert world.stops() == []


def test_a_handoff_with_unproven_exit_keeps_an_unknown_outcome(tmp_path: Path) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    _recovery_required(world, "promoting", None, exit_proven=False)

    for step in ("stage_and_handoff", "pending_handoff"):
        result = world.run("--unattended")

        assert result.returncode != 0
        assert world.report()["step"] == step
        assert world.report()["unit_state"] == "unknown"
        assert "could not prove exit" in world.report()["next_step"]
        assert "the promoting step failed" in world.report()["next_step"]
        assert HANDOFF_RESUME in world.report()["next_step"]
        assert "is stopped" not in result.stderr
    assert len(world.lines("managed operator")) == 1


@pytest.mark.parametrize(
    ("outcome", "remedy"),
    [
        ("timed_out", "Wait for the writer lease time-to-live"),
        ("unsafe", "collections.sqlite.superseded-<suffix>"),
    ],
)
def test_a_legacy_handoff_keeps_its_recovery_advice_while_exit_is_unknown(
    tmp_path: Path, outcome: str, remedy: str,
) -> None:
    require_posix_executable_scripts()
    world = _world(tmp_path)
    _recovery_required(world, "migrating", {"state": "ran", "outcome": outcome})
    waiting = world.config["status_after_failed_stage"]
    waiting["pending"].pop("owned_exit_proven")
    world.set(status_after_failed_stage=waiting)

    result = world.run("--unattended")

    assert result.returncode != 0
    report = world.report()
    assert report["unit_state"] == "unknown"
    assert "confirm the worker and its owned descendants exited" in report["next_step"]
    assert report["next_step"].index("leaving any retained standby running") < report["next_step"].index(remedy)
    assert report["next_step"].index(remedy) < report["next_step"].index(HANDOFF_RESUME)


def test_a_failed_handoff_whose_status_cannot_be_read_reports_an_unknown_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stage fails and the supervisor then answers no status, so nothing shows whether a worker serves.
    Fails when the report claims a state that nobody read."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(stage_fails=True, status_unreadable_after_failed_stage=True)
    result = world.run("--unattended")

    assert result.returncode != 0
    report = world.report()
    assert report["step"] == "stage_and_handoff" and report["unit_state"] == "unknown"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    check = doctor_module._check_unattended_upgrade()
    assert check.status == "fail" and "could not confirm" in check.message


def test_a_step_that_fails_after_the_handoff_reports_that_the_new_release_serves(tmp_path: Path) -> None:
    """The handoff succeeds and the CLI sync after it fails. Fails when the report says the unit is unchanged,
    so that the operator believes the old release still serves."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(cli_sync_fails=True)
    result = world.run("--unattended", "--cli-sync", "always")

    assert result.returncode != 0
    assert len(world.lines("managed operator")) == 1
    report = world.report()
    assert report["outcome"] == "failed" and report["step"] == "post_switch"
    assert report["unit_state"] == "serving_new_release"
    assert world.state()["service"]["state"] == "active"


# --- The warm ----------------------------------------------------------------------------------------------------


def test_the_handoff_waits_for_the_matrix_warm_to_finish(tmp_path: Path) -> None:
    """A handoff while the matrix still loads would restart the unit's warm inside the same window. Fails when the
    run stages the target as soon as the repair is done."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    running = {"retrieval": {"state": "ready", "repair": {"phase": "idle"}}, "matrix_warm": {"state": "running"}}
    finished = {"retrieval": {"state": "ready", "repair": {"phase": "idle"}}, "matrix_warm": {"state": "finished"}}
    # One read for the trigger and four more while the matrix loads; the loop then finds it finished.
    world.set(ready=[finished, finished] + [running] * 4 + [finished])
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.report()["warm_state"] == "finished"
    first_stage = world.trace().index("managed operator")
    assert world.trace()[:first_stage].count("/health/ready") >= 6


def test_a_serving_release_without_the_matrix_warm_field_settles_and_records_unknown(tmp_path: Path) -> None:
    """A release that predates the field cannot say when the matrix is warm. The run waits out the settle window
    after the repair, then records the state as unknown rather than finished. Fails when it reports a state it
    never observed, or hands off before the window."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(ready={"retrieval": {"state": "ready", "repair": {"phase": "idle"}}})
    result = world.run("--unattended", env={"EVERMATTER_UNATTENDED_SETTLE": "1"})

    assert result.returncode == 0, result.stderr + result.stdout
    assert "settling for 1s" in result.stdout
    assert world.report()["warm_state"] == "unknown"


@pytest.mark.parametrize("figures", [{"pages_done": 3, "pages_total": 8}, {}], ids=["figures", "state-only"])
def test_a_running_parser_pass_is_reported_and_the_run_finishes_without_waiting_for_it(
    tmp_path: Path, figures: dict[str, int]
) -> None:
    """Recall answers while stored pages are re-read for a newer parser, so the upgrade has nothing to wait for.
    Fails when the run waits for the pass, or finishes without telling the operator that pages are being re-read."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(
        post_switch_ready={
            "retrieval": {
                "state": "ready",
                "repair": {"phase": "idle"},
                "parser_pass": {"state": "running", **figures},
            },
            "matrix_warm": {"state": "finished"},
        }
    )
    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    line = "Parser pass: stored pages are being re-read"
    assert (line + (" (3 of 8)." if figures else ".")) in result.stdout.splitlines()
    assert world.report()["outcome"] == "completed"


def test_a_warm_that_outlasts_the_budget_reports_without_a_handoff(tmp_path: Path) -> None:
    """The refreshed unit serves, but it never finished warming. Fails when the run stages the target anyway, or
    waits without bound."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(ready={"retrieval": {"state": "ready", "repair": {"phase": "idle"}}, "matrix_warm": {"state": "running"}})
    result = world.run("--unattended")

    assert result.returncode != 0
    assert world.lines("managed operator") == []
    report = world.report()
    assert report["step"] == "warm_wait" and report["unit_state"] == "serving"
    assert world.state()["service"]["state"] == "active"


# --- The report -------------------------------------------------------------------------------------------------------


def test_the_report_is_owner_only_whether_the_run_completes_or_fails(tmp_path: Path) -> None:
    """The report names units and paths of the operator's host. Fails when another user could read or replace it."""
    require_posix_executable_scripts()
    completed = _world(tmp_path / "completed")
    failed = _world(tmp_path / "failed")
    failed.set(dry_run_fails=True)
    completed.run("--unattended")
    failed.run("--unattended")

    for world in (completed, failed):
        path = world.runtime / managed_runtime.UNATTENDED_REPORT
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(world.runtime.stat().st_mode) == 0o700
    assert completed.report()["outcome"] == "completed" and failed.report()["outcome"] == "failed"


@pytest.mark.parametrize("step", ["warm_wait", "precondition:quiet_ingress"])
def test_a_run_killed_mid_way_leaves_a_running_report_that_names_the_step_it_reached(tmp_path: Path, step: str) -> None:
    """A run that dies without writing its end must not look like the last success. Fails when the report of the
    previous run survives a run that never finished, or when the report still names the run's first step."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    assert world.run("--unattended").returncode == 0
    assert world.report()["outcome"] == "completed"
    world.update_state(refreshed=False, launcher_version=LAUNCHER_VERSION, transient="inactive", starts=0)
    # A warm that never ends keeps the second run alive after its refresh, where the test ends it.
    world.set(ready={"retrieval": {"state": "ready", "repair": {"phase": "idle"}}, "matrix_warm": {"state": "running"}})
    process = subprocess.Popen(
        ["bash", str(UPGRADE_SH), "--cli-sync", "never", "--unattended"],
        cwd=ROOT,
        env={**world.env, "EVERMATTER_UNATTENDED_RUN": "exomem",
             **({"EVERMATTER_UNATTENDED_QUIET_READS": "1000", "EVERMATTER_UNATTENDED_QUIET_WINDOW": "60"}
                if step != "warm_wait" else {})},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while world.report()["step"] != step:
            assert time.monotonic() < deadline and process.poll() is None, "the run never reached its warm wait"
            time.sleep(0.05)
    finally:
        process.kill()
        process.wait()

    report = world.report()
    assert report["outcome"] == "running" and report["step"] == step
    if step != "warm_wait":
        [abandoned] = world.runtime.glob("unattended.*/launcher-rollback")
        unrelated = world.runtime / "unattended.abcdef/launcher-rollback"
        unrelated.mkdir(parents=True)
        world.set(ready={"retrieval": {"state": "ready", "repair": {"phase": "idle"}}, "matrix_warm": {"state": "ready"}})
        retried = world.run("--refresh-launcher")
        assert retried.returncode == 0, retried.stderr
        assert not abandoned.exists() and unrelated.exists()


def test_the_shell_names_only_repair_phases_that_readiness_reports() -> None:
    """The shell names the lexical repair phases in which no full repair runs, and readiness reports the phases.
    Fails when one of those names is no longer a phase, so the shell would read an idle repair as running."""
    require_posix_executable_scripts()
    named = subprocess.run(
        ["bash", "-c", 'source "$1" && printf %s "$UNATTENDED_NO_FULL_REPAIR_PHASES"', "bash", str(ROOT / "scripts" / "_unattended-upgrade.sh")],
        text=True,
        capture_output=True,
        check=True,
    )

    assert named.stdout.split() and set(named.stdout.split()) <= runtime_readiness._LEXICAL_REPAIR_PHASES


def test_the_shell_names_the_report_file_as_the_reader_does() -> None:
    """The shell writes the report and `managed_runtime` reads it, and the shell cannot import the name. Fails
    when the two names differ, so that doctor never sees a report."""
    require_posix_executable_scripts()
    named = subprocess.run(
        ["bash", "-c", 'source "$1" && printf %s "$EXOMEM_UNATTENDED_REPORT_NAME"', "bash", str(ROOT / "scripts" / "_service-common.sh")],
        text=True,
        capture_output=True,
        check=True,
    )

    assert named.stdout == managed_runtime.UNATTENDED_REPORT


def test_an_unattended_upgrade_after_a_move_to_the_new_names_keeps_them(tmp_path: Path) -> None:
    """The upgrade finds the unit through the installer's one name decision. Fails when it falls back to the old
    unit name after a move, which would start or stop a unit that no longer exists."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    moved = subprocess.run(
        [sys.executable, str(ROOT / "src" / "evermatter" / "install_names.py"), "move", "--platform", "Linux"],
        env=world.env,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    assert moved.returncode == 0, moved.stderr + moved.stdout
    new_unit = world.unit.with_name("evermatter.service")
    assert "--unit-name evermatter.service" in new_unit.read_text(encoding="utf-8")
    world.set(control_group="/user.slice/app.slice/evermatter.service")
    (world.root / "trace.log").write_text("", encoding="utf-8")

    result = world.run("--unattended")

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.report()["outcome"] == "completed"
    (invocation,) = world.lines("systemd-run")
    assert "--unit=evermatter-unattended-upgrade-evermatter.service" in invocation
    assert "systemctl --user start evermatter" in world.lines("systemctl --user")
    old_unit_calls = [
        line for line in world.lines("systemctl --user") if {"exomem", "exomem.service"} & set(line.split())
    ]
    assert old_unit_calls == []
    assert new_unit.is_file() and not world.unit.exists()
    assert (world.root / "config" / "exomem").is_symlink()


def test_a_move_asked_for_during_a_managed_upgrade_waits_for_it(tmp_path: Path) -> None:
    """The upgrade reads the unit's names before it stages and uses them after the switch. Fails when a move can
    land in between, which left the post-switch steps on a vanished unit and wrote the manifest with the default
    port."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(move_during_switch=str(ROOT / "src" / "evermatter" / "install_names.py"))

    result = world.run()

    assert result.returncode == 0, result.stderr + result.stdout
    assert world.state()["move_returncode"] == 1
    assert "another installer, upgrade or name move holds its lock" in result.stderr
    assert world.unit.is_file() and not world.unit.with_name("evermatter.service").exists()
    assert not (world.root / "config" / "evermatter").exists()


def test_an_upgrade_that_read_its_names_before_a_move_changes_nothing(tmp_path: Path) -> None:
    """Fails when an upgrade stages under names that a move replaced after it read them: its release record would
    name the old root through the compatibility link, and its post-switch steps a unit that no longer exists."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    world.set(move_after_name_read=str(ROOT / "src" / "evermatter" / "install_names.py"))

    result = world.run()

    assert world.state()["moved"] is True
    assert result.returncode != 0
    assert "after this upgrade read them. Nothing changed" in result.stderr
    assert world.lines("managed operator") == []


def test_a_run_that_started_before_a_move_refuses_a_run_after_it(tmp_path: Path) -> None:
    """A move changes both the prefix and the id of the default unit's run. Fails when a run after the move checks
    only its own id under both prefixes, so two runs write one report."""
    require_posix_executable_scripts()
    world = _world(tmp_path)
    moved = subprocess.run(
        [sys.executable, str(ROOT / "src" / "evermatter" / "install_names.py"), "move", "--platform", "Linux"],
        env=world.env,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    assert moved.returncode == 0, moved.stderr + moved.stdout
    world.set(
        control_group="/user.slice/app.slice/evermatter.service",
        running_transient="exomem-unattended-upgrade-exomem.service",
    )

    result = world.run("--unattended")

    assert result.returncode != 0
    assert "already running as exomem-unattended-upgrade-exomem.service" in result.stderr
    assert world.lines("systemd-run") == []
