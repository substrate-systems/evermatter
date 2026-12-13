"""A content floor re-reads a page whose name a background rewrite replaced while the floor read it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evermatter import reserved_paths

PAGE = "Knowledge Base/Evidence/Notes/page.bin"


def _replace_after_open(monkeypatch, page: Path, swaps: int) -> None:
    """Replace the page's name once per attempt, between the open and the read, for `swaps` attempts."""
    real = reserved_paths._require_current_generic_directory  # noqa: SLF001 - the one seam between open and read
    left = [swaps]

    def swap_then_check(filesystem, parent):
        # A swap makes the read of that attempt fail, so the next call to this check is the next attempt's.
        if left[0] > 0:
            left[0] -= 1
            staged = page.with_name("page.next")
            staged.write_bytes(page.read_bytes())
            os.replace(staged, page)
        return real(filesystem, parent)

    monkeypatch.setattr(reserved_paths, "_require_current_generic_directory", swap_then_check)


def _count_attempts(monkeypatch) -> list[int]:
    """Count how many times the held reader is entered, one per attempt."""
    real = reserved_paths._read_generic_bytes_held  # noqa: SLF001 - one entry per attempt
    attempts = [0]

    def counted(*args, **kwargs):
        attempts[0] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(reserved_paths, "_read_generic_bytes_held", counted)
    return attempts


@pytest.fixture
def page(vault: Path) -> Path:
    path = vault / PAGE
    path.parent.mkdir(parents=True)
    path.write_bytes(b"saved just now")
    return path


def test_a_floor_read_outlasts_a_rewrite_that_replaces_the_name_twice(vault, page, monkeypatch) -> None:
    """Defect: a rewrite of a just-saved page made the floor's read fail, so the reply lost the page."""
    _replace_after_open(monkeypatch, page, swaps=2)

    read = reserved_paths.read_generic_bytes(vault, PAGE, retries=reserved_paths.FLOOR_READ_RETRIES)

    assert read.data == b"saved just now"


def test_a_floor_read_that_keeps_losing_the_race_still_refuses(vault, page, monkeypatch) -> None:
    """The bound holds: a read that loses every attempt refuses, so the floor denies as for a withheld one."""
    _replace_after_open(monkeypatch, page, swaps=3)
    attempts = _count_attempts(monkeypatch)

    with pytest.raises(reserved_paths.ReservedPathLeafError) as lost:
        reserved_paths.read_generic_bytes(vault, PAGE, retries=reserved_paths.FLOOR_READ_RETRIES)

    assert lost.value.code == "IDENTITY_CHANGED"
    assert attempts[0] == reserved_paths.FLOOR_READ_RETRIES + 1


def test_a_plain_read_asks_for_no_retry(vault, page, monkeypatch) -> None:
    """Only a floor opts in: any other reader keeps seeing the replaced name as a refusal."""
    _replace_after_open(monkeypatch, page, swaps=1)

    with pytest.raises(reserved_paths.ReservedPathLeafError) as lost:
        reserved_paths.read_generic_bytes(vault, PAGE)

    assert lost.value.code == "IDENTITY_CHANGED"


def test_a_page_with_a_second_name_is_never_read_again_as_a_race(vault, page, monkeypatch) -> None:
    """A second hard link may be a private name: it stays a refusal however many reads are allowed."""
    os.link(page, page.with_name("second-name.bin"))
    attempts = _count_attempts(monkeypatch)

    with pytest.raises(reserved_paths.ReservedPathLeafError) as refused:
        reserved_paths.read_generic_bytes(vault, PAGE, retries=reserved_paths.FLOOR_READ_RETRIES)

    assert refused.value.code == "RESERVED_PATH"
    assert attempts[0] == 1
