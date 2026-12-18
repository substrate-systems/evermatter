"""Tests for the D8 backup/restore Job manifests (task 3.6)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pytest

from cellctl.manifests import (
    RUNTIME_GID,
    RUNTIME_UID,
    hold_job_name,
    render_backup_job,
    render_clone_restore_job,
    render_restore_job,
)
from tests.test_manifests import _spec  # reuse the fixture builder

ENDPOINT = "https://s3.us-west-002.backblazeb2.com"
HOLD_STARTED_AT = "2026-01-01T00:00:00+00:00"
SNAPSHOT_ID = "a" * 64
DNS_1123_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def _held_spec(**overrides):
    # A Job only ever runs inside a hold; its name derives from the hold start.
    return _spec(**{"hold_kind": "backup", "hold_started_at": HOLD_STARTED_AT, **overrides})


def test_backup_job_runs_as_uid_10001_with_fsgroup() -> None:
    job = render_backup_job(_held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT)
    pod_spec = job["spec"]["template"]["spec"]
    assert pod_spec["securityContext"]["fsGroup"] == RUNTIME_GID
    container = pod_spec["containers"][0]
    assert container["securityContext"]["runAsUser"] == RUNTIME_UID


def test_backup_job_mounts_the_volume_read_only_with_a_cache_emptydir() -> None:
    job = render_backup_job(_held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT)
    pod_spec = job["spec"]["template"]["spec"]
    data_volume = next(v for v in pod_spec["volumes"] if v["name"] == "data")
    assert data_volume["persistentVolumeClaim"]["readOnly"] is True
    cache_volume = next(v for v in pod_spec["volumes"] if v["name"] == "cache")
    assert "emptyDir" in cache_volume


def test_backup_job_backs_up_vault_and_host_with_retention() -> None:
    job = render_backup_job(
        _held_spec(cell_id="aaaaaaaaaaaaaaaa"), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT
    )
    container = job["spec"]["template"]["spec"]["containers"][0]
    joined = " ".join(container["command"])
    repository = next(e["value"] for e in container["env"] if e["name"] == "RESTIC_REPOSITORY")
    assert repository.endswith("/cells/aaaaaaaaaaaaaaaa")
    assert "/data/vault" in joined and "/data/host" in joined
    assert "--keep-daily 7" in joined
    assert "--keep-weekly 4" in joined


def test_backup_job_uses_the_s3_compatible_restic_repo() -> None:
    # D8 amendment: restic reaches B2 through its S3-compatible endpoint, not
    # the native "b2:" backend.
    job = render_backup_job(_held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT)
    container = job["spec"]["template"]["spec"]["containers"][0]
    repository = next(e["value"] for e in container["env"] if e["name"] == "RESTIC_REPOSITORY")
    assert repository.startswith(f"s3:{ENDPOINT}/exomem-cloud-backups/cells/")
    assert "b2:" not in " ".join(container["command"]) + repository
    env_names = {e["name"] for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"} <= env_names
    assert "B2_ACCOUNT_ID" not in env_names and "B2_ACCOUNT_KEY" not in env_names


def test_backup_job_writes_the_real_snapshot_id_to_its_termination_message() -> None:
    # D8 amendment: cellctl reads the real restic snapshot id from the Job
    # pod's termination message, never a hardcoded "latest".
    job = render_backup_job(_held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT)
    joined = " ".join(job["spec"]["template"]["spec"]["containers"][0]["command"])
    assert "snapshot_id" in joined
    assert "/dev/termination-log" in joined


def test_backup_job_has_a_bounded_deadline() -> None:
    job = render_backup_job(_held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT)
    assert job["spec"]["activeDeadlineSeconds"] == 900


def test_restore_job_uses_delete_and_writes_the_volume() -> None:
    job = render_restore_job(
        _held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID
    )
    pod_spec = job["spec"]["template"]["spec"]
    data_volume = next(v for v in pod_spec["volumes"] if v["name"] == "data")
    assert data_volume["persistentVolumeClaim"]["readOnly"] is False
    command = " ".join(pod_spec["containers"][0]["command"])
    assert f"restore {SNAPSHOT_ID}" in command
    assert "--delete" in command
    # Regression: restic (0.17+) rejects `--delete` with no scoping filter
    # ("must be combined with an include or exclude filter") -- the restore
    # Job failed every single time live in 3.10 until this was added.
    assert "--include /data" in command


def test_restore_job_runs_as_uid_10001() -> None:
    job = render_restore_job(
        _held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID
    )
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["securityContext"]["runAsUser"] == RUNTIME_UID


def test_job_pods_carry_the_job_kind_label_for_the_egress_policy() -> None:
    backup = render_backup_job(_held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT)
    restore = render_restore_job(
        _held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID
    )
    assert backup["spec"]["template"]["metadata"]["labels"]["exomem.io/cell-job"] == "backup"
    assert restore["spec"]["template"]["metadata"]["labels"]["exomem.io/cell-job"] == "restore"


def test_each_hold_gets_its_own_job_name() -> None:
    # Regression: under a fixed name, a new hold's apply was a no-op against
    # the previous hold's finished (TTL-retained) Job, and cellctl read that
    # stale result back as the new hold's backup/restore outcome.
    first = _held_spec(hold_started_at="2026-01-01T00:00:00+00:00")
    second = _held_spec(hold_started_at="2026-01-01T00:04:00+00:00")
    backup_names = {
        render_backup_job(spec, bucket_name="b", endpoint=ENDPOINT)["metadata"]["name"]
        for spec in (first, second)
    }
    restore_names = {
        render_restore_job(spec, bucket_name="b", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID)["metadata"]["name"]
        for spec in (first, second)
    }
    assert len(backup_names) == 2
    assert len(restore_names) == 2
    assert not backup_names & restore_names


def test_job_name_is_stable_for_one_hold_and_dns_safe() -> None:
    # Every reconcile pass within one hold re-renders the Job; the name must
    # not move, or each pass would start a fresh Job.
    spec = _held_spec()
    backup = render_backup_job(spec, bucket_name="b", endpoint=ENDPOINT)["metadata"]["name"]
    again = render_backup_job(spec, bucket_name="b", endpoint=ENDPOINT)["metadata"]["name"]
    restore = render_restore_job(spec, bucket_name="b", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID)["metadata"]["name"]
    assert backup == again == hold_job_name("cell-backup", HOLD_STARTED_AT)
    assert restore == hold_job_name("cell-restore", HOLD_STARTED_AT)
    for name in (backup, restore):
        # 63, not 253: the Job controller copies the name into the pods'
        # batch.kubernetes.io/job-name label, which is capped at 63.
        assert DNS_1123_LABEL.match(name) and len(name) <= 63, name
        assert HOLD_STARTED_AT not in name


def test_a_job_is_never_rendered_outside_a_hold() -> None:
    with pytest.raises(ValueError):
        render_backup_job(_spec(), bucket_name="b", endpoint=ENDPOINT)
    with pytest.raises(ValueError):
        render_restore_job(_spec(), bucket_name="b", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID)


def test_restore_job_rejects_a_snapshot_id_that_is_not_real_restic_hex() -> None:
    # SR-L12: validated in Python before it can ever reach the shell string,
    # not merely trusted from whatever the caller happens to pass.
    for bad in ("snap-1", "latest", "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "; rm -rf /"):
        with pytest.raises(ValueError):
            render_restore_job(_held_spec(), bucket_name="b", endpoint=ENDPOINT, snapshot_id=bad)


def test_restore_and_backup_are_scoped_to_vault_and_host_leaving_the_volume_root_alone() -> None:
    # D6 step 4.3 / D8: `--include /data` let `--delete` reach lost+found,
    # which restic 0.19.1 running as UID 10001 cannot touch (exit 1). The
    # restore and the backup cover exactly the same two paths.
    spec = _held_spec(cell_id="aaaaaaaaaaaaaaaa")
    repo = f"s3:{ENDPOINT}/exomem-cloud-backups/cells/aaaaaaaaaaaaaaaa"
    restore = render_restore_job(spec, bucket_name="exomem-cloud-backups", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID)
    restore_container = restore["spec"]["template"]["spec"]["containers"][0]
    script = restore_container["command"][2]
    assert "ulimit -c 0" in script
    assert f"restic restore {SNAPSHOT_ID} --target / --delete --include /data/vault --include /data/host" in script
    assert {"name": "RESTIC_REPOSITORY", "value": repo} in restore_container["env"]
    backup = render_backup_job(spec, bucket_name="exomem-cloud-backups", endpoint=ENDPOINT)
    script = backup["spec"]["template"]["spec"]["containers"][0]["command"][2]
    backup_command = next(command for command in script.split(" && ") if command.startswith("restic backup "))
    assert " /data/vault /data/host " in backup_command
    assert backup_command.endswith(" > /tmp/backup.json || exit 1")


def test_the_repository_never_reaches_the_job_shell() -> None:
    # The endpoint and bucket are chart values; they reach restic through
    # RESTIC_REPOSITORY, never through the `sh -c` string.
    endpoint = "https://s3.example/$(touch /tmp/owned);x"
    spec = _held_spec(cell_id="aaaaaaaaaaaaaaaa")
    for job in (
        render_backup_job(spec, bucket_name="b`id`", endpoint=endpoint),
        render_restore_job(spec, bucket_name="b`id`", endpoint=endpoint, snapshot_id=SNAPSHOT_ID),
    ):
        container = job["spec"]["template"]["spec"]["containers"][0]
        assert "s3.example" not in container["command"][2] and "`id`" not in container["command"][2]
        assert {"name": "RESTIC_REPOSITORY", "value": f"s3:{endpoint}/b`id`/cells/aaaaaaaaaaaaaaaa"} in container["env"]


def test_a_snapshot_id_with_a_trailing_newline_never_reaches_the_restore_shell() -> None:
    with pytest.raises(ValueError):
        render_restore_job(_held_spec(), bucket_name="exomem-cloud-backups", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID + "\n")


def test_read_only_backup_scratch_uses_the_existing_job_memory_budget():
    """Normal pack queues must not receive a scratch cap smaller than the Job budget already reserves."""
    from cellctl.capacity import quantity

    job = render_backup_job(_held_spec(), bucket_name="b", endpoint=ENDPOINT)
    pod = job["spec"]["template"]["spec"]
    budget = quantity(pod["containers"][0]["resources"]["limits"]["memory"])
    for volume in pod["volumes"]:
        if "emptyDir" in volume:
            assert volume["emptyDir"]["medium"] == "Memory"
            assert quantity(volume["emptyDir"]["sizeLimit"]) == budget
    assert pod["volumes"][0]["persistentVolumeClaim"]["readOnly"] is True


@pytest.mark.parametrize("enforce_pod_templates", [False, True])
def test_backup_preamble_runs_the_new_command_without_importing_the_probe_target(tmp_path, enforce_pod_templates):
    package = tmp_path / "exomem"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "cell_backup.py").write_text("raise RuntimeError('the probe imported the module')\n")
    binary = tmp_path / "bin"
    binary.mkdir()
    exomem = binary / "exomem"
    exomem.write_text(f"#!{sys.executable}\nimport json, sys; print(json.dumps(sys.argv[1:]))\n")
    exomem.chmod(0o755)
    job = render_backup_job(_held_spec(enforce_pod_templates=enforce_pod_templates),
                            bucket_name="old", endpoint=ENDPOINT, retention="hourly",
                            backup_bucket="pinned", backup_endpoint="https://backups.example")
    container = job["spec"]["template"]["spec"]["containers"][0]
    command = container["command"]
    assert command[0:2] == ["sh", "-c"]
    assert command[2].startswith("ulimit -c 0 && ") and command[2].endswith('exec "$@"')
    assert "mkdir " not in command[2]
    if enforce_pod_templates:
        assert command[2] == 'ulimit -c 0 && exec "$@"'
    result = subprocess.run(command, env={**os.environ, "PYTHONPATH": str(tmp_path),
                                          "PATH": f"{binary}:{os.environ['PATH']}"}, capture_output=True, check=True)
    assert json.loads(result.stdout) == ["cell-backup", "--retention", "hourly", "--captured-at", HOLD_STARTED_AT]
    env = {entry["name"]: entry for entry in container["env"]}
    assert env.keys() == {"EXOMEM_CLOUD_CELL_ID", "EXOMEM_CLOUD_BACKUP_ENDPOINT", "EXOMEM_CLOUD_BACKUP_BUCKET",
                          "RESTIC_REPOSITORY", "RESTIC_PASSWORD", "RESTIC_CACHE_DIR", "TMPDIR",
                          "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
    assert env["EXOMEM_CLOUD_BACKUP_BUCKET"]["value"] == "pinned"
    assert env["EXOMEM_CLOUD_BACKUP_ENDPOINT"]["value"] == "https://backups.example"
    assert env["RESTIC_REPOSITORY"]["value"] == f"s3:{ENDPOINT}/old/cells/{_held_spec().cell_id}"


@pytest.mark.parametrize("from_clone", [False, True])
def test_restore_places_its_source_after_the_pinned_preamble_and_omits_empty_anchors(from_clone):
    spec = _held_spec(enforce_pod_templates=True)
    job = (render_clone_restore_job(spec, snapshot_claim="clone") if from_clone
           else render_restore_job(spec, bucket_name="b", endpoint=ENDPOINT, snapshot_id=SNAPSHOT_ID))
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["command"][4:] == [
        "exomem", "cell-restore", *(["--from-clone"] if from_clone else ["--snapshot", SNAPSHOT_ID]),
    ]
    script = container["command"][2]
    if from_clone:
        assert script == 'ulimit -c 0 && exec "$@"'
    else:
        assert script == ('ulimit -c 0 && mkdir -p /data/scratch/tmp /data/scratch/cache /data/scratch/export '
                          '&& exec "$@"')
    env = {entry["name"]: entry for entry in container["env"]}
    expected = {"EXOMEM_CLOUD_CELL_ID", "RESTIC_REPOSITORY", "RESTIC_PASSWORD", "RESTIC_CACHE_DIR", "TMPDIR"}
    if not from_clone:
        expected |= {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
    assert env.keys() == expected
    if from_clone:
        assert env["RESTIC_REPOSITORY"]["value"] == ""
    assert env["EXOMEM_CLOUD_CELL_ID"]["value"] == spec.cell_id
    assert env["RESTIC_CACHE_DIR"]["value"] == "/data/scratch/cache"
    assert env["TMPDIR"]["value"] == "/data/scratch/tmp"
