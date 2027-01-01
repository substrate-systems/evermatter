"""The Cloud restore tools' own logic: the backup digest the drill and the
in-place restore trust for their verdict, the move and rollback of a cell's
contents, and the restore resources they render with cellctl
(infra/scripts/cloud_vault_digest.py, cloud_restore_volume.sh and
cloud_restore_manifests.py, driven by infra/scripts/cloud_restore.sh).

The digest runs exactly as the tools run it: as a script, writing a hash list
to a file, comparing two lists and judging a restore against a reference.
The drill's verdict mapping and cutoff read run as the script's own bash
functions, sourced with one stubbed command."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
DIGEST = ROOT / "infra" / "scripts" / "cloud_vault_digest.py"
MANIFESTS = ROOT / "infra" / "scripts" / "cloud_restore_manifests.py"
VOLUME = ROOT / "infra" / "scripts" / "cloud_restore_volume.sh"
RESTORE = ROOT / "infra" / "scripts" / "cloud_restore.sh"
CELL_ID = "abcdefghijklmnop"
SNAPSHOT = "0123456789abcdef" * 4
IMAGE = "ghcr.io/example/exomem@sha256:" + "a" * 64

posix_trees = pytest.mark.skipif(
    os.name == "nt", reason="the restore tools run on the Linux node; these trees use POSIX names and symlinks"
)


def _digest(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(DIGEST), *map(str, args)], capture_output=True, text=True, check=False
    )


def _hash(root: Path, out: Path) -> Path:
    result = _digest("hash", root)
    assert result.returncode == 0, result.stderr
    out.write_text(result.stdout, encoding="utf-8")
    return out


def _vault(root: Path) -> Path:
    (root / "Knowledge Base" / "Projects").mkdir(parents=True)
    (root / "Knowledge Base" / "Projects" / "plan.md").write_text("# Plan\n", encoding="utf-8")
    (root / "Knowledge Base" / "inbox.md").write_text("first\n", encoding="utf-8")
    (root / "attachments").mkdir()
    (root / "attachments" / "scan.pdf").write_bytes(bytes(range(256)) * 64)
    return root


@posix_trees
def test_a_restore_identical_to_its_reference_passes(tmp_path: Path) -> None:
    reference = _vault(tmp_path / "reference")
    # Names a line-based list would split or mangle.
    (reference / "Knowledge Base" / "two\nlines.md").write_text("x\n", encoding="utf-8")
    (reference / os.fsdecode(b"latin-\xe9.md")).write_text("y\n", encoding="utf-8")
    restored = tmp_path / "restored"
    shutil.copytree(reference, restored, symlinks=True)

    result = _digest(
        "compare", _hash(restored, tmp_path / "r.list"), _hash(reference, tmp_path / "f.list"), tmp_path
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == (
        "restored=5 reference=5 identical=5 differ=0 only_restored=0 only_reference=0"
    )


@posix_trees
@pytest.mark.parametrize(
    ("change", "listed_in"),
    [
        ("edit", "differ.txt"),
        ("remove", "only_reference.txt"),
        ("add", "only_restored.txt"),
        ("empty", None),
    ],
)
def test_a_restore_that_differs_from_its_reference_fails(tmp_path: Path, change: str, listed_in: str | None) -> None:
    reference = _vault(tmp_path / "reference")
    restored = tmp_path / "restored"
    shutil.copytree(reference, restored)
    inbox = restored / "Knowledge Base" / "inbox.md"
    if change == "edit":
        inbox.write_text("second\n", encoding="utf-8")
    elif change == "remove":
        inbox.unlink()
    elif change == "add":
        (restored / "Knowledge Base" / "stray.md").write_text("z\n", encoding="utf-8")
    else:
        # Two empty vaults agree on every file, and still prove nothing.
        shutil.rmtree(reference)
        shutil.rmtree(restored)
        reference.mkdir()
        restored.mkdir()
    out = tmp_path / "names"
    out.mkdir()

    result = _digest("compare", _hash(restored, tmp_path / "r.list"), _hash(reference, tmp_path / "f.list"), out)

    assert result.returncode == 3, result.stdout + result.stderr
    # The run log carries counts; the names stay in the private hash directory.
    assert ".md" not in result.stdout
    if listed_in:
        assert (out / listed_in).read_text(encoding="utf-8").count(".md") == 1


@posix_trees
@pytest.mark.parametrize("empty_host", [False, True])
def test_scratch_and_in_place_restores_match_both_backup_roots(tmp_path: Path, empty_host: bool) -> None:
    reference = tmp_path / "reference"
    _vault(reference / "vault")
    (reference / "host").mkdir()
    if not empty_host:
        (reference / "host" / "custody.db").write_bytes(b"committed custody")
    scratch = tmp_path / "scratch"
    in_place = tmp_path / "in-place"
    shutil.copytree(reference, scratch, symlinks=True)
    shutil.copytree(scratch, in_place, symlinks=True)

    for backup_path in _manifests().BACKUP_PATHS:
        name = Path(backup_path).name
        reference_list = _hash(reference / name, tmp_path / f"reference-{name}.list")
        scratch_list = _hash(scratch / name, tmp_path / f"scratch-{name}.list")
        in_place_list = _hash(in_place / name, tmp_path / f"in-place-{name}.list")
        options = ["--allow-empty"] if name == "host" else []
        for restored, expected in ((scratch_list, reference_list), (in_place_list, scratch_list)):
            result = _digest("compare", restored, expected, tmp_path, *options)
            assert result.returncode == 0, result.stdout + result.stderr
        if name == "host" and empty_host:
            assert "restored=0 reference=0 identical=0" in result.stdout


@posix_trees
@pytest.mark.parametrize("change", ["edit", "remove", "add", "retarget"])
def test_unchanged_vault_does_not_hide_changed_host_state(tmp_path: Path, change: str) -> None:
    reference = tmp_path / "reference"
    _vault(reference / "vault")
    (reference / "host").mkdir()
    (reference / "host" / "custody.db").write_bytes(b"committed custody")
    (reference / "host" / "current").symlink_to("custody.db")
    restored = tmp_path / "restored"
    shutil.copytree(reference, restored, symlinks=True)
    if change == "edit":
        (restored / "host" / "custody.db").write_bytes(b"lost custody")
    elif change == "remove":
        (restored / "host" / "custody.db").unlink()
    elif change == "add":
        (restored / "host" / "stray.db").write_bytes(b"extra state")
    else:
        (restored / "host" / "current").unlink()
        (restored / "host" / "current").symlink_to("stray.db")

    vault_result = _digest(
        "compare", _hash(restored / "vault", tmp_path / "r-vault.list"),
        _hash(reference / "vault", tmp_path / "f-vault.list"), tmp_path,
    )
    host_result = _digest(
        "compare", _hash(restored / "host", tmp_path / "r-host.list"),
        _hash(reference / "host", tmp_path / "f-host.list"), tmp_path, "--allow-empty",
    )

    assert vault_result.returncode == 0, vault_result.stderr
    assert host_result.returncode == 3, host_result.stdout + host_result.stderr
    assert "custody.db" not in host_result.stdout and "current" not in host_result.stdout


@posix_trees
@pytest.mark.parametrize("root_kind", ["missing", "symlink"])
def test_missing_or_linked_host_root_cannot_pass_as_empty(tmp_path: Path, root_kind: str) -> None:
    host = tmp_path / "host"
    if root_kind == "symlink":
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "private.db").write_bytes(b"outside backup roots")
        host.symlink_to(outside, target_is_directory=True)

    spellings = [str(host)]
    if root_kind == "symlink":
        spellings.extend((str(host) + "/", str(host) + "/."))
    for root in spellings:
        result = _digest("hash", root)

        assert result.returncode == 1
        assert not result.stdout
        assert "private.db" not in result.stderr


@posix_trees
def test_a_symlink_is_recorded_by_its_target_and_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("not in the vault\n", encoding="utf-8")
    reference = _vault(tmp_path / "reference")
    (reference / "copy.md").write_text("# Plan\n", encoding="utf-8")
    restored = _vault(tmp_path / "restored")
    (restored / "copy.md").symlink_to(restored / "Knowledge Base" / "Projects" / "plan.md")
    (restored / "elsewhere").symlink_to(outside, target_is_directory=True)

    restored_list = _hash(restored, tmp_path / "r.list")
    result = _digest("compare", restored_list, _hash(reference, tmp_path / "f.list"), tmp_path)

    assert result.returncode == 3
    assert "differ=1 only_restored=1" in result.stdout
    assert "secret.md" not in restored_list.read_text(encoding="utf-8")


@posix_trees
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads any directory")
def test_an_unreadable_directory_stops_the_hash(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    locked = vault / "Knowledge Base" / "Projects"
    locked.chmod(0)
    try:
        result = _digest("hash", vault)
    finally:
        locked.chmod(0o700)

    assert result.returncode == 1
    # Only the error class reaches the log, never the path.
    assert result.stderr.strip() == "hash failed: PermissionError"


@posix_trees
@pytest.mark.parametrize("moved", [(), ("vault",), ("vault", "host")])
def test_a_rollback_brings_back_exactly_what_the_cell_held(tmp_path: Path, moved: tuple[str, ...]) -> None:
    # `moved` is how far the move got before the run stopped: not at all,
    # partway, or fully, after which the restore Job wrote part of a vault.
    data = tmp_path / "data"
    _vault(data / "vault")
    (data / "host" / ".cache").mkdir(parents=True)
    (data / "host" / ".cache" / "index").write_bytes(b"derived state")
    (data / "lost+found").mkdir()
    before = _digest("hash", data).stdout
    paths = [data / "vault", data / "host"]

    def volume(action: str, *targets: Path) -> None:
        with VOLUME.open("rb") as script:
            result = subprocess.run(
                ["sh", "-s", action, "0123abcd", *map(str, targets)], stdin=script, capture_output=True, check=False
            )
        assert result.returncode == 0, result.stderr

    if moved:
        volume("move", *(data / name for name in moved))
        if moved == ("vault", "host"):
            (data / "vault").mkdir()
            (data / "vault" / "partial.md").write_text("half a restore\n", encoding="utf-8")

    volume("rollback", *paths)

    assert _digest("hash", data).stdout == before
    assert not list(data.glob(".restore-prior-*"))


def _manifests():
    spec = importlib.util.spec_from_file_location("cloud_restore_manifests", MANIFESTS)
    module = importlib.util.module_from_spec(spec)
    # Its dataclass resolves annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _settings(manifests, job_egress_except: tuple[str, ...]):
    """Two distinct stores, so a test sees which one a restore Job reaches."""
    return manifests.PlatformSettings(
        object_storage_bucket="founder-backups", object_storage_endpoint="https://s3.founder.example",
        cell_data_backup_bucket="cell-data-backups", cell_data_endpoint="https://s3.cell-data.example",
        job_egress_except=job_egress_except,
    )


@pytest.mark.parametrize(("problem", "diagnostic"), [
    (None, None),
    ("claim replaced", "the volume no longer binds the selected claim"),
    ("wrong generation", "set RESTIC_REPOSITORY to the selected cell's repository"),
    ("snapshot missing", "cannot read the full snapshot ID from the selected repository"),
])
def test_restore_preview_requires_a_readable_snapshot_and_current_binding(monkeypatch, capsys, problem, diagnostic):
    manifests = _manifests()
    namespace = f"exo-cell-{CELL_ID}"
    namespace_uid = "0c74ffda-8a33-40f5-897f-45ad7df4a017"
    claim_uid = "99d7c14b-abae-46ae-b10f-6efdb748c63e"
    volume_uid = "c617e3a8-39fd-4aeb-818a-e7d254b4d8df"
    objects = {
        ("namespace", namespace, None): {
            "metadata": {"uid": namespace_uid, "labels": {"exomem.io/cloud-cell": CELL_ID}},
        },
        ("pvc", "cell-data", namespace): {
            "metadata": {"name": "cell-data", "uid": claim_uid},
            "spec": {"volumeName": "test-pv"},
            "status": {"phase": "Bound"},
        },
        ("pv", "test-pv", None): {
            "metadata": {"uid": volume_uid},
            "spec": {
                "claimRef": {"namespace": namespace, "name": "cell-data",
                             "uid": "old" if problem == "claim replaced" else claim_uid},
                "csi": {"driver": "storage.example.test", "volumeHandle": "volume-1"},
            },
        },
    }
    def get(_, kind, name, ns=None):
        if (kind, name, ns) not in objects:
            raise RuntimeError("NotFound")
        return objects[kind, name, ns]

    monkeypatch.setattr(manifests, "_get", get)
    monkeypatch.setattr(manifests, "_find", lambda _, kind, name: objects.get((kind, name, None)))
    actual_generation = 2 if problem == "wrong generation" else 3
    monkeypatch.setenv("RESTIC_REPOSITORY", f"s3:https://backup.example.test/backups/cells/{CELL_ID}/repo-{actual_generation}")
    monkeypatch.delenv("RESTIC_REPOSITORY_FILE", raising=False)

    def read_snapshot(args, **_):
        assert problem in (None, "snapshot missing")
        assert args == ["restic", "--no-lock", "--no-cache", "cat", "snapshot", "a" * 64]
        return subprocess.CompletedProcess(args, int(problem == "snapshot missing"), stdout='{"time": "2026-11-27T02:05:00Z"}')

    monkeypatch.setattr(manifests.subprocess, "run", read_snapshot)
    result = manifests.main([
        "preview", "--kubeconfig", "test-config", "--cell-id", CELL_ID, "--snapshot", "a" * 64,
        "--backup-endpoint", "https://backup.example.test", "--backup-bucket", "backups",
        "--repository-generation", "3",
    ])
    output = capsys.readouterr()
    if diagnostic is not None:
        assert result == 1
        assert output.out == ""
        assert diagnostic in output.err
    else:
        assert result == 0
        assert json.loads(output.out) == {
            "action": "preview", "cell_id": CELL_ID,
            "source": {"endpoint": "https://backup.example.test", "bucket": "backups",
                       "generation": 3, "snapshot_id": "a" * 64, "taken_at": "2026-11-27T02:05:00Z"},
            "destination": {"namespace_uid": namespace_uid, "claim_uid": claim_uid, "volume_uid": volume_uid,
                            "csi_driver": "storage.example.test", "csi_volume_handle": "volume-1"},
        }


def test_a_scratch_restore_never_creates_a_runtime_or_a_cell(tmp_path: Path) -> None:
    manifests = _manifests()
    scratch = f"exo-scratch-{CELL_ID}-0123abcd"

    documents = manifests.scratch_documents(
        cell_id=CELL_ID, scratch=scratch, snapshot=SNAPSHOT, image=IMAGE, storage_gib=10,
        credential={"backup-password": "p", "b2-key-id": "i", "b2-key-secret": "s"},
        settings=_settings(manifests, ("10.0.0.0/8",)),
        started_at="2026-10-09T10:00:00+00:00", storage_class="exomem-cloud-encrypted",
    )

    assert sorted(d["kind"] for d in documents) == [
        "Job", "Namespace", "NetworkPolicy", "NetworkPolicy", "PersistentVolumeClaim", "Secret",
    ]
    namespace = documents[0]
    assert namespace["metadata"]["name"] == scratch
    # cellctl reconciles every namespace labelled as a cell; the scratch one must never be.
    assert "exomem.io/cloud-cell" not in namespace["metadata"]["labels"]
    assert namespace["metadata"]["labels"]["exomem.io/scratch-of"] == CELL_ID
    assert all(d["metadata"]["namespace"] == scratch for d in documents[1:])
    secret = next(d for d in documents if d["kind"] == "Secret")
    assert "cell-token" not in secret["data"]


def test_a_scratch_restore_of_a_custodian_cell_reads_the_copied_custodian_key() -> None:
    # A cell the key custodian provisioned has no key in cell-credentials; its restore Job must
    # read a copy of the custodian's Secret in the scratch namespace, or restic cannot reach B2.
    manifests = _manifests()
    scratch = f"exo-scratch-{CELL_ID}-0123abcd"
    custodian_key = {"type": "Opaque", "metadata": {"name": "cell-object-store-key", "uid": "u-1"},
                     "data": {"keyId": "a2V5", "applicationKey": "c2VjcmV0"}}

    documents = manifests.scratch_documents(
        cell_id=CELL_ID, scratch=scratch, snapshot=SNAPSHOT, image=IMAGE, storage_gib=10,
        credential={"backup-password": "p"},
        settings=_settings(manifests, ("10.0.0.0/8",)),
        started_at="2026-10-09T10:00:00+00:00", storage_class="exomem-cloud-encrypted",
        object_store_key=custodian_key,
    )

    copied = next(d for d in documents if d["kind"] == "Secret" and d["metadata"]["name"] == "cell-object-store-key")
    assert copied["metadata"]["namespace"] == scratch
    assert copied["data"] == custodian_key["data"]
    assert "uid" not in copied["metadata"]
    job = documents[-1]
    assert job["kind"] == "Job"
    env = {e["name"]: e for c in job["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
    assert env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"] == {"name": "cell-object-store-key", "key": "keyId"}
    assert env["AWS_SECRET_ACCESS_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "cell-object-store-key"
    # The custodian's key opens only the locked cell-data bucket, where the cell's snapshots live.
    assert env["RESTIC_REPOSITORY"]["value"] == f"s3:https://s3.cell-data.example/cell-data-backups/cells/{CELL_ID}"


def test_a_scratch_volume_keeps_the_source_class_and_its_passphrase() -> None:
    # A per-cell encrypted class formats a blank volume as plain ext4 without a passphrase,
    # so the scratch copy of a customer's vault must carry the source's passphrase.
    manifests = _manifests()

    documents = manifests.scratch_documents(
        cell_id=CELL_ID, scratch=f"exo-scratch-{CELL_ID}-0123abcd", snapshot=SNAPSHOT, image=IMAGE,
        storage_gib=10, credential={"backup-password": "p", "encryption-passphrase": "vp",
                                    "b2-key-id": "i", "b2-key-secret": "s"},
        settings=_settings(manifests, ("10.0.0.0/8",)),
        started_at="2026-10-09T10:00:00+00:00", storage_class="exomem-cloud-per-cell",
    )

    claim = next(d for d in documents if d["kind"] == "PersistentVolumeClaim")
    assert claim["spec"]["storageClassName"] == "exomem-cloud-per-cell"
    secret = next(d for d in documents if d["kind"] == "Secret")
    assert secret["data"]["encryption-passphrase"] == "dnA="


@pytest.mark.parametrize(("stored_key_id", "key_secret", "repository"), [
    ("stored-id", "cell-credentials", "s3:https://s3.founder.example/founder-backups/cells/"),
    ("", "cell-object-store-key", "s3:https://s3.cell-data.example/cell-data-backups/cells/"),
])
def test_an_in_place_restore_reaches_the_store_its_cell_backs_up_to(stored_key_id, key_secret, repository) -> None:
    # An old cell's stored key opens the founder bucket; a custodian cell's key opens only the
    # locked cell-data bucket. A restore Job with the wrong pair cannot read the cell's snapshots.
    manifests = _manifests()
    statefulset = {"spec": {"replicas": 0, "template": {"spec": {"containers": [{"name": "exomem", "image": IMAGE}]}}}}

    job = manifests.in_place_job(
        cell_id=CELL_ID, namespace=f"exo-cell-{CELL_ID}", statefulset=statefulset, snapshot=SNAPSHOT,
        settings=_settings(manifests, ()), started_at="2026-10-09T10:00:00+00:00", stored_key_id=stored_key_id,
    )

    env = {e["name"]: e for c in job["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
    assert env["RESTIC_REPOSITORY"]["value"] == repository + CELL_ID
    assert env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == key_secret


def _cellctl_deployment(**env: str) -> dict:
    base = {
        "CELLCTL_B2_BUCKET_NAME": "founder-backups", "CELLCTL_B2_ENDPOINT": "https://s3.founder.example",
        "CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME": "cell-data-backups",
        "CELLCTL_CELL_DATA_ENDPOINT": "https://s3.cell-data.example", "CELLCTL_JOB_EGRESS_EXCEPT": "10.0.0.0/8",
    }
    container = {"env": [{"name": name, "value": value} for name, value in {**base, **env}.items()]}
    return {"spec": {"template": {"spec": {"containers": [container]}}}}


@pytest.mark.parametrize(("env", "closed"), [({"CELLCTL_ENFORCE_POD_TEMPLATES": "true"}, True), ({}, False)])
def test_the_restore_jobs_render_as_the_live_cellctl_renders_its_own(env, closed) -> None:
    # The hourly retention floor admits a credential-holding Job only with cellctl's closed command. A restore Job that
    # keeps the shell fallback is refused, and the operator's restore stops. The live cellctl's setting decides.
    manifests = _manifests()
    settings = manifests.platform_settings(_cellctl_deployment(**env))
    statefulset = {"spec": {"replicas": 0, "template": {"spec": {"containers": [{"name": "exomem", "image": IMAGE}]}}}}
    scratch = manifests.scratch_documents(
        cell_id=CELL_ID, scratch=f"exo-scratch-{CELL_ID}-0123abcd", snapshot=SNAPSHOT, image=IMAGE, storage_gib=10,
        credential={"backup-password": "p", "b2-key-id": "i", "b2-key-secret": "s"}, settings=settings,
        started_at="2026-10-09T10:00:00+00:00", storage_class="exomem-cloud-encrypted",
    )[-1]
    in_place = manifests.in_place_job(
        cell_id=CELL_ID, namespace=f"exo-cell-{CELL_ID}", statefulset=statefulset, snapshot=SNAPSHOT,
        settings=settings, started_at="2026-10-09T10:00:00+00:00",
    )

    assert settings.enforce_pod_templates is closed
    for job in (scratch, in_place):
        script = job["spec"]["template"]["spec"]["containers"][0]["command"][2]
        assert ("python3 -c" not in script) is closed


@pytest.mark.parametrize("namespace", [f"exo-cell-{CELL_ID}", f"evm-cell-{CELL_ID}"])
def test_the_in_place_restore_and_its_helper_run_where_the_cell_runs(namespace: str) -> None:
    manifests = _manifests()
    placement = {
        "nodeSelector": {"exomem.io/dedicated-cell": CELL_ID},
        "tolerations": [{"key": "exomem.io/dedicated-cell", "operator": "Equal", "value": CELL_ID,
                         "effect": "NoSchedule"}],
    }
    statefulset = {"spec": {"replicas": 0, "template": {"spec": {
        **placement,
        "containers": [{"name": "exomem", "image": IMAGE}],
    }}}}

    job = manifests.in_place_job(
        cell_id=CELL_ID, namespace=namespace, statefulset=statefulset, snapshot=SNAPSHOT,
        settings=_settings(manifests, ()),
        started_at="2026-10-09T10:00:00+00:00",
    )

    helper = manifests.helper_pod(cell_id=CELL_ID, namespace=namespace, statefulset=statefulset, name="cell-restore-helper")
    verify = manifests.helper_pod(
        cell_id=CELL_ID, namespace=namespace, statefulset=statefulset, name="restore-verify",
        scratch=f"exo-scratch-{CELL_ID}-0123abcd"
    )

    pod = job["spec"]["template"]["spec"]
    assert job["metadata"]["namespace"] == helper["metadata"]["namespace"] == namespace
    assert verify["metadata"]["namespace"] == f"exo-scratch-{CELL_ID}-0123abcd"
    assert pod["containers"][0]["image"] == helper["spec"]["containers"][0]["image"] == IMAGE
    # Without them, a dedicated or shared-profile cell's Job waits Pending while
    # the cell is down, and its helper moves the volume to another node.
    for spec in (pod, helper["spec"]):
        assert spec["nodeSelector"] == placement["nodeSelector"]
        assert spec["tolerations"] == placement["tolerations"]
    # The scratch verify pod follows the unplaced scratch Job, off the live cell's node.
    assert "nodeSelector" not in verify["spec"] and "tolerations" not in verify["spec"]
    assert verify["spec"]["volumes"][0]["persistentVolumeClaim"]["readOnly"] is True


def test_the_restore_renderers_refuse_a_namespace_outside_the_cells_names() -> None:
    manifests = _manifests()
    statefulset = {"spec": {"replicas": 0, "template": {"spec": {"containers": [{"name": "exomem", "image": IMAGE}]}}}}
    settings = _settings(manifests, ())
    request = {"snapshot": SNAPSHOT, "path": "a/b", "kind": "file", "sha256": "f" * 64}

    with pytest.raises(ValueError, match="one of the cell's names"):
        manifests.in_place_job(
            cell_id=CELL_ID, namespace="exo-scratch-" + CELL_ID, statefulset=statefulset, snapshot=SNAPSHOT,
            settings=settings, started_at="2026-10-09T10:00:00+00:00",
        )
    with pytest.raises(ValueError, match="one of the cell's names"):
        manifests.helper_pod(
            cell_id=CELL_ID, namespace="exo-scratch-" + CELL_ID, statefulset=statefulset, name="cell-restore-helper",
        )
    with pytest.raises(ValueError, match="one of the cell's names"):
        manifests.original_offer_documents(
            cell_id=CELL_ID, namespace="exo-scratch-" + CELL_ID, statefulset=statefulset, settings=settings,
            request=request,
        )


def _offer_documents(
    manifests, *, stored_key_id: str = "", statefulset: dict | None = None, namespace: str = f"exo-cell-{CELL_ID}",
):
    statefulset = statefulset or {"spec": {"replicas": 1, "template": {"spec": {
        "containers": [{"name": "exomem", "image": IMAGE}]}}}}
    request = {"snapshot": SNAPSHOT, "path": "Knowledge Base/Evidence/Field/photo.bin", "kind": "file",
               "sha256": "f" * 64, "not_before": "1970-01-01T00:00:00+00:00"}
    return request, manifests.original_offer_documents(
        cell_id=CELL_ID, namespace=namespace, statefulset=statefulset, settings=_settings(manifests, ()), request=request,
        stored_key_id=stored_key_id,
    )


@pytest.mark.parametrize("namespace", [f"exo-cell-{CELL_ID}", f"evm-cell-{CELL_ID}"])
def test_the_offer_job_mounts_only_the_host_root_and_carries_the_request_in_a_secret(namespace: str) -> None:
    # Catches an offer Job that can write the vault, or whose spec or log would name the original's path.
    manifests = _manifests()
    from cellctl import manifests as cell_manifests

    request, [secret, job] = _offer_documents(manifests, namespace=namespace)
    assert secret["metadata"]["namespace"] == job["metadata"]["namespace"] == namespace

    pod = job["spec"]["template"]["spec"]
    container = pod["containers"][0]
    mounts = {mount["name"]: mount for mount in container["volumeMounts"]}
    assert mounts["data"] == {"name": "data", "mountPath": "/data/host", "subPath": "host"}
    assert "/data/vault" not in json.dumps(job) and "/data/scratch" not in json.dumps(job)
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["data"]["persistentVolumeClaim"] == {"claimName": "cell-data", "readOnly": False}
    # A host-only mount has no /data/scratch, so restic's cache and temporary files go to emptyDir volumes.
    env = {entry["name"]: entry.get("value") for entry in container["env"]}
    assert env["RESTIC_CACHE_DIR"] == mounts["cache"]["mountPath"] and "emptyDir" in volumes["cache"]
    assert env["TMPDIR"] == mounts["tmp"]["mountPath"] and "emptyDir" in volumes["tmp"]
    assert volumes["request"]["secret"]["secretName"] == secret["metadata"]["name"]
    assert mounts["request"]["mountPath"] == cell_manifests.ORIGINAL_OFFER_REQUEST_DIR and mounts["request"]["readOnly"]
    assert set(secret["stringData"]) == set(cell_manifests.ORIGINAL_OFFER_REQUEST_FIELDS)
    assert request["path"] not in json.dumps(job)
    # Only the host root is writable, and only the offer's own command runs.
    assert container["command"][-2:] == ["exomem", "cell-original-offer"]


def test_the_offer_job_runs_beside_the_serving_pod_on_its_placement_and_gets_job_egress() -> None:
    # Catches an offer Job that cannot share the claim's node, or that the cell's egress policy leaves without a route
    # to the backup repository.
    manifests = _manifests()
    from cellctl import manifests as cell_manifests

    placement = {
        "nodeSelector": {"exomem.io/dedicated-cell": CELL_ID},
        "tolerations": [{"key": "exomem.io/dedicated-cell", "operator": "Equal", "value": CELL_ID,
                         "effect": "NoSchedule"}],
    }
    statefulset = {"spec": {"replicas": 1, "template": {"spec": {
        **placement, "containers": [{"name": "exomem", "image": IMAGE}]}}}}

    _, [_, job] = _offer_documents(manifests, statefulset=statefulset)

    pod = job["spec"]["template"]["spec"]
    assert pod["affinity"] == cell_manifests._beside_serving_pod()
    assert pod["nodeSelector"] == placement["nodeSelector"] and pod["tolerations"] == placement["tolerations"]
    assert job["metadata"]["labels"][cell_manifests.JOB_KIND_LABEL] == cell_manifests.JOB_KIND_ORIGINAL_OFFER
    assert job["spec"]["template"]["metadata"]["labels"][cell_manifests.JOB_KIND_LABEL] == "original-offer"
    assert cell_manifests.JOB_KIND_ORIGINAL_OFFER not in cell_manifests.NO_PUBLIC_EGRESS_JOB_KINDS
    assert job["spec"]["backoffLimit"] == 0 and job["spec"]["activeDeadlineSeconds"] == 3600


@pytest.mark.parametrize(("stored_key_id", "repository"), [
    ("stored-id", "s3:https://s3.founder.example/founder-backups/cells/"),
    ("", "s3:https://s3.cell-data.example/cell-data-backups/cells/"),
])
def test_the_offer_job_reaches_the_store_its_cell_backs_up_to(stored_key_id, repository) -> None:
    manifests = _manifests()

    _, [_, job] = _offer_documents(manifests, stored_key_id=stored_key_id)

    env = {entry["name"]: entry.get("value") for entry in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["RESTIC_REPOSITORY"] == repository + CELL_ID
    assert env["EXOMEM_CLOUD_CELL_ID"] == CELL_ID


def test_the_offer_protocol_names_match_the_command_that_reads_them() -> None:
    # cellctl cannot import the cell, so a renamed Secret key or mount directory would fail only in a cluster run.
    # Loading the script puts cellctl on the path; the import must come after it.
    manifests = _manifests()
    from cellctl import manifests as cell_manifests

    from evermatter import cell_original_offer

    assert cell_manifests.ORIGINAL_OFFER_REQUEST_FIELDS == cell_original_offer.REQUEST_FIELDS
    assert Path(cell_manifests.ORIGINAL_OFFER_REQUEST_DIR) == cell_original_offer.REQUEST_DIR
    assert manifests.OFFER_KINDS == cell_original_offer.OFFERED_KINDS


@pytest.mark.parametrize(("change", "message"), [
    ({"OFFER_KIND": "text"}, "OFFER_KIND"),
    ({"OFFER_SNAPSHOT": "latest"}, "OFFER_SNAPSHOT"),
    ({"OFFER_SHA256": "ABC"}, "OFFER_SHA256"),
    ({"OFFER_PATH": ""}, "OFFER_PATH"),
    ({"OFFER_NOT_BEFORE": ""}, "OFFER_NOT_BEFORE"),
])
def test_an_offer_request_that_the_cell_could_not_serve_is_refused_before_anything_is_applied(
        monkeypatch, change, message) -> None:
    manifests = _manifests()
    for name, value in {"OFFER_SNAPSHOT": SNAPSHOT, "OFFER_PATH": "a/b", "OFFER_KIND": "file",
                        "OFFER_SHA256": "f" * 64, "OFFER_NOT_BEFORE": "1970-01-01T00:00:00+00:00", **change}.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=message):
        manifests.offer_request_variables()


@pytest.mark.parametrize("writable_pod", [False, True])
def test_in_place_restore_guards_distinguish_the_read_only_verifier(monkeypatch, capsys, writable_pod) -> None:
    manifests = _manifests()
    from cellctl.manifests import render_restic_verify_job

    statefulset = {"metadata": {"uid": "statefulset-uid"}, "spec": {"replicas": 0, "template": {"spec": {
        "containers": [{"name": "exomem", "image": IMAGE}],
    }}}}
    # A verifier admitted before an image rollback still uses its already pinned image.
    verifier_image = IMAGE.rpartition(":")[0] + ":" + "b" * 64
    spec = manifests.CellManifestSpec(cell_id=CELL_ID, image=verifier_image, replicas=1, read_only=False)
    job = render_restic_verify_job(
        spec, bucket_name="bucket", endpoint="https://s3.example.test", attempt_id="fixture-attempt",
        part=1, total=24, download_kib_per_second=8192, deadline_seconds=300, start_before=1_800_000_000,
        statefulset_uid="statefulset-uid",
    )
    job["metadata"]["uid"] = "job-uid"
    job["status"] = {"active": 1}
    template = job["spec"]["template"]
    name = job["metadata"]["name"]
    pod = {"metadata": {"name": name + "-test", "labels": {**template["metadata"]["labels"],
            "batch.kubernetes.io/job-name": name, "batch.kubernetes.io/controller-uid": "job-uid"},
            "ownerReferences": [{"apiVersion": "batch/v1", "kind": "Job", "name": name,
                                 "uid": "job-uid", "controller": True} ]},
           "spec": {**template["spec"], "volumes": list(template["spec"]["volumes"])}, "status": {"phase": "Running"}}
    if writable_pod:
        pod["spec"]["volumes"].append({"name": "data", "persistentVolumeClaim": {"claimName": "cell-data"}})
    workloads = {"jobs": [job], "pods": [pod]}
    monkeypatch.setattr(manifests, "_kubectl", lambda _context, *args, **_kw: json.dumps({"items": workloads[args[3]]}))
    monkeypatch.setattr(manifests, "_check_cell_namespace", lambda _context, cell: f"exo-cell-{cell}")
    monkeypatch.setattr(manifests, "_get", lambda _context, kind, *_rest: {"data": {}} if kind == "secret" else statefulset)
    monkeypatch.setattr(manifests, "_cellctl", lambda _context: {"spec": {"replicas": 0}})
    monkeypatch.setattr(manifests, "platform_settings", lambda _deployment: _settings(manifests, ()))
    applied = []
    monkeypatch.setattr(manifests, "_apply", lambda _context, document, _manager: applied.append(document))

    if writable_pod:
        assert manifests.main(["idle", "--kubeconfig", "fixture", "--cell-id", CELL_ID]) == 1
        with pytest.raises(ValueError, match="a pod still runs"):
            manifests.apply_in_place("fixture", CELL_ID, SNAPSHOT, "restore-manager")
        assert not applied
    else:
        assert manifests.main(["idle", "--kubeconfig", "fixture", "--cell-id", CELL_ID]) == 0
        manifests.apply_in_place("fixture", CELL_ID, SNAPSHOT, "restore-manager")
        assert applied[0]["metadata"]["labels"][manifests.JOB_KIND_LABEL] == manifests.JOB_KIND_RESTORE

    # The shell treats an orphan the same way once the Job and owner reference are gone.
    workloads["jobs"] = []
    pod["metadata"].pop("ownerReferences")
    capsys.readouterr()
    assert manifests.main(["running-pods", "--kubeconfig", "fixture", "--cell-id", CELL_ID]) == 0
    assert capsys.readouterr().out.splitlines() == ([pod["metadata"]["name"]] if writable_pod else [])


def test_verifier_statefulset_lookup_has_both_request_and_subprocess_deadlines(monkeypatch, capsys) -> None:
    manifests = _manifests()
    pod = {"metadata": {"name": "fixture-pod", "labels": {manifests.JOB_KIND_LABEL: manifests.JOB_KIND_RESTIC_VERIFY}},
           "status": {"phase": "Running"}}
    monkeypatch.setattr(manifests, "_list_workloads", lambda *_args: [pod])
    monkeypatch.setattr(manifests, "_check_cell_namespace", lambda _kubeconfig, cell_id: f"exo-cell-{cell_id}")

    def timed_out(command, *, timeout, **_kw):
        assert command[-6:] == ["get", "statefulset", "cell", "-o", "json", "--request-timeout=10s"]
        assert timeout == 12
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(manifests.subprocess, "run", timed_out)

    assert manifests.main(["running-pods", "--kubeconfig", "fixture", "--cell-id", CELL_ID]) == 1
    assert "timed out" in capsys.readouterr().err


# 2026-11-27T02:05:00Z, the snapshot time the drill judges by.
SNAPSHOT_NS = 1_795_745_100 * 10**9


def _reference_list(root: Path, out: Path, *, changed_since: tuple[str, ...] = ()) -> Path:
    """A `hash --ctime` list as the drill captures it, with each ctime placed before the snapshot's time,
    or after it for `changed_since`. A file's real ctime cannot be set back, so the test sets it."""
    result = _digest("hash", "--ctime", root)
    assert result.returncode == 0, result.stderr
    lines = []
    for line in result.stdout.splitlines():
        digest, name, _ = json.loads(line)
        lines.append(json.dumps([digest, name, SNAPSHOT_NS + 1 if name in changed_since else SNAPSHOT_NS - 1]))
    out.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return out


def _judge(
    tmp_path: Path, restored: Path, reference: Path, *, root: str = "/data/vault",
    changed_since: tuple[str, ...] = (), excludes: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess[str], Path]:
    out = tmp_path / "judged"
    out.mkdir(exist_ok=True)
    patterns = [argument for pattern in excludes for argument in ("--exclude", pattern)]
    result = _digest(
        "judge", _hash(restored, tmp_path / "r.list"),
        _reference_list(reference, tmp_path / "f.list", changed_since=changed_since),
        SNAPSHOT_NS, out, "--root", root, *patterns,
    )
    return result, out


@posix_trees
def test_a_cell_that_moved_on_after_the_backup_still_passes(tmp_path: Path) -> None:
    # The drill failed on a serving cell: it wrote lock files and rewrote indexes after the snapshot.
    restored = tmp_path / "restored"
    (restored / "state").mkdir(parents=True)
    (restored / "custody.db").write_bytes(b"committed custody")
    (restored / "state" / "index.sqlite").write_bytes(b"index at the backup")
    (restored / "scratch.tmp").write_bytes(b"deleted later")
    reference = tmp_path / "reference"
    shutil.copytree(restored, reference)
    (reference / "state" / "index.sqlite").write_bytes(b"index after a restart")
    (reference / "state" / "a.lock").write_bytes(b"")
    (reference / "state" / "b.lock").write_bytes(b"")
    (reference / "scratch.tmp").unlink()

    result, out = _judge(
        tmp_path, restored, reference, root="/data/host",
        changed_since=("state/index.sqlite", "state/a.lock", "state/b.lock"),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "judged=1 changed_since=3 removed_since=1 moved_since=0 excluded=0 missing=0 differ=0"
    assert "lock" not in result.stdout
    assert (out / "changed_since.txt").read_text(encoding="utf-8").count("lock") == 2
    assert (out / "removed_since.txt").read_text(encoding="utf-8").count("scratch.tmp") == 1


@posix_trees
@pytest.mark.parametrize(
    ("change", "listed_in", "counts"),
    [("remove", "missing.txt", "missing=1 differ=0"), ("edit", "differ.txt", "missing=0 differ=1")],
)
def test_an_unchanged_file_the_backup_lost_or_altered_fails(
    tmp_path: Path, change: str, listed_in: str, counts: str
) -> None:
    reference = _vault(tmp_path / "reference")
    restored = tmp_path / "restored"
    shutil.copytree(reference, restored)
    inbox = restored / "Knowledge Base" / "inbox.md"
    if change == "remove":
        inbox.unlink()
    else:
        inbox.write_text("second\n", encoding="utf-8")
    # A later change elsewhere must not hide the loss.
    (reference / "attachments" / "scan.pdf").write_bytes(b"rewritten after the backup")

    result, out = _judge(tmp_path, restored, reference, changed_since=("attachments/scan.pdf",))

    assert result.returncode == 3, result.stdout + result.stderr
    assert result.stdout.strip() == f"judged=2 changed_since=1 removed_since=0 moved_since=0 excluded=0 {counts}"
    assert "inbox" not in result.stdout
    assert (out / listed_in).read_text(encoding="utf-8").count("inbox.md") == 1


@posix_trees
def test_a_file_the_backup_excludes_is_reported_and_never_judged(tmp_path: Path) -> None:
    # The backup never stores its staged search indexes, so the restore lacks them and the reference has them.
    reference = tmp_path / "reference"
    state = reference / ".local" / "state" / "exomem" / "state" / "0123"
    state.mkdir(parents=True)
    (state / ".lexical-staged-1.sqlite-wal").write_bytes(b"staged index")
    (reference / "custody.db").write_bytes(b"committed custody")
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / "custody.db").write_bytes(b"committed custody")

    result, out = _judge(
        tmp_path, restored, reference, root="/data/host", excludes=_manifests().STATE_BACKUP_EXCLUDES
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "judged=1 changed_since=0 removed_since=0 moved_since=0 excluded=1 missing=0 differ=0"
    assert (out / "excluded.txt").read_text(encoding="utf-8").count("lexical-staged") == 1


@posix_trees
@pytest.mark.parametrize(
    ("root", "lost"),
    [
        # restic's `*` stays inside one directory, so a file one level deeper is backed up.
        ("/data/host", ".local/state/exomem/state/0123/deeper/.lexical-staged-1.sqlite"),
        # A pattern of the host root says nothing about a vault file with the same relative path.
        ("/data/vault", ".local/state/exomem/state/0123/.lexical-staged-1.sqlite"),
    ],
)
def test_an_exclude_pattern_shields_only_what_restic_would_skip(tmp_path: Path, root: str, lost: str) -> None:
    reference = tmp_path / "reference"
    (reference / lost).parent.mkdir(parents=True)
    (reference / lost).write_bytes(b"a file the backup stored")
    (reference / "kept.md").write_bytes(b"kept")
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / "kept.md").write_bytes(b"kept")

    result, _ = _judge(tmp_path, restored, reference, root=root, excludes=_manifests().STATE_BACKUP_EXCLUDES)

    assert result.returncode == 3, result.stdout + result.stderr
    assert "missing=1" in result.stdout and "excluded=0" in result.stdout


@posix_trees
def test_a_vault_whose_every_file_changed_after_the_backup_is_inconclusive(tmp_path: Path) -> None:
    # A recursive ownership change moves every ctime; judging nothing must not read as a pass.
    reference = _vault(tmp_path / "reference")
    restored = tmp_path / "restored"
    shutil.copytree(reference, restored)

    result, _ = _judge(
        tmp_path, restored, reference,
        changed_since=("Knowledge Base/Projects/plan.md", "Knowledge Base/inbox.md", "attachments/scan.pdf"),
    )

    assert result.returncode == 4, result.stdout + result.stderr
    assert result.stdout.strip() == "judged=0 changed_since=3 removed_since=0 moved_since=0 excluded=0 missing=0 differ=0"


@posix_trees
def test_a_directory_renamed_after_the_backup_is_reported_as_moved_not_lost(tmp_path: Path) -> None:
    # A rename moves the directory's ctime, not its files': each file keeps an old ctime at its new path.
    restored = tmp_path / "restored"
    (restored / "Projects" / "alpha").mkdir(parents=True)
    (restored / "Projects" / "alpha" / "plan.md").write_text("# Plan\n", encoding="utf-8")
    (restored / "Projects" / "alpha" / "notes.md").write_text("notes\n", encoding="utf-8")
    (restored / "inbox.md").write_text("first\n", encoding="utf-8")
    reference = tmp_path / "reference"
    shutil.copytree(restored, reference)
    (reference / "Projects" / "alpha").rename(reference / "Projects" / "beta")

    result, out = _judge(tmp_path, restored, reference)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "judged=3 changed_since=0 removed_since=0 moved_since=2 excluded=0 missing=0 differ=0"
    moved = [json.loads(line) for line in (out / "moved_since.txt").read_text(encoding="utf-8").splitlines()]
    assert moved == [
        ["Projects/alpha/notes.md", "Projects/beta/notes.md"],
        ["Projects/alpha/plan.md", "Projects/beta/plan.md"],
    ]


@posix_trees
@pytest.mark.parametrize(
    ("reference_files", "restored_files", "counts"),
    [
        # Same file name, other content: the restore does not hold the file the reference holds.
        (
            {"a/plan.md": "# Plan\n"}, {"c/plan.md": "# Another plan\n"},
            "judged=1 changed_since=0 removed_since=1 moved_since=0 excluded=0 missing=1 differ=0",
        ),
        # One removed twin cannot stand in for two lost files of the same content and name.
        (
            {"a/.keep": "", "b/.keep": ""}, {"c/.keep": ""},
            "judged=2 changed_since=0 removed_since=0 moved_since=1 excluded=0 missing=1 differ=0",
        ),
    ],
)
def test_a_lost_file_without_its_own_removed_twin_still_fails(
    tmp_path: Path, reference_files: dict[str, str], restored_files: dict[str, str], counts: str
) -> None:
    for root, files in ((tmp_path / "reference", reference_files), (tmp_path / "restored", restored_files)):
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")

    result, _ = _judge(tmp_path, tmp_path / "restored", tmp_path / "reference")

    assert result.returncode == 3, result.stdout + result.stderr
    assert result.stdout.strip() == counts


@posix_trees
@pytest.mark.parametrize("pattern", ["/data/host/state/*/**/x", "/data/host/state/[ab]/x", "/data/host/state/\\*/x"])
def test_an_exclude_pattern_that_fnmatch_cannot_read_as_restic_does_ends_the_run_with_one(
    tmp_path: Path, pattern: str
) -> None:
    # A class, an escape or `**` would be matched differently here than by restic, so the drill must not guess.
    vault = _vault(tmp_path / "vault")
    restored_list = _hash(vault, tmp_path / "r.list")
    reference_list = _reference_list(vault, tmp_path / "f.list")

    result = _digest(
        "judge", restored_list, reference_list, SNAPSHOT_NS, tmp_path, "--root", "/data/host", "--exclude", pattern
    )

    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr.strip() == "judge failed: ValueError"


@posix_trees
@pytest.mark.parametrize("breakage", ["missing", "no-ctime"])
def test_a_list_that_judge_cannot_read_ends_the_run_with_one(tmp_path: Path, breakage: str) -> None:
    vault = _vault(tmp_path / "vault")
    restored_list = _hash(vault, tmp_path / "r.list")
    # A plain list is what a capture without --ctime would leave.
    reference_list = tmp_path / "absent.list" if breakage == "missing" else _hash(vault, tmp_path / "f.list")

    result = _digest("judge", restored_list, reference_list, SNAPSHOT_NS, tmp_path, "--root", "/data/vault")

    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr.strip() in {"judge failed: FileNotFoundError", "judge failed: ValueError"}


@posix_trees
def test_hash_ctime_records_each_entrys_own_change_time(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    target = root / "target.md"
    target.write_text("a", encoding="utf-8")
    (root / "link.md").symlink_to("target.md")
    time.sleep(0.05)  # the kernel's ctime clock is coarse; the rewrite must land on a later tick
    target.write_text("b", encoding="utf-8")

    result = _digest("hash", "--ctime", root)

    times = {name: ctime for _, name, ctime in map(json.loads, result.stdout.splitlines())}
    assert times["target.md"] == target.stat().st_ctime_ns
    # A link carries its own ctime, never its target's.
    assert times["link.md"] == (root / "link.md").lstat().st_ctime_ns != target.stat().st_ctime_ns


def test_exclude_patterns_print_cellctls_own_list(capsys) -> None:
    # Loading the script puts cellctl on the path; the import must come after it.
    manifests = _manifests()
    from cellctl.manifests import STATE_BACKUP_EXCLUDES

    assert manifests.main(["exclude-patterns"]) == 0

    assert capsys.readouterr().out.splitlines() == list(STATE_BACKUP_EXCLUDES)


RESTORE_LOG = (
    "repository 0123abcd opened (version 2, compression level auto)\n"
    "restoring snapshot 3a5f1b0c of [/data/vault /data/host] at {moment} by root@cell to /\n"
    "Summary: Restored 12 files/dirs (1.000 MiB) in 0:01\n"
)


@pytest.mark.parametrize("moment", ["2026-11-27 02:05:00.999999999 +0000 UTC", "2026-11-27 04:05:00 +0200 CEST"])
def test_the_cutoff_is_the_snapshot_time_truncated_down_to_the_second(moment: str) -> None:
    # A cutoff rounded up past the snapshot would judge entries the cell wrote after the backup.
    result = subprocess.run(
        [sys.executable, "-I", str(DIGEST), "cutoff"], input=RESTORE_LOG.format(moment=moment),
        capture_output=True, text=True, check=False,
    )

    assert result.stdout.strip() == str(SNAPSHOT_NS)


@pytest.mark.parametrize(
    "log", ["repository opened\nSummary: Restored 12 files/dirs\n", RESTORE_LOG.format(moment="last Tuesday")]
)
def test_a_restore_log_without_a_snapshot_time_has_no_cutoff(log: str) -> None:
    result = subprocess.run(
        [sys.executable, "-I", str(DIGEST), "cutoff"], input=log, capture_output=True, text=True, check=False
    )

    assert result.returncode == 1
    assert not result.stdout


def _restore_shell(tmp_path: Path, body: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run `body` in bash with cloud_restore.sh sourced, so its own functions run as the drill runs them."""
    return subprocess.run(
        ["bash", "-c", f'source "$1"\n{body}', "bash", str(RESTORE), str(tmp_path)],
        capture_output=True, text=True, check=False, env={**os.environ, **env},
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="the restore script is bash")
@pytest.mark.parametrize(
    ("vault_code", "host_code", "verdict"),
    [
        (0, 0, "pass"),
        (0, 4, "pass"),  # a host root may hold only what the cell rewrote since
        (4, 0, "inconclusive"),
        (4, 3, "fail"),
        (3, 0, "fail"),
        (1, 0, "fail"),  # judge could not run: never a pass
        (0, 9, "fail"),  # a code judge does not return
    ],
)
def test_each_judge_exit_code_maps_to_one_drill_verdict(
    tmp_path: Path, vault_code: int, host_code: int, verdict: str
) -> None:
    result = _restore_shell(
        tmp_path,
        """
BACKUP_PATHS=(/data/vault /data/host) HASH_DIR=$2 CUTOFF_NS=1
py() {
  case "$2" in
    exclude-patterns) echo /data/host/x ;;
    judge) case "$*" in *"--root /data/vault"*) return "$VAULT_CODE" ;; *) return "$HOST_CODE" ;; esac ;;
  esac
}
judge_roots > /dev/null
echo "$VERDICT"
""",
        VAULT_CODE=str(vault_code), HOST_CODE=str(host_code),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == verdict


@posix_trees
@pytest.mark.skipif(shutil.which("bash") is None, reason="the restore script is bash")
def test_the_drill_logs_a_count_line_and_verdict_for_each_root_through_the_real_judge(tmp_path: Path) -> None:
    # The shell's call into judge and the log lines that the runbook shows.
    snapshot, reference = tmp_path / "snapshot", tmp_path / "reference"
    _vault(snapshot / "vault")
    (snapshot / "host").mkdir()
    (snapshot / "host" / "custody.db").write_bytes(b"committed custody")
    shutil.copytree(snapshot, reference)
    (reference / "host" / "a.lock").write_bytes(b"")
    hashes = tmp_path / "hashes"
    hashes.mkdir()
    for name in ("vault", "host"):
        _hash(snapshot / name, hashes / f"snapshot-{name}.hashes")
        _reference_list(reference / name, hashes / f"reference-{name}.hashes", changed_since=("a.lock",))

    result = _restore_shell(
        hashes, 'BACKUP_PATHS=(/data/vault /data/host) HASH_DIR=$2 CUTOFF_NS="$CUTOFF"\njudge_roots\necho "$VERDICT"',
        CUTOFF=str(SNAPSHOT_NS),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "== judge /data/vault",
        "judged=3 changed_since=0 removed_since=0 moved_since=0 excluded=0 missing=0 differ=0",
        "/data/vault verdict=pass judge_exit=0",
        "== judge /data/host",
        "judged=1 changed_since=1 removed_since=0 moved_since=0 excluded=0 missing=0 differ=0",
        "/data/host verdict=pass judge_exit=0",
        "pass",
    ]


@pytest.mark.skipif(shutil.which("bash") is None, reason="the restore script is bash")
@pytest.mark.parametrize("has_time", [True, False])
def test_the_drill_reads_the_cutoff_from_the_restore_log_and_fails_without_one(
    tmp_path: Path, has_time: bool
) -> None:
    log = tmp_path / "restore.log"
    log.write_text(
        RESTORE_LOG.format(moment="2026-11-27 02:05:00.5 +0000 UTC") if has_time else "repository opened\n",
        encoding="utf-8",
    )

    result = _restore_shell(
        tmp_path, 'SCRATCH=scratch; admin() { cat "$LOG"; }\nread_snapshot_cutoff job\necho "$CUTOFF_NS"', LOG=str(log)
    )

    if has_time:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == ["snapshot time 2026-11-27T02:05:00Z", str(SNAPSHOT_NS)]
    else:
        assert result.returncode == 1
        assert not result.stdout
        assert "no snapshot time" in result.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="the restore script is bash")
@pytest.mark.parametrize(("removed_at", "allowed"), [("2026-11-27T02:05:00Z", True), ("2026-11-27T02:05:01Z", False)])
def test_a_restore_of_a_snapshot_from_before_a_removal_stops(tmp_path: Path, removed_at: str, allowed: bool) -> None:
    """The failure: an in-place restore brings back an item that its owner had removed for good."""
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"number": 1, "rows": 1, "cases": [
        {"case_id": "a-case", "cell_id": CELL_ID, "state": "closed", "clean_snapshot_at": removed_at}]}), encoding="utf-8")

    result = _restore_shell(
        tmp_path, f'CELL_ID={CELL_ID} CUTOFF_NS={SNAPSHOT_NS}\ncheck_removals "$2/cases.json"\necho went on')

    assert ("went on" in result.stdout) is allowed, result.stderr
    assert (result.returncode == 0) is allowed


@pytest.mark.skipif(shutil.which("bash") is None, reason="the restore script is bash")
@pytest.mark.parametrize(("answer", "allowed"), [("k7m2-q9x4=none", True), ("k7m2-q9x4=the letter", False), ("none", False)])
def test_a_restore_without_a_record_needs_the_word_of_the_account_holder(tmp_path: Path, answer: str, allowed: bool) -> None:
    """The failure: both records are lost, and the account can never be restored, or it is restored without asking."""
    result = _restore_shell(
        tmp_path, f'CELL_ID={CELL_ID} CUTOFF_NS={SNAPSHOT_NS} PGHOST="$2/no-database"; export PGHOST\n'
        f'check_arguments restore {CELL_ID} {"a" * 64} "answer:{answer}"\ncheck_removals "answer:{answer}"\necho went on')

    assert ("went on" in result.stdout) is allowed, result.stderr
    assert (result.returncode == 0) is allowed


# A wait that outlasts the opening lets the reaper delete every pod of a namespace that the opening
# named: during the in-place restore that is the Job's pod while it writes the tenant's volume, and
# during the start it is the starting cell. The waits run on a fake clock: `sleep` and a blocking
# rollout status advance it, the mint records when the newest binding lapses, and every poll checks
# that a binding is still live.
WAIT_FAKES = """
CELL_ID=abcdefghijklmnop MODE=restore NS=exo-cell-$CELL_ID SCRATCH=exo-scratch-$CELL_ID-0a0b0c0d
BG_DIR=$2/opening BG_LAPSES=0 BG_BOUND=0 FAKE=$2
now() { cat "$FAKE/clock"; }
advance() { echo $(($(now) + $1)) > "$FAKE/clock"; }
date() { if [ "$*" = "-u +%s" ]; then now; else command date "$@"; fi; }
sleep() { advance "$1"; }
reaped() { [ "$(now)" -lt "$(cat "$FAKE/lapses")" ] || echo "reaped at $(now)" >> "$FAKE/reaped"; }
# The mint, as cloud_break_glass.sh reports it: the bound is 55 minutes.
break_glass_mint() {
  echo "opening=$(now)" > "$1/opening"
  echo $(($(now) + 3300)) > "$FAKE/lapses"
  echo "minted at $(now)" >> "$FAKE/mints"
  BREAK_GLASS_LAPSES_AT=$(($(now) + 3300)) BREAK_GLASS_MAX_TTL_SECONDS=3300
}
admin() {
  reaped
  case "$*" in
    *"get namespace"*) ;;
    *"get job"*) if [ "$(now)" -ge "$DONE_AT" ]; then echo 1/; else echo /; fi ;;
    *"rollout status"*) [ "$(now)" -ge "$DONE_AT" ] || { advance 300; return 1; } ;;
  esac
}
echo 0 > "$FAKE/clock"
echo 99999999 > "$FAKE/lapses"
fresh_break_glass "$NS" > /dev/null
# The run reached the wait with ten minutes of the opening left.
advance 2700
"""


@pytest.mark.skipif(shutil.which("bash") is None, reason="the restore script is bash")
@pytest.mark.parametrize(
    ("wait", "lasts"),
    [
        ('wait_job "$NS" restore-in-place', 900),  # the in-place Job's deadline
        ("wait_ready 30", 1500),  # a cell that rebuilds its index on start
    ],
)
def test_a_wait_that_outlasts_the_opening_keeps_a_live_binding(tmp_path: Path, wait: str, lasts: int) -> None:
    result = _restore_shell(tmp_path, f"{WAIT_FAKES}\n{wait}\necho waited", DONE_AT=str(2700 + lasts))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "waited"
    assert not (tmp_path / "reaped").exists(), (tmp_path / "reaped").read_text(encoding="utf-8")
    assert len((tmp_path / "mints").read_text(encoding="utf-8").splitlines()) == 2


# The real mint (cloud_break_glass.sh) runs against this stand-in for `k3s kubectl` on the K3s
# server. It reports a namespace present while FAKE/namespaces lists it, and records each RoleBinding
# that it is asked to create or relabel in FAKE/bindings.json, in order.
STAND_IN_K3S = '''#!{python}
import json, os, subprocess, sys
from pathlib import Path

import yaml

fake = Path(os.environ["FAKE"])
call = sys.argv[1:]
assert call[:2] == ["kubectl", "--kubeconfig"], call
kubeconfig, args = Path(call[2]), call[3:]
namespace = None
if args[:1] == ["-n"]:
    namespace, args = args[1], args[2:]
present = fake.joinpath("namespaces").read_text().split()
bindings_file = fake / "bindings.json"
bindings = json.loads(bindings_file.read_text()) if bindings_file.exists() else []
verb = args[:2]
if verb == ["get", "configmap"]:
    print("exomem:break-glass exomem-break-glass-cell exomem.io/break-glass-ttl exomem-break-glass 3300", end="")
elif verb == ["get", "namespace"]:
    if args[2] in present:
        print(f"namespace/{{args[2]}}")
elif verb in (["apply", "-f"], ["create", "-f"]):
    document = yaml.safe_load(sys.stdin)
    if document["kind"] == "RoleBinding":
        meta = document["metadata"]
        bindings.append({{"namespace": meta["namespace"], "name": meta["name"], "ttl": meta["labels"]["exomem.io/break-glass-ttl"]}})
        bindings_file.write_text(json.dumps(bindings))
elif verb == ["get", "csr"]:
    print(fake.joinpath("certificate").read_text(), end="")
elif verb == ["config", "view"]:
    print("Q0E=" if "certificate-authority-data" in args[-1] else "https://127.0.0.1:6443", end="")
elif verb == ["auth", "whoami"]:
    opening = dict(line.split("=", 1) for line in kubeconfig.parent.joinpath("opening").read_text().splitlines())
    print(f"Username  {{opening['user']}}")
elif verb == ["get", "rolebinding"]:
    if namespace in present and any(b["namespace"] == namespace and b["name"] == args[2] for b in bindings):
        print(f"rolebinding.rbac.authorization.k8s.io/{{args[2]}}")
elif verb == ["label", "rolebinding"]:
    key, value = args[3].split("=")
    for b in bindings:
        if b["namespace"] == namespace and b["name"] == args[2] and key == "exomem.io/break-glass-ttl":
            b["ttl"] = value
    bindings_file.write_text(json.dumps(bindings))
elif verb[:1] == ["exec"]:
    # A helper pod on the scratch volume. `df` reports the disk under the volume, which on a class that shares
    # the node's filesystem holds far more than the volume does; `du` measures the volume's own tree.
    command = args[args.index("--") + 1:]
    if command[:1] == ["df"]:
        print("Used\\n" + fake.joinpath("disk_used").read_text())
    elif command[:1] == ["du"]:
        paths = [str(fake / "volume") + path.removeprefix("/data") for path in command[3:]]
        subprocess.run(command[:2] + ["--"] + paths, check=True)
    else:
        sys.exit("stand-in k3s: unexpected exec " + " ".join(command))
elif args[0] not in ("certificate", "config", "wait"):
    sys.exit(f"stand-in k3s: unexpected kubectl {{' '.join(call)}}")
'''

RESTORE_SCRATCH = f"exo-scratch-{CELL_ID}-0a0b0c0d"
RESTORE_NS = f"exo-cell-{CELL_ID}"


def _stand_in_cluster(tmp_path: Path) -> None:
    """The stand-in k3s, the cell and scratch namespaces, and a signed certificate that lasts the
    hour the mint asks for, which the mint checks before it binds anything."""

    k3s = tmp_path / "k3s"
    k3s.write_text(STAND_IN_K3S.format(python=sys.executable), encoding="utf-8")
    k3s.chmod(0o700)
    (tmp_path / "namespaces").write_text(f"{RESTORE_NS}\n{RESTORE_SCRATCH}\n", encoding="utf-8")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "stand-in")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(hours=1))
        .sign(key, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    (tmp_path / "certificate").write_text(base64.b64encode(pem).decode(), encoding="utf-8")


RESTORE_RUN = f"""
CELL_ID={CELL_ID} NS={RESTORE_NS} SCRATCH={RESTORE_SCRATCH} HELPER=cell-restore-helper FIELD_MANAGER=test
K3S=$2/k3s ADMIN_KUBECONFIG=$2/admin.yaml BG_DIR=$2/opening BG_LAPSES=0 BG_BOUND=0
export FAKE=$2
py() {{ :; }}  # the helper pod's manifest; the stand-in reports it Ready
"""


def _bindings(tmp_path: Path) -> list[dict[str, str]]:
    return json.loads((tmp_path / "bindings.json").read_text(encoding="utf-8"))


# The opening must reach the scratch namespace, where the run's first exec goes, and reach the live
# cell only once the restore execs there, after the scratch namespace is gone: a restore refused
# before downtime must not cost the tenant the reaper's restart, and a drill never execs into the cell.
@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("openssl") is None, reason="the mint is bash and openssl")
@pytest.mark.parametrize(
    ("mode", "bound"),
    [("restore", [RESTORE_SCRATCH, RESTORE_NS]), ("drill", [RESTORE_SCRATCH])],
)
def test_the_opening_binds_scratch_first_and_the_live_cell_only_at_a_restore_exec_there(
    tmp_path: Path, mode: str, bound: list[str]
) -> None:
    _stand_in_cluster(tmp_path)
    live_cell_phase = 'start_helper "$HELPER"' if mode == "restore" else "keep_break_glass"
    result = _restore_shell(tmp_path, f"""{RESTORE_RUN}
MODE={mode}
start_helper restore-verify --scratch "$SCRATCH" || exit 1
echo "after the scratch exec: $(cat "$FAKE/bindings.json")"
echo {RESTORE_NS} > "$FAKE/namespaces"  # cleanup_scratch removed the scratch namespace
{live_cell_phase}
""")

    assert result.returncode == 0, result.stderr
    first = json.loads(result.stdout.split("after the scratch exec: ", 1)[1].splitlines()[0])
    assert [b["namespace"] for b in first] == [RESTORE_SCRATCH]
    assert [b["namespace"] for b in _bindings(tmp_path)] == bound


# On exit the run shortens each binding it made to 0s, so the reaper restarts the cell on its next
# pass, while the operator watches, not when the TTL runs out up to 55 minutes later.
@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("openssl") is None, reason="the mint is bash and openssl")
def test_the_run_ends_its_bindings_on_exit(tmp_path: Path) -> None:
    _stand_in_cluster(tmp_path)
    result = _restore_shell(tmp_path, f"""{RESTORE_RUN}
MODE=restore RUN_ID=0a0b0c0d PHASE=finished VERDICT=pass SCRATCH_CLEAN=yes HASH_DIR=$2/hashes
start_helper restore-verify --scratch "$SCRATCH" || exit 1
echo {RESTORE_NS} > "$FAKE/namespaces"
start_helper "$HELPER" || exit 1
on_exit
""")

    assert result.returncode == 0, result.stderr
    assert {b["namespace"]: b["ttl"] for b in _bindings(tmp_path)}[RESTORE_NS] == "0s"
    assert not (tmp_path / "opening").exists()


# The size check counts the space that a restore needs beside the contents it moves aside. A volume on a class
# that shares the node's filesystem (K3s local-path, which the operator-restore-abort rehearsal runs on) reports
# the whole disk through `df`, so the check refused a small restore on a node that had room for it.
@posix_trees
@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("du") is None, reason="the restore script is bash")
def test_the_space_check_counts_the_restored_roots_not_the_disk_under_the_volume(tmp_path: Path) -> None:
    _stand_in_cluster(tmp_path)
    for root in ("vault", "host"):
        (tmp_path / "volume" / root).mkdir(parents=True)
        (tmp_path / "volume" / root / "file.bin").write_bytes(bytes(1024 * 1024))
    gib = 1024**3
    (tmp_path / "disk_used").write_text(str(100 * gib), encoding="utf-8")

    result = _restore_shell(tmp_path, f"""{RESTORE_RUN}
MODE=restore SNAPSHOT=$SNAPSHOT BACKUP_PATHS=(/data/vault /data/host)
admin() {{ case "$*" in *"get jobs"*) echo restore-job ;; *"get pvc"*) echo scratch-pv ;; esac; }}
wait_job() {{ :; }}; start_helper() {{ :; }}; hash_pod_roots() {{ :; }}; fresh_break_glass() {{ :; }}
scratch_restore > /dev/null
echo "restored=$RESTORED_BYTES"
check_space "$FREE"  # 10 GiB free: room for two small roots plus the 2 GiB margin, and not for the disk's 100 GiB
echo passed
""", FREE=str(10 * gib), SNAPSHOT=SNAPSHOT)

    assert result.returncode == 0, result.stderr
    restored = int(result.stdout.splitlines()[0].removeprefix("restored="))
    assert 2 * 1024 * 1024 <= restored < 1024 * 1024 * 1024
    assert result.stdout.splitlines()[-1] == "passed"


def _namespace_kubectl(answers: dict[str, tuple[int, str, str]]):
    """A fake kubectl that answers `get namespace <name>` from `answers`: (exit code, stdout, stderr)."""

    def run(command, **_kw):
        name = command[command.index("namespace") + 1]
        code, out, err = answers[name]
        return subprocess.CompletedProcess(command, code, out, err)

    return run


@pytest.mark.parametrize("prefix", ["exo-cell-", "evm-cell-"])
def test_the_restore_finds_the_cell_namespace_under_either_name(monkeypatch, prefix: str) -> None:
    manifests = _manifests()
    found = json.dumps({"metadata": {"labels": {"exomem.io/cloud-cell": CELL_ID}}})
    answers = {f"{name}{CELL_ID}": (0, found if name == prefix else "", "") for name in ("exo-cell-", "evm-cell-")}
    monkeypatch.setattr(manifests.subprocess, "run", _namespace_kubectl(answers))

    assert manifests._check_cell_namespace("fixture", CELL_ID) == f"{prefix}{CELL_ID}"

    answers[f"exo-cell-{CELL_ID}"] = answers[f"evm-cell-{CELL_ID}"] = (0, found, "")
    with pytest.raises(ValueError, match="exactly one of"):
        manifests._check_cell_namespace("fixture", CELL_ID)


@pytest.mark.parametrize("twin_label", [None, "aaaaaaaaaaaaaaaa"])
def test_a_twin_cell_namespace_stops_the_restore_whatever_it_is_labelled(monkeypatch, twin_label: str | None) -> None:
    manifests = _manifests()
    def document(label: str | None) -> str:
        labels = {} if label is None else {"exomem.io/cloud-cell": label}
        return json.dumps({"metadata": {"labels": labels}})

    answers = {
        f"exo-cell-{CELL_ID}": (0, document(CELL_ID), ""),
        f"evm-cell-{CELL_ID}": (0, document(twin_label), ""),
    }
    monkeypatch.setattr(manifests.subprocess, "run", _namespace_kubectl(answers))

    with pytest.raises(ValueError, match="exactly one of"):
        manifests._check_cell_namespace("fixture", CELL_ID)


@pytest.mark.parametrize("label", [None, "aaaaaaaaaaaaaaaa"])
def test_the_one_cell_namespace_must_carry_the_cell_label(monkeypatch, label: str | None) -> None:
    manifests = _manifests()
    labels = {} if label is None else {"exomem.io/cloud-cell": label}
    answers = {
        f"exo-cell-{CELL_ID}": (0, json.dumps({"metadata": {"labels": labels}}), ""),
        f"evm-cell-{CELL_ID}": (0, "", ""),
    }
    monkeypatch.setattr(manifests.subprocess, "run", _namespace_kubectl(answers))

    with pytest.raises(ValueError, match="does not carry exomem.io/cloud-cell"):
        manifests._check_cell_namespace("fixture", CELL_ID)


def test_a_failed_namespace_lookup_stops_the_restore_instead_of_reading_as_absent(monkeypatch) -> None:
    manifests = _manifests()
    found = json.dumps({"metadata": {"labels": {"exomem.io/cloud-cell": CELL_ID}}})
    monkeypatch.setattr(manifests.subprocess, "run", _namespace_kubectl({
        f"exo-cell-{CELL_ID}": (1, "", "Error from server (Forbidden): namespaces is forbidden"),
        f"evm-cell-{CELL_ID}": (0, found, ""),
    }))

    with pytest.raises(RuntimeError, match="Forbidden"):
        manifests._check_cell_namespace("fixture", CELL_ID)


@pytest.mark.skipif(shutil.which("bash") is None, reason="the restore script is bash")
@pytest.mark.parametrize(("legacy", "new", "code", "message"), [
    ("absent", "labelled", 0, f"evm-cell-{CELL_ID}"),
    ("labelled", "absent", 0, f"exo-cell-{CELL_ID}"),
    ("labelled", "labelled", 1, "exactly one of"),
    ("forbidden", "labelled", 1, "reading namespace exo-cell-"),
])
def test_the_restore_shell_reads_only_notfound_as_an_absent_namespace(
    tmp_path: Path, legacy: str, new: str, code: int, message: str,
) -> None:
    fake = f"""
admin() {{
  case "$3:$([ "$3" = exo-cell-{CELL_ID} ] && echo {legacy} || echo {new})" in
    *:absent) ;;
    *:labelled) printf '%s {CELL_ID}' "$3" ;;
    *:forbidden) echo 'Error from server (Forbidden): namespaces is forbidden' >&2; return 1 ;;
  esac
}}
resolve_cell_namespace {CELL_ID}
"""
    result = _restore_shell(tmp_path, fake)

    assert result.returncode == code, result.stderr
    assert message in (result.stdout if code == 0 else result.stderr)
