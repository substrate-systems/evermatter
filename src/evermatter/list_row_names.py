"""The names that the rows of a file-held list hold, so a recall reads the rows of a list only for a turn that names one.

A governed query decides and projects every row of its list, and most turns name nothing in most lists. This index is the
cheap question before that query: which files, if any, hold a name that the turn holds. It is never an answer: the
governed query then reads those files, and only what it returns is shown. The index holds every row's names, so only a
caller who may read every row asks it. For any other, the time of the lookup and of the read it leads to would tell that
a name stands in a row or a link that the caller may not see.

Each lookup lists the folder and compares each file's stat generation, so a new, changed or removed row counts in the same
turn. Only a file whose generation moved is read again. A generation is trusted as `record_item_cache` trusts one: not on
Windows, and not for a file written moments before it was read.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import (
    access,
    record_formats,
    record_item_cache,
    request_budget,
    structured_collections,
    vault,
)
from .working_set_index import tokens_of

log = logging.getLogger(__name__)

#: The most words of a value that still reads as a name.
NAME_WORDS = 4
#: The lists whose names this process keeps.
MAX_LISTS = 256

Name = tuple[str, ...]


def parts_of(words: Iterable[str]) -> Name:
    """The words with each hyphenated one in its parts, so the key `loft-boiler` and the title "Loft boiler" are one name."""
    return tuple(part for word in words for part in word.split("-") if part)


def name_of(value: str) -> Name:
    """The words of a value that is short enough to be a name and says something, else none."""
    # The cut comes first: a row can hold a page of text, and no name is that long.
    words = tokens_of(value) if len(value) <= 400 else ()
    if len(words) > NAME_WORDS or sum(map(len, words)) < 3 or not any(c.isalpha() for word in words for c in word):
        return ()
    return parts_of(words)


def said_in(turn: str) -> frozenset[Name]:
    """Every run of whole words in a turn that could be a name. A part of a hyphenated word is no run of its own."""
    words = tokens_of(turn)
    return frozenset(
        parts_of(words[at:at + length]) for length in range(1, NAME_WORDS + 1) for at in range(len(words) - length + 1)
    )


def spellings(value: Any) -> list[str]:
    """A row's value as it is written, and a link by the names it shows."""
    if isinstance(value, (list, tuple)):
        return [name for item in value for name in spellings(item)]
    if not isinstance(value, str):
        return []
    text = value.strip()
    if text.startswith("[[") and text.endswith("]]"):
        target, _, label = text[2:-2].partition("|")
        return [label, target.partition("#")[0].rsplit("/", 1)[-1].removesuffix(".md")]
    return [text]


def written_names(value: Any) -> Iterator[Name]:
    """The names that stand in a row's value."""
    return filter(None, map(name_of, spellings(value)))


@dataclass(frozen=True, slots=True)
class _File:
    """One file of a list: the generation its names were read at, or None where that proves nothing."""

    stamp: tuple[int, ...] | None
    digest: str
    #: Each name in the file's rows, with the field that holds it.
    names: frozenset[tuple[Name, str]]


@dataclass(frozen=True, slots=True)
class _List:
    manifest_stamp: tuple[int, ...] | None
    manifest: structured_collections.CollectionManifest
    files: Mapping[str, _File] = field(default_factory=dict)
    #: The fields and the files that hold each name, or None while some file is unread.
    holders: Mapping[Name, tuple[tuple[str, str], ...]] | None = None


_LOCK = threading.Lock()
_LISTS: OrderedDict[tuple[str, str], _List] = OrderedDict()


def clear() -> None:
    with _LOCK:
        _LISTS.clear()


def _keep(key: tuple[str, str], held: _List) -> None:
    with _LOCK:
        _LISTS[key] = held
        _LISTS.move_to_end(key)
        while len(_LISTS) > MAX_LISTS:
            _LISTS.popitem(last=False)


def _stamp(info: os.stat_result | None) -> tuple[int, ...] | None:
    """What moves whenever the file's bytes are written, or None where a later write could leave it as it is."""
    if info is None:
        return None
    newest = max(info.st_mtime_ns, info.st_ctime_ns)
    if not vault.STAT_GENERATION_TRUSTED or time.time_ns() - newest <= vault.GENERATION_RACY_WINDOW_NS:
        return None
    return info.st_dev, info.st_ino, *vault.stat_generation(info)


def _stat(path: Path) -> os.stat_result | None:
    """A file's stat, or None for one that is not on the disk, which its reader may still find in the vault's store."""
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _files_below(root: Path, folder: str) -> Iterator[tuple[str, os.stat_result]]:
    """Each Markdown file below a folder with its stat, following no link, as the item reader follows none."""
    pending = [folder]
    while pending:
        folder = pending.pop()
        with os.scandir(root / folder) as entries:
            for entry in entries:
                request_budget.checkpoint()
                relative = f"{folder}/{entry.name}"
                if entry.is_dir(follow_symlinks=False):
                    pending.append(relative)
                elif entry.name.endswith(".md"):
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # removed since the folder was listed
                    if stat.S_ISREG(info.st_mode):
                        yield relative, info


def _read(
    root: Path, manifest: structured_collections.CollectionManifest, relative: str, stamp: tuple[int, ...] | None,
    known: _File | None,
) -> _File | None:
    """The file's names now, or None where nobody may read it. A file that cannot be read as rows holds none.

    The governed query fails whole on such a file, so a name that stands in it would show no row either.
    """
    if access.refuse_if_excluded(root, relative):
        return None
    digest, rows = "", ()
    try:
        if manifest.storage.strategy == structured_collections.MARKDOWN_ITEMS_STORAGE:
            limit = record_formats._MAX_ITEM_BYTES  # noqa: SLF001 - the item reader's own bound
            data, digest, _guard = record_item_cache.read_item(root, relative, limit=limit)
            if known is not None and known.digest == digest:
                return _File(stamp, digest, known.names)
            text = record_formats._decode_item_bytes(data)  # noqa: SLF001 - as the item reader decodes it
            rows = (record_item_cache.parsed_frontmatter(digest, text)[0],)
        else:
            snapshot = record_formats.load_adapter(root, manifest).read()
            digest, rows = snapshot.data_snapshot, tuple(record.values for record in snapshot.records)
    except (structured_collections.CollectionError, vault.FrontmatterError, vault.PathGuardError):
        log.debug("list names: a file of the list could not be read as rows", exc_info=True)
    return _File(stamp, digest, frozenset(
        (name, str(column)) for row in rows for column, value in row.items() for name in written_names(value)
    ))


def _now(root: Path, path: str) -> _List:
    """The list's names as its files hold them now, kept for the next turn."""
    key = (str(root), path)
    with _LOCK:
        held = _LISTS.get(key)
    manifest_stamp = _stamp(_stat(root / path))
    if held is None or manifest_stamp is None or held.manifest_stamp != manifest_stamp:
        manifest = structured_collections.load_manifest(root, path)
        same = held is not None and held.manifest.manifest_version.hash == manifest.manifest_version.hash
        held = _List(manifest_stamp, manifest, held.files if same else {}, held.holders if same else None)
    manifest = held.manifest
    source = manifest.storage.source
    listed = (
        _files_below(root, source) if manifest.storage.strategy == structured_collections.MARKDOWN_ITEMS_STORAGE
        else ((source, _stat(root / source)),)
    )
    files: dict[str, _File] = {}
    try:
        for relative, info in listed:
            request_budget.checkpoint()
            known, stamp = held.files.get(relative), _stamp(info)
            if known is None or stamp is None or known.stamp != stamp:
                known = _read(root, manifest, relative, stamp, known)
            if known is not None:
                files[relative] = known
    except request_budget.ReadBudgetExhausted:
        # What was read stays read, so the next turn goes on from here.
        _keep(key, _List(held.manifest_stamp, manifest, {**held.files, **files}))
        raise
    holders = held.holders
    if holders is None or files.keys() != held.files.keys() or any(
        files[relative].names is not known.names for relative, known in held.files.items()
    ):
        found: dict[Name, list[tuple[str, str]]] = {}
        for relative, known in files.items():
            for name, column in known.names:
                found.setdefault(name, []).append((column, relative))
        holders = {name: tuple(places) for name, places in found.items()}
    held = _List(held.manifest_stamp, manifest, files, holders)
    _keep(key, held)
    return held


def files_naming(root: Path, path: str, said: frozenset[Name], skipped: frozenset[str]) -> frozenset[str]:
    """The files of the file-held list at `path` with a row that holds a name from `said`.

    A value of a field that the schema does not declare names nothing, nor does one of a `skipped` field. Ask it only for
    a caller who may read every row. Raises what an unreadable folder or manifest raises, and `ReadBudgetExhausted` at
    the bound deadline.
    """
    held = _now(Path(root), path)
    assert held.holders is not None  # `_now` returns a whole list
    fields = held.manifest.schema.fields
    return frozenset(
        relative for name in said & held.holders.keys() for column, relative in held.holders[name]
        if column in fields and column not in skipped
    )
