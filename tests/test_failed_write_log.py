"""The log line of a failed write says "partial write" only when some files stayed updated."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from evermatter import create_file
from evermatter import vault as vault_module

PLAIN = "Knowledge Base/Notes/plain.txt"


def _fail_after_the_file_landed(monkeypatch: pytest.MonkeyPatch, file: Path, *, changed_by_hand: bool) -> None:
    def fail(path: Path) -> None:
        if path == file:
            if changed_by_hand:
                path.write_bytes(b"another writer\n")
                moved = path.stat().st_mtime_ns + 1_000_000
                os.utime(path, ns=(moved, moved))
            raise RuntimeError("the disk failed")

    monkeypatch.setattr(vault_module, "_after_batch_destination_published", fail)


@pytest.mark.parametrize("changed_by_hand", [False, True])
def test_only_an_incomplete_rollback_is_logged_as_a_partial_write(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, changed_by_hand: bool,
) -> None:
    file = vault / PLAIN
    _fail_after_the_file_landed(monkeypatch, file, changed_by_hand=changed_by_hand)
    with caplog.at_level(logging.INFO), pytest.raises((RuntimeError, vault_module.BatchWriteError)):
        create_file.create_file(vault, path=PLAIN, content="Words.\n")
    assert file.exists() is changed_by_hand
    lines = [record for record in caplog.records if record.name == create_file.log.name]
    assert ["partial write" in record.getMessage() for record in lines] == [changed_by_hand]
    assert lines[0].exc_info is not None


def test_an_error_with_a_code_is_one_line_that_claims_nothing_about_the_files(caplog: pytest.LogCaptureFixture) -> None:
    error = vault_module.PathGuardError("PATH_GUARD_CHANGED", "the target changed")
    with caplog.at_level(logging.INFO):
        vault_module.log_failed_write(logging.getLogger("a writer"), "edit", error)
    (record,) = caplog.records
    assert record.getMessage() == "edit stopped code=PATH_GUARD_CHANGED" and record.exc_info is None
