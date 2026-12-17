"""A held directory lists a file created after an earlier listing of it.

On btrfs a listing through the held descriptor (or a dup of it) misses entries created since its read position was
last rewound, so a vault batch reported its own new file as an outside change. CI runs on ext4, where this passes
either way; on a btrfs checkout it fails if a listing goes back through the held descriptor.
"""

from __future__ import annotations

import os

import pytest

from evermatter import directory_listing

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows lists folders by path, not by a held descriptor")


def test_a_listing_after_a_create_sees_the_new_file(tmp_path):
    held = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert directory_listing.names(held) == []
        os.close(os.open("stage-0.tmp", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=held))
        assert directory_listing.names(held) == ["stage-0.tmp"]
    finally:
        os.close(held)
