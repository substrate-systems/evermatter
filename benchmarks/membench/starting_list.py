"""The plan list that a new vault starts with, taken out of a corpus that declares its own collections.

``init_vault`` writes one empty plan list, with an id of its own each time, into every new vault. A frozen or counted
corpus names every collection it holds and must come out the same on each build, so its seed removes the list. A rig
that measures the product as people get it (``membench/outcome``) keeps it.
"""

from __future__ import annotations

import shutil
from pathlib import Path


def remove_starting_list(vault: Path) -> None:
    """Remove the list right after ``init_vault``, before the corpus writes; a release without the list has none."""
    from evermatter.kbdir import managed_root

    planning = managed_root(vault) / "Planning"
    if planning.is_dir():
        shutil.rmtree(planning)
