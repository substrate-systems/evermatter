"""The read interface of a store-mode vault (OpenSpec make-vault-store-canonical, tasks 1.2, 1.6).

In store mode the collection store holds each page's exact bytes, so a reader asks the store where a
file-mode reader asks the disk. ``snapshot`` gives one consistent view at one store revision: every
page, binary record and derived row that a reader asks for through it belongs to the same committed
state. ``owned_page`` is the one-page form that the byte chokepoints in ``vault`` and
``reserved_paths`` call: it answers only for a path that the store serves, and returns None for
every other path.
"""

from __future__ import annotations

import functools
import json
import os
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING, TypeVar, overload

from rpds import HashTrieMap, HashTrieSet

from .. import access, find_corpus, request_budget, reserved_paths, semantic_index, vault
from ..collection_store import connection, runtime, schema
from ..governance import trusted_views
from ..kbdir import managed_state
from . import governed_views, kept, mode, ownership, path_keys, removal

if TYPE_CHECKING:
    from ..cli_ops import OpError
    from ..governance.admitted_view import AdmittedView, PageCut
    from ..governance.principal import RequestPrincipal

NOT_ACTIVE = "VAULT_STORE_NOT_ACTIVE"
#: A reader of derived rows that this build adds, on a store that an older build set up and that no
#: registry pass has given those rows yet (``rederive.OWNER_SCHEMA``).
DERIVED_BEHIND = "VAULT_STORE_DERIVED_BEHIND"
T = TypeVar("T")

# One covering index serves every metadata read, so a point read of a page's hash never walks the
# body's overflow pages (the body precedes the hash in the row). The `store_pages_meta` trusted view
# carries the index hint, because SQLite prefers the primary key for a point lookup.
_META_COLUMNS = governed_views.META_COLUMNS
#: The last code point sorts after every character: ``path < prefix + AFTER`` ends a prefix range.
AFTER = "\U0010ffff"
#: The most audit rows that one read of changed pages takes (``pages_changed_since``). That many
#: short rows cost far less than one reconcile of every page; a longer delta goes to a rebuild.
AUDIT_ROWS_PER_READ = 1024


@dataclass(frozen=True, slots=True)
class PageMeta:
    """A stored page without its body: what a stat-and-hash read of the file would give."""

    path: str
    revision: int
    sha256: str
    size: int
    mtime_ns: int
    #: The stored frontmatter as JSON text, or None when the page has none.
    frontmatter_json: str | None

    @property
    def mtime(self) -> float:
        """Modification seconds with the same rounding as the file stat's timestamp."""
        seconds, nanos = divmod(self.mtime_ns, 1_000_000_000)
        return seconds + nanos / 1e9


@dataclass(frozen=True, slots=True)
class StoredPage:
    """A stored page with its exact bytes, read in one snapshot."""

    body: bytes
    meta: PageMeta


@dataclass(frozen=True, slots=True)
class BinaryMeta:
    """A binary the store records but does not hold: its bytes stay on disk."""

    path: str
    sha256: str
    size: int
    revision: int


@dataclass(frozen=True, slots=True)
class Child:
    """One direct child of a folder: a page, or a folder that holds at least one page."""

    name: str
    is_dir: bool


@dataclass
class _PageBatch:
    chunks: list[list[str]]
    chunk_for: dict[str, int]
    metadata: dict[str, PageMeta]
    current: int = -1
    bodies: dict[str, bytes] = field(default_factory=dict)


def audit_point(conn: Connection) -> int:
    """The last audit row that ``conn``'s transaction sees: the store's canonical commit point.

    Every commit that changes a page's bytes writes a row, and so do a migration and a
    rollback, whichever process or release wrote them. The key is ``AUTOINCREMENT`` on an
    append-only table, so the point never goes back within one store.
    """
    return conn.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]


@dataclass(frozen=True, slots=True)
class StoreSnapshot:
    """One read-only view of the store at ``revision``; it ends when ``snapshot`` returns.

    ``connection`` is the pinned read-only connection, for the derived tables (lexical, graph,
    references) that a reader joins against the pages. Every read through it and through the methods
    below sees the same commit.
    """

    revision: int
    connection: Connection
    #: What a reader works out once per snapshot (``readiness``), shared by every read that joins it.
    memo: dict = field(default_factory=dict, compare=False, repr=False)

    @overload
    def governed(self) -> Connection: ...

    @overload
    def governed(
        self, *, principal: RequestPrincipal, purpose: str | None = None,
    ) -> AbstractContextManager[Connection]: ...

    def governed(
        self, *, principal: RequestPrincipal | None = None, purpose: str | None = None,
    ) -> Connection | AbstractContextManager[Connection]:
        """Prepare statements for the bound caller or scope them to an explicit caller and purpose.

        Consume statements for an explicit caller within the context. It restores the previous
        caller's view when it ends. An unbound snapshot refuses either form of access.
        """
        if principal is not None:
            return self._governed_for(principal.with_purpose(purpose))
        if purpose is not None:
            raise TypeError("an explicit purpose requires a principal")
        return governed_views.ready(self.connection)

    @contextmanager
    def _governed_for(self, caller: RequestPrincipal) -> Iterator[Connection]:
        from ..governance.principal import request_scope

        scope = _REQUEST.get()
        if scope is None or not scope.owns(governed_views.bound(self.connection)):
            raise governed_views.GovernedViewUnbound("an explicit caller needs a bound request snapshot")
        admitted = scope.admitted_for(caller)
        with request_scope(caller):
            previous = governed_views.bind(self.connection, admitted)
            try:
                yield governed_views.ready(self.connection)
            finally:
                governed_views.restore(self.connection, previous)

    def _trusted(self, table: str) -> str:
        """The trusted view that a byte or point read of `table` uses (D9): it reads whole, as the reads before it
        did; the terminal egress filter still decides each path that a result names."""
        return trusted_views.source(self.connection, table)

    def page(self, rel: str) -> StoredPage | None:
        """One page's exact bytes with its metadata, or None when the store holds no such page."""
        sources = self.memo.get("corpus_sources")
        if sources is not None:
            return sources.get(rel)
        prefetched = self.memo.get("pages", {})
        if rel in prefetched:
            return prefetched[rel]
        metadata = self.memo.get("page_metadata", {})
        if rel in metadata and metadata[rel] is None:
            return None  # The same immutable snapshot has already proved absence.
        batch = self.memo.get("page_batch")
        if batch is not None and rel in batch.chunk_for:
            meta = batch.metadata.get(rel)
            if meta is None:
                return None
            chunk = batch.chunk_for[rel]
            if batch.current != chunk:
                # Only an actual byte read loads bodies; moving through a collision bucket releases the previous batch.
                batch.bodies.clear()
                batch.bodies = self.bodies(batch.chunks[chunk])
                batch.current = chunk
            return StoredPage(batch.bodies[rel], meta)
        row = self.connection.execute(
            f"SELECT {_META_COLUMNS}, body FROM {self._trusted('store_pages')} WHERE path = ?", (rel,)
        ).fetchone()
        return None if row is None else StoredPage(row[-1], PageMeta(*row[:-1]))

    def page_meta(self, rel: str) -> PageMeta | None:
        """One page's path, revision, hash, size, mtime and frontmatter, without its body."""
        metadata = self.memo.setdefault("page_metadata", {})
        if rel in metadata:
            return metadata[rel]
        if "corpus_sources" in self.memo:
            return None
        prefetched = self.memo.get("pages", {})
        if rel in prefetched:
            page = prefetched[rel]
            return None if page is None else page.meta
        batch = self.memo.get("page_batch")
        if batch is not None and rel in batch.chunk_for:
            return batch.metadata.get(rel)
        row = self.connection.execute(
            f"SELECT {_META_COLUMNS} FROM {self._trusted('store_pages_meta')} WHERE path = ?", (rel,)
        ).fetchone()
        metadata[rel] = None if row is None else PageMeta(*row)
        return metadata[rel]

    def prime_page_metadata(self, rels: Iterable[str]) -> None:
        """Read the supplied pages' metadata in batches before checking each page."""
        metadata = self.memo.setdefault("page_metadata", {})
        missing = set(rels) - metadata.keys()
        if "corpus_sources" in self.memo:
            # The completed corpus read proves absence too, at this same pinned revision.
            metadata.update(dict.fromkeys(missing))
            return
        found = {row[0]: PageMeta(*row) for row in self._in_steps(missing, _META_COLUMNS, 6, "store_pages_meta")}
        metadata.update((rel, found.get(rel)) for rel in missing)

    def page_sources(self) -> Iterator[StoredPage]:
        """Each page's bytes and metadata, loaded once when a request scans the whole corpus."""
        from .. import request_budget

        sources = self.memo.get("corpus_sources")
        if sources is None:
            sources = {}
            for row in self.connection.execute(
                f"SELECT {_META_COLUMNS}, body FROM {self._trusted('store_pages')} ORDER BY path"
            ):
                request_budget.checkpoint()
                meta = PageMeta(*row[:-1])
                self.memo.setdefault("page_metadata", {})[meta.path] = meta
                sources[meta.path] = StoredPage(row[-1], meta)
            # Audit's parse, link and drift scans share bytes until this pinned snapshot ends.
            self.memo["corpus_sources"] = sources
        yield from sources.values()

    def page_metas(self, rels: Iterable[str]) -> dict[str, PageMeta]:
        """The requested pages' metadata, in bounded reads that avoid body overflow pages."""
        wanted = tuple(rels)
        self.prime_page_metadata(wanted)
        metadata = self.memo["page_metadata"]
        return {rel: metadata[rel] for rel in wanted if metadata[rel] is not None}

    @contextmanager
    def prefetch(self, rels: Iterable[str], *, max_bytes: int | None = None) -> Iterator[None]:
        """Batch metadata and lazily hold one body chunk. A page above the byte limit reads alone."""
        paths = list(dict.fromkeys(rels))
        metadata = self.page_metas(paths)
        chunks: list[list[str]] = [[]]
        chunk_for: dict[str, int] = {}
        used = 0
        for path in paths:
            page = metadata.get(path)
            size = page.size if page is not None else 0
            chunk = chunks[-1]
            if len(chunk) == KEYS_PER_QUERY or (max_bytes is not None and chunk and used + size > max_bytes):
                chunk = []
                chunks.append(chunk)
                used = 0
            chunk.append(path)
            chunk_for[path] = len(chunks) - 1
            used += size
        previous = self.memo.get("page_batch")
        self.memo["page_batch"] = _PageBatch(chunks, chunk_for, metadata)
        try:
            yield
        finally:
            if previous is None:
                self.memo.pop("page_batch", None)
            else:
                self.memo["page_batch"] = previous

    def pages(self, prefix: str = "") -> Iterator[PageMeta]:
        """The metadata of every page whose path starts with ``prefix``, in path order."""
        select = f"SELECT {_META_COLUMNS} FROM {self._trusted('store_pages_meta')}"
        if prefix:
            rows = self.connection.execute(
                f"{select} WHERE path >= ? AND path < ? ORDER BY path", (prefix, prefix + AFTER)
            )
        else:
            rows = self.connection.execute(f"{select} ORDER BY path")
        for row in rows:
            yield PageMeta(*row)

    def pages_after(self, *, after: str, limit: int) -> tuple[PageMeta, ...]:
        """One indexed window of page metadata in ascending path order."""
        rows = self.connection.execute(
            f"SELECT {_META_COLUMNS} FROM {self._trusted('store_pages_meta')} WHERE path > ? ORDER BY path LIMIT ?",
            (after, limit),
        )
        return tuple(PageMeta(*row) for row in rows)

    def audit_point(self) -> int:
        """The last audit row that this snapshot sees: the store's canonical commit point (``audit_point``)."""
        return audit_point(self.connection)

    def pages_changed_since(
        self, point: int, *, rows: int = AUDIT_ROWS_PER_READ,
    ) -> tuple[int, frozenset[str]] | None:
        """The Markdown pages that commits after ``point`` changed, and the point they reach.

        It reads at most ``rows`` audit rows by their key, and names both paths of a move. None
        when the log cannot name them: more rows than that, a row without a path (a migration or a
        rollback rewrote the whole store), or a ``point`` past the log (another store's).
        """
        found = self.connection.execute(
            "SELECT seq, path, from_path FROM store_audit WHERE seq > ? ORDER BY seq LIMIT ?",
            (point, rows + 1),
        ).fetchall()
        if len(found) > rows or any(path is None for _seq, path, _from in found):
            return None
        if not found:
            return (point, frozenset()) if self.audit_point() == point else None
        changed = {
            rel
            for _seq, path, from_path in found
            for rel in (path, from_path)
            if rel is not None and ownership.is_markdown(rel)
        }
        return found[-1][0], frozenset(changed)

    def page_bodies_before(
        self, prefix: str, *, before: str | None, limit: int,
    ) -> Iterator[tuple[str, bytes]]:
        """Read a descending window of exact bodies in a prefix range."""
        upper = prefix + AFTER
        yield from self.connection.execute(
            f"SELECT path, body FROM {self._trusted('store_pages')} WHERE path >= ? AND path < ? ORDER BY path DESC LIMIT ?",
            (prefix, min(upper, before) if before is not None else upper, limit),
        )

    def index_folder_counts(
        self, directories: tuple[str, ...], keep: Callable[[str], bool] | None = None,
    ) -> Iterator[tuple[str, str, int]]:
        """Each area's direct Markdown count per parent, including parents with only indexes.

        With ``keep``, only the paths it admits count, and a parent that holds none of them is absent (D9).
        """
        for directory in directories:
            # "/" sorts immediately before "0". Bound the scan to the area's children.
            prefix, upper = directory + "/", directory + "0"
            lower = prefix
            counts: dict[str, int] = {}
            while True:
                rows = self.connection.execute(
                    f"SELECT path FROM {self._trusted('store_pages')} WHERE path >= ? AND path < ? ORDER BY path LIMIT ?",
                    (lower, upper, KEYS_PER_QUERY),
                ).fetchall()
                for (path,) in rows:
                    if keep is not None and not keep(path):
                        continue
                    parent, slash, leaf = path.rpartition("/")
                    folder = parent + slash
                    counted = ownership.is_markdown(leaf) and leaf != "index.md"
                    counts[folder] = counts.get(folder, 0) + counted
                if len(rows) < KEYS_PER_QUERY:
                    break
                # NUL sorts immediately after the last key, as in the child scan.
                lower = rows[-1][0] + "\x00"
            yield from ((prefix, parent, count) for parent, count in counts.items())

    def children(self, dir_rel: str) -> Iterator[Child]:
        """The direct children of a folder, in name order: the pages and the folders that hold pages.

        A page that a commit stored counts at once, whether or not the projector has written its
        file, so a collision check reads the store and not the projection. ``dir_rel`` is the
        folder's vault-relative path, or "" for the vault root. Fetch bounded batches of keys and
        skip the rest of each child folder before issuing the next query.
        """
        return self._children(self._trusted("store_pages"), dir_rel)

    def binary_children(self, dir_rel: str) -> Iterator[Child]:
        """``children`` for the recorded binaries: the binaries of a folder, and the folders that hold one."""
        return self._children("store_binaries", dir_rel)

    def _children(self, source: str, dir_rel: str) -> Iterator[Child]:
        from .. import request_budget

        prefix = f"{dir_rel}/" if dir_rel else ""
        lower = prefix
        while True:
            request_budget.checkpoint()
            rows = self.connection.execute(
                f"SELECT path FROM {source} WHERE path >= ? AND path < ? ORDER BY path LIMIT ?",
                (lower, prefix + AFTER, KEYS_PER_QUERY),
            ).fetchall()
            for (path,) in rows:
                if path < lower:
                    continue
                name, slash, _ = path[len(prefix):].partition("/")
                yield Child(name, is_dir=bool(slash))
                # "0" is the code point after "/", so every path below "name/" sorts before it.
                lower = prefix + name + ("0" if slash else "\x00")
            if len(rows) < KEYS_PER_QUERY:
                return

    def folders(self, dir_rel: str) -> tuple[str, ...]:
        """The names of the folders directly in a folder that hold a page or a binary, in name order.

        The query passes the pages beside them, so a folder of many pages gives no row for each of them.
        """
        prefix = f"{dir_rel}/" if dir_rel else ""
        first = "SELECT path FROM {} WHERE path >= ?1 AND path < ?2 AND instr(substr(path, ?3), '/') ORDER BY path LIMIT 1"
        pages, binaries = (first.format(table) for table in (self._trusted("store_pages"), "store_binaries"))
        found, lower = [], prefix
        while True:
            request_budget.checkpoint()
            (path,) = self.connection.execute(
                f"SELECT min(path) FROM (SELECT * FROM ({pages}) UNION ALL SELECT * FROM ({binaries}))",
                (lower, prefix + AFTER, len(prefix) + 1),
            ).fetchone()
            if path is None:
                return tuple(found)
            found.append(path[len(prefix):].partition("/")[0])
            lower = f"{prefix}{found[-1]}0"  # "0" is the code point after "/", as in `children`

    def _keyed(self) -> bool:
        """Whether the store has the case-key table: a store that no release with it has opened has none."""
        if "path_keyed" not in self.memo:
            self.memo["path_keyed"] = self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_path_keys'"
            ).fetchone() is not None
        return self.memo["path_keyed"]

    def child_names(self, dir_rel: str) -> frozenset[str]:
        """The names of the direct children of every spelling of a folder: pages, binaries and the folders
        that hold either.

        A folder spelled ``garden`` lists what ``Garden`` holds, because a volume that folds case holds one
        folder for both. ``dir_rel`` is the folder's path, or "" for the vault root. A name stands for its
        case key, so two children with one key give one name, and the caller keys the names with its own
        function, which is at least as coarse as the store's. The read seeks the key index and skips each
        child folder whole before the next query.
        """
        if not self._keyed():
            return frozenset(child.name for child in self.children(dir_rel))
        prefix = f"{path_keys.key(dir_rel)}/" if dir_rel else ""
        depth = len(dir_rel.split("/")) if dir_rel else 0
        lower = prefix
        found: set[str] = set()
        while True:
            request_budget.checkpoint()
            rows = self.connection.execute(
                "SELECT path_key, path FROM store_path_keys WHERE path_key >= ? AND path_key < ? "
                "ORDER BY path_key LIMIT ?",
                (lower, prefix + AFTER, KEYS_PER_QUERY),
            ).fetchall()
            for path_key, path in rows:
                if path_key < lower:
                    continue
                name, slash, _ = path_key[len(prefix):].partition("/")
                found.add(path.split("/")[depth])
                # "0" is the code point after "/", so every key below "name/" sorts before it.
                lower = prefix + name + ("0" if slash else "\x00")
            if len(rows) < KEYS_PER_QUERY:
                break
        return frozenset(found)

    def case_twin(self, rel: str, vacated: str | None = None, folds_into: str | None = None) -> str | None:
        """The stored spelling that a new path ``rel`` would split by case, as the commit's check finds it.

        A file twin is the stored path; a folder twin is the stored folder with a trailing "/". None when
        the store holds ``rel`` itself, holds no twin of it, or has no keys yet. ``vacated`` is the path
        that the caller's own move leaves, and ``folds_into`` the folder that its merge folds a split into.
        """
        from . import case_check

        return case_check.twin_of(self.connection, rel, vacated, folds_into) if self._keyed() else None

    def holds_case_key(self, rel: str) -> bool:
        """Whether the store holds ``rel`` in any spelling, as a page, a binary or a folder that holds one.

        False before the store has keys. Two key seeks: one for a file, one for a folder's key range.
        """
        if not self._keyed():
            return False
        key = path_keys.key(rel)
        return self.connection.execute(
            "SELECT 1 FROM store_path_keys WHERE path_key = ? OR (path_key >= ? AND path_key < ?) LIMIT 1",
            (key, f"{key}/", f"{key}/{AFTER}"),
        ).fetchone() is not None

    def file_twins(self, rels: Iterable[str]) -> dict[str, str]:
        """The stored spelling of each path of ``rels`` that the store holds another spelling of, by key.

        A path that the store holds itself, and one with no twin, are absent. One key seek for each path.
        """
        from . import case_check

        if not self._keyed():
            return {}
        found = {}
        for rel in dict.fromkeys(rels):
            twin = case_check.file_twin(self.connection, rel)
            if twin is not None:
                found[rel] = twin
        return found

    def held_pages(self, rels: Iterable[str]) -> frozenset[str]:
        """The paths in ``rels`` that the store holds a page at, read in a few steps."""
        return frozenset(path for path, in self._in_steps(rels, "path", 1, "store_pages"))

    def page_paths(self) -> frozenset[str]:
        """The path of every page that the store holds, in one query over the key."""
        return frozenset(path for path, in self.connection.execute(f"SELECT path FROM {self._trusted('store_pages')}"))

    def pages_declaring(self, field: str, value: str) -> frozenset[str]:
        """The path of every page whose frontmatter holds the text ``value`` in ``field``, from the metadata index."""
        name = json.dumps(field, ensure_ascii=False)
        return frozenset(path for path, in self.connection.execute(
            f"SELECT path FROM {self._trusted('store_pages_meta')} "
            "WHERE instr(frontmatter_json, ?) AND json_extract(frontmatter_json, ?) = ?",
            (name, f"$.{name}", value),
        ))

    def pages_without_field(self, field: str) -> frozenset[str]:
        """The path of every page whose stored frontmatter proves that it has no ``field``, from the metadata index.

        A page without readable frontmatter proves nothing, so it is left out, and so is a page that only names ``field``.
        """
        return frozenset(path for path, in self.connection.execute(
            f"SELECT path FROM {self._trusted('store_pages_meta')} "
            "WHERE substr(frontmatter_json, 1, 1) = '{' AND NOT instr(frontmatter_json, ?)",
            (json.dumps(field, ensure_ascii=False),),
        ))

    def pages_with_text(self, field: str, part: str, *, beside: str) -> list[tuple[str, str]]:
        """Path and value of each page whose text in the frontmatter ``field`` holds ``part``, by path, from the metadata index.

        Only pages that have the field ``beside`` as well.
        """
        name, other = (json.dumps(key, ensure_ascii=False) for key in (field, beside))
        return self.connection.execute(
            f"SELECT path, json_extract(frontmatter_json, ?) FROM {self._trusted('store_pages_meta')} "
            "WHERE instr(frontmatter_json, ?) AND instr(json_extract(frontmatter_json, ?), ?) "
            "AND json_extract(frontmatter_json, ?) IS NOT NULL ORDER BY path",
            (f"$.{name}", part, f"$.{name}", part, f"$.{other}"),
        ).fetchall()

    def projection_paths(self) -> Iterator[tuple[str | None, str | None]]:
        """Each queued page name and vacated disk name, either of which can be absent."""
        after = ""
        while True:
            request_budget.checkpoint()
            rows = self.connection.execute(
                f"SELECT q.path, EXISTS(SELECT 1 FROM {self._trusted('store_pages')} p WHERE p.path = q.path), "
                "CASE WHEN q.operation = 'delete' THEN q.path ELSE q.from_path END "
                "FROM store_projection_queue q WHERE q.path > ? ORDER BY q.path LIMIT ?",
                (after, KEYS_PER_QUERY),
            ).fetchall()
            for path, present, vacated in rows:
                yield path if present else None, vacated
            if len(rows) < KEYS_PER_QUERY:
                return
            after = rows[-1][0]

    def page_paths_pending_projection(self) -> Iterator[str]:
        """Page names that a directory walk might miss, in bounded key ranges."""
        yield from (path for path, _ in self.projection_paths() if path is not None)

    def page_hashes(self, rels: Iterable[str]) -> dict[str, str]:
        """The SHA-256 of each page in ``rels`` that the store holds, read from the metadata index."""
        return dict(self._each(rels, "path, sha256", source=self._trusted("store_pages_meta")))

    def prefetch_pages(self, rels: Iterable[str], *, max_bytes_each: int | None = None) -> None:
        """Hold a bounded caller-selected batch for repeated parent and target reads in this snapshot."""
        if "corpus_sources" in self.memo:
            return  # The complete corpus already supplies the bodies, metadata and misses.
        pages = self.memo.setdefault("pages", {})
        wanted = {rel for rel in rels if rel not in pages}
        if max_bytes_each is None:
            loaded = {
                row[0]: StoredPage(row[-1], PageMeta(*row[:-1]))
                for row in self._each(wanted, f"{_META_COLUMNS}, body")
            }
            pages.update(dict.fromkeys(wanted))
            pages.update(loaded)
            return
        metadata = self.memo.setdefault("page_metadata", {})
        # The cap is an internal integer, and SQLite can skip oversized BLOBs without copying them.
        body = f"CASE WHEN size <= {max(0, int(max_bytes_each))} THEN body END"
        found = set()
        for row in self._each(wanted, f"{_META_COLUMNS}, {body}"):
            meta = PageMeta(*row[:-1])
            found.add(meta.path)
            metadata[meta.path] = meta
            if row[-1] is not None:
                pages[meta.path] = StoredPage(row[-1], meta)
        pages.update(dict.fromkeys(wanted - found))

    def bodies(self, rels: Iterable[str]) -> dict[str, bytes]:
        """The exact bytes of each page in ``rels`` that the store holds, read in a few queries."""
        return dict(self.iter_bodies(rels))

    def iter_bodies(self, rels: Iterable[str]) -> Iterator[tuple[str, bytes]]:
        """Stream a batch without retaining all its page bodies during rollback."""
        sources = self.memo.get("corpus_sources")
        if sources is not None:
            yield from ((rel, sources[rel].body) for rel in rels if rel in sources)
        else:
            yield from self._each(rels, "path, body")

    def body_prefixes(self, rels: Iterable[str], max_bytes: int) -> Iterator[tuple[str, bytes]]:
        """Yield at most ``max_bytes`` of each requested body from this pinned revision."""
        limit = max(0, max_bytes)
        addresses = self._each(rels, "path, store_rowid", source=self._trusted("store_pages_meta"))
        for path, rowid in addresses:
            request_budget.checkpoint()
            # The native handle uses the trusted view's row address and stays on its pinned snapshot.
            with self.connection.blobopen("store_pages", "body", rowid, readonly=True) as body:
                prefix = body.read(limit)
            yield path, prefix

    def _in_steps(self, rels: Iterable[str], columns: str, width: int, table: str) -> list[tuple]:
        """The ``width`` text and integer ``columns`` of each page in ``rels`` that the store holds.

        Each query returns its pages in one row. Python gives up the interpreter lock at every row that SQLite
        returns, so beside a busy thread a query of one row a page would wait once a page.
        """
        from ..query_engine import packed

        source = self._trusted(table)

        def read(chunk: Sequence[str]) -> list[tuple]:
            return packed.rows(
                self.connection, f"SELECT {columns} FROM {source} WHERE path IN ({', '.join('?' * len(chunk))})",
                chunk, width, plain_prefix=width,
            )

        return packed.in_chunks(read, list(dict.fromkeys(rels)), KEYS_PER_QUERY)

    def _each(
        self, rels: Iterable[str], columns: str, *, source: str | None = None,
    ) -> Iterator[tuple]:
        wanted = list(dict.fromkeys(rels))
        source = source or self._trusted("store_pages")
        for start in range(0, len(wanted), KEYS_PER_QUERY):
            chunk = wanted[start : start + KEYS_PER_QUERY]
            yield from self.connection.execute(
                f"SELECT {columns} FROM {source} WHERE path IN ({', '.join('?' * len(chunk))})",
                chunk,
            )

    def binary(self, rel: str) -> BinaryMeta | None:
        """The record of one binary, or None when the store records no such path."""
        row = self.connection.execute(
            "SELECT path, sha256, size, revision FROM store_binaries WHERE path = ?", (rel,)
        ).fetchone()
        return None if row is None else BinaryMeta(*row)

    def binaries(self, prefix: str) -> Iterator[BinaryMeta]:
        """The record of every binary whose path starts with ``prefix``, in path order."""
        yield from (
            BinaryMeta(*row)
            for row in self.connection.execute(
                "SELECT path, sha256, size, revision FROM store_binaries "
                "WHERE path >= ? AND path < ? ORDER BY path",
                (prefix, prefix + AFTER),
            )
        )

    def folders_named(self, prefix: str, suffix: str) -> frozenset[str]:
        """The folders below ``prefix`` whose name ends with ``suffix`` and that hold a page or a binary
        record directly, selected in the query so that no other path leaves it."""
        escaped = suffix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self.connection.execute(
            f"SELECT path FROM {self._trusted('store_pages')} WHERE path >= ?1 AND path < ?2 AND path LIKE ?3 ESCAPE '\\' "
            "UNION SELECT path FROM store_binaries WHERE path >= ?1 AND path < ?2 AND path LIKE ?3 ESCAPE '\\'",
            (prefix, prefix + AFTER, f"%{escaped}/%"),
        )
        found = set()
        for (path,) in rows:
            folder, _, leaf = path.rpartition("/")
            if folder.endswith(suffix) and leaf:
                found.add(folder)
        return frozenset(found)

    def holds_below(self, folder: str) -> bool:
        """Whether the store holds a page or a binary record whose path is below ``folder``."""
        prefix = f"{folder}/"
        return (
            next(self.pages(prefix), None) is not None
            or next(self.binaries(prefix), None) is not None
        )

    def binary_records(self, rels: Iterable[str]) -> dict[str, BinaryMeta]:
        """The record of each binary in ``rels`` that the store records, read in a few queries."""
        wanted = list(dict.fromkeys(rels))
        found: dict[str, BinaryMeta] = {}
        for start in range(0, len(wanted), KEYS_PER_QUERY):
            chunk = wanted[start : start + KEYS_PER_QUERY]
            for row in self.connection.execute(
                "SELECT path, sha256, size, revision FROM store_binaries "
                f"WHERE path IN ({', '.join('?' * len(chunk))})",
                chunk,
            ):
                found[row[0]] = BinaryMeta(*row)
        return found


def _build_names(view: StoreSnapshot) -> HashTrieMap[str, HashTrieSet[str]]:
    # The raw table, not a governed view: every page holds its name, whatever the writer may see.
    names: dict[str, HashTrieSet[str]] = {}
    for (path,) in view.connection.execute("SELECT path FROM store_pages"):
        key = path_keys.name_key(path)
        if key is not None:
            names[key] = names.get(key, HashTrieSet()).insert(path)
    return HashTrieMap(names)


def _step_names(
    names: HashTrieMap[str, HashTrieSet[str]], delta: kept.PathDelta
) -> HashTrieMap[str, HashTrieSet[str]]:
    for path in delta.removed:
        key = path_keys.name_key(path)
        if key is not None and path in names.get(key, ()):
            left = names[key].remove(path)
            names = names.insert(key, left) if len(left) else names.remove(key)
    for path in delta.added:
        key = path_keys.name_key(path)
        if key is not None:
            names = names.insert(key, names.get(key, HashTrieSet()).insert(path))
    return names


_NAMES = kept.Kept(_build_names, _step_names)


def _names_indexed(view: StoreSnapshot) -> bool:
    if "indexed_names" not in view.memo:
        view.memo["indexed_names"] = path_keys.indexed_names(view.connection)
    return view.memo["indexed_names"]


def page_name_paths(vault_root: Path, view: StoreSnapshot, name: str) -> Iterable[str]:
    """Stored Markdown paths with the given name key, independent of their projections."""
    if not _names_indexed(view):
        # A store opened by an earlier release may have no persisted name keys yet.
        return _NAMES.at(vault_root, view).get(name, ())
    return tuple(path for (path,) in view.connection.execute(
        "SELECT path FROM store_path_keys WHERE name_key = ? ORDER BY path", (name,),
    ))


def page_names(vault_root: Path, view: StoreSnapshot) -> Mapping[str, Collection[str]]:
    """Every stored Markdown path by name key, in one read, for a caller that asks about many names."""
    if not _names_indexed(view):
        return _NAMES.at(vault_root, view)
    names: dict[str, list[str]] = {}
    for key, path in view.connection.execute("SELECT name_key, path FROM store_path_keys ORDER BY path"):
        names.setdefault(key, []).append(path)
    return names


@dataclass(frozen=True, slots=True)
class Listing:
    """The store's names below one folder, relative to it."""

    pages: tuple[str, ...]
    #: The folders that hold at least one listed page.
    folders: tuple[str, ...]


def listing(vault_root: Path, folder: str, recursive: bool) -> Listing:
    """The store's pages and the folders that hold them below ``folder`` ("" for the vault root).

    A page under a reserved path is left out, as the walk of the disk leaves out its file. A page
    that a commit stored counts at once, whether or not the projector has written its file. A
    vault that is not in store mode raises ``VAULT_STORE_NOT_ACTIVE``.
    """
    root = _as_path(vault_root)
    prefix = f"{folder.rstrip('/')}/" if folder else ""
    pages: list[str] = []
    folders: set[str] = set()
    with snapshot(root) as view:
        if recursive:
            for meta in view.pages(prefix):
                if reserved_paths.classify_logical(meta.path).blocked:
                    continue
                name = meta.path[len(prefix) :]
                pages.append(name)
                parts = name.split("/")
                folders.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
        else:
            for child in view.children(folder):
                if reserved_paths.classify_logical(prefix + child.name).blocked:
                    continue
                if child.is_dir:
                    folders.add(child.name)
                else:
                    pages.append(child.name)
    return Listing(tuple(pages), tuple(sorted(folders)))


def holds_folder(vault_root: Path, rel: str) -> bool:
    """Whether the vault is in store mode and its store holds a page below this folder."""
    from .. import request_budget

    root = _as_path(vault_root)
    if not mode.store_mode_for_reads(root):
        return False
    prefix = f"{rel}/" if rel else ""
    with snapshot(root) as view:
        request_budget.checkpoint()
        return view.connection.execute(
            f"SELECT 1 FROM {view._trusted('store_pages')} WHERE path >= ? AND path < ? LIMIT 1",
            (prefix, prefix + AFTER),
        ).fetchone() is not None


def corpus_member(rel: str, scope: str) -> bool:
    """Whether the corpus of ``scope`` ("kb" or "vault") holds this stored page, as a walk of the
    disk would.

    The managed root corpus is ``find_corpus.walk_md`` over that folder; the vault corpus is
    ``vault.walk_vault_md``. The two differ in their anchor and in the folders they skip.
    """
    return find_corpus.kb_walk_member(rel) if scope == "kb" else walk_member(rel)


#: The most paths or page keys that one keyed store query binds. SQLite allows 32766 parameters;
#: a smaller chunk keeps each statement short to prepare and each result small.
KEYS_PER_QUERY = 500


def walk_member(rel: str) -> bool:
    """Whether ``vault.walk_vault_md`` would reach the file at this path, judged by path alone.

    The walk's own entry rule (``vault._walk_vault_md_entry``) also lstat's the file for a symlink,
    a hard link and a regular file, and a stored page may have no file yet, so it cannot judge a
    page. That is the gap: this keeps the rule's path tests (the reserved registry, the excluded
    scan folders, the Markdown suffix, the conflict copy). The importer asks it about files that
    the store does not own, so it cannot leave the conflict copy to ``ownership.classify``.
    """
    return (
        find_corpus.walk_name_admits(rel.rpartition("/")[2], directory=False)
        and not reserved_paths.classify_logical(rel).blocked
        and not vault.in_excluded_scan_dir(rel)
    )


def derived_behind():
    """The refusal of a reader whose derived rows the store does not hold yet: never an empty answer."""
    from ..cli_ops import OpError

    return OpError(
        DERIVED_BEHIND,
        "This vault's store was set up by an older Evermatter build, and its link rows are not derived "
        "yet, so Evermatter cannot say which pages link here.",
        "Start the Evermatter service: it derives the rows in the background. `evermatter store-mode "
        "status` shows `owner_schema` as current once they are done.",
    )


def rows_behind():
    """The refusal of a lookup that would answer that nothing matches while the rows of writes
    acknowledged before it are still being derived (``request_snapshot``): never a false absence."""
    from ..cli_ops import OpError

    return OpError(
        DERIVED_BEHIND,
        "Some recently saved pages are not yet in the search, graph and link rows, so Evermatter "
        "cannot say yet that nothing matches.",
        "Retry shortly: the running service derives the rows after each save, and status shows "
        "how many still wait.",
    )


def backlog_too_large():
    """The refusal of a check that reads every page whose rows wait
    (``derivation.underived_parsed``) while more pages wait than one check reads. Unlike
    ``rows_behind``, it answers a read as well as a write or a delete: a lookup of pages by id, or
    a link check before a save, cannot yet say that a link or a reference is safe. The call's
    access, as the dispatcher classifies it by its arguments (``invocation_answers``), picks the
    wording: a read says what it could not answer, and a write says that nothing was saved."""
    from ..cli_ops import OpError
    from ..writer_lease import invocation_answers

    if invocation_answers():
        message = ("Recently saved pages are still being indexed, so Evermatter cannot answer this "
                   "lookup safely yet.")
    else:
        message = ("Recently saved pages are still being indexed, so Evermatter cannot yet check "
                   "links or references safely. Nothing was saved or changed.")
    return OpError(
        DERIVED_BEHIND,
        message,
        "Retry in a few seconds: the running service indexes the saved pages, and status shows "
        "how many still wait.",
    )


def require_caught_up(vault_root: Path) -> None:
    """Refuse a direct read that found no page while the rows of the writes acknowledged before this
    request still lag (``request_snapshot``): its old path or its title may name a page that those
    rows do not hold yet."""
    if request_held_back(vault_root):
        raise rows_behind()


def request_held_back(vault_root: Path) -> bool:
    """Whether this request stopped waiting for the rows of the writes acknowledged before it began
    (``request_snapshot``), so what it reads from them may not show those writes yet."""
    scope = _REQUEST.get()
    return scope is not None and scope.held_back and scope.root == _as_path(vault_root)


def rows_lag(vault_root: Path, paths: Collection[str]) -> bool:
    """Whether the derived rows of any of these pages may lag a write that this request's view holds; False in file mode."""
    from . import derivation

    if not mode.store_mode_for_reads(vault_root):
        return False
    with snapshot(vault_root) as view:
        return bool(derivation.pending_paths(view.connection, list(paths)))


def request_held_back_file(vault_root: Path, file_name: str, seen: Callable[[str], bool] | None = None) -> bool:
    """Whether this request stopped waiting for derivation while a page named ``file_name`` was among the writes it
    left behind (``request_held_back``), so that page's rows may not show it yet. With ``seen``, only a page that it
    admits counts."""
    from . import derivation

    scope = _REQUEST.get()
    if scope is None or not scope.held_back or scope.root != _as_path(vault_root):
        return False
    return derivation.holds_back_file(scope.view.connection, scope.view.revision, file_name, seen)


def require_link_rows(conn: Connection) -> None:
    """Refuse a read of the store's link rows while a store that an older build set up lacks some:
    between the batches of its pass the tables exist, but the pages after its cursor lack rows."""
    from . import rederive

    if rederive.owner_schema_behind(conn, required_version=rederive.INBOUND_LINKS_OWNER_VERSION):
        raise derived_behind()


def snapshot_for_connection(conn: Connection) -> StoreSnapshot | None:
    """The active snapshot owning this connection; a raw connection alone proves no cache lifetime."""
    return conn._view if isinstance(conn, _Lend) else next(
        (view for view in reversed(_SNAPSHOTS.get()) if view.connection is conn), None,
    )


def snapshot_active(view: StoreSnapshot | None) -> bool:
    """Whether the current reader still holds this exact snapshot."""
    return view is not None and any(active is view for active in _SNAPSHOTS.get())


def snapshot_open() -> bool:
    """Whether the current reader holds any snapshot of a store open."""
    return bool(_SNAPSHOTS.get())


def derived_registry(conn: Connection):
    """Generation records read once through the exact stored snapshot, never a writer's partial rows."""
    from . import rederive

    view = snapshot_for_connection(conn)
    if view is None:
        return None
    key = ("derived_registry", semantic_index.PARSER_VERSION)
    if key not in view.memo:
        view.memo[key] = rederive.read(view.connection)
    return view.memo[key]


def has_unit_categories(conn: Connection, table: str) -> bool:
    """The owner stamp covers both tables. During a pass the DDL can precede the stamp."""
    from .. import epistemic_graph
    from . import rederive

    registry = derived_registry(conn)
    if registry is None:
        # File graphs require schema 19 at open. Older lexical catalogues can still serve.
        if table == epistemic_graph.UNIT_CATEGORIES:
            return True
    elif (registry.owner_schema_version or 0) >= rederive.UNIT_CATEGORIES_OWNER_VERSION:
        return True
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


def parser_pass_serving(conn: Connection) -> bool:
    """Whether this request answers from a snapshot whose registry pass has not recorded the running parser.

    True only inside `serving_answers` and while the snapshot's parser record differs from this build's.
    The answer then reads the rows of its snapshot: a page the pass has not reached keeps rows of the
    earlier parser, which `AdmittedParents` never interprets, so such a page answers as a page hit only.
    """
    if not _SERVING_ANSWERS.get():
        return False
    registry = derived_registry(conn)
    return registry is not None and registry.serving_upgrade


def parser_holds_units(vault_root: Path, path: str) -> bool:
    """Whether an admitted page lacks a current parser stamp in this answer's snapshot."""
    from ..lexstore import lexical_source

    scope = _REQUEST.get()
    if scope is None or scope.root != Path(vault_root):
        return False
    with snapshot(vault_root) as view:
        conn = view.connection
        if not parser_pass_serving(conn):
            return False
        row = conn.execute(
            "SELECT json_extract(structure_json, '$.parser_version'), "
            "json_extract(structure_json, '$.structural_complete') "
            f"FROM {lexical_source(conn, 'pages')} WHERE path = ?",
            (path,),
        ).fetchone()
        return row is None or tuple(row) != (semantic_index.PARSER_VERSION, 1)


def parser_withheld(conn: Connection, *, exact: bool = False) -> bool:
    """Whether the snapshot's parser record differs from this build's and this read may not use its rows.

    A read serves through the pass only inside `serving_answers`, and only when its result does not
    read as exact. An `exact` read decides a write, or reports a count or a total that a page the pass
    has not reached could change: it is withheld until the pass ends, or reports its own unknown.
    """
    registry = derived_registry(conn)
    return registry is not None and registry.parser_behind and (
        exact or not _SERVING_ANSWERS.get() or not registry.serving_upgrade
    )


def membership_withheld(conn: Connection) -> bool:
    """Whether the snapshot's stored project membership is older than this build's membership rule.

    Only the admission generation records that rule (`page_admission.FACTS_VERSION`). A parser pass leaves the
    stored membership valid, so a project-filtered read answers through it and reports it like any other read.
    """
    registry = derived_registry(conn)
    return registry is not None and registry.admission_behind


def require_current_parser(conn: Connection, *, exact: bool = False) -> None:
    """Withhold dependent answers until every stored page has current parser inputs.

    A request that answers (`serving_answers`) reads through the pass and reports what it cannot know;
    an `exact` read, whose result decides a write or reads as complete, refuses until the pass ends.
    """
    from ..cli_ops import OpError

    if parser_withheld(conn, exact=exact):
        raise OpError(
            DERIVED_BEHIND,
            "The stored semantic rows are not yet qualified for the current parser, so this answer is not available yet.",
            "Start the Evermatter service to finish the background pass. Check `evermatter store-mode status` "
            "until `parser_version` equals `required_parser_version`.",
        )


@dataclass(frozen=True, slots=True)
class StoreReadiness:
    """How current the derived rows of one snapshot are: what a store reader serves and shows.

    A page's rows follow its derivation intent, which commits with the page (``derivation``). A
    request waits for the intents of the writes acknowledged before it (``request_snapshot``), so it
    meets ``derived_pending`` intents when that wait ran out or when writes committed after it began.
    ``derived_failed`` counts intents that failed their retries, and the age is the oldest intent's.
    Parser inputs and registries are the other inputs that can lag the rows (``rederive``):
    ``registry`` is that module's closed state, ``current``, ``rebuilding`` or ``unknown``.
    """

    revision: int
    registry: str
    registry_revision: int | None
    registry_target: int | None
    #: Overlay paths that still wait to reach the disk, which the registry pass waits for.
    waiting_on_paths: int
    #: When the importer last finished a sweep of the files that the store does not own, whose
    #: rows are as fresh as that sweep; None when no sweep is recorded.
    unowned_rows_as_of: str | None
    derived_pending: int = 0
    derived_failed: int = 0
    derived_oldest_seconds: int | str | None = None
    #: Where the pass that records the running parser stands (``ParserPass``).
    parser_pass: ParserPass | None = None
    #: A withdrawn save command's rows are being written again (``save_rebuild``).
    saves_rebuilding: bool = False


#: The ``degraded`` lane name of a search answer that read the rows of a store whose parser pass is still running.
PARSER_PASS_LANE = "parser_pass"

#: A ``ParserPass.state``: the store records an older parser than this build's and a pass owes its pages,
#: the store records this build's parser, or the store could not be read.
PASS_RUNNING = "running"
PASS_CURRENT = "current"
PASS_UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ParserPass:
    """Where the registry pass that records the running parser stands, as readiness and status show it.

    ``pages_done`` and ``pages_total`` count the pass's pages when a batch covers this revision.
    Otherwise both are None. ``recorded_parser`` is the parser version of the last completed pass, None
    when the store records none or could not be read.
    """

    state: str
    pages_done: int | None
    pages_total: int | None
    required_parser: int
    recorded_parser: int | None

    @classmethod
    def of(cls, registry, conn: Connection, revision: int) -> ParserPass:
        """Read the cursor only while the registry owes a parser pass."""
        from . import rederive

        required = semantic_index.PARSER_VERSION
        if not registry.parser_behind:
            return cls(PASS_CURRENT, None, None, required, registry.parser_version)
        if not registry.serving_upgrade:
            return cls(PASS_UNKNOWN, None, None, required, registry.parser_version)
        done, total = rederive.progress(conn, revision)
        return cls(PASS_RUNNING, done, total, required, registry.parser_version)

    def figures(self) -> dict[str, int | str | None]:
        """The pass as readiness, status and the registry notice's figures show it."""
        return {
            "state": self.state,
            "pages_done": self.pages_done,
            "pages_total": self.pages_total,
            "required_parser": self.required_parser,
            "recorded_parser": self.recorded_parser,
        }


def _parser_pass(view: StoreSnapshot) -> ParserPass:
    """Share the progress from this snapshot's cursor across the request."""
    key = ("parser_pass", semantic_index.PARSER_VERSION)
    if key not in view.memo:
        view.memo[key] = ParserPass.of(derived_registry(view.connection), view.connection, view.revision)
    return view.memo[key]


def readiness(vault_root: Path) -> StoreReadiness:
    """The readiness of the snapshot that this request reads, worked out once per snapshot."""
    from .. import save_rebuild
    from . import derivation, rederive

    root = _as_path(vault_root)
    with snapshot(root) as view:
        found = view.memo.get("readiness")
        if found is None:
            registry = derived_registry(view.connection)
            waiting = 0 if registry.state == rederive.CURRENT else rederive.waiting_on(
                view.connection, root
            )
            pending, failed, oldest = derivation.lag(view.connection)
            found = view.memo["readiness"] = StoreReadiness(
                view.revision,
                registry.state,
                registry.revision,
                registry.target,
                waiting,
                unowned_sweep(view.connection).get("at"),
                pending,
                failed,
                oldest,
                _parser_pass(view),
                save_rebuild.rebuilding(view.connection),
            )
        return found


#: The ``store_meta`` key of the importer's last full sweep of the files that the store does not
#: own: ``{"revision", "at", "corpus_files"}``. It is no derived row, so writing it moves no revision.
UNOWNED_SWEEP = "vault_store_unowned_sweep"


def unowned_sweep(conn: Connection) -> dict:
    """The importer's record of its last full sweep of the unowned files, or {} when none is kept."""
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (UNOWNED_SWEEP,)).fetchone()
    try:
        found = json.loads(row[0]) if row is not None else {}
    except ValueError:
        return {}  # an unreadable record says no sweep is known, which status shows as such
    return found if isinstance(found, dict) else {}


#: The ``store_meta`` key of the listing cache's mismatch record: ``{"device", "at", "folder"}``. A server
#: process that compared a folder's listing and found names changed under an unchanged key writes it, and
#: every server process honours it before its cache turns on (``listing_cache``). No revision tracks it.
LISTING_MISMATCH = "vault_store_listing_mismatch"


def listing_mismatch_value(conn: Connection) -> str | None:
    """The listing cache's mismatch record exactly as stored, or None when the vault has none."""
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (LISTING_MISMATCH,)).fetchone()
    return None if row is None else row[0]


#: The one sentence for each registry state that every store reader (search, graph or links)
#: attaches unchanged while the pass runs or its state is unknown: an agent can repeat it as is,
#: and the figures go in ``lag``. It names every derived row that the pass rewrites, so no reader
#: needs a sentence of its own. A pass follows a change to either overlay input, the schema or the
#: access policy (``rederive.is_overlay_source``), so the sentence names both.
_REBUILDING_NOTICE = (
    "A schema or access-policy change is still being applied to the stored pages, so some "
    "search, graph and link rows may follow the previous schema or access policy until it "
    "finishes."
)
_UNKNOWN_NOTICE = (
    "Evermatter has not yet confirmed that the search, graph and link rows of every stored page "
    "follow the current parser, schema and access policy; a background pass is checking them."
)
#: The sentence while the pass re-reads stored pages for a newer parser. It leads with the outcome, so an
#: agent repeats it as is; the pass's figures go in ``lag``, and a restricted caller gets this sentence alone.
PARSER_PASS_SUMMARY = (
    "These results may be incomplete. Evermatter is re-reading stored pages after an update."
)
#: The sentence for a snapshot that holds pages whose rows the store thread has not derived yet.
_DERIVED_BEHIND_NOTICE = (
    "Some recently saved pages are not yet in the search, graph and link rows; their bytes are "
    "stored and read by path, and the rows follow them shortly."
)


def parser_notice(parser_pass: ParserPass | None) -> dict | None:
    """The notice from the parser cursor alone, without checking any work queues."""
    if parser_pass is None or parser_pass.state != PASS_RUNNING:
        return None
    figures = parser_pass.figures()
    figures.pop("state")
    return {"notice": PARSER_PASS_SUMMARY, "lag": figures, "degraded": [PARSER_PASS_LANE]}


def registry_notice(state: StoreReadiness, *, include_pending_pages: bool = True) -> dict | None:
    """The notice and lag figures for a reader to attach, or None when the registry is current.

    A reader serves the rows of its snapshot in every state: a pass re-derives pages in path order
    and never drops one, so only the labels of the pages after its cursor can lag, and the notice
    names them instead of refusing recall for the length of the pass.
    """
    from .. import save_rebuild
    from . import rederive

    behind = include_pending_pages and (state.derived_pending or state.derived_failed)
    if state.registry == rederive.CURRENT and not behind and not state.saves_rebuilding:
        return None
    parser = parser_notice(state.parser_pass)
    if state.registry == rederive.CURRENT:
        sentences = []
    elif state.registry == rederive.REBUILDING:
        sentences = [_REBUILDING_NOTICE]
    else:
        sentences = [parser["notice"] if parser is not None else _UNKNOWN_NOTICE]
    if behind:
        sentences.append(_DERIVED_BEHIND_NOTICE)
    if state.saves_rebuilding:
        sentences.append(save_rebuild.NOTICE)
    lag = {
        "registry": state.registry,
        "revision": state.registry_revision,
        "target": state.registry_target,
        "waiting_on_paths": state.waiting_on_paths,
        "derived_pending": state.derived_pending,
        "derived_failed": state.derived_failed,
        "oldest_derivation_age_seconds": state.derived_oldest_seconds,
        **({"saves_rebuilding": True} if state.saves_rebuilding else {}),
    }
    notice = {"notice": " ".join(sentences), "lag": lag}
    if parser is not None:
        lag.update(parser["lag"])
        notice["degraded"] = parser["degraded"]
    return notice


def notice_for_caller(notice: dict, *, restricted: bool) -> dict:
    """The notice for this caller: a restricted caller keeps the sentence and the marker, without the lag figures."""
    return {key: value for key, value in notice.items() if key != "lag"} if restricted else notice


#: How many of the newest waiting saves are looked at when a restricted caller's notice is decided.
_WAITING_PAGES = 256
#: How many of them one release decision takes. The request's time is read before each.
_DECIDED_TOGETHER = 16


def any_released(root: Path, paths: Sequence[str]) -> bool:
    """Whether this request's caller may read one of the first `_WAITING_PAGES` of `paths`, within the request's time.

    A page that a rule withholds but announces does not count: the caller must not learn that it waits.
    """
    from ..governance import egress

    budget = request_budget.current()
    for start in range(0, min(len(paths), _WAITING_PAGES), _DECIDED_TOGETHER):
        if budget is not None and budget.remaining() <= 0:
            return False
        if egress.release_among(root, paths[start:start + _DECIDED_TOGETHER], level=egress.RELEASE_FLOOR):
            return True
    return False


def _a_visible_page_waits(root: Path) -> bool:
    """Whether the rows of a stored page that this request's caller may see still wait to be derived.

    Only the pages that the caller may see are asked for, so a waiting page that is withheld from it
    never causes the notice. A page that is gone has no label left to judge, so it never counts.

    A page that waits has no derived rows, so each one is decided alone. The look therefore ends after the
    newest `_WAITING_PAGES` saves, or when the request's time is up. Nothing says that it ended early, in the
    reply or on the budget: the caller would learn that withheld saves wait.

    Several parts of one reply can ask this. The snapshot fixes the queue and the pages, so an answer
    stays for the rest of the request while the caller and its rules are the same.
    """
    from ..governance import egress
    from . import derivation

    with snapshot(root) as view:
        rules = egress.release_identity(root)
        key = ("a_visible_page_waits", rules)
        if rules is not None and key in view.memo:
            return view.memo[key]
        found = any_released(root, derivation.waiting_pages(view.connection, limit=_WAITING_PAGES))
        if rules is not None:
            view.memo[key] = found
    return found


def request_registry_notice(vault_root: Path, *, restricted: bool = False) -> dict | None:
    """``registry_notice`` at this request's snapshot, or None when the vault is not in store mode.

    The counts cover the whole vault. A ``restricted`` caller is told that recent saves wait only
    when a page that it may see is among them.
    """
    root = _as_path(vault_root)
    if not mode.store_mode_for_reads(root):
        return None
    try:
        state = readiness(root)
        waits = bool(state.derived_pending or state.derived_failed)
        return registry_notice(
            state, include_pending_pages=waits and (not restricted or _a_visible_page_waits(root)),
        )
    except connection.CollectionStoreError as error:
        if error.code != NOT_ACTIVE:
            raise
        return None  # the records stopped saying store mode: the request read files


def parser_pass_now(vault_root: Path) -> ParserPass | None:
    """The parser pass at this request's snapshot, or at a snapshot of its own outside a request.

    None when the vault is not in store mode. It reads the parser record and, while a pass runs, its
    cursor: no other figure that ``readiness`` gathers, so a probe or a status call pays for no more.
    """
    root = _as_path(vault_root)
    if not mode.store_mode_for_reads(root):
        return None
    try:
        with snapshot(root) as view:
            return _parser_pass(view)
    except connection.CollectionStoreError as error:
        if error.code != NOT_ACTIVE:
            raise
        return None  # the records stopped saying store mode: the request read files


def scope_triple(vault_root: Path, scope: str) -> tuple[int, int, str]:
    """A freshness triple for ``scope`` ("kb" or "vault") at this request's snapshot.

    It stands where file mode's triple over the files stands, as a cache key, so the key never
    needs a walk. The revision moves with every commit. A registry batch derives rows without a
    commit, and the catalogue's own triggers rotate its ``frequency_revision`` on every row write,
    so the key names both. The count is the derived page rows in the scope, read through the
    scope's index.
    """
    statement = _VAULT_PAGES if scope == "vault" else _KB_PAGES
    with snapshot(_as_path(vault_root)) as view:
        key = (statement, semantic_index.PARSER_VERSION)
        found = view.memo.get(key)
        if found is None:
            found = view.memo[key] = _triple(view.connection, statement, view.revision)
        return found


def vault_triple(conn: Connection, revision: int, *, indexed_pages: int | None = None) -> tuple[int, int, str]:
    """The vault scope's ``scope_triple`` that a reader at ``revision`` computes, read on ``conn``.

    A batch that holds the vault catalogue already knows its size. The trigger stamp still has
    to match before it can reuse that catalogue.
    """
    if indexed_pages is not None:
        stamp = lexical_revision(conn)
        if stamp is not None:
            return _stamped_triple(indexed_pages, revision, stamp)
    return _triple(conn, _VAULT_PAGES, revision)


def _triple(conn: Connection, statement: str, revision: int) -> tuple[int, int, str]:
    count, rows = conn.execute(statement.format(pages=trusted_views.source(conn, "pages_scopes"))).fetchone()
    return _stamped_triple(count, revision, rows)


def _stamped_triple(count: int, revision: int, rows: str | None) -> tuple[int, int, str]:
    return (count, revision, f"store:{revision}:{rows}:parser:{semantic_index.PARSER_VERSION}")


def recorded_revision(key: str) -> int | None:
    """The store revision that a recorded freshness key names (`_stamped_triple`). None for a key of a vault in files."""
    revision = key.partition("'store:")[2].partition(":")[0]
    return int(revision) if revision.isdecimal() else None


#: One entry of the store's change log as a text. The read engine makes the same one (`recall/trail.rs`).
_LOG_ENTRY = "seq || ' ' || at || ' ' || operation || ' ' || COALESCE(sha256, '') || ' ' || COALESCE(path, '')"


def log_entry_at(vault_root: Path, key: str | None) -> str:
    """The newest entry of the change log at the revision that a freshness key names; "" for a vault in files.

    A revision is a count. A store that was put back from a copy counts on from that copy, so one number can name two
    states. The entry tells them apart: a build records it beside its key, and a store that went another way has
    another entry there.
    """
    revision = recorded_revision(key or "")
    if revision is None:
        return ""
    try:
        with snapshot(vault_root) as view:
            row = view.connection.execute(
                f"SELECT {_LOG_ENTRY} FROM store_audit WHERE revision <= ? ORDER BY seq DESC LIMIT 1", (revision,)
            ).fetchone()
    except (connection.CollectionStoreError, sqlite3.Error):
        return ""  # the rows are served to a reader that compares pages, and to none that trusts the log alone
    return row[0] if row is not None else ""


def pages_changed_after(vault_root: Path, key: str, entry: str | None = None) -> frozenset[str] | None:
    """The pages that commits changed since the state that a freshness key names, both paths of a move.

    `entry` is the log's entry that a build recorded beside its key (`log_entry_at`); None is for a key that this
    request read itself. None when the log cannot name the pages, or when the store went another way since. A build
    can land while a request reads its own snapshot. The log is then read from the older of the two states on, as it
    is now.
    """
    revision = recorded_revision(key)
    if revision is None:
        return None
    newest = f"SELECT seq, {_LOG_ENTRY} FROM store_audit WHERE revision <= ? ORDER BY seq DESC LIMIT 1"
    with snapshot(vault_root) as asked, snapshot(vault_root, join_request=False) as now:
        found = now.connection.execute(newest, (revision,)).fetchone()
        if found is None or revision > now.revision or entry not in (None, found[1]):
            return None
        if asked.revision < revision:
            found = now.connection.execute(newest, (asked.revision,)).fetchone()
        named = None if found is None else now.pages_changed_since(found[0])
    return None if named is None else named[1]


#: The page rows of each scope, counted through the scope's own index (``pages_kb``,
#: ``pages_vault``), with the revision that the catalogue's triggers give its rows.
_FREQUENCY_REVISION = "SELECT value FROM meta WHERE key = 'frequency_revision'"
_KB_PAGES = f"SELECT COUNT(*), ({_FREQUENCY_REVISION}) FROM {{pages}} WHERE in_kb = 1"
_VAULT_PAGES = f"SELECT COUNT(*), ({_FREQUENCY_REVISION}) FROM {{pages}} WHERE in_vault = 1"


def lexical_revision(conn: Connection) -> str | None:
    """The lexical generation, including writes that do not advance the store revision."""
    row = conn.execute(_FREQUENCY_REVISION).fetchone()
    return row[0] if row is not None else None


def recall_checkpoint(vault_root: Path, scope: str):
    """The recall checkpoint of ``scope`` at this request's snapshot.

    The store's derived page rows are the recall projection, so the checkpoint names the store and
    its revision where file mode names a freshness generation, with the live policy identity.
    """
    from .. import freshness, recall_policy

    root = _as_path(vault_root)
    triple = scope_triple(root, scope)
    policy_version, access_fingerprint = recall_policy.recall_policy_identity(root)
    return freshness.RecallFreshnessCheckpoint(
        STORE_CHECKPOINT, triple[1], triple, policy_version, access_fingerprint
    )


#: The ``instance_id`` of a store checkpoint: no freshness registry instance issued it.
STORE_CHECKPOINT = "store"


def checkpoint_is_current(vault_root: Path, scope: str, expected) -> bool:
    """Whether a store checkpoint still names the store's projection: same revision and policy.

    Inside a request it reads the request's own snapshot, so a proof that the request took stays
    current for the request, as one freshness generation does in file mode.
    """
    try:
        return recall_checkpoint(vault_root, scope) == expected
    except connection.CollectionStoreError as error:
        if error.code != NOT_ACTIVE:
            raise
        return False  # the vault left store mode, so no store checkpoint names it any more


@dataclass(frozen=True, slots=True)
class _RequestScope:
    """The snapshot that one request holds open, and the thread and vault it belongs to.

    ``held_back`` says that rows of the writes acknowledged before the request began were still
    pending when its door stopped waiting for them (``request_snapshot``).
    """

    root: Path
    thread: int
    view: StoreSnapshot
    caller: RequestPrincipal
    #: The default caller's view, bound to every connection the request reads through.
    admitted: AdmittedView
    held_back: bool = False
    caller_views: dict[RequestPrincipal, AdmittedView] = field(default_factory=dict)
    views_lock: threading.Lock = field(default_factory=threading.Lock)

    def owns(self, binding: governed_views.Admitted | None) -> bool:
        with self.views_lock:
            return binding is self.admitted or any(binding is view for view in self.caller_views.values())

    def admitted_for(self, caller: RequestPrincipal) -> AdmittedView:
        from ..governance.admitted_view import AdmittedView

        if caller == self.caller:
            return self.admitted
        with self.views_lock:
            view = self.caller_views.get(caller)
            if view is None:
                view = self.caller_views[caller] = AdmittedView(self.root, caller=caller)
            return view

    def close_views(self) -> None:
        with self.views_lock:
            self.admitted.close()
            for view in self.caller_views.values():
                view.close()
            self.caller_views.clear()


#: The open request scope of this context. A connection cannot cross threads, so a worker thread
#: that inherits the context opens its own snapshot at the same revision (see ``snapshot``).
_REQUEST: ContextVar[_RequestScope | None] = ContextVar(
    "vault_store_request_snapshot", default=None
)
#: What the request names for the snapshots that it opens, so the store thread can say whose snapshot
#: keeps the WAL from resetting (``connection.pinned_read``). A fixed label such as a tool's name.
_HOLDER: ContextVar[str] = ContextVar("vault_store_snapshot_holder", default="unnamed")
#: The scope that ``pinned`` set: a derivation that answers for store-owned binaries from that snapshot's records.
_PINNED: ContextVar[_RequestScope | None] = ContextVar("vault_store_pinned_snapshot", default=None)
# This stack identifies borrowed read connections without treating writer-side derivation as a read.
_SNAPSHOTS: ContextVar[tuple[StoreSnapshot, ...]] = ContextVar("vault_store_snapshots", default=())
#: Whether this request reads to answer a person: only then does it serve through a registry pass of a newer
#: parser (`serving_answers`). The default refuses, so an entry point nobody marked shows a refusal, never a guess.
_SERVING_ANSWERS: ContextVar[bool] = ContextVar("vault_store_serving_answers", default=False)


@contextmanager
def serving_answers() -> Iterator[None]:
    """Mark this request's reads as answers, which serve during a parser pass and report what they cannot know.

    Search, recall and activation, and page and graph reads for display, set it at their entry point. A
    check whose result decides a write never does (`require_current_parser(exact=True)`), and a context
    copied to run a write elsewhere leaves it (`leave_request_scope`). A thread that a request hands work
    to copies the context, or it reads as a refusal.
    """
    token = _SERVING_ANSWERS.set(True)
    try:
        yield
    finally:
        _SERVING_ANSWERS.reset(token)


@contextmanager
def _request_scope(root: Path, view: StoreSnapshot, *, held_back: bool = False) -> Iterator[_RequestScope]:
    """Install a request scope for `view` on this context, with the request's admitted view bound to its connection.

    The one place a request scope is made, so no scope reads without a view to bind. The admitted view is
    built when the first governed statement needs it (`StoreSnapshot.governed`), so a request that reads no
    governed view pays an allocation. The scope's end unbinds it and closes it, leaving the connection to
    the next lend with no binding and the view with nothing to answer from.
    """
    from ..governance.admitted_view import AdmittedView
    from ..governance.principal import effective_principal

    caller = effective_principal()
    admitted = AdmittedView(root, caller=caller)
    scope = _RequestScope(root, threading.get_ident(), view, caller, admitted, held_back)
    previous = governed_views.bind(view.connection, admitted)
    token = _REQUEST.set(scope)
    try:
        yield scope
    finally:
        _REQUEST.reset(token)
        governed_views.restore(view.connection, previous)
        scope.close_views()


def leave_request_scope() -> None:
    """End the request scope on this context, for a copy of a caller's context that runs a write elsewhere.

    A write that another thread runs for the caller joins no pinned view: the store thread's ``snapshot``
    reads the latest revision and refuses ``VAULT_STORE_SNAPSHOT_CHANGED`` against a pin that anything has
    committed past, its own commit included.
    """
    _REQUEST.set(None)
    # The write's own checks decide it from complete rows: an answer's serving never reaches them.
    _SERVING_ANSWERS.set(False)


@contextmanager
def system_view(vault_root: Path, view: StoreSnapshot) -> Iterator[None]:
    """Bind the explicit system view to `view`'s connection, for a background builder that reads its own snapshot.

    What a builder builds is caller-independent: every page at full level. The path that serves the result
    must still filter.
    """
    from ..governance.admitted_view import AdmittedView

    previous = governed_views.bind(view.connection, AdmittedView.system(Path(vault_root)))
    try:
        yield
    finally:
        governed_views.restore(view.connection, previous)


@contextmanager
def page_snapshot_at_pin(vault_root: Path, path: Path, reader: Connection) -> Iterator[None]:
    """Bind page and link reads to the store request's already pinned transaction."""
    from . import derivation, foreign_commits

    root = Path(vault_root)
    if not reader.in_transaction or path.resolve() != connection.store_path(root).resolve():
        raise connection.RecordsSnapshotIneligible("page_snapshot_unpinned")
    row = reader.execute("SELECT mode, revision FROM store_mode WHERE id = 1").fetchone()
    if row is None or row[0] != mode.STORE_MODE:
        raise connection.RecordsSnapshotIneligible("store_mode_unreadable")
    foreign_commits.notice(root, reader, row[1])
    view = StoreSnapshot(revision=row[1], connection=reader)
    held_back = derivation.holds_back(reader, view.revision)
    snapshots = _SNAPSHOTS.set((*_SNAPSHOTS.get(), view))
    try:
        with _request_scope(root, view, held_back=held_back):
            yield
    finally:
        _SNAPSHOTS.reset(snapshots)


@contextmanager
def request_snapshot(
    vault_root: Path, *, catch_up: bool = False, holder: str | None = None
) -> Iterator[None]:
    """Hold one snapshot of the store for a whole request: every ``snapshot`` call that the request
    makes on this thread, for this vault, joins it.

    A reader that opens its own snapshot per page pays a connection, a transaction and a mode query
    for each page, and the pages of one request may then belong to different revisions. Here the
    request reads one revision. A vault that is not in store mode binds only its mode answer
    (``mode.read_mode_scope``), so a file-mode request pays one read of the mode records and no stat
    at each chokepoint; the scope nests, and an inner one joins the outer. In both modes the request
    also reads once which Sources a correction replaced (``source_corrections.one_request``).

    A write acknowledges once its page commits, and the store thread derives the page's rows after
    that (``derivation``). So the request door of a read (``catch_up``, the dispatcher's read-only
    invocation) first waits for the intents at or below the revision that it first read
    (``_caught_up``): what it reads then reflects every write acknowledged before it began. Any
    other scope reads at once, so no write, drain, warm-up or cache build waits for rows.

    ``holder`` names the request (a tool's name) for the snapshots that it opens: they stay open for
    the whole request, and a long one keeps every later commit in the WAL.
    """
    from .. import source_corrections

    root = Path(vault_root)
    with mode.read_mode_scope(root) as stored, source_corrections.one_request():
        if _REQUEST.get() is None and stored:
            with ExitStack() as scope:
                if holder is not None:
                    scope.callback(_HOLDER.reset, _HOLDER.set(holder))
                try:
                    view, held_back = _caught_up(root, scope, catch_up)
                except connection.CollectionStoreError as error:
                    if error.code != NOT_ACTIVE:
                        raise
                    # The records stopped saying store mode: the request reads files.
                else:
                    scope.enter_context(_request_scope(root, view, held_back=held_back))
                    yield
                    return
        yield


@contextmanager
def pinned(vault_root: Path, view: StoreSnapshot) -> Iterator[None]:
    """Make every ``snapshot`` call on this thread for this vault join ``view``, which the caller holds open.

    A background reader that derives facts from one snapshot (``media_bindings``) reads each page that the
    store owns through the byte chokepoints, which open their own snapshot otherwise and could read a later
    commit than the one it follows.
    """
    with _request_scope(Path(vault_root), view) as scope:
        marked = _PINNED.set(scope)
        try:
            yield
        finally:
            _PINNED.reset(marked)


def pinned_view(vault_root: Path) -> StoreSnapshot | None:
    """The snapshot that ``pinned`` binds on this thread for this vault, or None; a request's own scope is not one."""
    scope = _PINNED.get()
    if scope is None or scope.thread != threading.get_ident() or scope.root != Path(vault_root):
        return None
    return scope.view


def _caught_up(root: Path, scope: ExitStack, catch_up: bool) -> tuple[StoreSnapshot, bool]:
    """The request's snapshot, opened once the writes acknowledged before it are derived, and
    whether intents at or below its first revision were still pending when it stopped waiting.

    Only a read's request door waits (``catch_up``), and only while a store thread in this process
    derives the rows (``runtime.drains``); with none, the read answers at once and says what lags.
    The store thread and a holder of a mutation boundary never wait: the thread derives the rows
    itself, and a hold would make every queued writer wait too. The wait lasts at most
    ``derivation.READ_WAIT_SECONDS`` and ``derivation.READ_WAIT_BUDGET_SHARE`` of the request's
    remaining budget, which leaves the rest for the read itself. It holds no store connection: the
    first snapshot closes before it, and each look opens and closes its own. A write that commits
    after the first snapshot is not waited for, and neither is an intent with a recorded failure.
    """
    from .. import mutation_lock, request_budget
    from . import derivation

    first = ExitStack()
    with first:
        view = first.enter_context(snapshot(root))
        if not catch_up or runtime.on_store_thread(root) or mutation_lock.current_thread_holds_boundary():
            scope.enter_context(first.pop_all())
            return view, False
        target = view.revision
        behind = derivation.holds_back(view.connection, target)
        if not behind or not runtime.drains(root):
            scope.enter_context(first.pop_all())
            return view, behind

    def held_back() -> bool:
        with snapshot(root, join_request=False) as look:
            return derivation.holds_back(look.connection, target)

    budget = request_budget.current()
    seconds = derivation.READ_WAIT_SECONDS if budget is None else min(
        derivation.READ_WAIT_SECONDS, derivation.READ_WAIT_BUDGET_SHARE * budget.remaining()
    )
    caught_up = derivation.caught_up(held_back, seconds, may_progress=lambda: runtime.drains(root), root=root)
    view = scope.enter_context(snapshot(root))
    return view, not caught_up and derivation.holds_back(view.connection, target)


@contextmanager
def snapshot(vault_root: Path, *, join_request: bool = True, holder: str | None = None) -> Iterator[StoreSnapshot]:
    """Open one consistent view of a store-mode vault's store.

    The first read pins the WAL snapshot, so ``revision`` is the revision that every later read
    sees. A vault whose store row does not say store mode raises ``VAULT_STORE_NOT_ACTIVE``: an
    unknown state never reads as an empty store. That row is also the check on a reader's kept
    mode answer, at no cost beyond this query: when the row disagrees, the kept answer is dropped,
    so a read that runs again meets the mode the records now show.

    Inside ``request_snapshot`` on the same thread and vault, the request's own view is returned.
    A worker with inherited context must see that revision too, or refuse so the caller can retry the request.
    Under a mutation guard, ``join_request=False`` reads commits made after request preflight.
    ``holder`` names a reader outside any request (a fixed label) for the WAL bound, as ``request_snapshot`` does.
    """
    from . import foreign_commits

    root = Path(vault_root)
    scope = _REQUEST.get() if join_request else None
    if scope is not None and scope.thread == threading.get_ident() and scope.root == root:
        yield scope.view
        return
    path = connection.store_path(root)
    # A service reads its schema pages before its writer takes the lease and migrates the store, and a standby
    # never takes the lease, so page reads also serve a store that its writer has not migrated yet.
    oldest = schema.VAULT_STORE_READ_SCHEMA_VERSION
    with (
        connection.pinned_read(path, holder or _HOLDER.get()),
        connection.store_reader(path, runtime.reader_pool(root, path), oldest=oldest) as reader,
    ):
        reader.execute("BEGIN")
        try:
            row = reader.execute("SELECT mode, revision FROM store_mode WHERE id = 1").fetchone()
            if row is None or row[0] != mode.STORE_MODE:
                mode.forget_read_mode(vault_root)
                raise connection.CollectionStoreError(NOT_ACTIVE, "this vault is not in store mode")
            if scope is not None and scope.root == root and row[1] != scope.view.revision:
                # Mixing revisions corrupts a read; a false refusal costs the caller a fresh request.
                raise connection.CollectionStoreError(
                    "VAULT_STORE_SNAPSHOT_CHANGED",
                    "the worker read a different store revision; retry the request",
                )
            foreign_commits.notice(root, reader, row[1])
            view = StoreSnapshot(revision=row[1], connection=reader)
            token = _SNAPSHOTS.set((*_SNAPSHOTS.get(), view))
            # A worker of the request reads as the request's caller: it takes the request's admitted view for
            # the length of this lend, and leaves its pooled connection with none.
            joined = scope is not None and scope.root == root
            previous = governed_views.bind(reader, scope.admitted) if joined else None
            try:
                yield view
            finally:
                if joined:
                    governed_views.restore(reader, previous)
                _SNAPSHOTS.reset(token)
        finally:
            if reader.in_transaction:
                reader.execute("ROLLBACK")


class PageBatch:
    """Reuse one bounded body batch inside the caller's pinned request snapshot."""

    def __init__(self, root: Path, *, max_batch_files: int = KEYS_PER_QUERY) -> None:
        self.root = root
        # Cache capacity is distinct from the census's remaining valid-file slots.
        self._max_batch_files = max(1, max_batch_files)
        self._candidates: list[PageMeta] = []
        self._positions: dict[str, int] = {}
        self._batch_size = 1
        self._loaded: set[str] = set()

    def prefetch(self, pages: list[PageMeta], *, max_files: int, max_bytes: int) -> None:
        self._candidates = list(pages)
        self._positions = {page.path: index for index, page in enumerate(self._candidates)}
        self._batch_size = min(self._max_batch_files, max(1, max_files))
        self._prefetch(self._candidates, max_files=min(max_files, self._max_batch_files), max_bytes=max_bytes)

    def _prefetch(self, pages: list[PageMeta], *, max_files: int, max_bytes: int) -> None:
        wanted = []
        for page in pages:
            if max_files <= 0:
                break
            if page.size <= max_bytes:
                wanted.append(page.path)
                max_bytes -= page.size
                max_files -= 1
        with snapshot(self.root) as view:
            cached = view.memo.setdefault("pages", {})
            for key in self._loaded:
                cached.pop(key, None)
            self._loaded = set(wanted) - cached.keys()
            view.prefetch_pages(wanted)

    def body(self, page: PageMeta, *, max_files: int, max_bytes: int) -> bytes:
        with snapshot(self.root) as view:
            if page.path not in view.memo.get("pages", {}):
                # One oversized page occupies its own batch, as the scalar read would.
                self._batch_size = min(self._max_batch_files, self._batch_size * 2)
                self._prefetch(
                    self._candidates[self._positions[page.path]:],
                    max_files=min(self._max_batch_files, max(max_files, self._batch_size)),
                    max_bytes=max(max_bytes, page.size),
                )
            return view.page(page.path).body

    def clear(self) -> None:
        """Release only this batch's bytes, preserving anything another reader prefetched."""
        with snapshot(self.root) as view:
            for path in self._loaded:
                view.memo.get("pages", {}).pop(path, None)
        self._loaded.clear()


class _Lend:
    """The connection of a store snapshot, lent to a reader that treats it as its own and closes it.

    The graph readers open a private connection, install a deadline handler or SQL functions on it,
    and close it when they are done. Inside a request the lend is the request's own connection, so
    ``close`` ends only what lends opened: when the last open lend of the snapshot closes, it clears
    the progress handler and releases each SQL function registered through any of them (SQLite
    keeps the name, and a later call fails), and outside a request it ends the pooled snapshot. A lend that a reader opens while another is open (a nested
    read) leaves the outer reader's functions in place, and its own progress handler stands only
    while its lend is open: ``set_progress_handler`` stacks it over the outer reader's, and closing
    the lend puts the outer reader's back, so the outer reader never runs under the inner one's
    deadline. ``commit`` and ``rollback`` raise, because either would end the snapshot that the
    rest of the request reads. Everything else delegates.
    """

    __slots__ = ("_view", "_scope")

    def __init__(self, view: StoreSnapshot, scope: ExitStack) -> None:
        self._view = view
        self._scope: ExitStack | None = scope
        view.memo["lends"] = view.memo.get("lends", 0) + 1

    def __getattr__(self, name: str):
        return getattr(self._view.connection, name)

    def __enter__(self):
        raise TypeError("a lent store snapshot is not a context manager; call close()")

    def __exit__(self, *exc):
        raise TypeError("a lent store snapshot is not a context manager; call close()")

    def create_function(self, name: str, narg: int, func, **options) -> None:
        self._view.connection.create_function(name, narg, func, **options)
        self._view.memo.setdefault("lent_functions", set()).add((name, narg))

    def set_progress_handler(self, handler, n: int) -> None:
        """Install this lend's handler (None withdraws it); the connection runs the newest lend's."""
        stack = self._view.memo.setdefault("progress_handlers", [])
        stack[:] = [entry for entry in stack if entry[0] is not self]
        if handler is not None:
            stack.append((self, handler, n))
        self._run_newest_handler(stack)

    def _run_newest_handler(self, stack: list) -> None:
        """Leave the connection with the newest open lend's handler, or none."""
        _owner, handler, n = stack[-1] if stack else (None, None, 0)
        self._view.connection.set_progress_handler(handler, n)

    def commit(self) -> None:
        raise sqlite3.ProgrammingError("a lent store snapshot cannot commit; it is read-only")

    def rollback(self) -> None:
        raise sqlite3.ProgrammingError("a lent store snapshot cannot roll back the request's view")

    def close(self) -> None:
        scope, self._scope = self._scope, None
        if scope is None:
            return
        with scope:
            memo = self._view.memo
            memo["lends"] -= 1
            stack = memo.get("progress_handlers", [])
            stack[:] = [entry for entry in stack if entry[0] is not self]
            if memo["lends"]:
                # A nested read ends: the outer reader's own deadline takes the connection back.
                self._run_newest_handler(stack)
                return
            # A deadline handler or a function left on a shared or pooled connection would outlive
            # the read: it aborts the request's later reads and holds the reader's objects.
            connection = self._view.connection
            connection.set_progress_handler(None, 0)
            for name, narg in memo.pop("lent_functions", ()):
                connection.create_function(name, narg, None)


def lend(vault_root: Path) -> _Lend | None:
    """The connection of this request's snapshot (or of a pooled one), for a reader to close.

    None when the records no longer say store mode: the caller reads as file mode does.
    """
    scope = ExitStack()
    try:
        view = scope.enter_context(snapshot(_as_path(vault_root)))
    except connection.CollectionStoreError as error:
        scope.close()
        if error.code != NOT_ACTIVE:
            raise
        return None
    return _Lend(view, scope)


def current_revision(vault_root: Path) -> int:
    """The store revision now: it moves by one for each committed change, for each batch of the
    derivation drain (``derivation``) and for each batch of the registry pass (``rederive.settle``),
    which change derived rows without a page commit."""
    with snapshot(vault_root) as view:
        return view.revision


def snapshot_identity(reader, keys: tuple[str, ...]) -> dict[str, str]:
    """The open graph reader's identity: its store revision, or file mode's graph metadata.

    Graph generations advance on graph writes, but cannot identify every store commit.
    A lend already holds its revision. Static graph metadata retains the projection's identity;
    the copied recall checkpoint never describes a store snapshot.
    """
    values = {}
    if isinstance(reader, _Lend):
        values["generation"] = str(reader._view.revision)
        # These are graph metadata fields: the store revision replaces both volatile witnesses.
        keys = tuple(key for key in keys if key not in ("generation", "recall_projection_identity"))
    if keys:
        values.update(reader.execute(
            f"SELECT key, value FROM graph_meta WHERE key IN ({', '.join('?' for _ in keys)})",
            keys,
        ).fetchall())
    return values


def _as_path(value: Path | str) -> Path:
    """``Path(value)`` without copying a path that already is one: a file-mode read pays this per call."""
    return value if isinstance(value, Path) else Path(value)


def serves(vault_root: Path, rel: str) -> bool:
    """Whether the store, not the disk, answers for ``rel``: store mode is on and it owns the page.

    The one place that decides it; each byte chokepoint asks here. The path rule is pure and runs
    first, so a path that the store never owns costs no read of the mode records. The mode answer
    is the reader's: it holds until the manifest changes.
    """
    return owned_as_page(vault_root, rel) and mode.store_mode_for_reads(vault_root)


def stored_case_twin(
    vault_root: Path, rel: str, vacated: str | None = None, folds_into: str | None = None
) -> str | None:
    """The stored spelling that a new path ``rel`` would split by case, or None.

    A validation asks it before any bytes land, as the commit asks it after: a file twin is the stored
    path, a folder twin is the stored folder with a trailing "/". It is None in file mode and for a path
    that the store owns neither as a page nor as a binary. ``vacated`` is the path that a move leaves.
    """
    owned = ownership.classify(rel)
    if owned not in (ownership.Ownership.PAGE, ownership.Ownership.BINARY) or not mode.store_mode_for_reads(vault_root):
        return None
    with snapshot(vault_root) as view:
        return view.case_twin(rel, vacated, folds_into)


def holds_case_key(vault_root: Path, rel: str) -> bool:
    """Whether the store holds ``rel`` in any spelling: a name that differs only by case counts as taken.

    A name allocator such as the trash's asks it, because the commit refuses a case twin of a stored path or
    folder, and the allocator's next numbered name passes. False in file mode.
    """
    root = _as_path(vault_root)
    if not mode.store_mode_for_reads(root):
        return False
    with snapshot(root) as view:
        return view.holds_case_key(rel)


def case_refusal(
    vault_root: Path, rel: str, vacated: str | None = None, folds_into: str | None = None
) -> OpError | None:
    """The ``CASE_COLLISION`` error that a governed commit of the new path ``rel`` would raise, or None.

    A door that takes a path from its caller reads this before any bytes land, so that it refuses a twin with
    the commit's message. A concurrent write can still take the key before the commit, which then refuses.
    The error is the commit's own: a file twin names the path, a folder twin names the folder spelling that
    ``rel`` would split.
    """
    from . import case_check

    twin = stored_case_twin(vault_root, rel, vacated, folds_into)
    if twin is None:
        return None
    if twin.endswith("/"):
        rel = "/".join(rel.split("/")[: len(twin.rstrip("/").split("/"))]) + "/"
    return case_check.refusal(rel, twin, vault_root)


def serves_many(vault_root: Path, rels: Iterable[str]) -> dict[str, bool]:
    """``serves`` for each path of ``rels``, with one read of the mode records, and none when the store owns no page of them."""
    wanted = list(rels)
    pages = owned_as_pages(vault_root, wanted)
    stored = any(pages[rel] for rel in wanted) and mode.store_mode_for_reads(vault_root)
    return {rel: stored and pages[rel] for rel in wanted}


def owned_as_pages(vault_root: Path, rels: Iterable[str]) -> Mapping[str, bool]:
    """Whether ownership makes each path of ``rels`` a page, by path.

    Inside this thread's store request each path is classified once for the whole request.
    Ownership is a pure function of the path, the managed root (its name and unmanaged entries), the collection layers
    and the reserved registry, none of which a request changes; the managed root is part of the key.
    """
    wanted = list(rels)
    memo = request_memo(vault_root)
    page = ownership.Ownership.PAGE
    if memo is None:
        return {rel: owner is page for rel, owner in ownership.classify_many(wanted).items()}
    known = memo.setdefault((__name__, "page", managed_state()), {})
    missing = [rel for rel in wanted if rel not in known]
    if missing:
        known.update((rel, owner is page) for rel, owner in ownership.classify_many(missing).items())
    return known


def owned_as_page(vault_root: Path, rel: str) -> bool:
    """``owned_as_pages`` for one path; outside a store request it costs one context read beyond the rule."""
    if request_memo(vault_root) is None:
        return ownership.classify(rel) is ownership.Ownership.PAGE
    return owned_as_pages(vault_root, (rel,))[rel]


def retry_once_on_not_active(store_read: Callable[[], T]) -> T:
    """Run ``store_read``; when the store answers not active, run it once more.

    ``snapshot`` drops the kept mode answer before it raises, so the rerun reads through the mode
    that the records now show. A second refusal reaches the caller.
    """
    try:
        return store_read()
    except connection.CollectionStoreError as error:
        if error.code != NOT_ACTIVE:
            raise
    return store_read()


def from_store(vault_root: Path, rel: str, store_read: Callable[[], T]) -> T | None:
    """``store_read()`` when the store serves ``rel``, else None: the disk decides.

    A reader whose kept mode answer is stale meets ``VAULT_STORE_NOT_ACTIVE`` from ``snapshot``,
    which has dropped that answer. The read then runs once more, through the mode that the records
    now show, and a second refusal reaches the caller.
    """
    root = _as_path(vault_root)
    return retry_once_on_not_active(lambda: store_read() if serves(root, rel) else None)


def prefetch_pages(vault_root: Path, rels: Iterable[str], *, max_bytes_each: int | None = None) -> None:
    """Batch a request's upcoming page reads; unowned paths keep their file-mode readers."""
    root = _as_path(vault_root)
    if mode.store_mode_for_reads(root):
        wanted = list(rels)
        pages = owned_as_pages(root, wanted)
        with snapshot(root) as view:
            view.prefetch_pages((rel for rel in wanted if pages[rel]), max_bytes_each=max_bytes_each)


def owned_page(vault_root: Path, rel: str, *, max_bytes: int | None = None) -> StoredPage | None:
    """The stored page at ``rel`` when the store serves that path, else None: read the file.

    A path that the store serves but holds no page for raises ``FileNotFoundError``, as a missing
    file does. If a byte limit applies, the covering index measures the page before
    the same snapshot reads its body.
    """
    root = _as_path(vault_root)
    if not serves(root, rel):
        return None
    with snapshot(root) as view:
        if max_bytes is not None:
            meta = view.page_meta(rel)
            if meta is not None and meta.size > max_bytes:
                raise vault._refuse_unbounded_leaf(rel, vault._over_limit_reason(meta.size, max_bytes))
        page = view.page(rel)
    if page is None:
        raise FileNotFoundError(rel)
    return page


def owned_meta(vault_root: Path, rel: str) -> PageMeta | None:
    """``owned_page`` without the body: the stored page's size, hash and revision, else None."""
    root = _as_path(vault_root)
    if not serves(root, rel):
        return None
    with snapshot(root) as view:
        meta = view.page_meta(rel)
    if meta is None:
        raise FileNotFoundError(rel)
    return meta


def page_exists(vault_root: Path, rel: str) -> bool:
    """Whether a page is at ``rel``: the store's page when the store serves that path, else the
    file.
    """
    root = _as_path(vault_root)
    try:
        if owned_meta(root, rel) is not None:
            return True
    except FileNotFoundError:
        return False
    return (root / rel).exists()


def prime_page_metadata(vault_root: Path, rels: Iterable[str]) -> None:
    """Prime only the supplied store-owned pages in the current request snapshot."""
    if mode.store_mode_for_reads(vault_root):
        wanted = list(rels)
        pages = owned_as_pages(vault_root, wanted)
        with snapshot(vault_root) as view:
            view.prime_page_metadata(rel for rel in wanted if pages[rel])


def holds_file(vault_root: Path, rel: str) -> bool:
    """``(root / rel).is_file()`` as the store sees it: for a path that the store serves, whether it
    holds the page, with no look at the projection; for any other path, the disk's answer."""
    root = _as_path(vault_root)
    try:
        return owned_meta(root, rel) is not None or (root / rel).is_file()
    except FileNotFoundError:
        return False


def page_source(reader: Connection, vault_root: Path, rel: str) -> tuple[bytes, int] | None:
    """The exact bytes and modification time that a commit derives the page at ``rel`` from, or
    None when it has none: the store's page when ``reader``'s snapshot holds one, else the file.

    A page path the store holds no row for is a file like any unowned one: the disk is its source
    until a governed write holds it. A graph reader that re-derives a page's links reads here, so
    it derives them from the bytes that its rows came from.
    """
    if ownership.classify(rel) is ownership.Ownership.PAGE:
        row = reader.execute(
            f"SELECT body, mtime_ns FROM {trusted_views.source(reader, 'store_pages')} WHERE path = ?", (rel,)
        ).fetchone()
        if row is not None:
            return bytes(row[0]), row[1]
    try:
        return file_source(reader, vault_root, rel)
    except OSError:
        return None


def file_source(reader: Connection, vault_root: Path, rel: str) -> tuple[bytes, int] | None:
    """The bytes and modification time of the file at ``rel``, or None when no file is there.

    A removed Source's file that came back counts as no file, so nothing is derived from it. ``reader`` answers that.
    It raises the ``OSError`` of a file that is there and cannot be read, which ``page_source`` takes for no page.
    """
    path = _as_path(vault_root) / rel
    try:
        raw = vault.read_disk_bytes_without_pinning(path)
        mtime_ns = os.stat(path).st_mtime_ns
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None
    return None if removal.returned_page(reader, rel, raw) else (raw, mtime_ns)


def link_target_exists(reader: Connection, vault_root: Path, rel: str) -> bool:
    """Whether a typed link to ``rel`` lands on a page, as a commit derives the graph rows: for a
    page path, whether ``reader``'s snapshot holds the page; for any other path, the file.

    A target that the access file excludes is none either.

    A page path that the store holds no row for is no target, as every reader treats it: its file
    may be one that a commit just removed and the projector has not yet deleted, and nothing
    re-derives the linking page when the file goes. A graph reader that re-derives a page's links
    asks here, so they land as its rows did.
    """
    if ownership.classify(rel) is ownership.Ownership.PAGE:
        held = reader.execute(f"SELECT 1 FROM {trusted_views.source(reader, 'store_pages')} WHERE path = ?", (rel,)).fetchone()
        exists = held is not None
    else:
        exists = (_as_path(vault_root) / rel).exists()
    return exists and access.is_indexable(_as_path(vault_root), rel)


def served_lookup(vault_root: Path) -> Callable[[str], bool | None]:
    """``owned_meta``'s question for one pass over many paths: one query, not one per path.

    The lookup answers None for a path that the store does not serve (the disk decides it), and
    otherwise whether the store holds the page. It is as of the moment it was made.
    """
    root = _as_path(vault_root)
    if not mode.store_mode_for_reads(root):
        return _not_served
    with snapshot(root) as view:
        held = view.page_paths()
    page = ownership.Ownership.PAGE
    return lambda rel: rel in held if ownership.classify(rel) is page else None


def held_lookup(vault_root: Path, rels: Iterable[str]) -> Callable[[str], bool | None]:
    """``served_lookup`` for the paths ``rels`` alone: a few keyed reads, not a read of every page.

    The lookup answers None for a path that the store does not serve, and whether the store holds
    each served path in ``rels``.
    """
    root = _as_path(vault_root)
    if not mode.store_mode_for_reads(root):
        return _not_served
    wanted = list(dict.fromkeys(rels))
    classified = owned_as_pages(root, wanted)
    # Inside a store request the pinned snapshot cannot change, so each path is read once per request.
    memo = request_memo(root)
    held = {} if memo is None else memo.setdefault((__name__, "held"), {})
    unread = [rel for rel in wanted if classified[rel] and rel not in held]
    if unread:
        with snapshot(root) as view:
            found = view.held_pages(unread)
        held.update(dict.fromkeys(unread, False))
        held.update(dict.fromkeys(found, True))

    def lookup(rel: str) -> bool | None:
        served = classified.get(rel)
        if served is None:
            served = owned_as_page(root, rel)
        return held.get(rel, False) if served else None

    return lookup


def in_request(vault_root: Path) -> bool:
    """Whether this thread reads inside a request snapshot of this vault, which binds the request's caller."""
    return request_memo(vault_root) is not None


def page_cut(vault_root: Path, floor: str, *, purpose: str | None = None) -> PageCut | None:
    """The current caller's page cut at `floor` for this request (D9), or None when its reader keeps its own filter.

    None outside a request snapshot of this vault, while the store's admission rows are behind, for an unfiltered
    caller, and for a view that withholds every page at once (`governed_views.page_cut`). The caller is the one bound
    now, so a purpose that the request declared after it began decides the cut; `purpose` names one that the reader
    holds explicitly. A worker thread of the request reads the same cut, at the request's revision.
    """
    from ..governance.principal import effective_principal

    root = Path(vault_root)
    scope = _REQUEST.get()
    if scope is None or scope.root != root:
        return None
    with snapshot(root) as view:
        # Building the view reads the admission rows, so their state is checked first.
        if governed_views.admission_rows_behind(view.connection):
            return None
        with view.governed(principal=effective_principal(), purpose=purpose) as conn:
            return governed_views.page_cut(conn, floor)


def caller_unfiltered(vault_root: Path, *, purpose: str | None = None) -> bool:
    """Whether the current caller reads every page that the store holds at full release in this request.

    False outside a request snapshot of this vault and while the store's admission rows are behind, since then the
    store cannot say.
    """
    from ..governance.principal import effective_principal

    root = Path(vault_root)
    scope = _REQUEST.get()
    if scope is None or scope.root != root:
        return False
    with snapshot(root) as view:
        if governed_views.admission_rows_behind(view.connection):
            return False
        with view.governed(principal=effective_principal(), purpose=purpose) as conn:
            return governed_views.unfiltered(conn)


class SidecarCut:
    """A request's page cut as a reader of a sidecar file applies it (D9): a sidecar has no governed view.

    A row of a page that the store holds serves only when the cut admits the page. A row of any other path (a file
    outside the store, a Records item, a page that the store no longer holds) is its reader's own to decide, as it
    was before the cut. Each answer is a set lookup, so no page that the store holds costs a release decision.
    """

    def __init__(self, vault_root: Path, cut: PageCut, revision: int) -> None:
        self._root = Path(vault_root)
        self.cut = cut
        #: What a memo of a reader's cut work is keyed on, never the caller: the cut's content and the revision whose
        #: pages `withheld` names.
        self.key = (cut.digest, revision)

    @functools.cached_property
    def withheld(self) -> frozenset[str]:
        """The pages that the store holds and the cut leaves out, read once for each request and cut."""
        memo = request_memo(self._root)
        key = ("sidecar_cut_withheld", self.cut.digest)
        held = None if memo is None else memo.get(key)
        if held is None:
            with snapshot(self._root) as view:
                held = view.page_paths() - self.cut.paths
            if memo is not None:
                memo[key] = held
        return held

    def keeps(self, path: str) -> bool:
        """Whether the cut leaves a row of `path` to serve; a path outside the store's pages is its reader's."""
        return path in self.cut.paths or path not in self.withheld

    def decides(self, path: str) -> bool:
        """Whether the cut alone decides `path`: a page that the store holds."""
        return path in self.cut.paths or path in self.withheld

    def admits(self, path: str, check: Callable[[str], bool]) -> bool:
        """Whether a row of `path` serves: the cut decides a page that the store holds, `check` any other path."""
        return path in self.cut.paths or (path not in self.withheld and bool(check(path)))


def sidecar_cut(vault_root: Path, floor: str, *, purpose: str | None = None) -> SidecarCut | None:
    """The current caller's `page_cut` at `floor` as a sidecar reader applies it, or None when the reader keeps its
    own filter (an unfiltered caller, no request, admission rows behind, or a view that withholds every page)."""
    cut = page_cut(vault_root, floor, purpose=purpose)
    if cut is None:
        return None
    with snapshot(vault_root) as view:
        return SidecarCut(vault_root, cut, view.revision)


def cut_admitted(
    vault_root: Path, cut: PageCut, paths: Iterable[str], check: Callable[[str], bool], *,
    unit_parents: bool = False,
) -> set[str]:
    """The paths of `paths` that `cut` admits, and those that the store holds no page at and `check` admits.

    The cut alone decides a page that the store owns. A path that it does not own (a file outside the store, an
    artifact) keeps its reader's own check (D9). Ownership is read only for the paths outside the cut.
    """
    wanted = set(paths)
    admitted = wanted & cut.paths
    rest = wanted - admitted
    if rest:
        with snapshot(vault_root) as view:
            owned = view.held_pages(rest)
            unowned = rest - owned
            if unit_parents and unowned:
                from ..lexstore import lexical_source

                # File admission may parse the whole page. Only indexed unit parents can supply this lane.
                table = lexical_source(view.connection, "semantic_units")
                unowned = {row[0] for row in view.connection.execute(
                    f"SELECT DISTINCT parent_path FROM {table} WHERE parent_path IN "
                    "(SELECT value FROM json_each(?))", (json.dumps(sorted(unowned)),),
                )}
        admitted.update(path for path in unowned if check(path))
    return admitted


def request_memo(vault_root: Path) -> dict | None:
    """The current thread's pinned store request memo, or None outside that request."""
    scope = _REQUEST.get()
    if scope is None or scope.thread != threading.get_ident() or scope.root != Path(vault_root):
        return None
    return scope.view.memo


def _not_served(_rel: str) -> None:
    return None


def owned_bytes(vault_root: Path, rel: str) -> bytes | None:
    """``owned_page``'s bytes: the stored page when the store serves ``rel``, else None."""
    page = owned_page(vault_root, rel)
    return None if page is None else page.body


def owned_page_at(vault_root: Path, path: Path) -> StoredPage | None:
    """``owned_page`` for the file at ``path``, which a caller names by its location, not its vault path.

    A path that does not lie below the root is no page of it, and that lexical test runs first and
    costs no read of the mode records. In store mode only, the parent folder is resolved: a
    symlinked folder or a ``..`` spelling that leads into the vault names the page it reaches, and
    one that leads out names none. The file's own name is never resolved, so a symlink at a stored
    page's path does not name its target: the store key decides at the leaf. A file-mode read never
    pays that resolution.
    """
    root = _as_path(vault_root)
    try:
        rel = vault.relative_posix(path, root)  # a string slice for a path built under the root
    except ValueError:
        # A spelling of the vault that is not lexically below this root is a gap: it reads the disk.
        return None
    # A ``..`` can lead from a folder that is no page's into one that is, so it is not judged lexically.
    if ".." not in rel.split("/") and ownership.classify(rel) is not ownership.Ownership.PAGE:
        return None
    if not mode.store_mode_for_reads(root):
        return None
    key = _key_below(root, path)
    return None if key is None else owned_page(root, key)


def _key_below(root: Path, path: Path) -> str | None:
    """The vault path that the file at ``path`` names: its folders resolved, its own name never.

    None for a folder spelling and for a path whose folders lead out of the vault.
    """
    if path.name in ("", ".", ".."):
        return None  # a folder spelling, not a file's name: the store holds no page there
    try:
        return (path.parent.resolve() / path.name).relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def served_key(vault_root: Path, rel: str) -> str | None:
    """The store key of the page that vault path ``rel`` names: None when the disk decides.

    ``owned_page_at``'s rule for a caller that holds a vault path. The folders of ``rel`` resolve:
    a folder link inside the vault names the page it reaches and one that leads out names none. The
    page's own name never resolves: a link at a stored page's path is a stray projection, not the
    page, so it names neither its target nor an escape. A path that the store serves but holds no
    page for raises ``FileNotFoundError``, as ``owned_page`` does: the page is gone, and a file left
    at its name is not it.
    """
    root = _as_path(vault_root)
    if not serves(root, rel):
        return None
    key = _key_below(root, root / rel)
    if key is None:
        return None
    return key if owned_meta(root, key) is not None else None
