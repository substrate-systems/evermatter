"""The disk report and the owner's warning: figures the owner can act on, with unknown kept visible."""

import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from evermatter import disk_report, doctor, media_store, originals, state_paths

GiB = 1024**3
UPLOAD_FLOOR = 50 * GiB
TOTAL = 1000 * GiB  # one percent of it is the ten-GiB hard floor
OBSERVED = "2026-01-02T03:04:05+00:00"  # an invented inventory time


def personal_vault_with_floor(vault, monkeypatch, *, free):  # noqa: F811
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"vaults": {str(vault): {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR}}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free, total=TOTAL, used=TOTAL - free))


def recorded(monkeypatch, *, originals_bytes, evicted=0):
    """The inventory that the media worker last recorded: bound originals' bytes, the evicted count and its time."""
    monkeypatch.setattr(media_store, "recorded_local_originals",
                        lambda _vault: {"bytes": originals_bytes, "observed_at": OBSERVED, "evicted": evicted})


def test_the_doctor_line_says_when_the_originals_were_counted_and_never_shows_a_small_figure_as_zero(
    vault, monkeypatch,  # noqa: F811
):
    """Catches a line that reads a days-old inventory as a figure of now, and "0.0 GiB" for three mebibytes."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    recorded(monkeypatch, originals_bytes=3 * 1024**2)
    monkeypatch.setattr(disk_report, "_state_bytes", lambda _vault: disk_report._State(0, True))

    line = disk_report.describe(disk_report.report(vault))

    assert f"In use (originals counted {OBSERVED}): originals under 0.1 GiB," in line
    assert "state 0.0 GiB" in line


def test_a_figure_that_was_never_counted_is_unknown_not_zero(vault, monkeypatch):  # noqa: F811
    """Catches a report that turns an uncounted originals total into 0 bytes and reports the rest as 'other'."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)

    figures = disk_report.report(vault)

    assert (figures["free_bytes"], figures["total_bytes"], figures["hard_floor_bytes"]) == (200 * GiB, TOTAL, 10 * GiB)
    assert figures["categories"]["originals"] is None and figures["categories"]["other"] is None
    assert figures["originals_observed_at"] is None and figures["other_as_of"] is None
    assert "originals unknown" in disk_report.describe(figures)
    assert doctor._check_disk_usage(vault).details["categories"]["originals"] is None


def test_other_is_the_rest_of_the_used_bytes_as_of_the_inventory_it_rests_on(vault, monkeypatch):  # noqa: F811
    """Catches an 'other' figure that reads as current when it rests on an inventory taken earlier."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    recorded(monkeypatch, originals_bytes=300 * GiB)
    monkeypatch.setattr(disk_report, "_state_bytes", lambda _vault: disk_report._State(20 * GiB, True))
    monkeypatch.setattr(disk_report, "_backup_bytes", lambda _vault: disk_report._Backups(5 * GiB, True))

    figures = disk_report.report(vault)

    assert figures["categories"] == {"originals": 300 * GiB, "state": 20 * GiB, "backups": 5 * GiB,
                                     "other": TOTAL - 200 * GiB - 325 * GiB}
    assert figures["originals_observed_at"] == figures["other_as_of"] == OBSERVED


def test_other_is_unknown_when_the_inventory_and_the_volume_disagree(vault, monkeypatch):  # noqa: F811
    """Catches a negative or invented 'other' when the inventory is older than a deletion the volume already shows."""
    personal_vault_with_floor(vault, monkeypatch, free=900 * GiB)  # the volume uses 100 GiB
    recorded(monkeypatch, originals_bytes=300 * GiB)
    monkeypatch.setattr(disk_report, "_state_bytes", lambda _vault: disk_report._State(1 * GiB, True))

    figures = disk_report.report(vault)

    assert figures["categories"]["originals"] == 300 * GiB
    assert figures["categories"]["other"] is None and figures["other_as_of"] is None


def test_state_on_another_volume_is_not_taken_from_this_volumes_used_bytes(vault, monkeypatch):  # noqa: F811
    """Catches a state directory on its own disk (a mounted state root) subtracted from the vault volume's use."""
    elsewhere = tempfile.mkdtemp(dir="/dev/shm")  # a second filesystem is the point of this test
    try:
        if Path(elsewhere).stat().st_dev == vault.stat().st_dev:
            pytest.skip("this machine has no second filesystem at /dev/shm")
        (Path(elsewhere) / "state.bin").write_bytes(b"x" * 4096)
        monkeypatch.setattr(state_paths, "vault_state_dir", lambda _vault: Path(elsewhere))
        personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
        recorded(monkeypatch, originals_bytes=300 * GiB)

        figures = disk_report.report(vault)
    finally:
        shutil.rmtree(elsewhere, ignore_errors=True)

    assert figures["state_on_vault_volume"] is False
    assert figures["categories"]["state"] > 0
    assert figures["categories"]["other"] == TOTAL - 200 * GiB - 300 * GiB


def backup_configuration(vault, monkeypatch, repository: str) -> None:  # noqa: F811
    """Point the owner's backup configuration at ``repository`` for this vault, outside the vault as it must be."""
    password = vault.parent / "backup-password"
    password.write_text("an invented secret")
    config = vault.parent / "backup.json"
    config.write_text(json.dumps({"vaults": {str(vault.resolve()): {
        "repository": repository, "password_file": str(password)}}}))
    monkeypatch.setenv("EVERMATTER_VAULT_BACKUP_CONFIG", str(config))


@pytest.mark.skipif(not disk_report._REPORTS_ALLOCATION,
                    reason="Windows reports no allocated blocks; the next test covers the unknown figure")
def test_backups_are_the_local_repository_that_the_backup_configuration_names(vault, monkeypatch):  # noqa: F811
    """Catches a backups figure guessed from a directory name instead of read from the configured repository."""
    repository = vault.parent / "snapshots"
    repository.mkdir()
    (repository / "pack.bin").write_bytes(b"x" * 20_000)
    (vault.parent / "backups").mkdir()  # a directory with a backup-like name that the configuration does not name
    (vault.parent / "backups" / "stray.bak").write_bytes(b"x" * 90_000)
    backup_configuration(vault, monkeypatch, str(repository))
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    recorded(monkeypatch, originals_bytes=300 * GiB)
    monkeypatch.setattr(disk_report, "_state_bytes", lambda _vault: disk_report._State(0, True))

    figures = disk_report.report(vault)

    assert 20_000 <= figures["categories"]["backups"] < 90_000
    assert figures["backups_unknown_reason"] is None


def test_a_system_that_reports_no_allocated_blocks_leaves_state_and_backups_unknown(vault, monkeypatch):  # noqa: F811
    """Catches a disk report that fails, or counts zero, on a system without `st_blocks` (Windows), so that setup
    and doctor stop there."""
    repository = vault.parent / "snapshots"
    repository.mkdir()
    (repository / "pack.bin").write_bytes(b"x" * 20_000)
    backup_configuration(vault, monkeypatch, str(repository))
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    recorded(monkeypatch, originals_bytes=300 * GiB)
    monkeypatch.setattr(disk_report, "_REPORTS_ALLOCATION", False)

    figures = disk_report.report(vault)

    assert figures["categories"]["backups"] is None
    assert figures["backups_unknown_reason"]
    assert figures["categories"]["state"] is None
    assert figures["categories"]["other"] is None


def test_without_allocated_blocks_and_with_no_backup_the_rest_of_the_disk_is_unknown(vault, monkeypatch):  # noqa: F811
    """Catches a report that adds the originals to an unmeasured state on the vault's volume and fails, where no
    backup is configured to stop the sum earlier."""
    monkeypatch.delenv("EVERMATTER_VAULT_BACKUP_CONFIG", raising=False)
    state_paths.vault_state_dir(vault).mkdir(parents=True, exist_ok=True)
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    recorded(monkeypatch, originals_bytes=300 * GiB)
    monkeypatch.setattr(disk_report, "_REPORTS_ALLOCATION", False)

    figures = disk_report.report(vault)

    assert figures["categories"]["state"] is None
    assert figures["categories"]["other"] is None


@pytest.mark.parametrize(("repository", "reason"), [
    (None, "no backup is configured"),
    ("s3:storage.invalid/bucket", "remote"),
], ids=["not-configured", "remote"])
def test_backups_that_use_none_of_this_disk_are_unknown_with_a_reason_and_leave_other_whole(
    vault, monkeypatch, repository, reason,  # noqa: F811
):
    """Catches a backups figure of 0 for a repository that was never measured, or taken from a remote store."""
    if repository is None:
        monkeypatch.delenv("EVERMATTER_VAULT_BACKUP_CONFIG", raising=False)
    else:
        backup_configuration(vault, monkeypatch, repository)
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    recorded(monkeypatch, originals_bytes=300 * GiB)
    monkeypatch.setattr(disk_report, "_state_bytes", lambda _vault: disk_report._State(20 * GiB, True))

    figures = disk_report.report(vault)

    assert figures["categories"]["backups"] is None and reason in figures["backups_unknown_reason"]
    assert figures["categories"]["other"] == TOTAL - 200 * GiB - 320 * GiB
    assert "Backups unknown" in disk_report.describe(figures)


def test_the_cached_originals_are_reported_as_a_part_of_the_originals_not_a_category(vault, monkeypatch):  # noqa: F811
    """Catches cached copies counted twice: once in the originals and again as a category of their own."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    monkeypatch.setattr(media_store, "cached_bytes", lambda _vault, seconds=None: 7 * GiB)

    figures = disk_report.report(vault)

    assert figures["cached_originals_bytes"] == 7 * GiB
    assert "cached_originals_bytes" not in figures["categories"] and "derived_cache" not in figures["categories"]


def test_the_owner_is_warned_before_writes_are_refused_and_not_before(vault, monkeypatch):  # noqa: F811
    """Catches a warning that comes only with the refusal, or one that cries wolf with room to spare."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    assert disk_report.warning(vault) is None

    personal_vault_with_floor(vault, monkeypatch, free=25 * GiB)  # above the 10 GiB floor, below twice it and 3 %
    line = disk_report.warning(vault)

    assert line == "Evermatter's disk has 25 GiB free; saves stop at 10 GiB."


def test_a_vault_with_no_upload_floor_is_warned_from_the_volume_sized_floor(
    vault, monkeypatch,  # noqa: F811
):
    """Catches a vault with no floor, whose volume fills with nothing said, because the owner set no floor."""
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"vaults": {str(vault): {"store": "test"}}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=GiB, total=TOTAL, used=TOTAL - GiB))

    line = disk_report.warning(vault)

    assert line == "Evermatter's disk has 1.0 GiB free; saves stop at 10 GiB."
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=200 * GiB, total=TOTAL, used=0))
    assert disk_report.warning(vault) is None


def queue_open_saves(vault, *, ages_seconds):  # noqa: F811
    """Leave one queued save per age, oldest first, in the vault's real intake store."""
    import time

    from evermatter import write_intake

    now = time.time()
    with write_intake._write(vault, create=True) as database:
        for number, age in enumerate(ages_seconds):
            accepted_at = now - age
            database.execute(
                "INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at) "
                "VALUES (?, 'remember', '{}', '{}', 'queued', ?, ?, ?)",
                (f"{number:032x}", accepted_at, accepted_at, accepted_at))


def test_the_warning_reads_the_oldest_open_save_without_counting_the_queue(vault, monkeypatch):  # noqa: F811
    """Catches a warning that pays for the queue's full status on every recall: it must read the oldest save only."""
    from evermatter import write_intake

    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    queue_open_saves(vault, ages_seconds=[900, 40, 10])
    monkeypatch.setattr(write_intake, "status", lambda *a, **k: pytest.fail("the warning counted the queue"))

    assert disk_report.warning(vault) == "A queued save has waited 15 minutes."


def test_the_oldest_open_save_is_found_by_two_index_seeks_whatever_the_queue_length(vault):  # noqa: F811
    """Catches a rewrite of the queue-age read into a scan that grows with the queue."""
    from evermatter import write_intake

    queue_open_saves(vault, ages_seconds=[30, 20])
    with write_intake._store(vault, mode="read") as conn:
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + write_intake._OLDEST_OPEN_SQL,
                                               write_intake._OPEN_STATES)]

    assert plan and not any(step.startswith("SCAN intake") for step in plan), plan


def test_a_queue_that_cannot_be_read_raises_no_alarm(vault, monkeypatch):  # noqa: F811
    """Catches an alarm built on an unreadable queue: an unknown reading must stay silent, not read as 0 or old."""
    from evermatter import write_intake

    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    monkeypatch.setattr(write_intake, "_store", lambda *a, **k: (_ for _ in ()).throw(OSError("unreadable")))

    assert write_intake.oldest_open_age(vault) is None
    assert disk_report.warning(vault) is None


def test_evicted_originals_are_said_to_stay_away_while_space_is_below_the_upload_floor(vault, monkeypatch):  # noqa: F811
    """Catches an owner who finds out only on opening a file that the evicted original cannot come back."""
    personal_vault_with_floor(vault, monkeypatch, free=40 * GiB)  # below the upload floor, above the warning line
    recorded(monkeypatch, originals_bytes=GiB, evicted=3)

    assert disk_report.warning(vault) == "Files that Evermatter moved off this disk cannot come back until 50 GiB is free."

    recorded(monkeypatch, originals_bytes=GiB, evicted=0)
    assert disk_report.warning(vault) is None
    personal_vault_with_floor(vault, monkeypatch, free=70 * GiB)
    recorded(monkeypatch, originals_bytes=GiB, evicted=3)
    assert disk_report.warning(vault) is None


def test_media_status_carries_the_disk_figures_with_unknown_kept_null(vault, monkeypatch):  # noqa: F811
    """Catches an owner who can read the job counts but not where the disk went, or a null shown as 0."""
    from evermatter import commands

    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)

    status = commands.op_process_media(vault, operation="status")

    assert status["disk"]["free_bytes"] == 200 * GiB
    assert status["disk"]["categories"]["originals"] is None
