#!/usr/bin/env python
"""Rehearse a managed unattended install on a copy of the live vault and state.

OpenSpec change unattended-managed-installs, task 5.1 (design D12). This script runs the
rehearsal that docs/managed-service-upgrades.md ("Rehearse a release on a copy") describes:

1. Preflight. The run refuses unless every path and port is isolated from the live service
   (the isolation checks of scripts/store_mode_rehearsal.py) and the scratch filesystem has
   room for the vault copy, the state copy and the release environments.
2. It builds a launcher at the live launcher's version (or ``--launcher-version``, or from the local
   wheel that ``--launcher-wheel`` names) and a worker at the serving version, copies the vault and
   the state through SQLite's backup API, and writes the copy's environment file and unit file.
3. It starts the copy's unit, waits for it to settle, and starts the doc's probe loop.
4. It runs ``upgrade.sh --unit-file <unit> --unattended --package-version TARGET`` against the copy.
5. It observes the copy through the fixed window and judges the four documented checks.
6. It writes one report, ``report.json``, in ``--out``. It exits 0 on a pass, 1 on a hold and 2 on
   a refusal that started nothing. A pass removes the copy; a hold keeps it and names its path.

The unit is a unit file linked into the user manager's runtime directory, not a ``systemd-run``
transient unit. A transient unit vanishes when it stops, and the unattended refresh stops and starts
the unit. The link lives under ``$XDG_RUNTIME_DIR``; the script removes it at the end.

The run reads the live unit, its environment file and ``active.json`` only to copy values and
paths. It writes nothing outside the scratch root and ``--out``, and starts no process under the
live unit's name or ports.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import hashlib
import json
import os
import secrets
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import store_mode_rehearsal as isolation  # noqa: E402
from store_mode_rehearsal import Refusal  # noqa: E402

from evermatter.env_compat import is_module_command, rename_settings  # noqa: E402
from evermatter.install_info import DISTRIBUTION_NAMES, distribution_probe  # noqa: E402
from evermatter.managed_runtime import UNATTENDED_REPORT  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
UPGRADE_SH = SCRIPTS / "upgrade.sh"
SERVICE_ID = "exomem-rehearsal"

#: The doc's four bounds.
READY_AFTER_LIMIT_MS = 120_000
OBSERVATION_SECONDS = 2700
PROBE_INTERVAL_SECONDS = 30
#: How long the probe loop gets to finish the pair in flight once the stop marker exists.
PROBE_STOP_SECONDS = 180
#: Tools the run starts. A missing one refuses before anything is created.
TOOLS = ("bash", "curl", "restic", "systemctl", "uv")
#: What the unit may inherit from the user manager, besides the env file's own settings. The unit
#: unsets every other name that the manager's environment holds, so no live or external setting leaks in.
UNIT_PASS_THROUGH = (*isolation.PASS_THROUGH, "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
#: The two caller-visible refusals that the spec names: protocol error codes the product defines.
REFUSAL_CODES = ("MUTATION_BUSY", "VAULT_LOCK_TIMEOUT")
#: `lexical_repair_finished` results other than a published full repair leave the catalogue unrecovered.
PUBLISHED = "published"
#: Longest control-socket name under the runtime directory; `service_manager` refuses a path of 104 bytes.
SOCKET_NAME = "worker-standby.sock"
SOCKET_LIMIT = 104

#: The probe loop of the runbook, character for character, with the runbook's `/tmp/xr` and `LOCAL_PORT`.
#: tests/test_managed_install_rehearsal.py keeps it equal to the runbook's block. The loop never removes
#: the stop marker: the run removes it before the loop starts, so a marker written at once still stops it.
PROBE_LOOP = r"""TOKEN=$(cat /tmp/xr/home/local-token); : > /tmp/xr/calls.log
while [ ! -e /tmp/xr/stop-probes ]; do
  NOW=$(date -u +%H:%M:%S)
  for CALL in "read {\"name\":\"search_memory\",\"arguments\":{\"query\":\"rehearsal probe\"}}" "write {\"name\":\"save_episode\",\"arguments\":{\"subject\":\"Rehearsal probe\",\"summary\":\"Disposable rehearsal write at $NOW UTC.\",\"worked_on\":[\"rehearsal probe\"]}}"; do
    BODY=$(curl -s -m 120 -X POST "http://127.0.0.1:LOCAL_PORT/mcp" -H "authorization: Bearer $TOKEN" \
      -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
      -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":${CALL#* }}" | tr -d '\n')
    printf '%s\n' "$NOW ${CALL%% *} ${BODY:-no-response}" >> /tmp/xr/calls.log
  done
  sleep 30
done"""


class StepFailed(Exception):
    """A step of the run failed after the copy existed; the copy is kept as evidence."""


# --- The live install --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Live:
    """What the run copies from the live unit. Read-only."""

    unit_file: Path
    launcher_python: Path
    runtime_dir: Path
    port: int
    environment: Mapping[str, str]
    env_files: tuple[Path, ...]

    def setting(self, name: str) -> str | None:
        """A setting by its `EVERMATTER_` name, whichever prefix the live environment spelled it with."""
        return self.environment.get(name)

    @property
    def vault(self) -> Path:
        return Path(self.require("VAULT_PATH")).expanduser()

    @property
    def state_root(self) -> Path:
        return Path(self.require("STATE_ROOT")).expanduser()

    def require(self, suffix: str) -> str:
        value = self.setting(f"EVERMATTER_{suffix}")
        if not value:
            raise Refusal(f"the live service environment sets no {suffix}; the run cannot copy it.")
        return value


def read_live(unit_file: Path) -> Live:
    """Read the live unit's launcher, runtime directory, port and environment."""
    if not unit_file.is_file():
        raise Refusal(f"the live unit file {unit_file} does not exist; pass --live-unit-file.")
    exec_args: list[str] = []
    assignments: dict[str, str] = {}
    env_files: list[Path] = []
    for line in unit_file.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key == "ExecStart":
            exec_args = shlex.split(value)
        elif key == "Environment":
            assignments.update(word.split("=", 1) for word in shlex.split(value) if "=" in word)
        elif key == "EnvironmentFile":
            env_files.append(Path(value.strip().removeprefix("-")).expanduser())
        # The shipped unit runs its launcher in isolated mode; a unit installed before that has no `-I`.
    module_arg = 2 if exec_args[1:2] == ["-I"] else 1
    if not is_module_command(exec_args[module_arg:], "evermatter.service_manager", "serve"):
        raise Refusal(
            f"{unit_file} is not a managed unit: its ExecStart is not `-m evermatter.service_manager serve`."
        )
    try:
        runtime_dir = Path(exec_args[exec_args.index("--runtime-dir") + 1])
        port = int(exec_args[exec_args.index("--port") + 1])
    except (ValueError, IndexError) as error:
        raise Refusal(f"{unit_file} names no --runtime-dir or --port.") from error
    import dotenv

    merged: dict[str, str | None] = dict(assignments)
    for path in env_files:
        if path.is_file():
            merged.update(dotenv.dotenv_values(path))
    # An environment file wins over Environment= lines, as systemd applies it after them.
    renamed, _conflicts = rename_settings(merged)
    return Live(
        unit_file,
        Path(exec_args[0]),
        runtime_dir,
        port,
        {name: value for name, value in renamed.items() if value is not None},
        tuple(env_files),
    )


def _probe(python: Path, code: str, *args: str) -> str:
    """Run a read-only probe in an installed interpreter, isolated from its caller's environment."""
    done = subprocess.run(
        [str(python), "-I", "-c", code, *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        cwd="/",
    )
    if done.returncode != 0:
        raise Refusal(f"{python} could not answer a probe: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


_VERSION_PROBE = distribution_probe("found") + "if found is not None:\n    print(found)\n"
_EXTRAS_PROBE = (
    # Release boundary: the rehearsal's launcher and worker interpreters can be earlier releases; the D5 removal review flips it.
    "import sys; from exomem.service_upgrade import PROFILES; print(PROFILES[sys.argv[1]])"
)
# Release boundary: the rehearsal's launcher and worker interpreters can be earlier releases; the D5 removal review flips it.
_KEY_PROBE = "import sys; from pathlib import Path; from exomem.state_paths import vault_state_key; print(vault_state_key(Path(sys.argv[1])))"


# --- Sizes and refusals ------------------------------------------------------------------------


def allocated_bytes(path: Path) -> int:
    """The disk a tree takes: allocated blocks, so a sparse or compressed file is not overcounted."""
    total = 0
    for directory, _folders, names in os.walk(path):
        for name in (".", *names):
            with contextlib.suppress(OSError):
                total += os.lstat(Path(directory, name)).st_blocks * 512
    return total


def free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def needed_bytes(live: Live, live_state: Path, environment: Path) -> dict[str, int]:
    """What the copy needs, by part. A launcher, a worker and the staged release are one environment each;
    the unattended install's backup precondition adds a repository that holds at most the vault again."""
    vault, state, release = (
        allocated_bytes(live.vault),
        allocated_bytes(live_state),
        allocated_bytes(environment),
    )
    parts = {
        "vault copy": vault,
        "state copy": state,
        "release environments (3)": 3 * release,
        "backup repository": vault,
    }
    parts["margin (10%)"] = sum(parts.values()) // 10
    return parts


@dataclasses.dataclass(frozen=True)
class Plan:
    """Every path of the run, in the runbook's layout under the scratch root."""

    scratch: Path
    out: Path
    port: int
    local_port: int

    @property
    def vault(self) -> Path:
        return self.scratch / "vault"

    @property
    def state(self) -> Path:
        return self.scratch / "state"

    @property
    def managed(self) -> Path:
        return self.scratch / "managed"

    @property
    def home(self) -> Path:
        return self.scratch / "home"

    @property
    def logs(self) -> Path:
        return self.scratch / "logs"

    @property
    def lease(self) -> Path:
        return self.scratch / "lease"

    @property
    def cwd(self) -> Path:
        return self.scratch / "cwd"

    @property
    def backup(self) -> Path:
        return self.scratch / "backup"

    @property
    def transitions(self) -> Path:
        return self.scratch / "transitions"

    @property
    def env_file(self) -> Path:
        return self.scratch / "rehearsal.env"

    @property
    def unit_file(self) -> Path:
        return self.scratch / f"{SERVICE_ID}.service"

    @property
    def calls_log(self) -> Path:
        return self.scratch / "calls.log"

    @property
    def stop_marker(self) -> Path:
        return self.scratch / "stop-probes"

    @property
    def token(self) -> Path:
        return self.home / "local-token"

    def python(self, environment: str) -> Path:
        """The interpreter of the `launcher` or `worker` environment."""
        return self.scratch / environment / "bin" / "python"


def never_paths(live: Live, extra: Sequence[Path]) -> list[Path]:
    home = Path.home()
    return [
        live.vault,
        live.state_root,
        live.runtime_dir,
        live.unit_file,
        *live.env_files,
        home / ".config" / "exomem",
        home / ".local" / "share" / "exomem",
        *extra,
    ]


def preflight(args: argparse.Namespace, live: Live) -> tuple[Plan, Path]:
    """Refuse unless the run is isolated and fits the disk. Creates nothing. Returns the plan and the live state leaf."""
    missing = [tool for tool in TOOLS if shutil.which(tool) is None]
    if missing:
        raise Refusal(f"the run needs {', '.join(missing)} on PATH.")
    scratch, out = Path(args.scratch).resolve(), Path(args.out).resolve()
    never = never_paths(live, [Path(path) for path in args.never])
    isolation.refuse_overlaps({"scratch root": scratch, "report directory": out}, never)
    if isolation._overlap(scratch, out):
        raise Refusal(
            "the scratch root and the report directory must not contain each other: a passing run removes the first."
        )
    if scratch.exists() and any(scratch.iterdir()):
        raise Refusal("the scratch root is not empty. Every run starts from fresh state.")
    if (out / "report.json").exists():
        raise Refusal(f"{out / 'report.json'} exists. Keep it and choose another --out.")
    if len(os.fsencode(scratch / "managed" / SOCKET_NAME)) >= SOCKET_LIMIT:
        raise Refusal(
            f"the scratch root is too long: the control socket path must stay under {SOCKET_LIMIT} bytes. Use a short path such as /tmp/xr."
        )
    if not live.vault.is_dir():
        raise Refusal(f"the live vault {live.vault} is not a directory.")
    ports = [args.port or isolation.free_port(), args.local_port or isolation.free_port()]
    for port, label in zip(ports, ("service", "local session"), strict=True):
        isolation.check_port(port, label)
        if port == live.port:
            raise Refusal(f"the {label} port {port} is the live service's port.")
    if ports[0] == ports[1]:
        raise Refusal("the service port and the local session port must differ.")
    key = _probe(live.launcher_python, _KEY_PROBE, str(live.vault))
    live_state = live.state_root / key
    if not live_state.is_dir():
        raise Refusal(f"the live vault's state directory {live_state} does not exist.")
    environment = live.launcher_python.parent.parent
    parts = needed_bytes(live, live_state, environment)
    needed, free = sum(parts.values()), free_bytes(scratch)
    if free < needed:
        detail = ", ".join(f"{label} {size}" for label, size in parts.items())
        raise Refusal(
            f"the scratch filesystem has {free} bytes free and the copy needs {needed} ({detail}). Free space or choose another --scratch."
        )
    return Plan(scratch, out, ports[0], ports[1]), live_state


# --- Building the copy -------------------------------------------------------------------------


def run(
    command: Sequence[str], *, env: Mapping[str, str], cwd: Path, timeout: float, step: str
) -> subprocess.CompletedProcess[str]:
    try:
        done = subprocess.run(
            list(command),
            env=dict(env),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise StepFailed(f"{step}: {error}") from error
    if done.returncode != 0:
        raise StepFailed(
            f"{step} exited {done.returncode}: {(done.stderr or done.stdout).strip()[-600:]}"
        )
    return done


def closed_env(plan: Plan, **extra: str) -> dict[str, str]:
    """The environment of every child: a closed list, never a copy of the caller's."""
    env = {name: os.environ[name] for name in UNIT_PASS_THROUGH if name in os.environ}
    env.update(HOME=str(plan.home), UV_CACHE_DIR=_uv_cache())
    env.update(extra)
    return env


def _uv_cache() -> str:
    return os.environ.get("UV_CACHE_DIR") or str(Path.home() / ".cache" / "uv")


def copy_tree(source: Path, target: Path, *, state: bool) -> None:
    """Copy a tree, each SQLite database through its backup API so the copy is consistent while the source is written.

    A database is told by its file header. SQLite's side files are skipped beside a database. A state copy also
    skips rebuild temporaries (a crashed rebuild can leave a hot journal) and links, as the runbook does; a vault
    keeps its links, and `refuse_escaping_links` checks them. A file that disappears during the copy is skipped;
    a database that cannot be read stops the copy.
    """
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path in sorted(source.rglob("*")):
        destination = target / path.relative_to(source)
        try:
            if path.is_symlink():
                if not state:
                    os.symlink(os.readlink(path), destination)
            elif path.is_dir():
                destination.mkdir(mode=0o700, parents=True, exist_ok=True)
            elif state and "rebuild-" in path.name:
                continue
            elif (
                path.name.endswith(("-wal", "-shm", "-journal"))
                and path.with_name(path.name.rsplit("-", 1)[0]).exists()
            ):
                continue
            else:
                with path.open("rb") as handle:
                    database = handle.read(16) == b"SQLite format 3\0"
                if not database:
                    shutil.copy2(path, destination)
                    continue
                live = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=120)
                copy = sqlite3.connect(destination)
                with contextlib.closing(live), contextlib.closing(copy):
                    live.backup(copy)
        except (FileNotFoundError, sqlite3.OperationalError):
            if path.exists():
                raise  # a locked or unreadable database must stop the copy, not shorten it
            destination.unlink(missing_ok=True)


def refuse_escaping_links(tree: Path, root: Path) -> None:
    """Refuse a copied link that reaches outside the scratch root: a write through it would reach live data."""
    for path in tree.rglob("*"):
        if path.is_symlink() and not path.resolve(strict=False).is_relative_to(root.resolve()):
            raise StepFailed(
                f"{path} links outside the scratch root to {path.resolve(strict=False)}; a rehearsal write could reach it."
            )


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def environment_text(plan: Plan, live: Live) -> str:
    """The copy's environment file, from the runbook's template. Marked live values are copied; unset ones are left out."""
    random = secrets.token_hex
    lines = {
        "EVERMATTER_VAULT_PATH": plan.vault,
        "EVERMATTER_STATE_ROOT": plan.state,
        "EVERMATTER_LOG_DIR": plan.logs,
        "EVERMATTER_WRITER_LEASE_STATE_DIR": plan.lease,
        "HOME": plan.home,
        "XDG_STATE_HOME": plan.home / ".local/state",
        "XDG_CONFIG_HOME": plan.home / ".config",
        "XDG_DATA_HOME": plan.home / ".local/share",
        "EVERMATTER_REST_API_KEY": random(32),
        "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
        "EVERMATTER_ASR_PREWARM": "0",
        "EVERMATTER_DISABLE_CLIP": "1",
        "HF_HUB_OFFLINE": "1",
    }
    hub = live.environment.get("HF_HUB_CACHE")
    if hub:
        lines["HF_HUB_CACHE"] = hub
    elif live.environment.get("HF_HOME"):
        lines["HF_HOME"] = live.environment["HF_HOME"]
    for suffix in ("PRELOAD_MODELS", "PRELOAD_RERANKER", "STANDBY_WARM_SECONDS", "COLD_START_SECONDS"):
        if live.setting(f"EVERMATTER_{suffix}") is not None:
            lines[f"EVERMATTER_{suffix}"] = live.setting(f"EVERMATTER_{suffix}") or ""
    lines["EVERMATTER_LOCAL_PORT"] = plan.local_port
    # The local session needs an owner identity; with none live, any numeric id and any login do.
    lines["EVERMATTER_GITHUB_USER_ID"] = live.setting("EVERMATTER_GITHUB_USER_ID") or "1"
    lines["EVERMATTER_GITHUB_USERNAME"] = live.setting("EVERMATTER_GITHUB_USERNAME") or "rehearsal"
    lines["EVERMATTER_JWT_SIGNING_KEY"] = random(32)
    lines["EVERMATTER_VAULT_BACKUP_CONFIG"] = plan.backup / "config.json"
    return "".join(f"{name}={value}\n" for name, value in lines.items())


def unit_text(plan: Plan, memory_max: str, unset: Sequence[str]) -> str:
    """The copy's unit file: the live unit's shape, with the copy's own launcher, worker, paths and port."""
    unset_line = f"UnsetEnvironment={' '.join(unset)}\n" if unset else ""
    return (
        "[Unit]\nDescription=exomem rehearsal copy\n\n[Service]\nType=simple\n"
        f"EnvironmentFile={plan.env_file}\nWorkingDirectory={plan.cwd}\n{unset_line}"
        # Release boundary: the rehearsal's launcher and worker interpreters can be earlier releases; the D5 removal review flips it.
        f'ExecStart="{plan.python("launcher")}" -m exomem.service_manager serve --runtime-dir "{plan.managed}" '
        f'--worker-python "{plan.python("worker")}" --host 127.0.0.1 --port {plan.port} --unit-name {SERVICE_ID}.service\n'
        f"Restart=always\nRestartSec=5\nKillMode=control-group\nSendSIGKILL=yes\nTimeoutStopSec=30\nMemoryMax={memory_max}\n"
    )


def read_env_file(path: Path) -> dict[str, str]:
    import dotenv

    return {name: value for name, value in dotenv.dotenv_values(path).items() if value is not None}


def build_copy(
    args: argparse.Namespace, plan: Plan, live: Live, live_state: Path, facts: Mapping[str, str]
) -> dict[str, Any]:
    """Steps 1 to 11 of the runbook. Returns facts for the report."""
    for leaf in ("managed", "home", "logs", "lease", "cwd", "state", "backup", "transitions"):
        (plan.scratch / leaf).mkdir(mode=0o700, parents=True, exist_ok=True)
    plan.scratch.chmod(0o700)
    extras = f"[{facts['extras']}]" if facts["extras"] else ""
    env = closed_env(plan)
    requirements = {
        "launcher": f"exomem{extras}=={facts['launcher']}",
        "worker": f"exomem{extras}=={facts['serving']}",
    }
    if facts.get("launcher_wheel"):
        # A release that the package index does not hold yet: the launcher installs the wheel itself.
        wheel = Path(facts["launcher_wheel"])
        requirements["launcher"] = f"{wheel.name.partition('-')[0]}{extras} @ {wheel.as_uri()}"
    for which, requirement in requirements.items():
        run(
            ["uv", "venv", "--python", str(live.launcher_python), str(plan.scratch / which)],
            env=env,
            cwd=plan.cwd,
            timeout=600,
            step=f"create the {which} environment",
        )
        run(
            [
                "bash", "-c",
                '. "$1/scripts/_service-common.sh" && evermatter_install_managed "$2" "$3" "$4"',
                "rehearsal", str(SCRIPTS.parent), str(plan.python(which)), args.profile, requirement,
            ],
            env=env,
            cwd=plan.cwd,
            timeout=3600,
            step=f"install {requirement} into the {which}",
        )
    copy_tree(live.vault, plan.vault, state=False)
    refuse_escaping_links(plan.vault, plan.scratch)
    key = run(
        [str(plan.python("worker")), "-I", "-c", _KEY_PROBE, str(plan.vault)],
        env=env,
        cwd=plan.cwd,
        timeout=120,
        step="compute the copy's state key",
    ).stdout.strip()
    leaf = plan.state / key
    copy_tree(live_state, leaf, state=True)
    marker = leaf / ".state-migration.json"
    identity = "set"
    if marker.is_file():
        payload = json.loads(marker.read_text(encoding="utf-8"))
        payload["vault_identity"] = key
        marker.write_text(json.dumps(payload), encoding="utf-8")
    else:
        identity = "no .state-migration.json in the copied state"
    write_private(plan.env_file, environment_text(plan, live))
    password = plan.backup / "password"
    write_private(password, secrets.token_hex(32) + "\n")
    backup = {
        "vaults": {
            str(plan.vault): {
                "repository": str(plan.backup / "repository"),
                "password_file": str(password),
                "include_originals": False,
            }
        }
    }
    write_private(plan.backup / "config.json", json.dumps(backup))
    unit_env = {**env, **read_env_file(plan.env_file)}
    run(
        # Release boundary: the rehearsal's launcher and worker interpreters can be earlier releases; the D5 removal review flips it.
        [str(plan.python("worker")), "-m", "exomem", "backup", "run", "--init-repository"],
        env=unit_env,
        cwd=plan.cwd,
        timeout=args.step_timeout,
        step="initialise the copy's backup repository",
    )
    run(
        [
            str(plan.scratch / "worker/bin/exomem"),
            "auth",
            "issue-local",
            "--client",
            "rehearsal",
            "--output",
            str(plan.token),
        ],
        env=unit_env,
        cwd=plan.cwd,
        timeout=300,
        step="issue the local session",
    )
    manager = run(
        ["systemctl", "--user", "show-environment"],
        env=closed_env(plan),
        cwd=plan.cwd,
        timeout=60,
        step="read the user manager's environment",
    ).stdout
    inherited = [line.partition("=")[0] for line in manager.splitlines() if "=" in line]
    own = set(unit_env)
    unset = sorted(name for name in inherited if name not in UNIT_PASS_THROUGH and name not in own)
    plan.unit_file.write_text(unit_text(plan, args.memory_max, unset), encoding="utf-8")
    return {
        "state_key": key,
        "vault_identity": identity,
        "unset_environment": len(unset),
        "extras": extras,
    }


# --- Running the copy --------------------------------------------------------------------------


def get_json(url: str, timeout: float = 10.0) -> tuple[int, dict[str, Any] | None]:
    """One GET. Returns (HTTP status or 0 when unreachable, parsed body or None)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - a loopback URL built by this script
            code, text = response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        code, text = error.code, error.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, None
    try:
        body = json.loads(text)
    except ValueError:
        return code, None
    return code, body if isinstance(body, dict) else None


def readiness(plan: Plan) -> dict[str, Any]:
    """One /health/ready observation, with what the checks read from it."""
    code, body = get_json(f"http://127.0.0.1:{plan.port}/health/ready")
    retrieval = (body or {}).get("retrieval") or {}
    return {
        "at": time.time(),
        "http": code,
        "status": (body or {}).get("status"),
        "retrieval_state": retrieval.get("state"),
        "admitted": retrieval.get("admitted"),
        "repair_phase": (retrieval.get("repair") or {}).get("phase"),
    }


def managed_status(plan: Plan) -> dict[str, Any]:
    done = run(
        [
            str(plan.python("launcher")),
            # Release boundary: the rehearsal's launcher and worker interpreters can be earlier releases; the D5 removal review flips it.
            "-m",
            "exomem.service_upgrade",
            "--runtime-dir",
            str(plan.managed),
            "--status",
        ],
        env=closed_env(plan),
        cwd=plan.cwd,
        timeout=120,
        step="read the copy's supervisor status",
    )
    return json.loads(done.stdout)


def log_events(plan: Plan, names: Sequence[str], since: float = 0.0) -> list[dict[str, Any]]:
    """Structured log events by name, in time order, from the copy's log directory."""
    events: list[dict[str, Any]] = []
    # A folder keeps the log name that it holds, so the copy can write either product name.
    for path in sorted([*plan.logs.glob("exomem.log*"), *plan.logs.glob("evermatter.log*")]):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                event = json.loads(line)
                stamp = datetime.datetime.fromisoformat(str(event["ts"])).timestamp()
            except (ValueError, KeyError, TypeError):
                continue
            if event.get("event") in names and stamp >= since:
                events.append({**event, "epoch": stamp})
    return sorted(events, key=lambda event: event["epoch"])


def wait_settled(plan: Plan, timeout: float, poll: float) -> None:
    """Runbook steps 13 and 14: ready, the latest repair event finished, and the supervisor idle in `ready`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        repairs = log_events(plan, ("lexical_repair_started", "lexical_repair_finished"))
        if (
            readiness(plan)["http"] == 200
            and repairs
            and repairs[-1]["event"] == "lexical_repair_finished"
        ):
            status = managed_status(plan)
            if (
                status.get("phase") == "ready"
                and status.get("pending") is None
                and status.get("transition") is None
            ):
                return
        time.sleep(poll)
    raise StepFailed(
        f"the copy did not settle within {timeout:.0f}s: /health/ready, a finished repair and a ready supervisor were not all seen."
    )


def probe_loop_command(plan: Plan, interval: int) -> str:
    return (
        PROBE_LOOP.replace("/tmp/xr", str(plan.scratch))
        .replace("LOCAL_PORT", str(plan.local_port))
        .replace("sleep 30", f"sleep {interval}")
    )


# --- Judging -----------------------------------------------------------------------------------


def _reply(text: str) -> Any:
    """The JSON object in a probe line's reply, as the runbook's check reads it: from the first brace."""
    start = text.find("{")
    return json.loads(text[start:]) if start >= 0 else None


def _no_failed_success(value: Any) -> bool:
    if isinstance(value, dict):
        return value.get("success") is not False and all(
            _no_failed_success(item) for item in value.values()
        )
    if isinstance(value, list):
        return all(_no_failed_success(item) for item in value)
    return True


def probe_succeeded(kind: str, text: str) -> bool:
    """The runbook's check: a read has `isError` false and no `success: false`; a write names a saved episode."""
    try:
        result = (_reply(text) or {}).get("result") or {}
        if kind == "read":
            return result.get("isError") is False and _no_failed_success(result)
        content = result.get("structuredContent") or {}
        return str(content.get("episode") or "").startswith("ep-") and content.get("error") is None
    except (ValueError, AttributeError):
        return False


def parse_probes(text: str, anchor: float) -> list[dict[str, Any]]:
    """Each `TIME read|write REPLY` line as an epoch time and a verdict. TIME is UTC time of day; a clock that runs
    back past midnight moves to the next day."""
    day = datetime.datetime.fromtimestamp(anchor, tz=datetime.UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    probes, previous = [], 0
    for line in text.splitlines():
        parts = line.split(" ", 2)
        if len(parts) < 3 or parts[1] not in ("read", "write"):
            continue
        try:
            clock = datetime.datetime.strptime(parts[0], "%H:%M:%S")
        except ValueError:
            continue
        seconds = clock.hour * 3600 + clock.minute * 60 + clock.second
        if seconds < previous - 3600:
            day += datetime.timedelta(days=1)
        previous = seconds
        probes.append(
            {
                "epoch": day.timestamp() + seconds,
                "kind": parts[1],
                "ok": probe_succeeded(parts[1], parts[2]),
                "refused": [code for code in REFUSAL_CODES if code in parts[2]],
            }
        )
    return probes


def repair_pairs(
    events: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Pair each full repair's finish with the earliest unmatched start before it. Returns (pairs, unmatched events).
    A start with no finish and a finish with no start keep an unknown ownership, so they are reported, never dropped."""
    starts: list[dict[str, Any]] = []
    pairs: list[dict[str, Any]] = []
    orphans: list[dict[str, Any]] = []
    for event in events:
        if (event.get("fields") or {}).get("kind") != "full":
            continue
        if event["event"] == "lexical_repair_started":
            starts.append(event)
        elif starts:
            begun = starts.pop(0)
            pairs.append(
                {
                    "start": begun["epoch"],
                    "finish": event["epoch"],
                    "result": (event.get("fields") or {}).get("result"),
                    "declined_for": (event.get("fields") or {}).get("declined_for"),
                }
            )
        else:
            orphans.append(event)
    return pairs, orphans + starts


def judge(
    handoff: Mapping[str, Any] | None,
    observations: Sequence[Mapping[str, Any]],
    events: Sequence[dict[str, Any]],
    probes: Sequence[Mapping[str, Any]],
    window: tuple[float, float],
) -> dict[str, Any]:
    """The four documented checks, each with what it saw. A check that cannot be read fails: unknown is never a pass."""
    begin, end = window
    checks: dict[str, Any] = {}
    ready_after = (handoff or {}).get("ready_after_ms")
    ok = (
        isinstance(ready_after, int | float)
        and not isinstance(ready_after, bool)
        and ready_after < READY_AFTER_LIMIT_MS
    )
    checks["handoff_ready_after"] = {
        "passed": ok,
        "ready_after_ms": ready_after,
        "limit_ms": READY_AFTER_LIMIT_MS,
    }
    unready = [o for o in observations if o["http"] != 200 or o["status"] != "ready"]
    checks["ready_through_window"] = {
        "passed": bool(observations) and not unready,
        "observations": len(observations),
        "not_ready": list(unready),
    }
    pairs, orphans = repair_pairs(events)
    declined = [pair for pair in pairs if pair["result"] != PUBLISHED]
    unresolved = [
        pair
        for pair in declined
        if not any(
            later["result"] == PUBLISHED and later["finish"] > pair["finish"] for later in pairs
        )
    ]
    final = observations[-1] if observations else {}
    final_ok = (
        final.get("http") == 200
        and final.get("retrieval_state") == "ready"
        and final.get("admitted") is True
        and final.get("repair_phase") == "idle"
    )
    checks["recovery"] = {
        "passed": bool(final_ok) and not unresolved,
        "final_observation": dict(final),
        "declined": declined,
        "unresolved": unresolved,
        "unknown_attribution": [
            {"event": e["event"], "at": e["epoch"], "fields": e.get("fields")} for e in orphans
        ],
        "note": "final-state proof; it does not claim every event is paired or the internal queue is empty",
    }
    in_window = [pair for pair in pairs if pair["start"] <= end and pair["finish"] >= begin]
    in_window += [
        {"start": e["epoch"], "finish": end, "result": None}
        for e in orphans
        if e["event"] == "lexical_repair_started" and e["epoch"] <= end
    ]
    during: list[dict[str, Any]] = []
    for pair in in_window:
        inside = [p for p in probes if pair["start"] <= p["epoch"] <= pair["finish"]]
        reads = sum(p["ok"] for p in inside if p["kind"] == "read")
        writes = sum(p["ok"] for p in inside if p["kind"] == "write")
        refused = sorted({code for p in inside for code in p["refused"]})
        during.append(
            {
                **pair,
                "reads_ok": reads,
                "writes_ok": writes,
                "refusals": refused,
                "passed": reads >= 1 and writes >= 1 and not refused,
            }
        )
    failed_calls = {
        kind: sum(1 for p in probes if p["kind"] == kind and not p["ok"])
        for kind in ("read", "write")
    }
    checks["read_write_during_repair"] = {
        "passed": all(item["passed"] for item in during),
        "repairs_in_window": during,
        "probe_failures_all_window": failed_calls,
    }
    return checks


# --- The run -----------------------------------------------------------------------------------


def stop_probes(plan: Plan, probe: subprocess.Popen[bytes]) -> None:
    """End the probe loop: write the stop marker, let the pair in flight finish, then end what is left.

    The loop runs in its own session, so the kill reaches its `curl` and its `sleep` as well.
    """
    # A marker that cannot be written leaves the loop running; the bound below then ends it.
    with contextlib.suppress(OSError):
        plan.stop_marker.write_text("", encoding="utf-8")
    try:
        probe.wait(timeout=PROBE_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(probe.pid, signal.SIGKILL)
        probe.wait()


def stop_unit(plan: Plan) -> list[str]:
    """Runbook step 22. Stops the copy's unit and removes its link; returns what went wrong, for the report."""
    unit = f"{SERVICE_ID}.service"
    failed = []
    for command in (
        ["systemctl", "--user", "stop", unit],
        ["systemctl", "--user", "disable", "--runtime", unit],
        # The unattended run's transient unit takes the installed-unit decision's name as its prefix.
        ["systemctl", "--user", "reset-failed", f"exomem-unattended-upgrade-{SERVICE_ID}.service"],
        ["systemctl", "--user", "reset-failed", f"evermatter-unattended-upgrade-{SERVICE_ID}.service"],
        ["systemctl", "--user", "daemon-reload"],
    ):
        done = subprocess.run(
            command, env=closed_env(plan), capture_output=True, text=True, timeout=120, check=False
        )
        if done.returncode != 0:
            failed.append(f"{' '.join(command[2:])}: {done.stderr.strip()[-200:]}")
    # A unit that never loaded, a link never made and a run that never failed make these commands fail, and
    # none of them is a problem. The unit's own state says whether it still runs; an error text does not.
    state = subprocess.run(
        ["systemctl", "--user", "show", unit, "--property", "ActiveState", "--value"],
        env=closed_env(plan),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    # `inactive` and `failed` are the two values of systemd's ActiveState for a unit that runs nothing.
    if state.returncode == 0 and state.stdout.strip() in ("inactive", "failed"):
        return []
    observed = state.stdout.strip() or "unreadable"
    return [f"{unit} is not stopped: its ActiveState is {observed}", *failed]


def rehearse(
    args: argparse.Namespace, plan: Plan, live: Live, live_state: Path, facts: Mapping[str, str]
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "service": SERVICE_ID,
        "target": args.target_version,
        "versions": {"launcher": facts["launcher"], "serving": facts["serving"]},
        "started": time.time(),
    }
    if facts.get("launcher_wheel"):
        report["launcher_wheel"] = {
            "file": Path(facts["launcher_wheel"]).name,
            "sha256": facts["launcher_wheel_sha256"],
        }
    probe: subprocess.Popen[bytes] | None = None
    try:
        report["build"] = build_copy(args, plan, live, live_state, facts)
        run(
            ["systemctl", "--user", "link", "--runtime", str(plan.unit_file)],
            env=closed_env(plan),
            cwd=plan.cwd,
            timeout=60,
            step="link the copy's unit",
        )
        run(
            ["systemctl", "--user", "start", f"{SERVICE_ID}.service"],
            env=closed_env(plan),
            cwd=plan.cwd,
            timeout=120,
            step="start the copy's unit",
        )
        wait_settled(plan, args.step_timeout, args.poll_interval)
        selected = time.time()
        probe_started = time.time()
        plan.stop_marker.unlink(missing_ok=True)
        probe = subprocess.Popen(
            ["bash", "-c", probe_loop_command(plan, args.probe_interval)],
            env=closed_env(plan),
            cwd=plan.cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        upgrade_env = closed_env(
            plan,
            XDG_CONFIG_HOME=str(plan.home / ".config"),
            XDG_STATE_HOME=str(plan.home / ".local/state"),
            XDG_DATA_HOME=str(plan.home / ".local/share"),
            EVERMATTER_DISABLE_UPGRADE_HOOK_REFRESH="1",
            EVERMATTER_TRANSITION_RECEIPT_ROOT=str(plan.transitions),
        )
        command = [
            "bash",
            str(UPGRADE_SH),
            "--unit-file",
            str(plan.unit_file),
            "--unattended",
            "--package-version",
            args.target_version,
            "--profile",
            args.profile,
        ]
        try:
            done = subprocess.run(
                command,
                env=upgrade_env,
                cwd=SCRIPTS.parent,
                capture_output=True,
                text=True,
                timeout=args.upgrade_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise StepFailed(f"upgrade.sh did not finish within {args.upgrade_timeout}s") from error
        (plan.out / "upgrade.log").write_text(done.stdout + done.stderr, encoding="utf-8")
        unattended = plan.managed / UNATTENDED_REPORT
        if unattended.is_file():
            report["unattended_report"] = json.loads(unattended.read_text(encoding="utf-8"))
        if done.returncode != 0:
            raise StepFailed(
                f"upgrade.sh exited {done.returncode}; its output is in {plan.out / 'upgrade.log'}"
            )
        status = managed_status(plan)
        handoff = (status.get("last_transition") or {}).get("handoff")
        report["handoff"] = handoff
        report["upgrade_blocker"] = status.get("upgrade_blocker")
        if not (
            (status.get("last_transition") or {}).get("ok") is True and isinstance(handoff, dict)
        ):
            raise StepFailed(
                "the handoff did not complete: --status holds no completed last_transition.handoff"
            )
        # The window starts after the handoff completed and the target answers ready.
        deadline = time.monotonic() + args.step_timeout
        while readiness(plan)["http"] != 200:
            if time.monotonic() > deadline:
                raise StepFailed("the target did not answer /health/ready after the handoff")
            time.sleep(args.poll_interval)
        begin = time.time()
        end = begin + args.observation_seconds
        observations: list[dict[str, Any]] = []
        while True:
            observations.append(readiness(plan))
            if time.time() >= end:
                break
            time.sleep(min(args.poll_interval, max(0.0, end - time.time())))
        stop_probes(plan, probe)
        probes = parse_probes(
            plan.calls_log.read_text(encoding="utf-8", errors="replace"), probe_started
        )
        events = log_events(
            plan, ("lexical_repair_started", "lexical_repair_finished"), since=selected
        )
        report["checks"] = judge(handoff, observations, events, probes, (begin, end))
        report["window"] = {"begin": begin, "end": end, "seconds": args.observation_seconds}
        report["events"] = [
            {"event": e["event"], "at": e["epoch"], "fields": e.get("fields")} for e in events
        ]
        report["verdict"] = (
            "pass" if all(check["passed"] for check in report["checks"].values()) else "hold"
        )
    except (StepFailed, OSError, ValueError, subprocess.SubprocessError) as error:
        report["verdict"] = "hold"
        report["error"] = str(error)
    finally:
        if probe is not None:
            stop_probes(plan, probe)
        report["unit_stop_problems"] = stop_unit(plan)
    return report


def finish(report: dict[str, Any], plan: Plan) -> int:
    """Write the one report. A pass removes the copy; a hold keeps it and names its path."""
    report["finished"] = time.time()
    if report["verdict"] == "pass":
        report["copy"] = {"state": "removed", "path": str(plan.scratch)}
    else:
        report["copy"] = {"state": "kept as evidence", "path": str(plan.scratch)}
    (plan.out / "report.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    if report["verdict"] == "pass":
        shutil.rmtree(plan.scratch, ignore_errors=True)
    failed = [name for name, check in (report.get("checks") or {}).items() if not check["passed"]]
    print(f"verdict: {report['verdict']}")
    if report.get("error"):
        print(f"error: {report['error']}")
    for name in failed:
        print(f"failed check: {name}")
    print(f"report: {plan.out / 'report.json'}")
    print(f"copy: {report['copy']['state']} ({plan.scratch})")
    return 0 if report["verdict"] == "pass" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--target-version",
        required=True,
        help="the release to install on the copy (upgrade.sh --package-version)",
    )
    parser.add_argument(
        "--memory-max",
        required=True,
        help="MemoryMax of the copy's unit, from the serving worker's resident size (two workers warm at once)",
    )
    parser.add_argument(
        "--out",
        required=True,
        help="directory for report.json and upgrade.log; outside the scratch root",
    )
    parser.add_argument(
        "--live-unit-file", default=str(Path.home() / ".config/systemd/user/exomem.service")
    )
    parser.add_argument(
        "--scratch",
        default="/tmp/xr",
        help="the copy's root; short, because control sockets have a 104-byte limit",
    )
    launcher = parser.add_mutually_exclusive_group()
    launcher.add_argument("--launcher-version", help="default: the live launcher's version")
    launcher.add_argument(
        "--launcher-wheel",
        help="a local wheel for the copy's launcher, for a release the package index does not hold yet",
    )
    parser.add_argument(
        "--serving-version", help="default: active.version of the live runtime directory"
    )
    parser.add_argument("--profile", default="standard")
    parser.add_argument(
        "--never", action="append", default=[], help="another path the run must never touch"
    )
    parser.add_argument("--port", type=int, help="the copy's service port; default a free one")
    parser.add_argument(
        "--local-port", type=int, help="the copy's local session port; default a free one"
    )
    parser.add_argument("--observation-seconds", type=int, default=OBSERVATION_SECONDS)
    parser.add_argument("--probe-interval", type=int, default=PROBE_INTERVAL_SECONDS)
    parser.add_argument("--poll-interval", type=float, default=5.0)
    parser.add_argument(
        "--step-timeout",
        type=float,
        default=3600.0,
        help="longest wait for the copy to settle or a backup to run",
    )
    parser.add_argument("--upgrade-timeout", type=float, default=7200.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if sys.platform != "linux":
        print("refused: the managed service runs on Linux and WSL.", file=sys.stderr)
        return 2
    args = build_parser().parse_args(argv)
    try:
        live = read_live(Path(args.live_unit_file))
        facts = {
            "launcher": args.launcher_version or _probe(live.launcher_python, _VERSION_PROBE),
            "serving": args.serving_version or _serving_version(live),
            "extras": _probe(live.launcher_python, _EXTRAS_PROBE, args.profile),
        }
        if args.launcher_wheel:
            facts.update(_launcher_wheel(Path(args.launcher_wheel)))
        plan, live_state = preflight(args, live)
        plan.out.mkdir(parents=True, exist_ok=True)
    except Refusal as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 2
    return finish(rehearse(args, plan, live, live_state, facts), plan)


def _launcher_wheel(path: Path) -> dict[str, str]:
    """The facts of the local wheel the copy's launcher installs: its path, version and SHA-256."""
    wheel = path.expanduser().resolve()
    # The wheel format fixes the file name: `{distribution}-{version}-{python}-{abi}-{platform}.whl`.
    name, _, rest = wheel.name.partition("-")
    version = rest.partition("-")[0]
    if wheel.suffix != ".whl" or not wheel.is_file() or not version:
        raise Refusal(f"--launcher-wheel must name a wheel file; {wheel} is not one.")
    if name.lower() not in DISTRIBUTION_NAMES:
        raise Refusal(
            f"--launcher-wheel must name a wheel of {' or '.join(DISTRIBUTION_NAMES)}; {wheel.name} is not one."
        )
    return {
        "launcher": version,
        "launcher_wheel": str(wheel),
        "launcher_wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
    }


def _serving_version(live: Live) -> str:
    record = live.runtime_dir / "active.json"
    try:
        return str(json.loads(record.read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError) as error:
        raise Refusal(
            f"the serving version is not readable from {record}; pass --serving-version."
        ) from error


if __name__ == "__main__":
    raise SystemExit(main())
