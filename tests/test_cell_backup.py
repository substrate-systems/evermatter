"""The lean backup and restore CLI against the restic process boundary."""

import json
import os
import signal
import subprocess
import sys
import time
from contextlib import closing, suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import get_args
from uuid import UUID

import pytest

from evermatter import cell_backup, read_door_shadow, reserved_paths
from evermatter.__main__ import main

CELL = "abcdefghijklmnop"
SNAPSHOT = "a" * 64
# The restic tag the hosted-tenant-cell retention protocol names.
RESTORE_POINT_TAG = "store-migration-restore-point"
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
if command == "snapshots" and "--json" in sys.argv:
    print(os.environ.get("RESTIC_LISTING", "[]"))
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
    media = bin_dir / "evermatter"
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


def test_no_backup_holds_the_comparison_of_the_two_read_programs(job, repository, vault):
    """Catches the digests of a person's requests in a backup, where no deletion and no age limit reaches them."""
    for home in ("evermatter", "exomem"):
        state = job / "data/host/.local/state" / home / "state/vault-key"
        state.mkdir(parents=True)
        for name in reserved_paths.READ_COMPARISON_NAMES:
            (state / name).write_bytes(b"digest")
        (state / "kept").write_bytes(b"other state")
    with closing(read_door_shadow.Shadow(vault)) as shadow:
        assert {file.name for file in shadow.path.parent.glob(f"{shadow.path.name}*")} <= set(reserved_paths.READ_COMPARISON_NAMES)
    snapshot = backed_up(job, "none")
    held = subprocess.run(["restic", "ls", snapshot], capture_output=True, check=True, text=True).stdout.splitlines()
    assert sum(line.endswith("/state/vault-key/kept") for line in held) == 2, "control"
    assert not [line for line in held if "read-door-shadow" in line]


def test_cellctl_renders_only_the_retentions_and_restore_point_tag_this_job_accepts(monkeypatch):
    """cellctl cannot import the product. A copy that drifts renders a Job that refuses its arguments or a tag
    that no prune keeps."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / "cellctl" / "src"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / "key-custodian" / "src"))
    from cellctl.manifests import RESTORE_POINT_TAG as RENDERED_TAG
    from cellctl.manifests import BackupRetention

    assert set(get_args(BackupRetention)) == set(cell_backup.RETENTION)
    assert RENDERED_TAG == cell_backup.RESTORE_POINT_TAG


@pytest.mark.parametrize(("retention", "keep"), [
    ("daily", ["--keep-daily", "7", "--keep-weekly", "4"]),
    ("hourly", ["--keep-hourly", "24", "--keep-daily", "7", "--keep-weekly", "4"]),
    ("none", []),
])
def test_backup_keeps_its_scoped_argv_and_report(job, monkeypatch, capsys, retention, keep):
    monkeypatch.setenv(cell_backup.MEDIA_EDGE_URL_ENV, ENDPOINT)
    assert main(["cell-backup", "--retention", retention, "--captured-at", CAPTURED]) == 0
    run = calls(job)
    assert [entry["argv"][0] for entry in run] == (
        ["snapshots", "backup", "snapshots", "forget"] if keep else ["snapshots", "backup"])
    backup = run[1]["argv"]
    assert backup[:4] == ["backup", "--json", "--host", CELL]
    assert backup[-3:] == [str(job / "data" / "vault"), str(job / "data" / "host"), str(job / "media-manifest.json")]
    assert "RESTIC_REPOSITORY" in run[1]["env"] and "RESTIC_PASSWORD" in run[1]["env"]
    assert CAPTURED not in backup
    if keep:
        assert backup[4] == "--tag"
        tag = backup[5]
        assert UUID(tag).version == 4
        assert run[3]["argv"] == ["forget", "--group-by", "", *keep, "--keep-tag", tag,
                                  "--keep-tag", RESTORE_POINT_TAG, "--prune"]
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
    assert all(argv.count("--keep-tag") == 2 for argv in operations if argv[0] == "forget")
    assert keep_tags == backup_tags
    assert len(set(backup_tags)) == 2


@pytest.mark.parametrize(("name", "value", "code"), [
    ("RESTIC_FAIL", "snapshots init", "BACKUP_REPOSITORY_FAILED"),
    ("RESTIC_FAIL", "backup", "BACKUP_FAILED"),
    ("RESTIC_NO_SUMMARY", "1", "BACKUP_SNAPSHOT_ID_FAILED"),
    ("RESTIC_FAIL", "forget", f"BACKUP_PRUNE_FAILED {SNAPSHOT}"),
    # An unreadable restore-point listing must not guess which points expired.
    ("RESTIC_LISTING", "not a listing", f"BACKUP_PRUNE_FAILED {SNAPSHOT}"),
])
def test_failed_backup_steps_leave_only_their_code(job, monkeypatch, name, value, code):
    monkeypatch.setenv(name, value)
    assert main(["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == code


def test_a_restore_point_backup_tags_its_snapshot_and_never_prunes(job):
    assert main(["cell-backup", "--retention", "restore-point", "--captured-at", CAPTURED]) == 0
    run = [entry["argv"] for entry in calls(job)]
    assert [argv[0] for argv in run] == ["snapshots", "backup"]
    assert run[1][4:6] == ["--tag", RESTORE_POINT_TAG]
    assert (job / "report").read_text().split()[0] == SNAPSHOT


@pytest.fixture
def repository(job, restic_binary, monkeypatch):
    """The job's volume backed up by the real restic into a repository under the test's folder."""
    (job / "bin" / "restic").unlink()
    monkeypatch.setenv("RESTIC_REPOSITORY", str(job / "repository"))
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(job / "restic-cache"))
    return job / "repository"


def restic_snapshots():
    listed = subprocess.run(["restic", "snapshots", "--json"], capture_output=True, check=True).stdout
    return json.loads(listed)


def backed_up(job, retention):
    assert main(["cell-backup", "--retention", retention, "--captured-at", CAPTURED]) == 0
    return (job / "report").read_text().split()[0]


def test_a_restore_point_survives_a_prune_in_the_same_hour(job, repository):
    # In one hour, retention keeps only the newest and the oldest snapshot; the dropped one shows the prune ran.
    oldest = backed_up(job, "none")
    point = backed_up(job, "restore-point")
    dropped = backed_up(job, "none")
    newest = backed_up(job, "hourly")
    tags = {snapshot["id"]: snapshot.get("tags", []) for snapshot in restic_snapshots()}
    assert dropped not in tags
    assert set(tags) == {oldest, point, newest}
    assert tags[point] == [RESTORE_POINT_TAG]


def test_a_prune_after_fourteen_days_removes_the_restore_point_tag(job, repository):
    subprocess.run(["restic", "init"], capture_output=True, check=True)
    now = datetime.now()
    for days in (15, 2):
        taken = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["restic", "backup", "--host", CELL, "--tag", RESTORE_POINT_TAG, "--time", taken,
                        str(job / "data" / "vault")], capture_output=True, check=True)
    backed_up(job, "daily")
    age = {round((now.astimezone() - datetime.fromisoformat(snapshot["time"])).total_seconds() / 86400):
           snapshot.get("tags", []) for snapshot in restic_snapshots()}
    # Fifteen days back is the newest of its week, so weekly retention keeps it without the tag.
    assert RESTORE_POINT_TAG not in age[15]
    assert age[2] == [RESTORE_POINT_TAG]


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


def store_volume(job, monkeypatch):
    import sqlite3

    from evermatter import embedded_lease, state_migration, state_paths
    from evermatter.collection_store import connection, derived_rows, schema

    monkeypatch.setenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "1")
    key = state_paths.vault_state_key(job / "data/vault")
    directory = job / "data/host/.local/state/evermatter/state" / key
    directory.mkdir(parents=True)
    (directory / state_migration.MANIFEST_NAME).write_text(json.dumps({
        "version": 1, "vault_identity": key, "descriptors": [state_migration.VAULT_STORE_COMPATIBILITY_ID],
        "state": "complete", "families": {},
    }))
    with closing(sqlite3.connect(directory / connection.STORE_FILENAME)) as db, db:
        db.execute("CREATE TABLE store_meta(key TEXT, value TEXT)")
        db.execute("INSERT INTO store_meta VALUES (?, ?)", (schema.META_SCHEMA_VERSION, schema.VAULT_STORE_SCHEMA_VERSION))
        db.execute("CREATE TABLE store_mode(id INTEGER, mode TEXT)")
        db.execute("INSERT INTO store_mode VALUES (1, 'store')")
    with closing(sqlite3.connect(directory / embedded_lease.DATABASE_NAME)) as db, db:
        db.execute("CREATE TABLE leases(name TEXT)")
    (directory / derived_rows.FILENAME).write_bytes(b"derived")
    return directory


@pytest.mark.parametrize("missing", ["collections.sqlite", "collections-derived.sqlite", "writer-leases.sqlite"])
def test_a_snapshot_missing_a_store_member_cannot_replace_the_last_backup(job, repository, monkeypatch, missing):
    directory = store_volume(job, monkeypatch)
    good = backed_up(job, "none")
    # A same-named file elsewhere in the snapshot is no substitute for the cell's state.
    (job / "data/vault" / missing).write_bytes((directory / missing).read_bytes())
    monkeypatch.setattr(cell_backup, "STATE_EXCLUDES", (*cell_backup.STATE_EXCLUDES, missing))
    assert main(["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == "BACKUP_STORE_INCOMPLETE"
    assert [snapshot["id"] for snapshot in restic_snapshots()] == [good]


@pytest.mark.parametrize("retention", ["restore-point", "daily", "none"])
def test_an_incomplete_snapshot_is_forgotten_and_no_other(job, monkeypatch, retention):
    """Defect: a refused snapshot keeps its restore-point tag for the whole window and takes retention slots."""
    store_volume(job, monkeypatch)
    assert main(["cell-backup", "--retention", retention, "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == "BACKUP_STORE_INCOMPLETE"
    # The listing of the stand-in restic is empty, so no member is in the snapshot.
    assert [entry["argv"] for entry in calls(job) if entry["argv"][0] == "forget"] == [["forget", SNAPSHOT]]


def test_a_snapshot_that_cannot_be_listed_is_kept(job, monkeypatch):
    """Defect: a listing that failed on the network counted as an incomplete snapshot, and a good one was forgotten."""
    store_volume(job, monkeypatch)
    monkeypatch.setenv("RESTIC_FAIL", "ls")
    assert main(["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == "BACKUP_FAILED"
    assert all(entry["argv"][0] != "forget" for entry in calls(job))


def fill(path):
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE sample(body TEXT)")
        db.executemany("INSERT INTO sample VALUES (?)", [("text" * 500,)] * 50)


def break_last_page(path):
    with path.open("r+b") as raw:
        raw.seek(path.stat().st_size - 4096)
        raw.write(b"\xff" * 4096)


@pytest.mark.parametrize("name", ["collections.sqlite", "writer-leases.sqlite"])
def test_a_damaged_store_stops_the_prune_and_keeps_its_snapshot(job, monkeypatch, name):
    """Defect: one readable row and the right size pass a store with a broken page, and the prune drops good copies."""
    path = store_volume(job, monkeypatch) / name
    monkeypatch.setattr(cell_backup, "_verify_store", lambda snapshot, required: True)
    fill(path)
    assert backed_up(job, "daily") == SNAPSHOT
    break_last_page(path)
    (job / "calls").unlink()
    assert main(["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == "BACKUP_STORE_DAMAGED"
    # The refused snapshot is the only copy of the newest saves outside the cell, so it stays.
    assert all(entry["argv"][0] != "forget" for entry in calls(job))


@pytest.mark.parametrize("retention", ["none", "restore-point"])
def test_a_damaged_store_fails_the_backup_before_an_upgrade_or_a_move(job, monkeypatch, retention):
    """Defect: the backup passes, the volume is given up, and then the restore of the same bytes is refused."""
    path = store_volume(job, monkeypatch) / "collections.sqlite"
    monkeypatch.setattr(cell_backup, "_verify_store", lambda snapshot, required: True)
    fill(path)
    break_last_page(path)
    assert main(["cell-backup", "--retention", retention, "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == "BACKUP_STORE_DAMAGED"


@pytest.mark.parametrize("retention", ["daily", "none"])
def test_a_store_that_cannot_be_read_keeps_its_snapshot(job, monkeypatch, retention):
    """Defect: a broken page among the first that the check reads counted as a missing store, and the snapshot with
    the newest saves was forgotten."""
    path = store_volume(job, monkeypatch) / "collections.sqlite"
    with path.open("r+b") as raw:
        raw.seek(4096)
        raw.write(b"\xff" * (path.stat().st_size - 4096))
    assert main(["cell-backup", "--retention", retention, "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == "BACKUP_STORE_DAMAGED"
    assert all(entry["argv"][0] != "forget" for entry in calls(job))


def test_a_word_index_behind_its_text_is_no_damage(job, monkeypatch):
    """Defect: a fault that the cell can rebuild stops its backups, its upgrades and its restores."""
    import sqlite3
    from contextlib import closing

    path = store_volume(job, monkeypatch) / "collections.sqlite"
    monkeypatch.setattr(cell_backup, "_verify_store", lambda snapshot, required: True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE VIRTUAL TABLE words USING fts5(body)")
        db.execute("INSERT INTO words VALUES ('first')")
        db.execute("UPDATE words_content SET c0 = 'second'")
        db.commit()
        assert db.execute("PRAGMA quick_check").fetchall() != [("ok",)]
    assert backed_up(job, "daily") == SNAPSHOT
    fill(path)
    break_last_page(path)
    assert main(["cell-backup", "--retention", "daily", "--captured-at", CAPTURED]) == 1


def test_the_coordinators_log_is_read_with_it(job, monkeypatch):
    """Defect: a coordinator that a killed cell left with its log would fail each daily backup on a read-only mount."""
    import sqlite3
    from contextlib import closing

    from evermatter import cell_backup_store

    path = store_volume(job, monkeypatch) / "writer-leases.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO leases VALUES ('sample')")
        db.commit()
        killed = job / "killed" / path.name
        killed.parent.mkdir()
        for suffix in ("", "-wal"):
            (killed.parent / (killed.name + suffix)).write_bytes((path.parent / (path.name + suffix)).read_bytes())
    before = sorted(killed.parent.iterdir())
    assert not cell_backup_store.damaged({str(killed): 1, str(killed) + "-wal": 1})
    assert sorted(killed.parent.iterdir()) == before


def test_a_store_manifest_without_its_store_fails_a_restic_restore(job, repository, monkeypatch):
    directory = store_volume(job, monkeypatch)
    (directory / "collections.sqlite").unlink()
    monkeypatch.delenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS")
    snapshot = backed_up(job, "none")
    monkeypatch.setenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "1")
    assert main(["cell-restore", "--snapshot", snapshot]) == 1
    assert (job / "report").read_text() == "RESTORE_STORE_INCOMPLETE"


@pytest.mark.parametrize("name", ["collections.sqlite", "writer-leases.sqlite", ".state-migration.json"])
def test_an_incomplete_store_clone_leaves_the_destination_alone(job, monkeypatch, name):
    path = store_volume(job, monkeypatch) / name
    path.unlink()
    (job / "data").rename(job / "clone")
    (job / "data/host").mkdir(parents=True)
    (job / "data/vault").mkdir()
    prior = job / "data/vault/prior"
    prior.touch()
    assert main(["cell-restore", "--from-clone"]) == 1
    assert (job / "report").read_text() == "RESTORE_STORE_INCOMPLETE"
    assert prior.exists()


@pytest.mark.parametrize("name", ["collections.sqlite", "writer-leases.sqlite"])
def test_an_attempts_own_clone_goes_back_with_the_damage_that_it_had(job, monkeypatch, name):
    """Defect: a cell on local storage upgrades beside its backup. The target fails, the clone is refused for a page
    that was broken before, and a cell that served stays down."""
    path = store_volume(job, monkeypatch) / name
    fill(path)
    break_last_page(path)
    before = path.read_bytes()
    (job / "data").rename(job / "clone")
    (job / "data/host").mkdir(parents=True)
    (job / "data/vault").mkdir()
    assert main(["cell-restore", "--from-clone"]) == 0
    assert path.read_bytes() == before
    # The same bytes from the repository are refused: an older copy can be whole.
    assert main(["cell-restore", "--snapshot", SNAPSHOT]) == 1
    assert (job / "report").read_text() == "RESTORE_STORE_INCOMPLETE"


@pytest.mark.parametrize("name", ["collections.sqlite", "writer-leases.sqlite", ".state-migration.json"])
def test_a_volume_that_lost_a_part_is_incomplete_and_not_damaged(job, monkeypatch, name):
    """Defect: a lost coordinator reports damage, and that runbook stops a cell whose process may hold the only copy."""
    (store_volume(job, monkeypatch) / name).unlink()
    monkeypatch.setattr(cell_backup, "_verify_store", lambda snapshot, required: True)
    assert main(["cell-backup", "--retention", "none", "--captured-at", CAPTURED]) == 1
    assert (job / "report").read_text() == "BACKUP_STORE_INCOMPLETE"


def test_a_file_cell_needs_no_store_listing(job, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "1")
    assert backed_up(job, "none") == SNAPSHOT
    assert all(call["argv"][0] != "ls" for call in calls(job))
