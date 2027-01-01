"""The names that the pack of a Cloud export gives to originals of shared storage.

Shared storage keeps an original once, under its checksum, and the page that files it holds its name. A person who
leaves needs the file under that name. The pack works from the staged copies, so it reads no vault and holds no writer.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path, PurePosixPath

from . import access, original_pool, originals, trash_metadata
from .held_fs import vault_name_key

_DIGEST_BYTES = 64
_SCAN_BYTES = 1024 * 1024
#: A SHA-256 as text. It is a fixed encoding, not a word of any language.
_DIGEST = re.compile(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
# A checksum covers 8 of every 8th byte, so a window without 8 such digits in a row holds none. This is a quick look
# that skips almost all of a recording.
_DIGEST_SAMPLE = re.compile(rb"[0-9A-Fa-f]{8}")


@dataclass(frozen=True, slots=True)
class Member:
    """One staged archive member, with the SHA-256 of its staged bytes."""

    path: str
    source: Path
    size: int
    sha256: str


@dataclass(slots=True)
class _Filings:
    names: dict[str, None] = field(default_factory=dict)
    unnamed: bool = False


def _mentions(member: Member, wanted: frozenset[str]) -> set[str]:
    """The checksums in `wanted` that the member's bytes contain as text."""
    found: set[str] = set()
    with member.source.open("rb") as handle:
        kept = b""
        while block := handle.read(_SCAN_BYTES):
            window = kept + block
            if _DIGEST_SAMPLE.search(window[::8]):
                found.update(digest for match in _DIGEST.finditer(window)
                             if (digest := match.group().decode().lower()) in wanted)
            kept = window[-(_DIGEST_BYTES + 1):]
    return found


def _filed(member: Member) -> originals.BinaryBinding | None:
    """The original that a live page files, else None."""
    from .vault import parse_frontmatter

    if not member.path.casefold().endswith(".md") or trash_metadata.is_trash_path(member.path):
        return None
    try:
        fields, _body, _marker = parse_frontmatter(member.source.read_text(encoding="utf-8"), custody=True)
        # The page of an original that its owner deleted keeps the name, and the file must not come back. A delete takes
        # the stored-copy reference off the page, so a page that holds one files a live original.
        if "original_retirement_meta" in fields and "stored_object" not in fields:
            return None
        return originals.companion_binding(fields, sidecar_path=member.path)
    except (ValueError, RecursionError):  # A page that cannot be read names no file, so the stored object stays.
        return None


def _placeable(path: str, allowed: Callable[[str], bool]) -> bool:
    """Whether an original may be written at `path`. One that is named as the access file would add rules, and a
    Markdown file would be a live page."""
    return (not trash_metadata.is_trash_path(path) and allowed(path) and not path.casefold().endswith(".md")
            and not any(access.is_access_filename(part) for part in PurePosixPath(path).parts))


def _prefixes(path: str) -> Iterator[str]:
    parts = PurePosixPath(path).parts
    return ("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))


class _Taken:
    """The names in the archive. A name fits when no file has it and no folder on its way is a file or differs in case."""

    def __init__(self, paths: Iterable[str]) -> None:
        self.files: set[str] = set()
        self.spelled: dict[str, str] = {}
        for path in paths:
            self.add(path)

    def add(self, path: str) -> None:
        self.files.add(vault_name_key(path))
        for prefix in _prefixes(path):
            self.spelled.setdefault(vault_name_key(prefix), prefix)

    def fits(self, path: str) -> bool:
        *folders, _name = _prefixes(path)
        return vault_name_key(path) not in self.spelled and all(
            self.spelled.get(vault_name_key(folder), folder) == folder and vault_name_key(folder) not in self.files
            for folder in folders)


def named(members: Iterable[Member], *, others: Iterable[str], allowed: Callable[[str], bool],
          spare_files: int, spare_bytes: int, cost: Callable[[str, int], int]) -> dict[str, tuple[str, ...]]:
    """The archive paths of each shared object that gets a name, by its storage path.

    An object that is absent from the result keeps its storage path. It keeps that path beside its names when any
    member that holds its checksum is not a page that got its name: a page in Trash, a page moved without its
    original, a page that cannot be read, or a name that does not fit. A live page that files another original is
    no such member. `others` are the archive's paths that are not staged. `cost` gives the bytes that a member of a
    path and size takes in the archive. Names stay inside the spare files and bytes. First each object gets what one
    more copy allows, for which the plan keeps room, and then further names as long as they fit.
    """
    listed = list(members)
    # Only whole objects: bytes that differ from their checksum are not the file that the page names.
    pooled = {member.sha256: member for member in listed
              if original_pool.is_canonical_member(member.path) and PurePosixPath(member.path).stem == member.sha256}
    if not pooled:
        return {}
    taken = _Taken([*(member.path for member in listed), *others])
    filings = {digest: _Filings() for digest in pooled}
    wanted = frozenset(pooled)
    for member in listed:
        if original_pool.is_canonical_member(member.path):
            continue
        mentioned = sorted(_mentions(member, wanted))
        binary = _filed(member) if mentioned else None
        for digest in mentioned:
            if binary is not None and binary.sha256 != digest:
                continue  # The page files another original and only refers to this one, as a video's frame does.
            if (binary is None or binary.size != pooled[digest].size or not _placeable(binary.path, allowed)
                    or not taken.fits(binary.path)):
                filings[digest].unnamed = True
                continue
            taken.add(binary.path)
            filings[digest].names[binary.path] = None
    given = dict.fromkeys(pooled, 0)

    def grow(digest: str, count: int) -> bool:
        """Give the object its first `count` names, if they fit. Until it has them all, its storage path stays too."""
        nonlocal spare_files, spare_bytes
        filed, stored, had = filings[digest], pooled[digest], given[digest]
        leaves = count == len(filed.names) and not filed.unnamed
        files = count - had - leaves
        size = (sum(cost(name, stored.size) for name in islice(filed.names, had, count))
                - (cost(stored.path, stored.size) if leaves else 0))
        if files > spare_files or size > max(spare_bytes, 0):
            return False
        spare_files, spare_bytes, given[digest] = spare_files - files, spare_bytes - size, count
        return True

    # Fewest copies first: a logo in every mail must not take the room that another original needs for its names.
    order = sorted((digest for digest in pooled if filings[digest].names),
                   key=lambda digest: (len(filings[digest].names) + filings[digest].unnamed, digest))
    for digest in order:
        names = len(filings[digest].names)
        grow(digest, names if names + filings[digest].unnamed <= 2 else 1)
    for digest in order:
        while given[digest] < len(filings[digest].names) and grow(digest, given[digest] + 1):
            pass
    result: dict[str, tuple[str, ...]] = {}
    for digest in order:
        filed, stored, count = filings[digest], pooled[digest].path, given[digest]
        if count:
            keeps = filed.unnamed or count < len(filed.names)
            result[stored] = (*islice(filed.names, count), *((stored,) if keeps else ()))
    return result
