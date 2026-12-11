#!/usr/bin/env python3
"""Operator-only rotation of the K3s server token and etcd snapshot upload key.

Never run this in an agent session. The script never prints a secret: command
output is captured, credentials travel only on a transport's standard input or
in a subprocess environment, and its own output is limited to step outcomes,
counts, HTTP status codes and Terraform's one value-free plan summary line.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = "exomem-k3s-credential-rotation-state-v1"
STATE_NAME = "rotate-k3s-credentials.state.json"
SELECTION = Path("infra/contracts/active-ansible-selection-v1.json")
MATRIX = Path("infra/contracts/secret-destinations-v1.json")
INVENTORY = Path("infra/ansible/inventory.yml")
PLAN_LINE = "Plan: 1 to add, 0 to change, 1 to destroy."
VERSION = re.compile(r"v[1-9][0-9]*\Z")
AGE_RECIPIENT = re.compile(r"age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}\Z")
STEPS = [
    "06-pre-snapshot",
    "07-escrow-server-token",
    "09-wait-upload",
    "10-plan-upload-key",
    "11-apply-upload-key",
    "12-escrow-upload-key",
    "13-select-version",
    "14-rotate-server-token",
    "15-converge",
    "16a-resave",
    "16b-restart-server",
    "17-probe-tokens",
    "18-post-snapshot",
    "19-bucket-check",
    "20-tamper-check",
    "21-scheduled-upload",
]
NODE_OR_FLEET_STEPS = {
    "06-pre-snapshot",
    "09-wait-upload",
    "14-rotate-server-token",
    "15-converge",
    "16a-resave",
    "17-probe-tokens",
    "18-post-snapshot",
    "20-tamper-check",
    "21-scheduled-upload",
}
NODE_ONLY_STEPS = {"14-rotate-server-token", "16a-resave", "16b-restart-server", "17-probe-tokens"}
PAUSE_NEXT = (
    "push this branch and open the selection pull request; no session runs site.yml or a gate "
    "until it merges after step 17"
)
RECOVERY_POINTER = (
    "docs/runbooks/cloud-dedicated-host.md failure branches: wrong token, newer than datastore, "
    "re-save refusing"
)


class RotationError(RuntimeError):
    """A content-free rotation failure."""

    def __init__(self, kind: str, detail: str, exit_code: int) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.exit_code = exit_code


class PauseRotation(RuntimeError):
    """Step 13 completed and the rotation intentionally pauses."""


@dataclass(frozen=True)
class Options:
    version: str
    previous_version: str
    server: str
    since: str
    work_dir: Path
    state_dir: Path
    repo_root: Path
    node_command: tuple[str, ...]
    escrow_source: str
    restore_key_version: str
    group_vars: Path
    age_recipients: tuple[str, ...]


@dataclass
class State:
    version: str
    previous_version: str
    server: str
    since: str
    completed: dict[str, str] | None = None
    written: dict[str, str] | None = None
    options_sha256: str = ""

    def __post_init__(self) -> None:
        if self.completed is None:
            self.completed = {}
        if self.written is None:
            self.written = {}

    def document(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "version": self.version,
            "previous_version": self.previous_version,
            "server": self.server,
            "since": self.since,
            "completed": self.completed,
            "written": self.written,
            "options_sha256": self.options_sha256,
        }


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _run_quiet(
    command: list[str],
    *,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: int = 600,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            input=input_text,
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(command, 127, "", "")


def _state_path(work_dir: Path) -> Path:
    return work_dir / STATE_NAME


def _default_state_root() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    return base / "exomem/k3s-credential-rotation"


def _options_fingerprint(options: Options) -> str:
    comparable = {
        "version": options.version,
        "previous_version": options.previous_version,
        "server": options.server,
        "since": options.since,
        "repo_root": str(options.repo_root),
        "node_command": options.node_command,
        "escrow_source": options.escrow_source,
        "restore_key_version": options.restore_key_version,
        "group_vars": str(options.group_vars),
        "age_recipients": list(options.age_recipients),
    }
    return hashlib.sha256(json.dumps(comparable, sort_keys=True).encode()).hexdigest()


def _load_state(work_dir: Path) -> State | None:
    path = _state_path(work_dir)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise RotationError("refused", "the rotation state file is invalid", 2) from None
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise RotationError("refused", "the rotation state file is invalid", 2)
    completed = raw.get("completed")
    if not isinstance(completed, dict):
        raise RotationError("refused", "the rotation state file is invalid", 2)
    return State(
        version=str(raw.get("version", "")),
        previous_version=str(raw.get("previous_version", "")),
        server=str(raw.get("server", "")),
        since=str(raw.get("since", "")),
        completed={str(key): str(value) for key, value in completed.items()},
        written={str(key): str(value) for key, value in (raw.get("written") or {}).items()},
        options_sha256=str(raw.get("options_sha256", "")),
    )


def _write_state(work_dir: Path, state: State) -> None:
    path = _state_path(work_dir)
    payload = json.dumps(state.document(), indent=2, sort_keys=True) + "\n"
    path.write_text(payload, encoding="utf-8")
    path.chmod(0o600)


def _require_tmpfs(work_dir: Path) -> None:
    findmnt = shutil.which("findmnt")
    if findmnt is None:
        raise RotationError(
            "refused", "findmnt is required to prove the work directory is tmpfs or ramfs", 2
        )
    result = _run_quiet([findmnt, "--noheadings", "--output", "FSTYPE", "--target", str(work_dir)])
    filesystem = (
        result.stdout.strip().splitlines()[0]
        if result.returncode == 0 and result.stdout.strip()
        else ""
    )
    if filesystem not in {"tmpfs", "ramfs"}:
        raise RotationError("refused", "work directory must be tmpfs or ramfs", 2)


def _dirty_paths(repo_root: Path) -> list[str]:
    result = _run_quiet(
        ["git", "-C", str(repo_root), "status", "--porcelain", "--untracked-files=all"]
    )
    if result.returncode != 0:
        raise RotationError("refused", "the repository state cannot be read", 2)
    paths: list[str] = []
    for line in result.stdout.splitlines():
        if not line:
            continue
        path = line[3:] if len(line) > 3 else ""
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        paths.append(path.strip('"'))
    return paths


def _allowed_resume_path(path: str, version: str) -> bool:
    if path == str(SELECTION):
        return True
    for root in ("infra/secrets/ansible/", "infra/secrets/escrow/"):
        if (
            path.startswith(root)
            and path.endswith(f".{version}.sops.json")
            and "/" not in path[len(root) :]
        ):
            return True
    return False


def _require_tree(options: Options, state: State | None, step_id: str | None) -> None:
    if step_id in NODE_ONLY_STEPS:
        return
    dirty = _dirty_paths(options.repo_root)
    if state is None:
        if dirty:
            raise RotationError("refused", f"dirty tree ({len(dirty)} paths)", 2)
        return
    unexpected = [path for path in dirty if not _allowed_resume_path(path, options.version)]
    if unexpected:
        raise RotationError("refused", f"dirty tree ({len(unexpected)} unexpected paths)", 2)


def _require_matching_options(options: Options, state: State | None) -> None:
    if state is None:
        return
    if (
        state.version != options.version
        or state.previous_version != options.previous_version
        or state.server != options.server
        or state.since != options.since
        or state.options_sha256 != _options_fingerprint(options)
    ):
        raise RotationError("refused", "options differ from the recorded rotation", 2)


def _node(
    options: Options, script: str, input_text: str | None = None, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    # Exactly one argument is appended to the transport prefix. For ssh it is
    # parsed by the remote shell after sudo; for the rehearsal the prefix itself
    # already ends in `sh -c`. Secret material is only in input_text.
    command = [*options.node_command, "sh -c " + shlex.quote(script)]
    return _run_quiet(command, input_text=input_text, timeout=timeout)


def _node_ok(
    options: Options, script: str, input_text: str | None = None, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    result = _node(options, script, input_text=input_text, timeout=timeout)
    if result.returncode != 0:
        raise RotationError("failed", f"exit {result.returncode}", 1)
    return result


def _node_counts_not_ready(options: Options) -> tuple[int, int] | None:
    result = _node(options, "k3s kubectl get nodes -o json", timeout=60)
    if result.returncode != 0:
        return None
    try:
        document = json.loads(result.stdout)
        items = document.get("items", [])
    except json.JSONDecodeError:
        return None
    total = len(items)
    not_ready = 0
    for item in items:
        conditions = (item.get("status") or {}).get("conditions") or []
        ready: dict[str, Any] = next(
            (condition for condition in conditions if condition.get("type") == "Ready"), {}
        )
        if ready.get("status") != "True":
            not_ready += 1
    return not_ready, total


def _require_nodes_ready(options: Options) -> None:
    counts = _node_counts_not_ready(options)
    if counts is None:
        raise RotationError("refused", "node readiness cannot be read", 2)
    not_ready, total = counts
    if not_ready:
        raise RotationError("refused", f"{not_ready} of {total} nodes NotReady", 2)


def _target_paths(stem: str, version: str, *, escrow: bool) -> list[Path]:
    roots = [Path("infra/secrets/ansible")]
    if escrow:
        roots.append(Path("infra/secrets/escrow"))
    return [root / f"{stem}.{version}.sops.json" for root in roots]


def _require_new_targets(repo_root: Path, paths: list[Path], state: State | None = None) -> bool:
    written = (state.written if state else None) or {}
    unexpected = False
    recorded = 0
    for path in paths:
        target = repo_root / path
        if not target.exists():
            continue
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if written.get(str(path)) == digest:
            recorded += 1
        else:
            unexpected = True
    if unexpected:
        raise RotationError("refused", "target files for the selected version already exist", 2)
    return bool(paths) and recorded == len(paths)


def _handoff(
    options: Options,
    *,
    secret: str,
    version: str,
    destinations: list[str],
    source: str,
    input_text: str | None = None,
    state: State,
    targets: list[Path],
) -> None:
    command = [
        sys.executable,
        str(options.repo_root / "infra/scripts/secret_handoff.py"),
        "--matrix",
        str(options.repo_root / MATRIX),
        "--repository-root",
        str(options.repo_root),
        "--secret",
        secret,
        "--version",
        version,
        "--source",
        source,
        "--terraform-bin",
        os.environ.get("TERRAFORM_BIN", "terraform"),
        "--sops-bin",
        os.environ.get("SOPS_BIN", "sops"),
    ]
    for destination in destinations:
        command.extend(["--destination", destination])
    env = {**os.environ, "SOPS_AGE_RECIPIENTS": ",".join(options.age_recipients)}
    result = _run_quiet(command, input_text=input_text, env=env, timeout=300)
    if result.returncode != 0:
        raise RotationError("failed", f"exit {result.returncode}", 1)
    assert state.written is not None
    for relative in targets:
        target = options.repo_root / relative
        state.written[str(relative)] = hashlib.sha256(target.read_bytes()).hexdigest()
    _write_state(options.state_dir, state)


def _escrow_secret(options: Options, stem: str, version: str, key: str) -> str:
    if options.escrow_source == "sops":
        path = options.repo_root / "infra/secrets/escrow" / f"{stem}.{version}.sops.json"
        result = _run_quiet(
            [
                os.environ.get("SOPS_BIN", "sops"),
                "decrypt",
                "--extract",
                json.dumps([key]),
                str(path),
            ],
            timeout=60,
        )
        if result.returncode != 0:
            raise RotationError("failed", f"exit {result.returncode}", 1)
        value = result.stdout
    elif options.escrow_source.startswith("plain-dir:"):
        root = Path(options.escrow_source[len("plain-dir:") :])
        try:
            value = (root / f"{stem}.{version}").read_text(encoding="utf-8")
        except OSError:
            raise RotationError("failed", "exit 1", 1) from None
    else:
        raise RotationError("refused", "escrow source must be sops or plain-dir:PATH", 2)
    return value.rstrip("\r\n")


def _snapshot_documents(options: Options) -> list[dict[str, Any]]:
    result = _node_ok(
        options, "k3s kubectl get etcdsnapshotfiles.k3s.cattle.io -o json", timeout=90
    )
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RotationError("failed", "exit 1", 1) from None
    items = document.get("items")
    if not isinstance(items, list):
        raise RotationError("failed", "exit 1", 1)
    return [item for item in items if isinstance(item, dict)]


def _snapshot_created(item: dict[str, Any]) -> datetime:
    return _parse_time(str((item.get("metadata") or {}).get("creationTimestamp", "")))


def _snapshot_name(item: dict[str, Any]) -> str:
    spec = item.get("spec") or {}
    return str(spec.get("snapshotName") or (item.get("metadata") or {}).get("name") or "")


def _snapshot_location(item: dict[str, Any]) -> str:
    return str((item.get("spec") or {}).get("location") or "")


def _s3_snapshots(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in items if _snapshot_location(item).startswith("s3://")]


def _wait_snapshot_upload(options: Options) -> str:
    deadline = time.monotonic() + 35 * 60
    while True:
        items = _s3_snapshots(_snapshot_documents(options))
        now = datetime.now(UTC)
        recent = [
            item
            for item in items
            if (item.get("status") or {}).get("readyToUse") is True
            and 0 <= (now - _snapshot_created(item)).total_seconds() <= 35 * 60
        ]
        if recent:
            return f"{len(recent)} recent S3 snapshots"
        if time.monotonic() >= deadline:
            raise RotationError("failed", "exit 1", 1)
        time.sleep(20)


def _terraform_show_plan(options: Options, plan: Path) -> str:
    result = _run_quiet(
        [
            os.environ.get("TERRAFORM_BIN", "terraform"),
            "-chdir=infra/terraform/durability",
            "show",
            str(plan),
        ],
        cwd=options.repo_root,
        timeout=300,
    )
    if result.returncode != 0:
        raise RotationError("failed", f"exit {result.returncode}", 1)
    return next((line for line in result.stdout.splitlines() if line.startswith("Plan:")), "")


def _delete_plan_artifacts(work_dir: Path) -> None:
    for path in (work_dir / "etcd.plan", work_dir / "etcd.plan.review.json"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _group_vars(options: Options) -> dict[str, str]:
    try:
        lines = (options.repo_root / options.group_vars).read_text(encoding="utf-8").splitlines()
    except OSError:
        raise RotationError("refused", "the group vars file cannot be read", 2) from None
    values: dict[str, str] = {}
    for line in lines:
        if not line or line.startswith((" ", "#", "-")) or ":" not in line:
            continue
        key, value = line.split(":", 1)
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")
        values[key.strip()] = value
    missing = [
        key
        for key in ("k3s_etcd_s3_endpoint", "k3s_etcd_s3_region", "k3s_etcd_s3_bucket")
        if not values.get(key)
    ]
    if missing:
        raise RotationError("refused", "the group vars file lacks the etcd S3 settings", 2)
    return values


def _aws_options(options: Options, key_id: str, key: str) -> tuple[str, str, str, dict[str, str]]:
    values = _group_vars(options)
    endpoint = values["k3s_etcd_s3_endpoint"]
    if not endpoint.startswith(("https://", "http://")):
        endpoint = "https://" + endpoint
    env = {
        **os.environ,
        "AWS_ACCESS_KEY_ID": key_id,
        "AWS_SECRET_ACCESS_KEY": key,
        "AWS_DEFAULT_REGION": values["k3s_etcd_s3_region"],
    }
    return os.environ.get("AWS_BIN", "aws"), endpoint, values["k3s_etcd_s3_bucket"], env


def _parse_aws_json(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    if result.returncode != 0:
        raise RotationError("failed", f"exit {result.returncode}", 1)
    try:
        document = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        raise RotationError("failed", "exit 1", 1) from None
    if not isinstance(document, dict):
        raise RotationError("failed", "exit 1", 1)
    return document


def _token_password(token: str) -> str:
    return token.split("::server:")[-1]


def _token_digest(token: str) -> str:
    return hashlib.sha256(_token_password(token).encode()).hexdigest()


def _node_token_digest(options: Options) -> str:
    script = """set -eu
f=/var/lib/rancher/k3s/server/token
t="$(cat "$f")"
case "$t" in
  *::server:*) t="${t##*::server:}";;
esac
printf '%s' "$t" | sha256sum | cut -d' ' -f1
"""
    return _node_ok(options, script, timeout=60).stdout.strip()


def _step06(options: Options, state: State) -> str:
    _node_ok(options, "exomem-k3s-etcd-snapshot save --name pre-credential-rotation", timeout=300)
    return ""


def _step07(options: Options, state: State) -> str:
    paths = _target_paths("k3s-server-token", options.version, escrow=True)
    if _require_new_targets(options.repo_root, paths, state):
        return "2 destinations (already written)"
    token = secrets.token_urlsafe(48)
    _handoff(
        options,
        secret="k3s_server_token",
        version=options.version,
        destinations=[
            "ansible.hosted-node.k3s-server-token.active",
            "escrow.k3s-server-token.active",
        ],
        source="stdin",
        input_text=token,
        state=state,
        targets=paths,
    )
    return "2 destinations"


def _step09(options: Options, state: State) -> str:
    return _wait_snapshot_upload(options)


def _step10(options: Options, state: State) -> str:
    missing = [
        name
        for name in ("TF_CLOUD_ORGANIZATION", "TF_TOKEN_app_terraform_io")
        if not os.environ.get(name)
    ]
    if missing:
        raise RotationError("refused", "missing " + ", ".join(missing), 2)
    plan = options.work_dir / "etcd.plan"
    result = _run_quiet(
        [
            str(options.repo_root / "infra/scripts/plan.sh"),
            "durability",
            str(plan),
            "--allow-destructive",
            "b2_application_key.etcd_snapshot_upload",
            "-replace=b2_application_key.etcd_snapshot_upload",
            "-target=b2_application_key.etcd_snapshot_upload",
        ],
        cwd=options.repo_root,
        timeout=1800,
    )
    if result.returncode != 0:
        raise RotationError("failed", f"exit {result.returncode}", 1)
    line = _terraform_show_plan(options, plan)
    if line != PLAN_LINE:
        _delete_plan_artifacts(options.work_dir)
        raise RotationError("refused", line or "no Terraform plan summary", 2)
    return PLAN_LINE


def _step11(options: Options, state: State) -> str:
    plan = options.work_dir / "etcd.plan"
    if not plan.exists():
        assert state.completed is not None
        state.completed.pop("10-plan-upload-key", None)
        _write_state(options.state_dir, state)
        raise RotationError("refused", "saved plan missing; rerun to plan again", 2)
    try:
        result = _run_quiet(
            [
                str(options.repo_root / "infra/scripts/apply_saved_plan.sh"),
                "durability",
                str(plan),
                "--allow-destructive",
                "b2_application_key.etcd_snapshot_upload",
            ],
            cwd=options.repo_root,
            timeout=1800,
        )
        if result.returncode != 0:
            raise RotationError("failed", f"exit {result.returncode}", 1)
    finally:
        _delete_plan_artifacts(options.work_dir)
    return "plan applied"


def _step12(options: Options, state: State) -> str:
    for secret, stem, destination in (
        (
            "etcd_snapshot_upload_key_id",
            "etcd-s3-access-key",
            "ansible.hosted-node.etcd-s3-access-key.active",
        ),
        (
            "etcd_snapshot_upload_key",
            "etcd-s3-secret-key",
            "ansible.hosted-node.etcd-s3-secret-key.active",
        ),
    ):
        paths = _target_paths(stem, options.version, escrow=False)
        if _require_new_targets(options.repo_root, paths, state):
            continue
        _handoff(
            options,
            secret=secret,
            version=options.version,
            destinations=[destination],
            source="terraform",
            state=state,
            targets=paths,
        )
    return "2 destinations; update the B2 key watcher's pinned set (docs/runbooks/cloud-key-custody.md)"


def _step13(options: Options, state: State) -> str:
    path = options.repo_root / SELECTION
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise RotationError("refused", "the active Ansible selection cannot be read", 2) from None
    destinations = document.get("destinations")
    if not isinstance(destinations, dict):
        raise RotationError("refused", "the active Ansible selection is invalid", 2)
    selected = {
        "ansible.hosted-node.k3s-server-token.active": options.version,
        "ansible.hosted-node.etcd-s3-access-key.active": options.version,
        "ansible.hosted-node.etcd-s3-secret-key.active": options.version,
    }
    ordered: dict[str, Any] = {}
    for key, value in destinations.items():
        ordered[key] = selected.get(key, value)
    for key, value in selected.items():
        ordered.setdefault(key, value)
    document["destinations"] = ordered
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    active = _run_quiet(
        [
            os.environ.get("PYTHON_BIN", sys.executable),
            str(options.repo_root / "infra/scripts/active_ansible_vars.py"),
            "hosted-node",
        ],
        cwd=options.repo_root,
    )
    if active.returncode != 0:
        raise RotationError("failed", f"exit {active.returncode}", 1)
    expected = [
        f"infra/secrets/ansible/k3s-server-token.{options.version}.sops.json",
        f"infra/secrets/ansible/etcd-s3-access-key.{options.version}.sops.json",
        f"infra/secrets/ansible/etcd-s3-secret-key.{options.version}.sops.json",
    ]
    if any(str(options.repo_root / relative) not in active.stdout for relative in expected):
        raise RotationError("failed", "exit 1", 1)

    escrowed = [f"infra/secrets/escrow/k3s-server-token.{options.version}.sops.json"]
    staged = [str(SELECTION), *expected, *escrowed]
    for command in (
        ["git", "-C", str(options.repo_root), "add", "--", *staged],
        [
            "git",
            "-C",
            str(options.repo_root),
            "commit",
            "-m",
            f"chore(infra): select {options.version} of the k3s server token and etcd snapshot upload key",
        ],
    ):
        result = _run_quiet(command, cwd=options.repo_root)
        if result.returncode != 0:
            raise RotationError("failed", f"exit {result.returncode}", 1)
    return f"{len(staged)} paths committed"


def _step14(options: Options, state: State) -> str:
    token = _escrow_secret(options, "k3s-server-token", options.version, "token")
    script = 'read -r t; test -n "$t" || exit 3; k3s token rotate --new-token "$t" >/dev/null 2>&1'
    result = _node(options, script, input_text=token + "\n", timeout=180)
    if result.returncode != 0:
        raise RotationError("failed", f"exit {result.returncode}", 1)
    digest = _node_token_digest(options)
    if digest != _token_digest(token):
        raise RotationError("failed", f"server token digest mismatch; {RECOVERY_POINTER}", 1)
    return "digest matches"


def _step15(options: Options, state: State) -> str:
    active = _run_quiet(
        [
            os.environ.get("PYTHON_BIN", sys.executable),
            str(options.repo_root / "infra/scripts/active_ansible_vars.py"),
            "hosted-node",
        ],
        cwd=options.repo_root,
    )
    if active.returncode != 0:
        raise RotationError("failed", f"exit {active.returncode}", 1)
    lines = active.stdout.splitlines()
    variables: list[str] = []
    for index, line in enumerate(lines[:-1]):
        if line == "--vars":
            variables.extend(["--vars", lines[index + 1]])
    if not variables:
        raise RotationError("failed", "exit 1", 1)
    # The earlier name is dropped: the script refuses a child that holds both names with different values.
    env = {
        **{name: value for name, value in os.environ.items() if name != "EXOMEM_SECRET_TMPFS_DIR"},
        "EVERMATTER_SECRET_TMPFS_DIR": str(options.work_dir),
    }
    result = _run_quiet(
        [
            str(options.repo_root / "infra/scripts/ansible_with_sops.sh"),
            "--inventory",
            str(options.repo_root / INVENTORY),
            *variables,
        ],
        env=env,
        cwd=options.repo_root,
        timeout=3600,
    )
    if result.returncode != 0:
        raise RotationError("failed", f"exit {result.returncode}", 1)
    return "converged"


def _step16a(options: Options, state: State) -> str:
    result = _node(options, "/usr/local/sbin/exomem-k3s-resave-bootstrap", timeout=180)
    if result.returncode != 0:
        detail = f"exit {result.returncode}"
        if result.returncode == 1:
            detail += f"; {RECOVERY_POINTER}"
        raise RotationError("failed", detail, 1)
    return ""


def _step16b(options: Options, state: State) -> str:
    _node_ok(options, "systemctl restart k3s", timeout=60)
    deadline = time.monotonic() + 5 * 60
    while time.monotonic() < deadline:
        ready = _node(options, "k3s kubectl get --raw=/readyz", timeout=30)
        if ready.returncode == 0 and ready.stdout.strip() == "ok":
            counts = _node_counts_not_ready(options)
            if counts is not None and counts[0] == 0:
                return f"{counts[1]} nodes Ready"
        time.sleep(5)
    raise RotationError("failed", "exit 1", 1)


def _probe_token(options: Options, token: str, user: str) -> int:
    script = (
        f'read -r t; printf \'user = "{user}:%s"\\n\' "$t" | '
        "curl -sS -o /dev/null -w '%{http_code}' -K - "
        "--cacert /var/lib/rancher/k3s/server/tls/server-ca.crt "
        "https://127.0.0.1:6443/v1-k3s/encrypt/status"
    )
    # The server token holds only the k3s:server role, so agent routes such as /readyz answer it 403; this read-only server-role route answers 200 and its body carries no key material.
    # Basic auth takes the bare password; a full K10 token carries it after `::<user>:`.
    password = token.split(f"::{user}:")[-1]
    deadline = time.monotonic() + 3 * 60
    code = 0
    while True:
        result = _node(options, script, input_text=password + "\n", timeout=60)
        try:
            code = int(result.stdout.strip()) if result.returncode == 0 else 0
        except ValueError:
            code = 0
        if code not in {500, 503} or time.monotonic() >= deadline:
            return code
        time.sleep(5)


def _step17(options: Options, state: State) -> str:
    old = _escrow_secret(options, "k3s-server-token", options.previous_version, "token")
    new = _escrow_secret(options, "k3s-server-token", options.version, "token")
    old_code = _probe_token(options, old, "server")
    new_code = _probe_token(options, new, "server")
    if (old_code, new_code) != (401, 200):
        raise RotationError("failed", f"old {old_code}, new {new_code}", 1)
    return "old 401, new 200"


def _step18(options: Options, state: State) -> str:
    _node_ok(options, "exomem-k3s-etcd-snapshot save --name post-credential-rotation", timeout=300)
    deadline = time.monotonic() + 10 * 60
    while True:
        items = _s3_snapshots(_snapshot_documents(options))
        matches = [
            item
            for item in items
            if "post-credential-rotation" in _snapshot_name(item)
            and (item.get("status") or {}).get("readyToUse") is True
            and not (item.get("status") or {}).get("error")
        ]
        if matches:
            return f"{len(matches)} post-rotation snapshots ready"
        if time.monotonic() >= deadline:
            raise RotationError("failed", "exit 1", 1)
        time.sleep(10)


def _restore_env(options: Options) -> tuple[str, str, str, dict[str, str]]:
    key_id = _escrow_secret(
        options, "etcd-snapshot-restore-key-id", options.restore_key_version, "application_key_id"
    )
    key = _escrow_secret(
        options, "etcd-snapshot-restore-key", options.restore_key_version, "application_key"
    )
    return _aws_options(options, key_id, key)


def _step19(options: Options, state: State) -> str:
    aws_bin, endpoint, bucket, env = _restore_env(options)
    result = _run_quiet(
        [
            aws_bin,
            "s3api",
            "list-objects-v2",
            "--endpoint-url",
            endpoint,
            "--bucket",
            bucket,
            "--prefix",
            "etcd-snapshot/",
            "--output",
            "json",
        ],
        env=env,
        timeout=120,
    )
    document = _parse_aws_json(result)
    contents = document.get("Contents") or []
    prefix = "etcd-snapshot/"
    matches = []
    for item in contents:
        if not isinstance(item, dict):
            continue
        key = str(item.get("Key", ""))
        name = key[len(prefix) :] if key.startswith(prefix) else ""
        if (
            name
            and "/" not in name
            and "post-credential-rotation" in name
            and int(item.get("Size", 0)) > 0
        ):
            matches.append(item)
    if not matches:
        raise RotationError("failed", "exit 1", 1)
    return f"{len(matches)} post-rotation objects"


def _object_key_for_snapshot(item: dict[str, Any]) -> str:
    location = _snapshot_location(item)
    if location.startswith("s3://"):
        rest = location[len("s3://") :]
        if "/" in rest:
            return rest.split("/", 1)[1]
    return "etcd-snapshot/" + _snapshot_name(item)


def _step20(options: Options, state: State) -> str:
    aws_bin, endpoint, bucket, env = _restore_env(options)
    result = _run_quiet(
        [
            aws_bin,
            "s3api",
            "list-object-versions",
            "--endpoint-url",
            endpoint,
            "--bucket",
            bucket,
            "--prefix",
            "etcd-snapshot/",
            "--output",
            "json",
        ],
        env=env,
        timeout=120,
    )
    document = _parse_aws_json(result)
    versions = [item for item in document.get("Versions") or [] if isinstance(item, dict)]
    delete_markers = [
        item for item in document.get("DeleteMarkers") or [] if isinstance(item, dict)
    ]
    by_key: dict[str, int] = {}
    for item in versions:
        key = str(item.get("Key", ""))
        by_key[key] = by_key.get(key, 0) + 1
    multiply_versioned = sum(1 for count in by_key.values() if count > 1)

    since = _parse_time(options.since)
    records = [
        item
        for item in _s3_snapshots(_snapshot_documents(options))
        if _snapshot_created(item) >= since
    ]
    object_keys = {str(item.get("Key", "")) for item in versions}
    missing_objects = sum(
        1 for item in records if _object_key_for_snapshot(item) not in object_keys
    )
    record_keys = {_object_key_for_snapshot(item) for item in records}
    companion_keys = set()
    for key in record_keys:
        folder, separator, basename = key.rpartition("/")
        if separator:
            companion_keys.add(f"{folder}/.metadata/{basename}")
    unrecorded = 0
    for item in versions:
        modified = _parse_time(str(item.get("LastModified", "")))
        key = str(item.get("Key", ""))
        if (
            modified >= since
            and key not in record_keys
            and key not in companion_keys
            and not key.endswith("/")
        ):
            unrecorded += 1
    if delete_markers or multiply_versioned or missing_objects or unrecorded:
        raise RotationError(
            "failed",
            f"{len(delete_markers)} delete markers, {multiply_versioned} multiply versioned names, "
            f"{missing_objects} missing objects, {unrecorded} unrecorded objects; "
            "treat as an incident; never restore from an unrecorded object",
            1,
        )
    return f"{len(records)} records, {len(object_keys)} objects"


def _step21(options: Options, state: State) -> str:
    completed = (state.completed or {}).get("18-post-snapshot", _utc_now())
    after = _parse_time(completed)
    deadline = time.monotonic() + 35 * 60
    while True:
        items = _s3_snapshots(_snapshot_documents(options))
        scheduled = [
            item
            for item in items
            if _snapshot_name(item).startswith("etcd-snapshot-")
            and _snapshot_created(item) > after
            and (item.get("status") or {}).get("readyToUse") is True
        ]
        if scheduled:
            return f"{len(scheduled)} scheduled S3 snapshots"
        if time.monotonic() >= deadline:
            raise RotationError("failed", "exit 1", 1)
        time.sleep(20)


STEP_FUNCTIONS = {
    "06-pre-snapshot": _step06,
    "07-escrow-server-token": _step07,
    "09-wait-upload": _step09,
    "10-plan-upload-key": _step10,
    "11-apply-upload-key": _step11,
    "12-escrow-upload-key": _step12,
    "13-select-version": _step13,
    "14-rotate-server-token": _step14,
    "15-converge": _step15,
    "16a-resave": _step16a,
    "16b-restart-server": _step16b,
    "17-probe-tokens": _step17,
    "18-post-snapshot": _step18,
    "19-bucket-check": _step19,
    "20-tamper-check": _step20,
    "21-scheduled-upload": _step21,
}


def _execute_step(options: Options, state: State, step_id: str) -> str:
    if step_id in NODE_OR_FLEET_STEPS and step_id != "16b-restart-server":
        _require_nodes_ready(options)
    facts = STEP_FUNCTIONS[step_id](options, state)
    assert state.completed is not None
    state.completed[step_id] = _utc_now()
    _write_state(options.state_dir, state)
    if step_id == "13-select-version":
        raise PauseRotation
    return facts


def _next_action(state: State | None, failed_step: str | None = None) -> str:
    if state is None:
        return "resolve the refusal and rerun"
    assert state.completed is not None
    if failed_step is not None:
        return f"resolve {failed_step} and rerun"
    if "21-scheduled-upload" in state.completed:
        return "lift the freeze; run the governed gate (second pass no change)"
    if "17-probe-tokens" in state.completed:
        return "merge the selection pull request now"
    if "13-select-version" in state.completed and "14-rotate-server-token" not in state.completed:
        return PAUSE_NEXT
    for step in STEPS:
        if step not in state.completed:
            return f"run {step}"
    return "done"


def _print_step(step_id: str, outcome: str, detail: str = "") -> None:
    suffix = f" ({detail})" if detail else ""
    print(f"step {step_id}: {outcome}{suffix}")


def _load_or_create_state(options: Options) -> State:
    state = _load_state(options.state_dir)
    _require_matching_options(options, state)
    if state is None:
        state = State(
            version=options.version,
            previous_version=options.previous_version,
            server=options.server,
            since=options.since,
            options_sha256=_options_fingerprint(options),
        )
    return state


def _run_steps(options: Options, requested: str | None) -> int:
    print("recipients: " + ", ".join(options.age_recipients))
    failed_step: str | None = None
    exit_code = 0
    state: State | None = None
    try:
        prior_state = _load_state(options.state_dir)
        state = _load_or_create_state(options)
        step_ids = (
            [requested]
            if requested
            else [step for step in STEPS if step not in (state.completed or {})]
        )
        for step_id in step_ids:
            try:
                _require_tree(options, prior_state, step_id)
                facts = _execute_step(options, state, step_id)
            except PauseRotation:
                _print_step(step_id, "done", "selection committed")
                break
            except RotationError as error:
                failed_step = step_id
                exit_code = error.exit_code
                _print_step(step_id, error.kind, error.detail)
                break
            else:
                _print_step(step_id, "done", facts)
                prior_state = state
        else:
            if requested == "13-select-version":
                print(f"next: {PAUSE_NEXT}")
                return 0
    except RotationError as error:
        exit_code = error.exit_code
        print(f"step setup: {error.kind} ({error.detail})")
    print(f"next: {_next_action(state, failed_step)}")
    return exit_code


def _status(work_dir: Path) -> int:
    state = _load_state(work_dir)
    completed = (state.completed if state else {}) or {}
    for step in STEPS:
        print(f"{step}: {'done' if step in completed else 'pending'}")
    if state is not None:
        print(f"next: {_next_action(state)}")
    return 0


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous-version", required=True)
    parser.add_argument("--server", required=True)
    parser.add_argument("--since", required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--node-command", default="")
    parser.add_argument("--escrow-source", default="sops")
    parser.add_argument("--age-recipient", action="append", default=[])
    parser.add_argument("--restore-key-version", default="v1")
    parser.add_argument(
        "--group-vars", type=Path, default=Path("infra/ansible/group_vars/hosted_nodes.yml")
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run")
    _common(run)
    step = subparsers.add_parser("step")
    step.add_argument("step_id", choices=STEPS)
    _common(step)
    status = subparsers.add_parser("status")
    status.add_argument("--state-dir", type=Path, default=None)
    status.add_argument("--version")
    status.add_argument("--previous-version")
    return parser


def _options(args: argparse.Namespace) -> Options:
    for version in (args.version, args.previous_version, args.restore_key_version):
        if not VERSION.fullmatch(version):
            raise RotationError("refused", "versions must look like v1", 2)
    recipients = tuple(str(value) for value in args.age_recipient)
    if not recipients or any(not AGE_RECIPIENT.fullmatch(value) for value in recipients):
        raise RotationError("refused", "age recipients are missing or invalid", 2)
    if args.node_command:
        try:
            raw_command = json.loads(args.node_command)
        except json.JSONDecodeError:
            raise RotationError("refused", "node command must be a JSON argv list", 2) from None
        if (
            not isinstance(raw_command, list)
            or not raw_command
            or not all(isinstance(part, str) for part in raw_command)
        ):
            raise RotationError("refused", "node command must be a JSON argv list", 2)
        node_command = tuple(str(part) for part in raw_command)
    else:
        node_command = ("ssh", "-T", f"exomem-admin@{args.server}", "sudo")
    work_dir = args.work_dir
    work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_dir = args.state_dir
    if state_dir is None:
        state_dir = _default_state_root() / f"{args.previous_version}-to-{args.version}"
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_dir.chmod(0o700)
    return Options(
        version=args.version,
        previous_version=args.previous_version,
        server=args.server,
        since=args.since,
        work_dir=work_dir,
        state_dir=state_dir,
        repo_root=args.repo_root.resolve(),
        node_command=node_command,
        escrow_source=args.escrow_source,
        restore_key_version=args.restore_key_version,
        group_vars=args.group_vars,
        age_recipients=recipients,
    )


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    args = _parser().parse_args(argv)
    if args.command == "status":
        state_dir = args.state_dir
        if state_dir is None:
            if not args.version or not args.previous_version:
                print("status: refused (give --state-dir or --version and --previous-version)")
                return 2
            if not VERSION.fullmatch(args.version) or not VERSION.fullmatch(args.previous_version):
                print("status: refused (versions must look like v1)")
                return 2
            state_dir = _default_state_root() / f"{args.previous_version}-to-{args.version}"
        return _status(state_dir)
    try:
        options = _options(args)
        _require_tmpfs(options.work_dir)
    except RotationError as error:
        print(f"step setup: {error.kind} ({error.detail})")
        print("next: resolve the refusal and rerun")
        return error.exit_code
    return _run_steps(options, args.step_id if args.command == "step" else None)


if __name__ == "__main__":
    raise SystemExit(main())
