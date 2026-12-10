"""The lean backup and restore CLI against the restic process boundary."""

import json
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from uuid import UUID

import pytest

from evermatter import cell_backup
from evermatter.__main__ import main

CELL = "abcdefghijklmnop"
SNAPSHOT = "a" * 64
CAPTURED = "2026-01-01T00:00:00+00:00"
ENDPOINT = "https://s3.example.test:8443"
REPOSITORY = f"s3:{ENDPOINT}/backups/cells/{CELL}"
# Compact JWT shape with "not-a-signature" as its third segment.
SYNTACTIC_GRANT = "eyJhbGciOiJFZERTQSJ9.e30.bm90LWEtc2lnbmF0dXJl"


@pytest.fixture
def job(monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    restic = bin_dir / "restic"
    restic.write_text(f"#!{sys.executable}\n" + """\
import json
import os
import signal
import sys

command = sys.argv[1]
with open(os.environ["CALLS"], "a") as calls:
    print(json.dumps({"argv": sys.argv[1:], "env": sorted(os.environ)}), file=calls)
if command == "backup":
    print(json.dumps({"message_type": "status", "snapshot_id": "b" * 64}))
    if os.environ.get("RESTIC_NO_SUMMARY") != "1":
        print(json.dumps({"message_type": "summary", "snapshot_id": "a" * 64}))
if command == "forget" and os.environ.get("RESTIC_WAIT") == "1":
    def terminated(*args):
        with open(os.environ["SIGNAL_FILE"], "w") as marker:
            marker.write("SIGTERM")
        sys.exit(0)
    signal.signal(signal.SIGTERM, terminated)
    with open(os.environ["PRUNE_READY_FILE"], "w") as marker:
        marker.write("ready")
    signal.pause()
failed = os.environ.get("RESTIC_FAIL", "").split()
sys.exit(int(command in failed))
""", encoding="utf-8")
    restic.chmod(0o755)
    media = bin_dir / "exomem"
    media.write_text("""#!/bin/sh
case "$1" in
  cell-media-manifest) printf '{}';;
  cell-media-collect) printf 'stopped unavailable ? ? ?\n'; exit 1;;
  *) exit 1;;
esac
""", encoding="utf-8")
    media.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    for key, value in {
        "CALLS": str(tmp_path / "calls"),
        "SIGNAL_FILE": str(tmp_path / "signal"),
        "PRUNE_READY_FILE": str(tmp_path / "prune-ready"),
        "RESTIC_REPOSITORY": REPOSITORY,
        "RESTIC_PASSWORD": "sample-password",
        "EVERMATTER_CLOUD_CELL_ID": CELL,
        "EVERMATTER_CLOUD_BACKUP_ENDPOINT": ENDPOINT,
        "EVERMATTER_CLOUD_BACKUP_BUCKET": "backups",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(cell_backup.MEDIA_EDGE_URL_ENV, raising=False)
    data = tmp_path / "data"
    (data / "vault" / "Knowledge Base" / "_Schema").mkdir(parents=True)
    (data / "vault" / "Knowledge Base" / "_Schema" / "SKILL.md").touch()
    (data / "host").mkdir()
    monkeypatch.setattr(cell_backup, "DATA", data)
    monkeypatch.setattr(cell_backup, "CLONE", tmp_path / "clone")
    monkeypatch.setattr(cell_backup, "TERMINATION_LOG", tmp_path / "report")
    monkeypatch.setattr(cell_backup, "MEDIA_MANIFEST", tmp_path / "media-manifest.json")
    return tmp_path


def calls(job):
    return [json.loads(line) for line in (job / "calls").read_text().splitlines()]


def test_backup_covers_the_paths_and_excludes_the_restore_drill_reads(job, monkeypatch):
    """The restore drill judges a restore against cellctl's copies; a family added on one side only fails the drill."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / "cellctl" / "src"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / "key-custodian" / "src"))
    from cellctl.manifests import BACKUP_PATHS, STATE_BACKUP_EXCLUDES

    assert main(["cell-backup", "--retention", "none", "--captured-at", CAPTURED]) == 0
    backup = calls(job)[1]["argv"]
    data = str(job / "data")
    excludes = [backup[i + 1].replace(data, "/data", 1) for i, arg in enumerate(backup) if arg == "--exclude"]
    assert sorted(excludes) == sorted(STATE_BACKUP_EXCLUDES)
    # Without a media edge, the backed-up paths end the command.
    assert [arg.replace(data, "/data", 1) for arg in backup[-len(BACKUP_PATHS):]] == list(BACKUP_PATHS)


@pytest.mark.parametrize(("retention", "keep"), [
    ("daily", ["--keep-daily", "7", "--keep-weekly", "4"]),
    ("hourly", ["--keep-hourly", "24", "--keep-daily", "7", "--keep-weekly", "4"]),
    ("none", []),
])
def test_backup_keeps_its_scoped_argv_and_report(job, monkeypatch, capsys, retention, keep):
    monkeypatch.setenv(cell_backup.MEDIA_EDGE_URL_ENV, ENDPOINT)
    assert main(["cell-backup", "--retention", retention, "--captured-at", CAPTURED]) == 0
    run = calls(job)
    assert [entry["argv"][0] for entry in run] == (["snapshots", "backup", "forget"] if keep else ["snapshots", "backup"])
    backup = run[1]["argv"]
    assert backup[:4] == ["backup", "--json", "--host", CELL]
    assert backup[-3:] == [str(job / "data" / "vault"), str(job / "data" / "host"), str(job / "media-manifest.json")]
    assert "RESTIC_REPOSITORY" in run[1]["env"] and "RESTIC_PASSWORD" in run[1]["env"]
    assert CAPTURED not in backup
    if keep:
        assert backup[4] == "--tag"
        tag = backup[5]
        assert UUID(tag).version == 4
        assert run[2]["argv"] == ["forget", "--group-by", "", *keep, "--keep-tag", tag, "--prune"]
    else:
        assert "--tag" not in backup
    stats = os.statvfs(job / "data")
    expected = [
        f"unknown unknown {CAPTURED}",
        f'{{"captured_at":"{CAPTURED}","vault_bytes":null,"media_used_bytes":null,"media_observed_at":null}}',
    ]
    if keep:
        expected.append("stopped unavailable ? ? ?")
    report = (job / "report").read_text()
    first_line, _, tail = report.partition("\n")
    recorded_snapshot, used, total = first_line.split()
    assert recorded_snapshot == SNAPSHOT and 0 <= int(used) <= int(total)
    assert int(total) == stats.f_blocks * stats.f_frsize
    assert tail == "\n".join(expected)
    event = capsys.readouterr().err
    assert "cloud_operation_check" in event and "operation=backup" in event and "verdict=pass" in event
    assert "operation_id=" not in event


def test_a_later_prune_keeps_only_its_own_backup_tag(job):
    # Reusing a tag would let obsolete snapshots survive every pruning run.
    command = ["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]
    assert main(command) == 0
    assert main(command) == 0
    operations = [entry["argv"] for entry in calls(job)]
    backup_tags = [argv[argv.index("--tag") + 1] for argv in operations if argv[0] == "backup"]
    keep_tags = [argv[argv.index("--keep-tag") + 1] for argv in operations if argv[0] == "forget"]
    assert keep_tags == backup_tags
    assert len(set(backup_tags)) == 2


@pytest.mark.parametrize(("name", "value", "code"), [
    ("RESTIC_FAIL", "snapshots init", "BACKUP_REPOSITORY_FAILED"),
    ("RESTIC_FAIL", "backup", "BACKUP_FAILED"),
    ("RESTIC_NO_SUMMARY", "1", "BACKUP_SNAPSHOT_ID_FAILED"),
    ("RESTIC_FAIL", "forget", f"BACKUP_PRUNE_FAILED {SNAPSHOT}"),
])
def test_failed_backup_steps_leave_only_their_code(job, monkeypatch, name, value, code):
    monkeypatch.setenv(name, value)
    assert main(["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == code


def test_prune_times_out_with_sigterm_and_keeps_the_snapshot_id(job, monkeypatch):
    monkeypatch.setenv("RESTIC_WAIT", "1")
    monkeypatch.setattr(cell_backup, "PRUNE_BY_SECONDS", 1)
    assert main(["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == f"BACKUP_PRUNE_FAILED {SNAPSHOT}"
    assert (job / "signal").read_text() == "SIGTERM"


def test_external_sigterm_forwards_to_restic_and_keeps_the_published_snapshot(job, monkeypatch):
    monkeypatch.setenv("RESTIC_WAIT", "1")
    entry = """\
import sys
from pathlib import Path

from evermatter import cell_backup
from evermatter.__main__ import main

job = Path(sys.argv[1])
cell_backup.DATA = job / "data"
cell_backup.TERMINATION_LOG = job / "report"
raise SystemExit(main(sys.argv[2:]))
"""
    ready = job / "prune-ready"
    report = job / "report"
    expected = f"BACKUP_PRUNE_FAILED {SNAPSHOT}"
    command = [sys.executable, "-c", entry, str(job), "cell-backup", "--retention", "daily", "--captured-at", CAPTURED]
    with subprocess.Popen(command, start_new_session=True) as cli:
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and cli.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert ready.exists(), "restic never started waiting for SIGTERM"
            assert cli.poll() is None
            assert report.read_text() == expected
            cli.terminate()
            assert cli.wait(timeout=5) == 1
            assert (job / "signal").read_text() == "SIGTERM"
            assert report.read_text() == expected
        finally:
            # On assertion failure, reap the isolated fake restic even if its parent failed to forward TERM.
            if cli.poll() is None or not (job / "signal").exists():
                with suppress(ProcessLookupError):
                    os.killpg(cli.pid, signal.SIGTERM)


def test_restore_accepts_grant_shape_and_passes_only_the_snapshot_to_restic(job, capsys):
    operation = "00000000-0000-4000-8000-000000000001"
    assert main(["cell-restore", "--snapshot", SNAPSHOT, f"--grant={SYNTACTIC_GRANT}", "--operation-id", operation]) == 0
    assert calls(job)[0]["argv"] == [
        "restore", SNAPSHOT, "--target", "/", "--delete",
        "--include", str(job / "data" / "vault"), "--include", str(job / "data" / "host"),
    ]
    event = capsys.readouterr().err
    assert "operation=restore" in event and f"operation_id={operation}" in event
    assert SYNTACTIC_GRANT not in event


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux protected restore worker")
def test_protected_restore_never_falls_back_when_the_authority_is_unavailable(job, monkeypatch):
    monkeypatch.delenv("EVERMATTER_CLOUD_RESTORE_EXECUTOR_URL", raising=False)
    operation = "00000000-0000-4000-8000-000000000001"

    assert main(["cell-restore", "--protected", "--snapshot", SNAPSHOT, "--operation-id", operation]) == 1

    assert (job / "report").read_text() == "RESTORE_PROTECTED_NOT_COMPLETE"
    assert not (job / "calls").exists()
    assert not list((job / "data").glob(".restore-*"))


@pytest.mark.parametrize("grant", ["secret\nvalue", "secret value", "secret.two", "secret..two", "secret.two.pad="])
def test_invalid_arguments_never_reach_restic_or_print_the_token(job, capsys, grant):
    assert main(["cell-restore", "--snapshot", SNAPSHOT, f"--grant={grant}"]) == 1
    assert (job / "report").read_text() == "CELL_BACKUP_INVALID_ARGUMENT"
    assert not (job / "calls").exists()
    assert "secret" not in capsys.readouterr().err


def test_clone_restore_replaces_only_the_backup_paths(job, capsys):
    clone = job / "clone"
    (clone / "vault").mkdir(parents=True)
    (clone / "host").mkdir()
    (clone / "vault" / "source").touch()
    (job / "data" / "vault" / "target-only").touch()
    (job / "data" / "keep").touch()
    assert main(["cell-restore", "--from-clone", f"--grant={SYNTACTIC_GRANT}",
                 "--operation-id", "00000000-0000-4000-8000-000000000001"]) == 0
    assert list((job / "data" / "vault").iterdir()) == [job / "data" / "vault" / "source"]
    assert (job / "data" / "keep").exists()
    assert not (job / "calls").exists()
    stdout, stderr = capsys.readouterr()
    assert "cell-restore: clone restore complete" in stdout
    assert "cloud_operation_check" not in stderr



def test_a_closed_repository_is_initialized_before_the_backup(job, monkeypatch):
    monkeypatch.setenv("RESTIC_FAIL", "snapshots")
    assert main(["cell-backup", "--retention", "none", "--captured-at", CAPTURED]) == 0
    assert [entry["argv"][0] for entry in calls(job)] == ["snapshots", "init", "backup"]


def test_restic_restore_failure_reports_only_its_code(job, monkeypatch):
    monkeypatch.setenv("RESTIC_FAIL", "restore")
    assert main(["cell-restore", "--snapshot", SNAPSHOT]) == 1
    assert (job / "report").read_text() == "RESTORE_FAILED"


def test_clone_with_a_missing_source_does_not_empty_the_destination(job):
    (job / "clone" / "vault").mkdir(parents=True)
    target = job / "data" / "vault" / "existing"
    target.touch()
    assert main(["cell-restore", "--from-clone"]) == 1
    assert (job / "report").read_text() == "RESTORE_CLONE_COPY_FAILED"
    assert target.exists()


@pytest.mark.parametrize("check_fails", [False, True])
def test_bad_vault_is_different_from_a_vault_check_that_could_not_run(job, monkeypatch, check_fails):
    from evermatter import vault

    def check(path):
        if check_fails:
            raise OSError("the volume cannot be read")
        return False

    monkeypatch.setattr(vault, "_is_vault", check)
    assert main(["cell-backup", "--retention", "none", "--captured-at", CAPTURED]) == 1
    code = "BACKUP_VAULT_CHECK_FAILED" if check_fails else "BACKUP_SOURCE_NOT_A_VAULT"
    assert (job / "report").read_text() == code
    assert not (job / "calls").exists()
