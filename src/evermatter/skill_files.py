"""The files in a vault skill's folder, as the current caller may read them.

The `skill` block's `files` and the MCP skills extension's manifest list a skill's files through one walk and one file
rule here, so they name the same files. It goes through the vault's file layer, the layer that `read_page` reads a file through,
so it lists only what the server can serve, in a file-mode and in a store-mode vault.
"""

from __future__ import annotations

import codecs
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

from . import list_directory, reserved_paths, vault_skills
from .governance import egress


class FolderFile(NamedTuple):
    """One file of a skill's folder."""

    #: The path relative to the skill's folder, in the form a skill's body links it.
    path: str
    #: The vault-relative path, which `read_page` opens.
    ref: str
    size: int
    #: The file's modification time in seconds: its revision for a cache, never shown to an agent.
    modified: float


class FolderFiles(NamedTuple):
    """The files of one folder, at most the asked count, and what the listing left out."""

    files: tuple[FolderFile, ...]
    #: The files the caller may read that are not in `files`; a lower bound when `exact` is False.
    omitted: int
    #: False when the walk stopped at `SCAN_MAX` entries, so `omitted` counts only what the walk reached.
    exact: bool
    #: The omitted files themselves, in path order, for the listing that the skills extension serves.
    left_out: tuple[FolderFile, ...] = ()


class Walk(NamedTuple):
    """One folder's walk: every file below it but its own `SKILL.md`, the files of skills nested in it included."""

    files: tuple[FolderFile, ...]
    #: False when the walk stopped at `SCAN_MAX` entries.
    exact: bool
    #: False when the walk deferred the egress pass that drops what the caller may not read (see `release_folders`).
    released: bool
    #: False when the folder is there and could not be listed, such as one that changed during the walk.
    listed: bool = True


#: How many files the skill block lists. An agent reads a reference when the body calls for it, so a long list costs more than it helps.
BLOCK_FILES = 50

#: How many visible entries one listing walks before it stops; it bounds a folder that holds a whole tree.
SCAN_MAX = 1000

#: How many leading bytes decide whether a file is text that `read_page` can open (see `is_text`).
SNIFF_BYTES = 8192

#: The MCP skills extension's limits on one skill: a manifest of at most 512 files, `SKILL.md` included, and 16 MiB in all.
SERVED_MAX_FILES = 512
SERVED_MAX_BYTES = 16 * 1024 * 1024
#: Skills per batch that walks and releases folders: one page of the extension's list, and one budgeted chunk of the
#: audit, so a cold page and an audit chunk bound the same work.
SKILLS_PER_PAGE = 50

_NONE = FolderFiles((), 0, True)
_NO_WALK = Walk((), True, True)
_CACHE_MAX = 4096
_LOCK = threading.Lock()
#: Whether a file is text, by vault and ref, kept with the size and modification time it was decided for. The least
#: recently used answer leaves first: clearing all of it when full made an audit of many skills drop every answer.
_TEXT: OrderedDict[tuple[str, str], tuple[int, float, bool]] = OrderedDict()


class FolderUnread(Exception):
    """A skill's folder is there, and its files could not be listed."""


def list_files(root: Path, skill_path: str, *, limit: int = BLOCK_FILES) -> FolderFiles:
    """The files below a skill page's folder other than the skill page, in path order, the first `limit` of them.

    A file that egress withholds from the caller is neither listed nor counted, and the folder's own `SKILL.md` is not a
    file of the folder. A folder below it that holds a `SKILL.md` of its own is another skill, so none of its files is
    listed. A skill page at the top of the vault has no folder of its own, so it lists none. A folder whose listing
    failed is no folder without files: it raises `FolderUnread`.
    """
    walk = _walk(root, skill_path, release_pass=True)
    if not walk.listed:
        raise FolderUnread(skill_path)
    return _files(walk, limit)


def walk_folders(root: Path, skill_paths: Iterable[str]) -> dict[str, Walk]:
    """Each skill page's folder walked, by the page's path, with the egress pass left to `release_folders`.

    A walk reads names, sizes and modification times; the egress pass decides each file's release and costs far more,
    so a caller that holds what it built from an unchanged walk passes only the changed ones on to that pass.
    """
    return {path: _walk(root, path, release_pass=False) for path in dict.fromkeys(skill_paths)}


def release_folders(
    root: Path, walks: dict[str, Walk], *, downloadable: Callable[..., bool] | None = None,
) -> dict[str, FolderFiles]:
    """The served files of each walked folder, after one egress pass over all of them.

    A folder past the extension's limits serves its smallest files and names the others in `left_out`.

    The manifest's read hands over a file's complete bytes, so a file the caller's release does not
    reach FULL for is left out as well: the listing floor alone would advertise a file the read refuses.
    `downloadable` is that consult; a caller deciding several surfaces in one pass builds it once
    (`egress.release_download_filter`) and hands it in.
    """
    owed = [file.ref for walk in walks.values() if not walk.released for file in walk.files]
    kept: set[str] = set()
    if owed:
        payload = egress.filter_withheld_entries(root, {"entries": [{"path": ref} for ref in owed]})
        kept = {entry["path"] for entry in payload.get("entries") or ()}
    if downloadable is None:
        downloadable = egress.release_download_filter(root)
    disclosed = {
        file.ref
        for walk in walks.values()
        for file in walk.files
        if (walk.released or file.ref in kept) and downloadable(file.ref)
    }
    return {
        path: _served(_files(
            walk._replace(files=tuple(file for file in walk.files if file.ref in disclosed)),
            SCAN_MAX,
        ))
        for path, walk in walks.items()
    }


def _walk(root: Path, skill_path: str, *, release_pass: bool) -> Walk:
    folder, _, _ = skill_path.rpartition("/")
    if not folder:
        return _NO_WALK
    try:
        listing = list_directory.list_directory(
            root, path=folder, recursive=True, limit=SCAN_MAX, release_pass=release_pass,
        )
    except list_directory.ListDirectoryError as error:
        # A folder that is missing or withheld from this caller holds no file that caller may read.
        return _NO_WALK._replace(listed=not error.unread)
    prefix = f"{folder}/"
    own = f"{prefix}{vault_skills.SKILL_FILE}"
    return Walk(
        tuple(
            FolderFile(entry.path.removeprefix(prefix), entry.path, entry.size_bytes or 0, entry.mtime or 0.0)
            for entry in listing.entries
            if entry.type == "file" and entry.path != own
        ),
        not listing.truncated,
        listing.released,
    )


def _files(walk: Walk, limit: int) -> FolderFiles:
    # The folders of the skills below this one, each with its trailing slash.
    nested = tuple(
        file.path.removesuffix(vault_skills.SKILL_FILE) for file in walk.files
        if file.path.endswith(f"/{vault_skills.SKILL_FILE}")
    )
    found = sorted(
        (file for file in walk.files if not file.path.startswith(nested)),
        key=lambda file: (file.path.lower(), file.path),
    )
    return FolderFiles(tuple(found[:limit]), max(len(found) - limit, 0), walk.exact)


def _served(listed: FolderFiles) -> FolderFiles:
    """`listed` within the extension's limits: the smallest files fit first, so one large file costs no other its place."""
    kept: set[str] = set()
    room = SERVED_MAX_BYTES
    for file in sorted(listed.files, key=lambda file: (file.size, file.path)):
        if len(kept) >= SERVED_MAX_FILES - 1 or file.size > room:
            break
        kept.add(file.ref)
        room -= file.size
    left_out = tuple(file for file in listed.files if file.ref not in kept)
    return FolderFiles(
        tuple(file for file in listed.files if file.ref in kept), listed.omitted + len(left_out), listed.exact, left_out,
    )


def is_text(root: Path, file: FolderFile) -> bool:
    """Whether `read_page` can open the file: its first `SNIFF_BYTES` bytes are UTF-8 text.

    A file the vault's file layer will not open is counted as text, so its read reports why. The answer is kept until
    the file's size or modification time moves.
    """
    try:
        return sniff_text(root, file, verify_open=False)
    except reserved_paths.ReservedPathLeafError:
        return True


def sniff_text(root: Path, file: FolderFile, *, verify_open: bool = True) -> bool:
    """Check a bounded prefix. Report a vault file-layer error to the caller."""
    key = (str(root), file.ref)
    with _LOCK:
        known = _TEXT.get(key)
        if known is not None:
            _TEXT.move_to_end(key)
    cached_text = known[2] if known is not None and known[:2] == (file.size, file.modified) else None
    if cached_text is not None and not verify_open:
        return cached_text
    with reserved_paths.open_generic_binary(root, file.ref) as source:
        # Unchanged bytes can still be unreadable. Inspection must open the file even on a text-cache hit.
        if cached_text is not None:
            return cached_text
        head = source.stream.read(SNIFF_BYTES)
    text = is_text_prefix(head)
    with _LOCK:
        _TEXT[key] = (file.size, file.modified, text)
        _TEXT.move_to_end(key)
        if len(_TEXT) > _CACHE_MAX:
            _TEXT.popitem(last=False)
    return text


def is_text_prefix(head: bytes) -> bool:
    """Whether a bounded prefix can start a UTF-8 text file."""
    try:
        # A prefix can end inside one character.
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return False
    return True
