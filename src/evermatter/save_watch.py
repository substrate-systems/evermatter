"""Whether the files that a save was stated from are still the same when the core commits it.

To look at them takes a walk of the vault's folders, whose time grows with the vault, and the core asks while every other
writer waits for it. So the walk runs just before the core is asked, and the answer inside the commit is a short one while
no writer of the vault has committed since. The core refuses a save at the start of its turn once one has, and the walk
runs again outside."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING

from . import writer_lease

if TYPE_CHECKING:
    from .governance.artifact_census import VaultListing


class Watch:
    """``look`` walks and gives all that has to stay equal. ``glance`` gives the part of it that takes no walk, and
    ``folders`` the stamps by which a new file of that part shows."""

    def __init__(self, root: Path, look: Callable[[], object], glance: Callable[[], object],
                 folders: Callable[[], object]) -> None:
        self._root, self._look, self._glance, self._folders = root, look, glance, folders
        self._mark = writer_lease.commit_mark(root)
        self.seen = look()
        self._glanced, self._stamps = glance(), folders()
        #: The listing that the first look was taken from, for a state that is read from the same one.
        self.listing: VaultListing | None = None

    @property
    def looked_at(self) -> int | None:
        """The commit generation at which the last look began. None where it could not be read: no look counts then."""
        return None if self._mark is None else self._mark.generation

    def coming(self) -> AbstractContextManager[None]:
        """The sign that a save comes, from its look to its end. The steps that follow an earlier save, such as the writing of
        its files, move the commit generation too, and without the sign each one would send this save round."""
        return writer_lease.active_manager()._mutation_coordinator_for(self._root).coming()  # noqa: SLF001

    def look_again(self) -> bool:
        """Walk before the core is asked, outside each lock, and say whether the files are still the same."""
        mark, stamps = writer_lease.commit_mark(self._root), self._folders()
        try:
            stands = self._look() == self.seen
        except OSError:  # a file that went while it was looked at
            stands = False
        # After a difference no walk speaks for the files any more, so the next answer walks.
        self._mark, self._stamps = mark if stands else None, stamps
        return stands

    def __call__(self) -> bool:
        """Whether the files stand. The core asks while it holds the vault's boundary, so no writer of the vault can commit
        between this answer and the save."""
        if self._glance() != self._glanced:
            return False
        if self._mark is not None and writer_lease.commit_mark(self._root) == self._mark and self._folders() == self._stamps:
            return True
        return self._look() == self.seen
