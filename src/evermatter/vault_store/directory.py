"""Directory scans over canonical pages and the files the store does not own."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Container, Iterator, Mapping
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

from ..governance import trusted_views
from . import mode, ownership, read


def is_dir(root: Path, rel: str) -> bool:
    """A virtual stored folder exists before its directory projection does."""
    if mode.store_mode_for_reads(root):
        if read.holds_folder(root, rel):
            return True
        if read.serves(root, rel):
            return False
    return (root / rel).is_dir()


def stored_children(root: Path, rel: str) -> dict[str, Entry]:
    """A folder's stored children by name, its pages and the folders that hold pages, read in one
    statement."""
    return Reader(root)._stored_entries(rel, None)


def page_paths(root: Path, rel: str, *, below: bool = False) -> list[str]:
    """The Markdown pages in the folder `rel`, or with `below` also in its folders, sorted by path.

    In store mode these are the stored pages: a file that the store does not own is no page, and a page counts
    before its file is written.
    """
    if mode.store_mode_for_reads(root):
        with read.snapshot(root) as view:
            found = [meta.path for meta in view.pages(f"{rel}/")]
    else:
        folder = root / rel
        found = [path.relative_to(root).as_posix() for path in (folder.rglob("*.md") if below else folder.glob("*.md"))]
    return sorted(
        path for path in found if path.endswith(".md") and (below or "/" not in path[len(rel) + 1:])
    )


def page_headers(root: Path, rel: str, *, below: bool = False) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Each page of `page_paths` with its frontmatter. A store gives them all in one read; a file is read when
    its turn comes, and one that cannot be read is left out."""
    from .. import vault

    if mode.store_mode_for_reads(root):
        with read.snapshot(root) as view:
            headers = {meta.path: meta.frontmatter_json for meta in view.pages(f"{rel}/")}
        for path in sorted(headers):
            if path.endswith(".md") and (below or "/" not in path[len(rel) + 1:]):
                yield path, json.loads(headers[path]) if headers[path] else {}
        return
    for path in page_paths(root, rel, below=below):
        try:
            text = vault.read_bytes_without_pinning(root / path, root).decode("utf-8")
        except OSError:
            continue
        yield path, vault.parse_frontmatter(text)[0]


def folder_names(root: Path, rel: str) -> list[str]:
    """The names of the folders in `rel`, sorted. In store mode a folder that only the disk has counts when no
    stored folder looks like it, as one with only binaries does; a leftover twin of a stored folder does not."""
    from .. import vault

    try:
        with os.scandir(root / rel) as entries:
            on_disk = {entry.name for entry in entries if entry.is_dir()}
    except OSError:
        on_disk = set()
    if not mode.store_mode_for_reads(root):
        return sorted(on_disk)
    stored = {name for name, child in stored_children(root, rel).items() if child.directory}
    taken = {vault.folder_lookalike_key(name) for name in stored}
    return sorted(stored | {name for name in on_disk if vault.folder_lookalike_key(name) not in taken})


def unowned_disk_children(
    root: Path, directory: Path, held: Container[str], limit: int | None = None,
) -> Iterator[os.DirEntry]:
    """The disk children of `directory` that the store does not own, skipping the names in `held`.

    A virtual directory can have a missing or symlinked projection. Only its stored children count
    there, so this yields nothing: following that projection could import unrelated disk files.
    Raises FileNotFoundError when `directory` is gone.
    """
    rel = directory.relative_to(root).as_posix()
    rel = "" if rel == "." else rel
    if directory.resolve(strict=True) != root.resolve() / directory.relative_to(root):
        return
    with os.scandir(directory) as scanned:
        for child in islice(scanned, limit):
            child_rel = f"{rel}/{child.name}" if rel else child.name
            if child.name in held or ownership.classify(child_rel) is ownership.Ownership.PAGE:
                continue
            yield child


@dataclass(frozen=True)
class Entry:
    """A directory child, with stored metadata or its original filesystem entry."""

    path: Path
    directory: bool
    meta: read.PageMeta | None = None
    disk: os.DirEntry | None = None

    @property
    def name(self) -> str:
        return self.path.name


class Reader:
    """Merge directory names once; never inspect a page's projected leaf.

    Read one kept directory at a time. Retain only its metadata and the current bounded
    body batch; the caller prunes subtrees and admits files before prefetching their bytes.
    """

    def __init__(self, root: Path, *, max_batch_files: int = read.KEYS_PER_QUERY) -> None:
        self.root = root
        self._batch = read.PageBatch(root, max_batch_files=max_batch_files)
        self._metadata: dict[str, read.PageMeta] = {}

    def entries(self, directory: Path, limit: int | None = None) -> list[Entry]:
        rel = directory.relative_to(self.root).as_posix()
        rel = "" if rel == "." else rel
        with read.snapshot(self.root) as view:
            metadata = view.memo.get("page_metadata", {})
            for key, value in self._metadata.items():
                if metadata.get(key) is value:
                    metadata.pop(key)
            self._metadata.clear()
        stored = self._stored_entries(rel, limit)
        try:
            for child in unowned_disk_children(self.root, directory, stored, limit):
                stored[child.name] = Entry(Path(child.path), child.is_dir(follow_symlinks=False), disk=child)
        except FileNotFoundError:
            if not stored:
                raise
        return sorted(stored.values(), key=lambda entry: entry.name)

    def _stored_entries(self, rel: str, limit: int | None) -> dict[str, Entry]:
        from ..query_engine import packed

        prefix = f"{rel}/" if rel else ""
        # Each recursive step seeks past the previous child's subtree through the primary key.
        # LIMIT bounds the names visited, even when one child contains the whole vault.
        # The final join uses the covering metadata index, keeping large body overflow off this read.
        # CROSS JOIN keeps the children as the outer loop, so each child seeks its metadata row by
        # path; joined the other way, the read scans the metadata of every page in the vault.
        sql = """
            WITH RECURSIVE children(path, tail) AS (
                SELECT path, substr(path, ?1) FROM (
                    SELECT path FROM {pages}
                    WHERE path >= ?2 AND path < ?3 ORDER BY path LIMIT 1
                )
                UNION ALL
                SELECT p.path, substr(p.path, ?1) FROM children
                JOIN {pages} AS p ON p.path = (
                    SELECT min(path) FROM {pages}
                    WHERE path >= CASE WHEN instr(children.tail, '/') > 0
                        THEN ?2 || substr(children.tail, 1, instr(children.tail, '/') - 1) || '0'
                        ELSE children.path || char(0) END
                    AND path < ?3
                )
                LIMIT ?4
            )
            SELECT children.tail, p.path, p.revision, p.sha256, p.size, p.mtime_ns, p.frontmatter_json
            FROM children CROSS JOIN {meta} AS p ON p.path = children.path
        """
        found = {}
        with read.snapshot(self.root) as view:
            # Every caller decides over every page (D9): the census and the case-folded path resolution need them
            # all, and overview filters each page through its release walk filter before it counts.
            conn = view.connection
            sql = sql.format(
                pages=trusted_views.source(conn, "store_pages"), meta=trusted_views.source(conn, "store_pages_meta"),
            )
            bounds = (len(prefix) + 1, prefix, prefix + read.AFTER, -1 if limit is None else limit)
            # All children in one step: at every row Python gives up the interpreter lock, and beside a busy
            # thread it waits for it once a child.
            try:
                rows = packed.rows(conn, sql, bounds, 7, plain_prefix=7)
            except sqlite3.Error as error:
                if not packed.too_big(error):
                    raise
                rows = conn.execute(sql, bounds).fetchall()
            for tail, *row in rows:
                name, slash, _rest = tail.partition("/")
                found[name] = Entry(
                    self.root / prefix / name, bool(slash),
                    None if slash else read.PageMeta(*row),
                )
            metadata = view.memo.setdefault("page_metadata", {})
            for entry in found.values():
                if entry.meta is not None and entry.meta.path not in metadata:
                    metadata[entry.meta.path] = entry.meta
                    self._metadata[entry.meta.path] = entry.meta
        return found

    def prefetch(self, entries: list[Entry], *, max_files: int, max_bytes: int) -> None:
        self._batch.prefetch(
            [entry.meta for entry in entries if entry.meta is not None and entry.name.lower().endswith(".md")],
            max_files=max_files, max_bytes=max_bytes,
        )

    def body(self, entry: Entry, *, max_files: int, max_bytes: int) -> bytes:
        return self._batch.body(entry.meta, max_files=max_files, max_bytes=max_bytes)
