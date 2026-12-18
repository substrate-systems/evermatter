"""Contract tests for the operator-only K3s credential rotation script."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "infra/scripts/rotate_k3s_credentials.py"
OLD_TOKEN = "rotation-old-server-token-sentinel_0123456789"
NEW_TOKEN = "rotation-new-server-token-sentinel_0123456789"
SENTINELS = (OLD_TOKEN, NEW_TOKEN)
AGE_RECIPIENT = "age1" + "q" * 58
AGE_RECIPIENT_OTHER = "age1" + "p" * 58
AGE_RECIPIENT_CALLER = "age1" + "z" * 58


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o700)


def _is_tmpfs(path: Path) -> bool:
    result = subprocess.run(
        ["findmnt", "--noheadings", "--output", "FSTYPE", "--target", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and result.stdout.strip() in {"tmpfs", "ramfs"}


@pytest.fixture
def shm_workdir():
    if not Path("/dev/shm").is_dir() or not _is_tmpfs(Path("/dev/shm")):
        pytest.skip("/dev/shm is not tmpfs")
    path = Path(tempfile.mkdtemp(prefix="exomem-k3s-rotation-test-", dir="/dev/shm"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _make_repo(root: Path) -> Path:
    repo = root / "repo"
    for relative in (
        "infra/contracts",
        "infra/scripts",
        "infra/ansible/group_vars",
        "infra/secrets/ansible",
        "infra/secrets/escrow",
    ):
        (repo / relative).mkdir(parents=True, exist_ok=True)
    shutil.copy(
        ROOT / "infra/contracts/secret-destinations-v1.json",
        repo / "infra/contracts/secret-destinations-v1.json",
    )
    selection = {
        "destinations": {
            "ansible.hosted-node.k3s-server-token.active": "v1",
            "ansible.hosted-node.k3s-agent-token.active": "v1",
            "ansible.hosted-node.etcd-s3-access-key.active": "v1",
            "ansible.hosted-node.etcd-s3-secret-key.active": "v1",
        },
        "schema_version": 1,
    }
    (repo / "infra/contracts/active-ansible-selection-v1.json").write_text(
        json.dumps(selection, indent=2) + "\n", encoding="utf-8"
    )
    shutil.copy(
        ROOT / "infra/scripts/active_ansible_vars.py", repo / "infra/scripts/active_ansible_vars.py"
    )
    (repo / "infra/ansible/group_vars/hosted_nodes.yml").write_text(
        "k3s_etcd_s3_endpoint: s3.example.test\n"
        "k3s_etcd_s3_region: test-region\n"
        "k3s_etcd_s3_bucket: test-bucket\n",
        encoding="utf-8",
    )
    (repo / "infra/ansible/inventory.yml").write_text("all: {}\n", encoding="utf-8")
    (repo / "infra/secrets/ansible/k3s-agent-token.v1.sops.json").write_text(
        '{"ciphertext":"ENC[test]"}\n', encoding="utf-8"
    )

    (repo / "infra/scripts/secret_handoff.py").write_text(
        r"""#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--matrix", type=Path, required=True)
parser.add_argument("--repository-root", type=Path, required=True)
parser.add_argument("--secret", required=True)
parser.add_argument("--version", required=True)
parser.add_argument("--destination", action="append", required=True)
parser.add_argument("--source", required=True)
parser.add_argument("--terraform-bin", default="terraform")
parser.add_argument("--sops-bin", default="sops")
args = parser.parse_args()
if os.environ.get("TEST_FAIL_HANDOFF"):
    raise SystemExit(7)
with (args.repository_root.parent / "handoff-env.jsonl").open("a") as handle:
    handle.write(json.dumps({"secret": args.secret, "recipients": os.environ.get("SOPS_AGE_RECIPIENTS", "")}) + "\n")
secret = sys.stdin.buffer.read() if args.source == "stdin" else b"terraform-sentinel"
matrix = json.loads(args.matrix.read_text())
route = matrix["secrets"][args.secret]
for destination_id in args.destination:
    target = route["destinations"][destination_id]["target"].replace("{version}", args.version)
    path = args.repository_root / target
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ciphertext": "ENC[test]", "sha256": hashlib.sha256(secret).hexdigest()}) + "\n")
""",
        encoding="utf-8",
    )
    for name in ("plan.sh", "apply_saved_plan.sh", "ansible_with_sops.sh"):
        if name == "plan.sh":
            body = """#!/usr/bin/env python3
import pathlib
import sys
plan = pathlib.Path(sys.argv[2])
plan.write_text("saved plan")
plan.chmod(0o600)
pathlib.Path(str(plan) + ".review.json").write_text("{}")
"""
        else:
            body = """#!/usr/bin/env python3
raise SystemExit(0)
"""
        _write_executable(repo / "infra/scripts" / name, body)

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "infra"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "fixture"], cwd=repo, check=True, capture_output=True)
    return repo


def _make_node(
    root: Path,
    *,
    ready: int = 2,
    total: int = 2,
    update_token: bool = True,
    probe_503: int = 0,
    probe_500: int = 0,
    accept_old: bool = False,
) -> tuple[Path, Path]:
    fixture = root / "node-fixture"
    fixture.mkdir()
    behavior = {
        "ready": ready,
        "total": total,
        "update_token": update_token,
        "probe_503": probe_503,
        "probe_500": probe_500,
        "probe_calls": 0,
        "accept_old": accept_old,
        "current_token": OLD_TOKEN,
        "valid_token": NEW_TOKEN,
        "snapshots": {"items": []},
    }
    (fixture / "behavior.json").write_text(json.dumps(behavior), encoding="utf-8")
    stub = root / "node_stub.py"
    _write_executable(
        stub,
        r"""#!/usr/bin/env python3
import hashlib
import json
import os
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

fixture = Path(sys.argv[1])
raw = sys.argv[-1]
body = raw[len("sh -c "):] if raw.startswith("sh -c ") else raw
try:
    script = shlex.split(body)[0]
except Exception:
    script = body
stdin = sys.stdin.read()
behavior_path = fixture / "behavior.json"
behavior = json.loads(behavior_path.read_text())
with (fixture / "argv.jsonl").open("a") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:], "script": script}) + "\n")
with (fixture / "stdin.jsonl").open("a") as handle:
    handle.write(json.dumps({"script": script, "stdin": stdin}) + "\n")

def save():
    behavior_path.write_text(json.dumps(behavior))

if "k3s kubectl get nodes -o json" in script:
    total = behavior["total"]
    ready = behavior["ready"]
    items = []
    for index in range(total):
        status = "True" if index < ready else "False"
        items.append({"status": {"conditions": [{"type": "Ready", "status": status}]}})
    print(json.dumps({"items": items}))
elif script.startswith("test -s /etc/rancher/k3s/agent-token"):
    raise SystemExit(1)
elif "k3s token rotate" in script:
    token = stdin.rstrip("\n")
    if not token:
        raise SystemExit(3)
    if behavior["update_token"]:
        behavior["current_token"] = token
        save()
elif "sha256sum" in script and "/var/lib/rancher/k3s/server/token" in script:
    print(hashlib.sha256(behavior["current_token"].encode()).hexdigest())
elif "curl" in script and "/v1-k3s/encrypt/status" in script:
    behavior["probe_calls"] += 1
    if behavior["probe_503"]:
        behavior["probe_503"] -= 1
        code = 503
    elif behavior["probe_500"]:
        behavior["probe_500"] -= 1
        code = 500
    else:
        token = stdin.rstrip("\n")
        code = 200 if token == behavior["valid_token"] or behavior["accept_old"] else 401
    save()
    print(code, end="")
elif "k3s kubectl get etcdsnapshotfiles.k3s.cattle.io -o json" in script:
    print(json.dumps(behavior["snapshots"]))
elif "exomem-k3s-etcd-snapshot save" in script:
    name = "post-credential-rotation" if "post-credential-rotation" in script else "pre-credential-rotation"
    items = behavior["snapshots"].setdefault("items", [])
    if not any((item.get("metadata") or {}).get("name") == name for item in items):
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        items.append({
            "metadata": {"name": name, "creationTimestamp": now},
            "spec": {"snapshotName": name, "location": "s3://test-bucket/etcd-snapshot/" + name},
            "status": {"readyToUse": True},
        })
        save()
elif "/usr/local/sbin/exomem-k3s-resave-bootstrap" in script:
    pass
elif "systemctl restart k3s" in script:
    pass
elif "k3s kubectl get --raw=/readyz" in script:
    print("ok")
else:
    print("unknown fixture script", file=sys.stderr)
    raise SystemExit(9)
""",
    )
    return stub, fixture


def _tool_stubs(
    root: Path, plan_line: str = "Plan: 1 to add, 0 to change, 1 to destroy."
) -> dict[str, str]:
    terraform = root / "terraform"
    _write_executable(
        terraform,
        """#!/usr/bin/env python3
import os
import sys
if "show" in sys.argv:
    print(os.environ.get("TEST_PLAN_LINE", "Plan: 1 to add, 0 to change, 1 to destroy."))
""",
    )
    sops = root / "sops"
    _write_executable(
        sops,
        """#!/usr/bin/env python3
raise SystemExit(2)
""",
    )
    aws = root / "aws"
    _write_executable(
        aws,
        r"""#!/usr/bin/env python3
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

fixture = Path(__file__).parent / "node-fixture"
behavior = json.loads((fixture / "behavior.json").read_text()) if fixture.exists() else {"snapshots": {"items": []}}
items = behavior["snapshots"].setdefault("items", [])
if "list-object-versions" in sys.argv:
    override = fixture / "aws-list-object-versions.json"
    if override.exists():
        print(override.read_text())
        raise SystemExit(0)
    scheduled = "etcd-snapshot-scheduled-test"
    if not any((item.get("metadata") or {}).get("name") == scheduled for item in items):
        items.append({
            "metadata": {"name": scheduled, "creationTimestamp": now()},
            "spec": {"snapshotName": scheduled, "location": "s3://test-bucket/etcd-snapshot/" + scheduled},
            "status": {"readyToUse": True},
        })
        (fixture / "behavior.json").write_text(json.dumps(behavior))
    versions = [
        {"Key": (item.get("spec") or {}).get("location", "").split("/", 3)[-1], "LastModified": now(), "Size": 1}
        for item in items
    ]
    print(json.dumps({"Versions": versions, "DeleteMarkers": []}))
elif "list-objects-v2" in sys.argv:
    override = fixture / "aws-list-objects-v2.json"
    if override.exists():
        print(override.read_text())
        raise SystemExit(0)
    contents = [
        {"Key": (item.get("spec") or {}).get("location", "").split("/", 3)[-1], "LastModified": now(), "Size": 1}
        for item in items
    ]
    print(json.dumps({"Contents": contents}))
else:
    print("{}")
""",
    )
    return {
        "TERRAFORM_BIN": str(terraform),
        "SOPS_BIN": str(sops),
        "AWS_BIN": str(aws),
        "PYTHON_BIN": sys.executable,
        "TEST_PLAN_LINE": plan_line,
    }


def _base_args(
    repo: Path, workdir: Path, node: Path, escrow: Path | None = None, state_dir: Path | None = None
) -> list[str]:
    node_command = json.dumps([sys.executable, str(node), str(node.parent / "node-fixture")])
    return [
        "--version",
        "v2",
        "--previous-version",
        "v1",
        "--server",
        "192.0.2.10",
        "--since",
        "2026-01-01T00:00:00Z",
        "--work-dir",
        str(workdir),
        "--state-dir",
        str(state_dir or workdir / "state"),
        "--repo-root",
        str(repo),
        "--node-command",
        node_command,
        *(["--escrow-source", f"plain-dir:{escrow}"] if escrow else []),
        "--age-recipient",
        AGE_RECIPIENT,
    ]


def _invoke(
    arguments: list[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **(env or {})},
    )


def test_non_tmpfs_work_dir_is_refused(tmp_path: Path) -> None:
    result = _invoke(
        [
            "run",
            "--version",
            "v2",
            "--previous-version",
            "v1",
            "--server",
            "192.0.2.10",
            "--since",
            "2026-01-01T00:00:00Z",
            "--work-dir",
            str(tmp_path),
            "--repo-root",
            str(tmp_path),
            "--age-recipient",
            AGE_RECIPIENT,
        ]
    )
    assert result.returncode == 2
    assert "tmpfs or ramfs" in result.stdout


def _without_age_recipient(arguments: list[str]) -> list[str]:
    result: list[str] = []
    skip = False
    for item in arguments:
        if skip:
            skip = False
            continue
        if item == "--age-recipient":
            skip = True
            continue
        result.append(item)
    return result


def test_missing_age_recipient_is_refused(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    args = _without_age_recipient(_base_args(repo, shm_workdir, node))
    result = _invoke(["run", *args], _tool_stubs(tmp_path))
    assert result.returncode == 2
    assert "age recipients are missing or invalid" in result.stdout


def test_invalid_age_recipient_is_refused(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    args = [
        item if item != AGE_RECIPIENT else "age1invalid"
        for item in _base_args(repo, shm_workdir, node)
    ]
    result = _invoke(["run", *args], _tool_stubs(tmp_path))
    assert result.returncode == 2
    assert "age recipients are missing or invalid" in result.stdout


def test_step07_prints_and_hands_off_exactly_the_age_recipients(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    env = _tool_stubs(tmp_path)
    env["SOPS_AGE_RECIPIENTS"] = AGE_RECIPIENT_CALLER
    result = _invoke(["step", "07-escrow-server-token", *_base_args(repo, shm_workdir, node)], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"recipients: {AGE_RECIPIENT}" in result.stdout
    records = [
        json.loads(line)
        for line in (repo.parent / "handoff-env.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert records == [{"secret": "k3s_server_token", "recipients": AGE_RECIPIENT}]


def test_dirty_tree_is_refused_on_a_fresh_run(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    (repo / "unrelated.txt").write_text("dirty", encoding="utf-8")
    result = _invoke(["run", *_base_args(repo, shm_workdir, node)], _tool_stubs(tmp_path))
    assert result.returncode == 2
    assert "step 06-pre-snapshot: refused (dirty tree (1 paths))" in result.stdout
    assert not (shm_workdir / "state" / "rotate-k3s-credentials.state.json").exists()


def test_not_ready_nodes_are_refused_with_counts_only(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path, ready=1, total=2)
    result = _invoke(["run", *_base_args(repo, shm_workdir, node)], _tool_stubs(tmp_path))
    assert result.returncode == 2
    assert "refused (1 of 2 nodes NotReady)" in result.stdout


def test_unexpected_terraform_plan_is_refused_and_the_plan_is_deleted(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    env = _tool_stubs(tmp_path, plan_line="Plan: 2 to add, 0 to change, 1 to destroy.")
    env.update({"TF_CLOUD_ORGANIZATION": "test-org", "TF_TOKEN_app_terraform_io": "test-token"})
    result = _invoke(["step", "10-plan-upload-key", *_base_args(repo, shm_workdir, node)], env)
    assert result.returncode == 2
    assert "refused (Plan: 2 to add, 0 to change, 1 to destroy.)" in result.stdout
    assert not (shm_workdir / "etcd.plan").exists()
    assert not (shm_workdir / "etcd.plan.review.json").exists()


def test_expected_terraform_plan_is_accepted(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    env = _tool_stubs(tmp_path)
    env.update({"TF_CLOUD_ORGANIZATION": "test-org", "TF_TOKEN_app_terraform_io": "test-token"})
    result = _invoke(["step", "10-plan-upload-key", *_base_args(repo, shm_workdir, node)], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "step 10-plan-upload-key: done (Plan: 1 to add, 0 to change, 1 to destroy.)"
        in result.stdout
    )
    assert (shm_workdir / "etcd.plan").exists()


def _install_real_plan_harness(repo: Path, tmp_path: Path) -> dict[str, str]:
    """Install the real plan wrapper and a deterministic Terraform double."""

    scripts = repo / "infra/scripts"
    for name in ("plan.sh", "inspect_terraform_plan.py", "verify_hcp_backend.py"):
        shutil.copy2(ROOT / "infra/scripts" / name, scripts / name)
    terraform_root = repo / "infra/terraform"
    terraform_root.mkdir(exist_ok=True)
    shutil.copytree(ROOT / "infra/terraform/durability", terraform_root / "durability")
    subprocess.run(["git", "add", "infra"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "real plan harness"], cwd=repo, check=True, capture_output=True
    )

    terraform = tmp_path / "terraform-real-plan-double"
    _write_executable(
        terraform,
        r"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if args and args[0].startswith("-chdir="):
    args = args[1:]
command = args[0] if args else ""
if command in {"init", "fmt", "validate"}:
    raise SystemExit(0)
if command == "plan":
    output = next(arg.partition("=")[2] for arg in args if arg.startswith("-out="))
    Path(output).write_text("saved plan sentinel")
    raise SystemExit(0)
if command == "show":
    if "-json" in args:
        print(json.dumps({
            "format_version": "1.0",
            "resource_changes": [{
                "address": "b2_application_key.etcd_snapshot_upload",
                "mode": "managed",
                "type": "b2_application_key",
                "name": "etcd_snapshot_upload",
                "change": {"actions": ["delete", "create"]},
            }],
            "output_changes": {},
        }))
    else:
        print(os.environ.get("TEST_PLAN_LINE", "Plan: 1 to add, 0 to change, 1 to destroy."))
    raise SystemExit(0)
raise SystemExit(0)
""",
    )
    python_shim = tmp_path / "python-preflight-shim"
    _write_executable(
        python_shim,
        r"""#!/usr/bin/env python3
import os
import sys

if len(sys.argv) > 1 and sys.argv[1].endswith("verify_hcp_backend.py"):
    raise SystemExit(0)
os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
""",
    )
    return {
        "TERRAFORM_BIN": str(terraform),
        "PYTHON_BIN": str(python_shim),
        "TEST_PLAN_LINE": "Plan: 1 to add, 0 to change, 1 to destroy.",
        "TF_CLOUD_ORGANIZATION": "test-org-sentinel",
        "TF_TOKEN_app_terraform_io": "test-token-sentinel",
    }


def _run_real_plan(repo: Path, plan: Path, args: list[str], env: dict[str, str]):
    return subprocess.run(
        [
            str(repo / "infra/scripts/plan.sh"),
            "durability",
            str(plan),
            *args,
            "-replace=b2_application_key.etcd_snapshot_upload",
            "-target=b2_application_key.etcd_snapshot_upload",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **env},
    )


def test_step10_real_plan_wrapper_requires_exact_destructive_approval(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    env = {**_tool_stubs(tmp_path), **_install_real_plan_harness(repo, tmp_path)}

    result = _invoke(["step", "10-plan-upload-key", *_base_args(repo, shm_workdir, node)], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "step 10-plan-upload-key: done (Plan: 1 to add, 0 to change, 1 to destroy.)"
        in result.stdout
    )
    assert (shm_workdir / "etcd.plan").exists()

    unapproved = _run_real_plan(repo, tmp_path / "unapproved.plan", [], env)
    assert unapproved.returncode == 2
    assert "replacement/deletion lacks exact approval" in unapproved.stderr

    wrong = _run_real_plan(
        repo,
        tmp_path / "wrong-approved.plan",
        ["--allow-destructive", "b2_application_key.unrelated"],
        env,
    )
    assert wrong.returncode == 2
    assert "replacement/deletion lacks exact approval" in wrong.stderr

    approved = _run_real_plan(
        repo,
        tmp_path / "approved.plan",
        ["--allow-destructive", "b2_application_key.etcd_snapshot_upload"],
        env,
    )
    assert approved.returncode == 0, approved.stdout + approved.stderr


def test_resume_skips_completed_steps_and_refuses_changed_options(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    args = _base_args(repo, shm_workdir, node)
    first = _invoke(["step", "06-pre-snapshot", *args], _tool_stubs(tmp_path))
    assert first.returncode == 0, first.stdout + first.stderr

    env = _tool_stubs(tmp_path)
    env["TEST_FAIL_HANDOFF"] = "1"
    resumed = _invoke(["run", *args], env)
    assert resumed.returncode == 1
    assert "step 06-pre-snapshot" not in resumed.stdout
    assert "step 07-escrow-server-token: failed (exit 7)" in resumed.stdout

    changed = [item if item != "192.0.2.10" else "192.0.2.11" for item in args]
    refused = _invoke(["run", *changed], _tool_stubs(tmp_path))
    assert refused.returncode == 2
    assert "options differ from the recorded rotation" in refused.stdout


def test_resume_refuses_changed_age_recipients(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    args = _base_args(repo, shm_workdir, node)
    first = _invoke(["step", "06-pre-snapshot", *args], _tool_stubs(tmp_path))
    assert first.returncode == 0, first.stdout + first.stderr

    changed = [item if item != AGE_RECIPIENT else AGE_RECIPIENT_OTHER for item in args]
    refused = _invoke(["run", *changed], _tool_stubs(tmp_path))
    assert refused.returncode == 2
    assert "options differ from the recorded rotation" in refused.stdout


def test_step13_pauses_and_commits_only_the_selection_ciphertexts(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    args = _base_args(repo, shm_workdir, node)
    first = _invoke(["step", "06-pre-snapshot", *args], _tool_stubs(tmp_path))
    assert first.returncode == 0, first.stdout + first.stderr
    names = ["k3s-server-token", "etcd-s3-access-key", "etcd-s3-secret-key"]
    for name in names:
        (repo / "infra/secrets/ansible" / f"{name}.v2.sops.json").write_text(
            '{"ciphertext":"ENC[test]"}\n'
        )
    for name in ("k3s-server-token",):
        (repo / "infra/secrets/escrow" / f"{name}.v2.sops.json").write_text(
            '{"ciphertext":"ENC[test]"}\n'
        )

    result = _invoke(["step", "13-select-version", *args], _tool_stubs(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "step 13-select-version: done" in result.stdout
    assert "next: push this branch and open the selection pull request" in result.stdout
    committed = subprocess.run(
        ["git", "show", "--pretty=", "--name-only", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert committed == [
        "infra/contracts/active-ansible-selection-v1.json",
        "infra/secrets/ansible/etcd-s3-access-key.v2.sops.json",
        "infra/secrets/ansible/etcd-s3-secret-key.v2.sops.json",
        "infra/secrets/ansible/k3s-server-token.v2.sops.json",
        "infra/secrets/escrow/k3s-server-token.v2.sops.json",
    ]
    clean = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True
    ).stdout
    assert clean == ""


def _plain_escrow(root: Path) -> Path:
    escrow = root / "plain-escrow"
    escrow.mkdir()
    (escrow / "k3s-server-token.v1").write_text(OLD_TOKEN + "\n", encoding="utf-8")
    (escrow / "k3s-server-token.v2").write_text(NEW_TOKEN + "\n", encoding="utf-8")
    (escrow / "etcd-snapshot-restore-key-id.v1").write_text("restore-key-id\n", encoding="utf-8")
    (escrow / "etcd-snapshot-restore-key.v1").write_text("restore-key\n", encoding="utf-8")
    return escrow


def _recorded_argv(fixture: Path) -> str:
    path = fixture / "argv.jsonl"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _recorded_stdin(fixture: Path) -> list[dict[str, str]]:
    path = fixture / "stdin.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("update_token,expected_code", [(True, 0), (False, 1)])
def test_step14_rotates_the_server_token_and_refuses_a_digest_mismatch(
    tmp_path: Path, shm_workdir: Path, update_token: bool, expected_code: int
) -> None:
    repo = _make_repo(tmp_path)
    node, fixture = _make_node(tmp_path, update_token=update_token)
    escrow = _plain_escrow(tmp_path)
    result = _invoke(
        ["step", "14-rotate-server-token", *_base_args(repo, shm_workdir, node, escrow)],
        _tool_stubs(tmp_path),
    )
    assert result.returncode == expected_code, result.stdout + result.stderr
    if expected_code == 0:
        assert "step 14-rotate-server-token: done (digest matches)" in result.stdout
    else:
        assert "server token digest mismatch" in result.stdout
        assert "docs/runbooks/cloud-dedicated-host.md failure branches" in result.stdout
    output = result.stdout + result.stderr
    state = (
        (shm_workdir / "state" / "rotate-k3s-credentials.state.json").read_text(encoding="utf-8")
        if (shm_workdir / "state" / "rotate-k3s-credentials.state.json").exists()
        else ""
    )
    for sentinel in SENTINELS:
        assert sentinel not in output
        assert sentinel not in state
        assert sentinel not in _recorded_argv(fixture)


def test_step17_requires_old_401_new_200_and_retries_503_and_500(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, fixture = _make_node(tmp_path, probe_503=1, probe_500=1)
    escrow = _plain_escrow(tmp_path)
    result = _invoke(
        ["step", "17-probe-tokens", *_base_args(repo, shm_workdir, node, escrow)],
        _tool_stubs(tmp_path),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "step 17-probe-tokens: done (old 401, new 200)" in result.stdout
    behavior = json.loads((fixture / "behavior.json").read_text(encoding="utf-8"))
    assert behavior["probe_calls"] >= 3
    assert "next: merge the selection pull request now" in result.stdout
    output = result.stdout + result.stderr
    state = (shm_workdir / "state" / "rotate-k3s-credentials.state.json").read_text(
        encoding="utf-8"
    )
    for sentinel in SENTINELS:
        assert sentinel not in output
        assert sentinel not in state
        assert sentinel not in _recorded_argv(fixture)


def _rotation_module():
    spec = importlib.util.spec_from_file_location("rotate_k3s_credentials", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "codes",
    [
        (401, 403),
        (401, 401),
        (200, 200),
        (403, 200),
        (0, 200),
    ],
)
def test_step17_refuses_every_code_pair_except_old_401_new_200(codes, monkeypatch) -> None:
    module = _rotation_module()
    answers = iter(codes)
    monkeypatch.setattr(module, "_escrow_secret", lambda *_args: "server-token-sentinel")
    monkeypatch.setattr(module, "_probe_token", lambda *_args: next(answers))

    with pytest.raises(module.RotationError) as error:
        module._step17(SimpleNamespace(previous_version="v1", version="v2"), None)

    assert error.value.detail == f"old {codes[0]}, new {codes[1]}"
    assert error.value.exit_code == 1


def test_step17_accepts_old_401_new_200(monkeypatch) -> None:
    module = _rotation_module()
    answers = iter((401, 200))
    monkeypatch.setattr(module, "_escrow_secret", lambda *_args: "server-token-sentinel")
    monkeypatch.setattr(module, "_probe_token", lambda *_args: next(answers))

    assert (
        module._step17(SimpleNamespace(previous_version="v1", version="v2"), None)
        == "old 401, new 200"
    )


def test_step17_sends_only_the_bare_password_from_a_full_k10_token(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, fixture = _make_node(tmp_path)
    escrow = tmp_path / "plain-escrow"
    escrow.mkdir()
    full_tokens = {
        "v1": f"K10{'0' * 64}::server:{OLD_TOKEN}",
        "v2": f"K10{'1' * 64}::server:{NEW_TOKEN}",
    }
    for version, token in full_tokens.items():
        (escrow / f"k3s-server-token.{version}").write_text(token + "\n", encoding="utf-8")

    result = _invoke(
        ["step", "17-probe-tokens", *_base_args(repo, shm_workdir, node, escrow)],
        _tool_stubs(tmp_path),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    stdin_records = _recorded_stdin(fixture)
    probe_scripts = [record["script"] for record in stdin_records if "curl" in record["script"]]
    assert probe_scripts
    assert all("/v1-k3s/encrypt/status" in script for script in probe_scripts)
    assert all("server-bootstrap" not in script for script in probe_scripts)
    assert all("-o /dev/null" in script for script in probe_scripts)
    probe_stdin = [record["stdin"] for record in stdin_records if "curl" in record["script"]]
    assert probe_stdin == [OLD_TOKEN + "\n", NEW_TOKEN + "\n"]
    transport_stdin = "".join(record["stdin"] for record in stdin_records)
    assert "K10" not in transport_stdin
    assert "::server:" not in transport_stdin
    output = result.stdout + result.stderr
    state = (shm_workdir / "state" / "rotate-k3s-credentials.state.json").read_text(
        encoding="utf-8"
    )
    for token in (*full_tokens.values(), *SENTINELS):
        assert token not in output
        assert token not in state


def _step19_result(
    tmp_path: Path, shm_workdir: Path, contents: list[dict[str, object]], label: str
):
    case = tmp_path / label
    case.mkdir()
    repo = _make_repo(case)
    node, fixture = _make_node(case)
    escrow = _plain_escrow(case)
    (fixture / "aws-list-objects-v2.json").write_text(
        json.dumps({"Contents": contents}), encoding="utf-8"
    )
    return _invoke(
        [
            "step",
            "19-bucket-check",
            *_base_args(repo, shm_workdir, node, escrow, state_dir=case / "state"),
        ],
        _tool_stubs(case),
    )


def test_step19_requires_the_snapshot_object_not_only_its_metadata(
    tmp_path: Path, shm_workdir: Path
) -> None:
    metadata_only = _step19_result(
        tmp_path,
        shm_workdir,
        [{"Key": "etcd-snapshot/.metadata/post-credential-rotation-test", "Size": 1}],
        "metadata-only",
    )
    assert metadata_only.returncode == 1

    accepted = _step19_result(
        tmp_path,
        shm_workdir,
        [
            {"Key": "etcd-snapshot/post-credential-rotation-test", "Size": 1},
            {"Key": "etcd-snapshot/.metadata/post-credential-rotation-test", "Size": 1},
        ],
        "accepted",
    )
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert "step 19-bucket-check: done" in accepted.stdout

    empty = _step19_result(
        tmp_path,
        shm_workdir,
        [{"Key": "etcd-snapshot/post-credential-rotation-test", "Size": 0}],
        "empty",
    )
    assert empty.returncode == 1


def _write_snapshot_record(fixture: Path, name: str) -> None:
    behavior_path = fixture / "behavior.json"
    behavior = json.loads(behavior_path.read_text(encoding="utf-8"))
    behavior["snapshots"] = {
        "items": [
            {
                "metadata": {"name": name, "creationTimestamp": "2026-01-02T00:00:00Z"},
                "spec": {
                    "snapshotName": name,
                    "location": f"s3://test-bucket/etcd-snapshot/{name}",
                },
                "status": {"readyToUse": True},
            }
        ]
    }
    behavior_path.write_text(json.dumps(behavior), encoding="utf-8")


def _step20_result(
    tmp_path: Path, shm_workdir: Path, versions: list[dict[str, object]], label: str
):
    case = tmp_path / label
    case.mkdir()
    repo = _make_repo(case)
    node, fixture = _make_node(case)
    escrow = _plain_escrow(case)
    _write_snapshot_record(fixture, "recorded-snapshot")
    (fixture / "aws-list-object-versions.json").write_text(
        json.dumps({"Versions": versions, "DeleteMarkers": []}), encoding="utf-8"
    )
    return _invoke(
        [
            "step",
            "20-tamper-check",
            *_base_args(repo, shm_workdir, node, escrow, state_dir=case / "state"),
        ],
        _tool_stubs(case),
    )


def test_step20_accepts_a_recorded_snapshots_metadata_companion(
    tmp_path: Path, shm_workdir: Path
) -> None:
    modified = "2026-01-02T00:00:01Z"
    correct = _step20_result(
        tmp_path,
        shm_workdir,
        [
            {"Key": "etcd-snapshot/recorded-snapshot", "LastModified": modified, "Size": 1},
            {
                "Key": "etcd-snapshot/.metadata/recorded-snapshot",
                "LastModified": modified,
                "Size": 1,
            },
        ],
        "correct",
    )
    assert correct.returncode == 0, correct.stdout + correct.stderr
    assert "step 20-tamper-check: done" in correct.stdout

    extra = _step20_result(
        tmp_path,
        shm_workdir,
        [
            {"Key": "etcd-snapshot/recorded-snapshot", "LastModified": modified, "Size": 1},
            {
                "Key": "etcd-snapshot/.metadata/recorded-snapshot",
                "LastModified": modified,
                "Size": 1,
            },
            {"Key": "etcd-snapshot/unrecorded-snapshot", "LastModified": modified, "Size": 1},
        ],
        "extra-snapshot",
    )
    assert extra.returncode == 1
    assert "1 unrecorded objects" in extra.stdout

    orphan = _step20_result(
        tmp_path,
        shm_workdir,
        [
            {"Key": "etcd-snapshot/recorded-snapshot", "LastModified": modified, "Size": 1},
            {
                "Key": "etcd-snapshot/.metadata/recorded-snapshot",
                "LastModified": modified,
                "Size": 1,
            },
            {
                "Key": "etcd-snapshot/.metadata/unrecorded-snapshot",
                "LastModified": modified,
                "Size": 1,
            },
        ],
        "orphan-companion",
    )
    assert orphan.returncode == 1
    assert "1 unrecorded objects" in orphan.stdout


def test_step17_fails_unless_the_old_token_is_refused(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, fixture = _make_node(tmp_path, accept_old=True)
    escrow = _plain_escrow(tmp_path)
    result = _invoke(
        ["step", "17-probe-tokens", *_base_args(repo, shm_workdir, node, escrow)],
        _tool_stubs(tmp_path),
    )
    assert result.returncode == 1
    assert "old 200, new 200" in result.stdout
    for sentinel in SENTINELS:
        assert sentinel not in result.stdout + result.stderr
        assert sentinel not in _recorded_argv(fixture)


def test_step15_hands_the_runner_only_the_new_tmpfs_name_when_the_parent_holds_the_earlier_one(
    tmp_path: Path, shm_workdir: Path
) -> None:
    """Defect: the child keeps a stale earlier name, so the runner sees two different values and refuses to converge."""
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    escrow = _plain_escrow(tmp_path)
    seen = tmp_path / "runner-environment.json"
    _write_executable(
        repo / "infra/scripts/ansible_with_sops.sh",
        "#!/usr/bin/env python3\nimport json, os, pathlib\n"
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps({{k: v for k, v in os.environ.items() if 'SECRET_TMPFS_DIR' in k}}))\n",
    )
    subprocess.run(["git", "commit", "-am", "record the runner environment"], cwd=repo, check=True, capture_output=True)
    args = _base_args(repo, shm_workdir, node, escrow, state_dir=tmp_path / "rotation-state")
    env = {
        **_tool_stubs(tmp_path),
        "TF_CLOUD_ORGANIZATION": "test-org",
        "TF_TOKEN_app_terraform_io": "test-token",
        "EXOMEM_SECRET_TMPFS_DIR": str(tmp_path / "stale"),
    }
    assert _invoke(["run", *args], env).returncode == 0
    assert _invoke(["step", "14-rotate-server-token", *args], env).returncode == 0

    result = _invoke(["run", *args], env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(seen.read_text(encoding="utf-8")) == {"EVERMATTER_SECRET_TMPFS_DIR": str(shm_workdir)}


def _state_file(state_dir: Path) -> Path:
    return state_dir / "rotate-k3s-credentials.state.json"


def _handoff_lines(repo: Path) -> list[str]:
    path = repo.parent / "handoff-env.jsonl"
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def test_recorded_step07_targets_complete_without_a_new_handoff(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    args = _base_args(repo, shm_workdir, node)
    first = _invoke(["step", "07-escrow-server-token", *args], _tool_stubs(tmp_path))
    assert first.returncode == 0, first.stdout + first.stderr
    assert len(_handoff_lines(repo)) == 1

    state_path = _state_file(shm_workdir / "state")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    del state["completed"]["07-escrow-server-token"]
    state_path.write_text(json.dumps(state), encoding="utf-8")

    rerun = _invoke(["step", "07-escrow-server-token", *args], _tool_stubs(tmp_path))
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert "2 destinations (already written)" in rerun.stdout
    assert len(_handoff_lines(repo)) == 1


def test_unrecorded_existing_step07_target_is_refused(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    target = repo / "infra/secrets/ansible/k3s-server-token.v2.sops.json"
    target.write_text('{"ciphertext":"ENC[unrecorded]"}\n', encoding="utf-8")
    subprocess.run(["git", "add", str(target.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "unrecorded target"], cwd=repo, check=True, capture_output=True
    )

    result = _invoke(
        ["step", "07-escrow-server-token", *_base_args(repo, shm_workdir, node)],
        _tool_stubs(tmp_path),
    )
    assert result.returncode == 2
    assert "target files for the selected version already exist" in result.stdout
    assert _handoff_lines(repo) == []


def test_missing_step11_plan_is_refused_and_the_next_run_replans(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    args = _base_args(repo, shm_workdir, node)
    env = _tool_stubs(tmp_path)
    env.update({"TF_CLOUD_ORGANIZATION": "test-org", "TF_TOKEN_app_terraform_io": "test-token"})
    planned = _invoke(["step", "10-plan-upload-key", *args], env)
    assert planned.returncode == 0, planned.stdout + planned.stderr
    (shm_workdir / "etcd.plan").unlink()

    refused = _invoke(["step", "11-apply-upload-key", *args], env)
    assert refused.returncode == 2
    assert "saved plan missing; rerun to plan again" in refused.stdout
    state = json.loads(_state_file(shm_workdir / "state").read_text(encoding="utf-8"))
    assert "10-plan-upload-key" not in state["completed"]

    state["completed"].update(
        {
            "06-pre-snapshot": "2026-01-01T00:00:00Z",
            "07-escrow-server-token": "2026-01-01T00:00:00Z",
            "09-wait-upload": "2026-01-01T00:00:00Z",
        }
    )
    _state_file(shm_workdir / "state").write_text(json.dumps(state), encoding="utf-8")
    env["TEST_FAIL_HANDOFF"] = "1"
    rerun = _invoke(["run", *args], env)
    assert rerun.returncode == 1
    assert "step 10-plan-upload-key: done" in rerun.stdout
    assert "step 11-apply-upload-key: done" in rerun.stdout
    assert rerun.stdout.index("step 10-plan-upload-key: done") < rerun.stdout.index(
        "step 11-apply-upload-key: done"
    )


def test_reboot_resume_uses_persistent_state_without_repeating_handoffs(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    escrow = _plain_escrow(tmp_path)
    state_dir = tmp_path / "rotation-state-outside-workdir"
    args = _base_args(repo, shm_workdir, node, escrow, state_dir=state_dir)
    env = _tool_stubs(tmp_path)
    env.update({"TF_CLOUD_ORGANIZATION": "test-org", "TF_TOKEN_app_terraform_io": "test-token"})

    first = _invoke(["run", *args], env)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "step 13-select-version: done" in first.stdout
    assert "step 14-rotate-server-token" not in first.stdout

    rotated = _invoke(["step", "14-rotate-server-token", *args], env)
    assert rotated.returncode == 0, rotated.stdout + rotated.stderr

    ciphertext_paths = [
        repo / "infra/secrets/ansible/k3s-server-token.v2.sops.json",
        repo / "infra/secrets/escrow/k3s-server-token.v2.sops.json",
    ]
    before = [path.read_bytes() for path in ciphertext_paths]
    handoffs_before = len(_handoff_lines(repo))
    assert handoffs_before == 3

    shutil.rmtree(shm_workdir)
    shm_workdir.mkdir(mode=0o700)

    resumed = _invoke(["run", *args], env)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "step 15-converge: done" in resumed.stdout
    assert "step 21-scheduled-upload: done" in resumed.stdout
    assert len(_handoff_lines(repo)) == handoffs_before
    assert before == [path.read_bytes() for path in ciphertext_paths]

    for path in state_dir.rglob("*"):
        if path.is_file():
            contents = path.read_text(encoding="utf-8")
            for sentinel in SENTINELS:
                assert sentinel not in contents


def _without_state_dir(arguments: list[str]) -> list[str]:
    result: list[str] = []
    skip = False
    for item in arguments:
        if skip:
            skip = False
            continue
        if item == "--state-dir":
            skip = True
            continue
        result.append(item)
    return result


def _with_versions(arguments: list[str], previous: str, version: str) -> list[str]:
    result = list(arguments)
    result[result.index("--previous-version") + 1] = previous
    result[result.index("--version") + 1] = version
    return result


def test_keyed_state_dirs_allow_the_next_rotation(tmp_path: Path, shm_workdir: Path) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    xdg = tmp_path / "xdg-state"
    env = {**_tool_stubs(tmp_path), "XDG_STATE_HOME": str(xdg)}
    args = _without_state_dir(_base_args(repo, shm_workdir, node))
    first_args = _with_versions(args, "v2", "v3")
    first = _invoke(["step", "06-pre-snapshot", *first_args], env)
    assert first.returncode == 0, first.stdout + first.stderr

    old_state = xdg / "exomem/k3s-credential-rotation/v2-to-v3/rotate-k3s-credentials.state.json"
    assert old_state.exists()
    before = old_state.read_bytes()

    next_args = _with_versions(args, "v3", "v4")
    second = _invoke(["run", *next_args], env)
    assert "options differ from the recorded rotation" not in second.stdout
    assert (
        second.returncode != 0
    )  # the fixture has no Terraform cloud tokens; progression is enough
    new_state = xdg / "exomem/k3s-credential-rotation/v3-to-v4/rotate-k3s-credentials.state.json"
    assert new_state.exists()
    assert old_state.read_bytes() == before


def test_default_state_dir_is_keyed_by_the_rotation_versions(
    tmp_path: Path, shm_workdir: Path
) -> None:
    repo = _make_repo(tmp_path)
    node, _fixture = _make_node(tmp_path)
    xdg = tmp_path / "xdg-state"
    env = {**_tool_stubs(tmp_path), "XDG_STATE_HOME": str(xdg)}
    args = _with_versions(_without_state_dir(_base_args(repo, shm_workdir, node)), "v2", "v3")
    result = _invoke(["step", "06-pre-snapshot", *args], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        xdg / "exomem/k3s-credential-rotation/v2-to-v3/rotate-k3s-credentials.state.json"
    ).exists()
    assert not (xdg / "exomem/k3s-credential-rotation/rotate-k3s-credentials.state.json").exists()


def test_status_needs_versions_unless_state_dir_is_explicit(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg-state"
    keyed = xdg / "exomem/k3s-credential-rotation/v2-to-v3"
    keyed.mkdir(parents=True)
    document = {
        "schema": "exomem-k3s-credential-rotation-state-v1",
        "version": "v3",
        "previous_version": "v2",
        "server": "192.0.2.10",
        "since": "2026-01-01T00:00:00Z",
        "completed": {"06-pre-snapshot": "2026-01-01T00:00:00Z"},
        "written": {},
        "options_sha256": "test",
    }
    (keyed / "rotate-k3s-credentials.state.json").write_text(json.dumps(document), encoding="utf-8")
    env = {"XDG_STATE_HOME": str(xdg)}

    missing = _invoke(["status"], env)
    assert missing.returncode == 2
    assert (
        "status: refused (give --state-dir or --version and --previous-version)" in missing.stdout
    )

    keyed_status = _invoke(["status", "--version", "v3", "--previous-version", "v2"], env)
    assert keyed_status.returncode == 0, keyed_status.stdout + keyed_status.stderr
    assert "06-pre-snapshot: done" in keyed_status.stdout

    explicit = tmp_path / "explicit-state"
    explicit.mkdir()
    empty = dict(document, completed={})
    (explicit / "rotate-k3s-credentials.state.json").write_text(json.dumps(empty), encoding="utf-8")
    explicit_status = _invoke(["status", "--state-dir", str(explicit)], env)
    assert explicit_status.returncode == 0
    assert "06-pre-snapshot: pending" in explicit_status.stdout
