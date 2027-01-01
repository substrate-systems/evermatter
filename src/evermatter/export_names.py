"""The names that the pack of a Cloud export gives to originals of shared storage.

Shared storage keeps an original once, under its checksum, and the page that files it holds its name. A person who
leaves needs the file under that name. The pack works from the staged copies, so it reads no vault and holds no writer.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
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
        # The page of an original that its owner deleted keeps the name, and the file must not come back.
        if "original_retirement_meta" in fields:
            return None
        return originals.companion_binding(fields, sidecar_path=member.path)
    except (ValueError, RecursionError):  # A page that cannot be read names no file, so the stored object stays.
        return None


def _placeable(path: str, allowed: Callable[[str], bool]) -> bool:
    """Whether an original may be written at `path`. One that is named as the access file would add rules."""
    rules = vault_name_key(access.ACCESS_FILENAME)
    return (not trash_metadata.is_trash_path(path) and allowed(path)
            and not any(vault_name_key(part) == rules for part in PurePosixPath(path).parts))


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
    no such member. `others` are the archive's paths that are not
    staged. `cost` gives the bytes that a member of a path and size takes in the archive. Names stay inside the spare
    files and bytes; an object whose names would pass them keeps its storage path.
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
    result: dict[str, tuple[str, ...]] = {}
    # Fewest copies first: a logo in every mail must not take the room that the plan keeps for a second large recording.
    for digest, filed in sorted(filings.items(), key=lambda item: (len(item[1].names) + item[1].unnamed, item[0])):
        stored = pooled[digest]
        paths = (*filed.names, *((stored.path,) if filed.unnamed else ()))
        extra = len(paths) - 1
        growth = sum(cost(path, stored.size) for path in paths) - cost(stored.path, stored.size)
        if not filed.names or extra > spare_files or growth > max(spare_bytes, 0):
            continue
        spare_files -= extra
        spare_bytes -= growth
        result[stored.path] = paths
    return result
