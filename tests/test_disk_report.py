"""The disk report and the owner's warning: figures the owner can act on, with unknown kept visible."""

import json
import shutil
from types import SimpleNamespace

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from exomem import disk_report, doctor, originals

GiB = 1024**3
UPLOAD_FLOOR = 50 * GiB
TOTAL = 1000 * GiB  # one percent of it is the ten-GiB hard floor


def personal_vault_with_floor(vault, monkeypatch, *, free):  # noqa: F811
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"vaults": {str(vault): {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR}}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free, total=TOTAL, used=TOTAL - free))


def test_a_figure_that_was_never_counted_is_unknown_not_zero(vault, monkeypatch):  # noqa: F811
    """Catches a report that turns an uncounted originals total into 0 bytes and reports the rest as 'other'."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)

    figures = disk_report.report(vault)

    assert (figures["free_bytes"], figures["total_bytes"], figures["hard_floor_bytes"]) == (200 * GiB, TOTAL, 10 * GiB)
    assert figures["categories"]["originals"] is None and figures["categories"]["other"] is None
    assert "originals unknown" in disk_report.describe(figures)
    assert doctor._check_disk_usage(vault).details["categories"]["originals"] is None


def test_the_owner_is_warned_before_writes_are_refused_and_not_before(vault, monkeypatch):  # noqa: F811
    """Catches a warning that comes only with the refusal, or one that cries wolf with room to spare."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)
    assert disk_report.warning(vault) is None

    personal_vault_with_floor(vault, monkeypatch, free=25 * GiB)  # above the 10 GiB floor, below twice it and 3 %
    line = disk_report.warning(vault)

    assert line == "Evermatter's disk has 25 GB free; saves stop at 10 GB."


def test_an_unknown_disk_never_raises_an_alarm(vault, monkeypatch):  # noqa: F811
    """Catches a vault with no floor, whose free space means nothing, warned as if it were about to refuse."""
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"vaults": {str(vault): {"store": "test"}}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=GiB, total=TOTAL, used=TOTAL - GiB))

    assert disk_report.warning(vault) is None


def test_media_status_carries_the_disk_figures_with_unknown_kept_null(vault, monkeypatch):  # noqa: F811
    """Catches an owner who can read the job counts but not where the disk went, or a null shown as 0."""
    from exomem import commands

    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)

    status = commands.op_process_media(vault, operation="status")

    assert status["disk"]["free_bytes"] == 200 * GiB
    assert status["disk"]["categories"]["originals"] is None
