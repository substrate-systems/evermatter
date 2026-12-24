"""What the cleaners of logs, listings, receipts and records share: where a recorded path leads now, and one whole
write of one file."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from .. import vault
from ..kbdir import managed_join, managed_relative
from ..vault_store import mode
from ..vault_store import read as store_read
from . import memory, text_cut
from .marks import path_key
from .progress import Progress, present_path
from .wordings import REMOVED, Wordings

#: How often one file is read again because another process wrote it meanwhile.
_TRIES = 5
CHANGED_MEANWHILE = "another process kept changing it; call again"


class Paths:
    """Where a recorded path leads after the pages have been cleaned.

    A path stays unless it holds a wording. One that does follows its page to the new name. When its page is gone, the
    path keeps only its folder, and names no page that is there. When the page or file still has that name, so has the
    path: its readers find the page by it.
    """

    def __init__(self, root: Path, wordings: Wordings, progress: Progress) -> None:
        self.root, self.wordings, self.places = root, wordings, progress.places()

    def now(self, path: str) -> str:
        """``path`` as a log, listing or record spells it: with or without the managed folder and the ending."""
        for whole, spell in _spellings(path):
            if self._there(whole):
                return path
            if (new := self._followed(whole)) is not None:
                return spell(new) if self._there(new) else self._gone(path)
            if path_key(whole) in self.places and self.wordings.in_name(path):
                return self._gone(path)  # A page that this removal took away: its name loses the letters as well.
        return self._gone(path) if self.wordings.stand_in_name(path) else path

    def value(self, value: Any) -> Any:
        """``value`` of a record with each path in it followed and each other text that holds a wording replaced."""
        if isinstance(value, dict):
            return {key: self.value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.value(item) for item in value]
        if not isinstance(value, str):
            return value
        managed = managed_join("")
        if "\n" not in value and (managed and value.startswith(managed) or value.lower().endswith(".md")):
            return self.now(value)
        return REMOVED if self.wordings.stand_in(value) else value

    def leads_somewhere(self, path: str) -> bool:
        """Whether a page, file or folder has this path."""
        return any(self._there(whole) for whole, _spell in _spellings(path))

    def only_names(self, value: Any) -> bool:
        """Whether the words stand in ``value`` only in paths that a page, file or folder still has."""
        if isinstance(value, dict):
            return all(self.only_names(key) and self.only_names(item) for key, item in value.items())
        if isinstance(value, list):
            return all(map(self.only_names, value))
        return not self.wordings.stand_in(value) or isinstance(value, str) and self.leads_somewhere(value)

    def _there(self, path: str) -> bool:
        try:
            return memory.holds(self.root, path) or (self.root / path).exists()
        except (OSError, ValueError):
            return False

    def _followed(self, path: str) -> str | None:
        """The last name that this removal gave the page; None for a page that it did not rename."""
        seen = {path}
        found = None
        while (new := present_path(self.places.get(path_key(path), {}), path)) is not None and new not in seen:
            seen.add(new)
            found = path = new
        return found

    def _gone(self, path: str) -> str:
        found = PurePosixPath(path)
        folders = [text_cut.name_without(part, self.wordings, inside=True) if self.wordings.in_name(part) else part
                   for part in found.parent.parts]
        ending = ".md" if found.suffix.lower() == ".md" else ""
        stem = REMOVED.replace(" ", "-")
        while self.leads_somewhere(new := "/".join((*folders, stem + ending))):
            stem += "-gone"
        return new


def without_words(text: str, wordings: Wordings) -> str:
    """``text`` with only the words replaced, or replaced whole where they stand in it in a packed form."""
    left = wordings.replaced(text)
    return REMOVED if wordings.stand_in(left) else left


def _spellings(path: str) -> Iterator[tuple[str, Callable[[str], str]]]:
    """The full paths that ``path`` can stand for, each with the way to spell another one like it."""
    if not path or path.startswith("/"):
        return
    whole = path if path.startswith(managed_join("")) else managed_join(path)
    for base in dict.fromkeys((path, whole)):
        short = managed_relative if base != path else str
        yield base, short
        if not base.lower().endswith(".md"):
            yield f"{base}.md", lambda new, short=short: short(new).removesuffix(".md")


def rewrite(root: Path, rel: str, change: Callable[[str], str]) -> bool:
    """Replace one page or listing by its changed text, in one step and only over the bytes that were read.

    What another process adds meanwhile is read again, never lost. False when that did not end.
    """
    for _attempt in range(_TRIES):
        found = memory.read(root, rel)
        if found is None:
            return True
        text, guard = found
        new = change(text)
        if new == text:
            return True
        write = vault.PlannedWrite(root / rel, new, guard=guard, expected_hash=vault.content_hash(text))
        if commit(root, [write]):
            return True
    return False


def commit(root: Path, writes: list[vault.PlannedWrite]) -> bool:
    """Whether the writes went in; False when a file is no longer what was read, and then none of them did."""
    try:
        memory.commit(root, writes)
    except (vault.PathGuardError, vault.ContentHashMismatchError):
        return False
    except vault.BatchWriteError as error:
        if isinstance(error.__cause__, (vault.PathGuardError, vault.ContentHashMismatchError)):
            return False
        raise
    return True


def records(root: Path, folder: str) -> list[str]:
    """Every JSON file directly in ``folder``, from the store where that owns the folder."""
    if mode.store_mode_active(root) and store_read.serves(root, f"{folder}/0.json"):
        with store_read.snapshot(root) as view:
            found = [page.path for page in view.pages(f"{folder}/")]
    else:
        found = [path.relative_to(root).as_posix() for path in (root / folder).glob("*.json")]
    return sorted(path for path in found if path.endswith(".json") and "/" not in path[len(folder) + 1:])
