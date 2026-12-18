"""A held directory lists every entry, whatever reading its own descriptor has already done.

A listing through the held descriptor, or a dup of it, shares that descriptor's read position. On btrfs that position
also hides entries created since it was last rewound, so a vault batch reported its own new file as an outside
change. A partly read listing of the held descriptor shows the shared position on any filesystem.
"""

from __future__ import annotations

import os

import pytest

from evermatter import directory_listing

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows lists folders by path, not by a held descriptor")


def test_a_listing_sees_every_entry_while_another_reading_of_the_held_descriptor_is_open(tmp_path):
    for name in ("stage-0.tmp", "stage-1.tmp"):
        (tmp_path / name).write_bytes(b"")
    held = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with os.scandir(held) as earlier:
            next(earlier)
            assert sorted(directory_listing.names(held)) == ["stage-0.tmp", "stage-1.tmp"]
    finally:
        os.close(held)
