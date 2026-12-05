"""The disk report and the owner's warning: figures the owner can act on, with unknown kept visible."""

import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from exomem import disk_report, doctor, media_store, originals, state_paths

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
    monkeypatch.setattr(disk_report, "_state_bytes", lambda _vault: disk_report._State(20 * GiB, 5 * GiB, True))

    figures = disk_report.report(vault)

    assert figures["categories"] == {"originals": 300 * GiB, "state": 20 * GiB, "backups": 5 * GiB,
                                     "other": TOTAL - 200 * GiB - 325 * GiB}
    assert figures["originals_observed_at"] == figures["other_as_of"] == OBSERVED


def test_other_is_unknown_when_the_inventory_and_the_volume_disagree(vault, monkeypatch):  # noqa: F811
    """Catches a negative or invented 'other' when the inventory is older than a deletion the volume already shows."""
    personal_vault_with_floor(vault, monkeypatch, free=900 * GiB)  # the volume uses 100 GiB
    recorded(monkeypatch, originals_bytes=300 * GiB)
    monkeypatch.setattr(disk_report, "_state_bytes", lambda _vault: disk_report._State(1 * GiB, 0, True))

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

    assert line == "Evermatter's disk has 25 GB free; saves stop at 10 GB."


def test_a_vault_with_no_upload_floor_is_warned_from_the_volume_sized_floor_without_a_stop_promised(
    vault, monkeypatch,  # noqa: F811
):
    """Catches a vault with no floor, whose volume fills with nothing said, because the owner set no floor."""
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"vaults": {str(vault): {"store": "test"}}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=GiB, total=TOTAL, used=TOTAL - GiB))

    line = disk_report.warning(vault)

    assert line is not None and "1.0 GB free" in line and "no floor is set" in line
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=200 * GiB, total=TOTAL, used=0))
    assert disk_report.warning(vault) is None


def test_evicted_originals_are_said_to_stay_away_while_space_is_below_the_upload_floor(vault, monkeypatch):  # noqa: F811
    """Catches an owner who finds out only on opening a file that the evicted original cannot come back."""
    personal_vault_with_floor(vault, monkeypatch, free=40 * GiB)  # below the upload floor, above the warning line
    recorded(monkeypatch, originals_bytes=GiB, evicted=3)

    assert disk_report.warning(vault) == "Files that Evermatter moved off this disk cannot come back until 50 GB is free."

    recorded(monkeypatch, originals_bytes=GiB, evicted=0)
    assert disk_report.warning(vault) is None
    personal_vault_with_floor(vault, monkeypatch, free=70 * GiB)
    recorded(monkeypatch, originals_bytes=GiB, evicted=3)
    assert disk_report.warning(vault) is None


def test_media_status_carries_the_disk_figures_with_unknown_kept_null(vault, monkeypatch):  # noqa: F811
    """Catches an owner who can read the job counts but not where the disk went, or a null shown as 0."""
    from exomem import commands

    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)

    status = commands.op_process_media(vault, operation="status")

    assert status["disk"]["free_bytes"] == 200 * GiB
    assert status["disk"]["categories"]["originals"] is None
