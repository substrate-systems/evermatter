"""Bin entries that hold the words: shown, and deleted with their side files when marked."""

from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .. import extraction_parts, list_trash, originals, trash_metadata
from . import deletion
from .progress import Progress
from .report import Outcome, named, stays
from .wordings import Wordings

PLACE = "bin"


@dataclass(frozen=True)
class _Entry:
    path: str
    files: tuple[str, ...]


def entry_id(path: str, wordings: Wordings) -> str:
    """How a find list and a removal name one entry; a name that holds a wording is given by its hash."""
    return f"bin:{named(path, wordings)}"


def clean(
    root: Path, wordings: Wordings, *, marked: Collection[str] = (), progress: Progress
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for entry in _entries(root):
        name = entry_id(entry.path, wordings)
        if name in marked:
            outcomes += _delete(root, entry, name, progress)
        elif shown := _holding(root, entry, wordings):
            whole = any(wordings.stand_in_name(rel) or wordings.stand_in(text) for rel, text in shown.items())
            outcomes.append(stays(name, whole, "nobody marked this bin entry", shown))
    return outcomes or [Outcome(PLACE, "done")]


def _entries(root: Path) -> Iterator[_Entry]:
    """Each entry with everything that lies in the bin because of it, and each stray file as an entry of its own."""
    listing = list_trash.list_trash(root)
    strays = [*listing.orphan_files, *(path.removesuffix(trash_metadata.METADATA_SUFFIX)
                                       for path in listing.orphan_sidecars)]
    own = {entry.trash_path for entry in listing.entries}
    covered: set[str] = set()
    for path in dict.fromkeys((*(entry.trash_path for entry in listing.entries), *strays)):
        if path in covered:
            continue  # The listing also gives the part pages and the companion of an entry as strays.
        companion = originals.sidecar_path(Path(path)).as_posix()
        pages = [path] if path.endswith(".md") or companion in own else [path, companion]
        parts = [extraction_parts.folder_for(PurePosixPath(page)).as_posix() for page in pages if page.endswith(".md")]
        files = [file for start in (*pages, *parts) for file in deletion.tree(root, start)]
        # The side file goes last: while it is there, a stopped deletion is found again as this entry.
        side = f"{path}{trash_metadata.METADATA_SUFFIX}"
        covered.update((*files, *parts))
        yield _Entry(path, tuple(dict.fromkeys((*files, *([side] if deletion.exists(root, side) else [])))))


def _holding(root: Path, entry: _Entry, wordings: Wordings) -> dict[str, str]:
    """The texts of the entry's files that hold a wording, by path; a held name counts as well."""
    found = {}
    for rel in entry.files:
        data = deletion.read(root, rel)
        text = "" if data is None else data.decode("utf-8", "replace")
        if wordings.in_name(rel) or wordings.holds(data):
            found[rel] = text
    return found


def _delete(root: Path, entry: _Entry, name: str, progress: Progress) -> list[Outcome]:
    if not deletion.recorded(root, {entry.path, *entry.files}):
        return [Outcome(name, "open", "the deletion that made this entry must finish first; call again")]
    documents = [deletion.fields_of(deletion.read(root, rel)) for rel in entry.files if rel.endswith(".md")]
    deletion.record_shared_bytes(root, documents, progress)
    deletion.record_copies(root, documents, "the document of a deleted bin entry", progress)
    if left := deletion.delete(root, entry.files):
        return [Outcome(name, "open", f"{len(left)} files of it are still there; call again")]
    deletion.remove_empty_folders(root, {PurePosixPath(rel).parent.as_posix() for rel in entry.files} | {
        PurePosixPath(entry.path).as_posix()})
    return []
