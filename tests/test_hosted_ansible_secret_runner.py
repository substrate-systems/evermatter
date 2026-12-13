from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from benchmark_capabilities import has_posix_executable_scripts

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "infra" / "scripts" / "ansible_with_sops.sh"

# Every test here runs that shell script as a program. Windows has no shebang,
# so `subprocess` reports `OSError: [WinError 193] %1 is not a valid Win32
# application` before the runner's own refusals are ever reached. The runner is
# Linux/macOS operator tooling; there is nothing here for Windows to check.
pytestmark = pytest.mark.skipif(
    not has_posix_executable_scripts(),
    reason="the ansible runner is a shebang script, which is not a program here",
)


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o700)


def test_ansible_secret_runner_requires_tmpfs_before_decrypting(tmp_path: Path) -> None:
    # ext4 is a documented filesystem type; pytest's own directory can use tmpfs.
    _write_executable(tmp_path / "findmnt", "#!/bin/sh\nprintf 'ext4\\n'\n")
    decrypt_marker = tmp_path / "decryption-attempted"
    fake_sops = tmp_path / "sops"
    _write_executable(fake_sops, '#!/bin/sh\n: > "$TEST_DECRYPT_MARKER"\nexit 2\n')

    encrypted = tmp_path / "secret.v1.sops.json"
    encrypted.write_text('{"sops":{}}', encoding="utf-8")
    inventory = tmp_path / "inventory.yml"
    inventory.write_text("all: {}\n", encoding="utf-8")
    result = subprocess.run(
        [
            str(RUNNER),
            "--inventory",
            str(inventory),
            "--vars",
            str(encrypted),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "EVERMATTER_SECRET_TMPFS_DIR": str(tmp_path),
            "PATH": str(tmp_path) + os.pathsep + os.environ.get("PATH", ""),
            "SOPS_BIN": str(fake_sops),
            "TEST_DECRYPT_MARKER": str(decrypt_marker),
        },
    )
    assert result.returncode != 0
    assert "must be tmpfs or ramfs" in result.stderr
    assert not decrypt_marker.exists()


def _runner_result(tmp_path: Path, settings: dict[str, str]) -> subprocess.CompletedProcess:
    """The runner on a filesystem that reports ext4, so a run that accepts its tmpfs setting stops at the tmpfs check."""
    _write_executable(tmp_path / "findmnt", "#!/bin/sh\nprintf 'ext4\\n'\n")
    encrypted = tmp_path / "secret.v1.sops.json"
    encrypted.write_text('{"sops":{}}', encoding="utf-8")
    inventory = tmp_path / "inventory.yml"
    inventory.write_text("all: {}\n", encoding="utf-8")
    return subprocess.run(
        [str(RUNNER), "--inventory", str(inventory), "--vars", str(encrypted)],
        capture_output=True,
        text=True,
        check=False,
        env={
            **{name: value for name, value in os.environ.items() if "SECRET_TMPFS_DIR" not in name},
            **settings,
            "PATH": str(tmp_path) + os.pathsep + os.environ.get("PATH", ""),
        },
    )


def test_ansible_secret_runner_still_reads_the_earlier_tmpfs_name(tmp_path: Path) -> None:
    result = _runner_result(tmp_path, {"EXOMEM_SECRET_TMPFS_DIR": str(tmp_path), "XDG_RUNTIME_DIR": ""})

    assert "must be tmpfs or ramfs" in result.stderr


def test_ansible_secret_runner_names_the_earlier_variable_when_that_one_holds_a_missing_directory(tmp_path: Path) -> None:
    result = _runner_result(tmp_path, {"EXOMEM_SECRET_TMPFS_DIR": str(tmp_path / "missing"), "XDG_RUNTIME_DIR": ""})

    assert "EXOMEM_SECRET_TMPFS_DIR or XDG_RUNTIME_DIR must name an existing tmpfs" in result.stderr


def test_ansible_secret_runner_refuses_two_different_tmpfs_directories(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()

    result = _runner_result(
        tmp_path, {"EVERMATTER_SECRET_TMPFS_DIR": str(tmp_path), "EXOMEM_SECRET_TMPFS_DIR": str(other)},
    )

    assert result.returncode == 2
    assert "EVERMATTER_SECRET_TMPFS_DIR and EXOMEM_SECRET_TMPFS_DIR" in result.stderr
    assert str(tmp_path) not in result.stderr


@pytest.mark.parametrize(
    "passthrough",
    [
        ("--extra", "k3s_server_token=must-not-reach-argv"),
        ("--extra-v", "k3s_server_token=must-not-reach-argv"),
        ("--extra-var", "k3s_server_token=must-not-reach-argv"),
        ("--extra-vars", "k3s_server_token=must-not-reach-argv"),
        ("--extra=k3s_server_token=must-not-reach-argv",),
        ("--extra-v=k3s_server_token=must-not-reach-argv",),
        ("--extra-var=k3s_server_token=must-not-reach-argv",),
        ("--extra-vars=k3s_server_token=must-not-reach-argv",),
        ("-e", "k3s_server_token=must-not-reach-argv"),
        ("-ek3s_server_token=must-not-reach-argv",),
        # -e bundled behind another short option, which overrides the guard flags too.
        ("-ve", "k3s_flannel_backend_change=must-not-reach-argv"),
        ("-Cvek3s_etcd_restore=must-not-reach-argv",),
        # argparse takes the shortest unambiguous prefix.
        ("--ex", "k3s_server_token=must-not-reach-argv"),
        ("--limit", "-ek3s_server_token=must-not-reach-argv"),
        ("--limit", "exomem-alpha", "-ve", "k3s_server_token=must-not-reach-argv"),
        # Ansible reads a file for @, and runs on every host for a blank pattern.
        ("--limit", "@must-not-reach-argv"),
        ("--limit=exomem-alpha,@must-not-reach-argv",),
        ("--limit", ","),
        ("--limit= ",),
        # A second playbook would run with the decrypted secrets.
        ("must-not-reach-argv.yml",),
    ],
    ids=[
        "extra",
        "extra-v",
        "extra-var",
        "extra-vars",
        "extra-equals",
        "extra-v-equals",
        "extra-var-equals",
        "extra-vars-equals",
        "short-separate",
        "short-attached",
        "short-bundled",
        "short-bundled-attached",
        "shorter-prefix",
        "limit-value",
        "after-limit",
        "limit-file",
        "limit-file-in-list",
        "limit-blank-list",
        "limit-blank",
        "second-playbook",
    ],
)
def test_ansible_secret_runner_rejects_extra_vars_passthrough(
    tmp_path: Path,
    passthrough: tuple[str, ...],
) -> None:
    encrypted = tmp_path / "secret.v1.sops.json"
    encrypted.write_text('{"sops":{}}', encoding="utf-8")
    inventory = tmp_path / "inventory.yml"
    inventory.write_text("all: {}\n", encoding="utf-8")
    result = subprocess.run(
        [
            str(RUNNER),
            "--inventory",
            str(inventory),
            "--vars",
            str(encrypted),
            "--",
            *passthrough,
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "EVERMATTER_SECRET_TMPFS_DIR": str(tmp_path)},
    )
    assert result.returncode != 0
    assert "Ansible passthrough accepts only" in result.stderr
    assert "must-not-reach-argv" not in result.stdout + result.stderr


@pytest.mark.skipif(not Path("/dev/shm").is_dir(), reason="tmpfs is unavailable")
@pytest.mark.parametrize("shared_playbook", [False, True])
def test_ansible_secret_runner_decrypts_only_on_tmpfs_and_removes_files(
    tmp_path: Path, shared_playbook: bool,
) -> None:
    fake_sops = tmp_path / "sops"
    fake_ansible = tmp_path / "ansible-playbook"
    marker = tmp_path / "ansible.json"
    decrypted_paths = tmp_path / "decrypted-paths.txt"
    sentinel = "tmpfs-only-secret"
    _write_executable(
        fake_sops,
        """#!/usr/bin/env python3
import json
import os
import pathlib
import sys

args = sys.argv[1:]
output = pathlib.Path(args[args.index('--output') + 1])
output.write_text(json.dumps({'k3s_server_token': os.environ['TEST_SENTINEL']}))
with pathlib.Path(os.environ['TEST_DECRYPTED_PATHS']).open('a') as handle:
    handle.write(str(output) + '\\n')
""",
    )
    _write_executable(
        fake_ansible,
        """#!/usr/bin/env python3
import json
import os
import pathlib
import stat
import sys

paths = [pathlib.Path(arg[1:]) for arg in sys.argv[1:] if arg.startswith('@')]
for path in paths:
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert os.statvfs(path).f_fsid == os.statvfs(os.environ['TEST_TMPFS_ROOT']).f_fsid
# Ansible's controller-side temp files (copy content, module payloads with
# their arguments) carry the same secrets, so they must stay on tmpfs too.
local = pathlib.Path(os.environ['ANSIBLE_LOCAL_TEMP'])
assert stat.S_IMODE(local.stat().st_mode) == 0o700
assert os.statvfs(local).f_fsid == os.statvfs(os.environ['TEST_TMPFS_ROOT']).f_fsid
(local / 'ansible-local-1').mkdir()
(local / 'ansible-local-1' / 'content').write_text(os.environ['TEST_SENTINEL'])
pathlib.Path(os.environ['TEST_MARKER']).write_text(
    json.dumps({'args': sys.argv[1:], 'values': [json.loads(path.read_text()) for path in paths],
                'local_temp': str(local), 'config': os.environ.get('ANSIBLE_CONFIG'),
                'inject': os.environ.get('ANSIBLE_INJECT_FACT_VARS'),
                'tags': [os.environ.get('ANSIBLE_RUN_TAGS'), os.environ.get('ANSIBLE_SKIP_TAGS')]})
)
""",
    )
    encrypted = tmp_path / "k3s-server-token.v1.sops.json"
    encrypted.write_text('{"sops":{}}', encoding="utf-8")
    inventory = tmp_path / "inventory.yml"
    inventory.write_text("all: {}\n", encoding="utf-8")
    playbook = tmp_path / "shared-control.yml" if shared_playbook else ROOT / "infra/ansible/site.yml"
    config = tmp_path / "shared-ansible.cfg" if shared_playbook else ROOT / "infra/ansible/ansible.cfg"
    if shared_playbook:
        playbook.write_text("[]\n", encoding="utf-8")
        config.write_text("[defaults]\ninject_facts_as_vars = False\n", encoding="utf-8")
    result = subprocess.run(
        [
            str(RUNNER),
            "--inventory",
            str(inventory),
            "--vars",
            str(encrypted),
            *(["--playbook", str(playbook), "--config", str(config)] if shared_playbook else []),
            "--",
            "--check",
            "--limit",
            "!exomem-agent-01",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "ANSIBLE_PLAYBOOK_BIN": str(fake_ansible),
            "ANSIBLE_INJECT_FACT_VARS": "True",
            "ANSIBLE_RUN_TAGS": "always",
            "ANSIBLE_SKIP_TAGS": "untagged",
            "EVERMATTER_SECRET_TMPFS_DIR": "/dev/shm",
            "SOPS_BIN": str(fake_sops),
            "TEST_DECRYPTED_PATHS": str(decrypted_paths),
            "TEST_MARKER": str(marker),
            "TEST_SENTINEL": sentinel,
            "TEST_TMPFS_ROOT": "/dev/shm",
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    invocation = json.loads(marker.read_text(encoding="utf-8"))
    assert invocation["values"] == [{"k3s_server_token": sentinel}]
    assert invocation["args"][-3:] == ["--check", "--limit", "!exomem-agent-01"]
    for path in decrypted_paths.read_text(encoding="utf-8").splitlines():
        assert not Path(path).exists()
    assert not Path(invocation["local_temp"]).exists()
    # Run from any directory, the repository's configuration still applies; it
    # keeps module-returned facts from shadowing inventory variables.
    assert invocation["config"] == str(config)
    assert str(playbook) in invocation["args"]
    # An operator's environment cannot switch fact injection back on.
    assert invocation["inject"] is None
    # Nor skip the role's guards, which carry no tag.
    assert invocation["tags"] == [None, None]
    assert stat.S_IMODE(RUNNER.stat().st_mode) & stat.S_IXUSR


@pytest.mark.skipif(not Path("/dev/shm").is_dir(), reason="tmpfs is unavailable")
@pytest.mark.parametrize(
    "flag,restore_json",
    [
        ("--k3s-etcd-restore", '{"k3s_etcd_restore": true}'),
        # The flannel backend switch and its rollback: the passthrough refuses -e.
        ("--k3s-flannel-backend-change", '{"k3s_flannel_backend_change": true}'),
    ],
)
def test_ansible_secret_runner_window_flag_adds_exactly_one_input(
    tmp_path: Path, flag: str, restore_json: str
) -> None:
    fake_sops = tmp_path / "sops"
    fake_ansible = tmp_path / "ansible-playbook"
    _write_executable(
        fake_sops,
        """#!/bin/sh
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--output" ]; then out="$2"; shift 2; else shift; fi
done
printf '{"selected": true}\n' > "$out"
""",
    )
    _write_executable(
        fake_ansible,
        """#!/usr/bin/env python3
import json
import os
import pathlib
import sys

pathlib.Path(os.environ["TEST_MARKER"]).write_text(json.dumps({"args": sys.argv[1:]}))
""",
    )
    encrypted = tmp_path / "k3s-server-token.v1.sops.json"
    encrypted.write_text('{"sops":{}}', encoding="utf-8")
    inventory = tmp_path / "inventory.yml"
    inventory.write_text("all: {}\n", encoding="utf-8")

    def run_with(restore: bool, marker: Path) -> list[str]:
        result = subprocess.run(
            [
                str(RUNNER),
                "--inventory",
                str(inventory),
                "--vars",
                str(encrypted),
                *([flag] if restore else []),
            ],
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "ANSIBLE_PLAYBOOK_BIN": str(fake_ansible),
                "EVERMATTER_SECRET_TMPFS_DIR": "/dev/shm",
                "SOPS_BIN": str(fake_sops),
                "TEST_MARKER": str(marker),
            },
        )
        assert result.returncode == 0, result.stderr
        return json.loads(marker.read_text(encoding="utf-8"))["args"]

    restore_args = run_with(True, tmp_path / "restore.json")
    assert restore_args.count("--extra-vars") == 2
    assert restore_args.count(restore_json) == 1
    pair = restore_args.index(restore_json)
    assert restore_args[pair - 1] == "--extra-vars"

    ordinary_args = run_with(False, tmp_path / "ordinary.json")
    assert ordinary_args.count("--extra-vars") == 1
    assert restore_json not in ordinary_args
    assert not any(item.startswith("{") for item in ordinary_args)


def test_ansible_secret_runner_still_rejects_the_manual_restore_extra_var(
    tmp_path: Path,
) -> None:
    encrypted = tmp_path / "secret.v1.sops.json"
    encrypted.write_text('{"sops":{}}', encoding="utf-8")
    inventory = tmp_path / "inventory.yml"
    inventory.write_text("all: {}\n", encoding="utf-8")
    result = subprocess.run(
        [
            str(RUNNER),
            "--inventory",
            str(inventory),
            "--vars",
            str(encrypted),
            "--",
            "-e",
            "k3s_etcd_restore=true",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "EVERMATTER_SECRET_TMPFS_DIR": str(tmp_path)},
    )
    assert result.returncode != 0
    assert "Ansible passthrough accepts only" in result.stderr


@pytest.mark.reads_repository_docs
def test_restore_runbook_uses_the_exact_wrapper_flag_command() -> None:
    runbook = (ROOT / "docs/runbooks/cloud-node-loss.md").read_text(encoding="utf-8")
    assert (
        'infra/scripts/ansible_with_sops.sh --inventory infra/ansible/inventory.yml '
        '"${fleet_vars[@]}" --k3s-etcd-restore'
    ) in runbook
    assert "-- -e k3s_etcd_restore=true" not in runbook


def _load_active_ansible_vars():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "active_ansible_vars", ROOT / "infra" / "scripts" / "active_ansible_vars.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "selected,expected,refusal",
    [
        # Escrowing v2 activates nothing: the selection still says v1.
        ({"ansible.hosted-node.tang-keys.active": "v1"}, ["tang-keys.v1.sops.json"], None),
        ({"ansible.hosted-node.tang-keys.active": "v3"}, None, "the selected v3 file is missing"),
        ({"ansible.hosted-node.tang-key.active": "v1"}, None, "not an Ansible destination"),
    ],
)
def test_active_ansible_vars_follow_the_selection_not_the_newest_file(
    tmp_path: Path, selected: dict, expected: list | None, refusal: str | None
) -> None:
    module = _load_active_ansible_vars()
    matrix = tmp_path / "matrix.json"
    matrix.write_text(json.dumps({"schema_version": 1, "secrets": {"tang": {"destinations": {
        "ansible.hosted-node.tang-keys.active": {
            "kind": "sops_ansible_vars",
            "target": "infra/secrets/ansible/tang-keys.{version}.sops.json",
        },
    }}}}), encoding="utf-8")
    selection = tmp_path / "selection.json"
    selection.write_text(json.dumps({"schema_version": 1, "destinations": selected}), encoding="utf-8")
    secrets = tmp_path / "infra" / "secrets" / "ansible"
    secrets.mkdir(parents=True)
    for version in ("v1", "v2"):
        (secrets / f"tang-keys.{version}.sops.json").write_text("{}", encoding="utf-8")

    if refusal is None:
        assert module.active_files("hosted-node", matrix, selection, tmp_path) == [
            secrets / name for name in expected
        ]
    else:
        with pytest.raises(ValueError, match=refusal):
            module.active_files("hosted-node", matrix, selection, tmp_path)
