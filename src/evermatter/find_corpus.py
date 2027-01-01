"""Corpus parsing, walking, freshness, and filters for find()."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import sys
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from . import access, freshness, install_names, privacy_log, request_budget
from .find_types import ParsedPage
from .kbdir import managed_root, managed_split, outside_managed_root
from .project_membership import all_projects as all_projects
from .vault import _FM_PATTERN as FRONTMATTER_PATTERN
from .vault import (
    CORPUS_EXCLUDED_DIR_NAMES,
    is_markdown_name,
    markdown_lf,
    opens_frontmatter_fence,
    relative_posix,
)

if TYPE_CHECKING:
    from . import source_corrections
    from .note_types import Basis
    from .reserved_paths import GenericFileSnapshot
    from .vault_store.read import PageMeta, StoredPage

log = logging.getLogger(__name__)

# The KB corpus walk skips the folders `vault.CORPUS_EXCLUDED_DIR_NAMES` names: operational state
# and machinery, never knowledge. The vault-wide walk skips those and more (`vault.VAULT_SCAN_SKIP_DIRS`).
EXCLUDED_DIR_NAMES = CORPUS_EXCLUDED_DIR_NAMES
EXCLUDED_DIR_PREFIXES = (".exomem-batch-",)
NAVIGATION_BASENAMES = frozenset({"index.md", "log.md"})
H1_PATTERN = re.compile(r"^# (.+)$", re.MULTILINE)
_DEFAULT_PAGE_CACHE_SIZE = 4096


def _page_cache_size() -> int:
    raw = os.environ.get("EVERMATTER_PAGE_CACHE_SIZE")
    if raw is None or not raw.strip():
        return _DEFAULT_PAGE_CACHE_SIZE
    try:
        return max(0, int(raw))
    except ValueError:
        log.warning("EVERMATTER_PAGE_CACHE_SIZE=%r is not an int; using default", raw)
        return _DEFAULT_PAGE_CACHE_SIZE


def _page_cache_bytes() -> int | None:
    from . import mode

    default = 32 * 1024 * 1024 if mode.service_profile_enabled() else None
    raw = os.environ.get("EVERMATTER_PAGE_CACHE_BYTES")
    if raw is None or not raw.strip():
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        log.warning("EVERMATTER_PAGE_CACHE_BYTES is not an int; using default")
        return default


def _page_retained_bytes(page: ParsedPage) -> int:
    # Charge existing lazy text copies before admission. Alias-aware traversal
    # also terminates on recursive YAML and does not duplicate shared metadata.
    page.__dict__["_byte_bounded_cache"] = True
    page.__dict__.pop("stem_set", None)
    _ = page.body_stripped
    _ = page.body_norm
    _ = page.title_norm
    total = sys.getsizeof(page)
    pending = [vars(page)]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if id(value) in seen:
            continue
        seen.add(id(value))
        total += sys.getsizeof(value)
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            pending.extend(value)
    return total


@dataclass
class FrontmatterCache:
    """Per-process cache invalidated by file identity or content changes."""

    entries: OrderedDict[Path, ParsedPage] = field(default_factory=OrderedDict)
    #: A file's stat-and-hash signature, or ``("store", page revision, sha256)`` for a page that the
    #: store serves.
    _signatures: dict[Path, tuple] = field(default_factory=dict, repr=False)
    #: The store revision at which each stored page's signature was last checked: while the store
    #: stays at that revision no page of it changed, so a hit needs no per-page query.
    _validated_at: dict[Path, int] = field(default_factory=dict, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)
    _weights: dict[Path, int] = field(default_factory=dict, repr=False)
    _retained_bytes: int = field(default=0, repr=False)
    #: Served-from-cache count: the use signal the idle reaper watches.
    hits: int = 0

    def cache_status(self) -> dict[str, int]:
        """Read page counts and cache hits under the cache lock."""
        with self._lock:
            return {
                "entries": len(self.entries),
                "body_chars": sum(len(page.body) for page in self.entries.values()),
                "hits": int(self.hits),
            }

    def resident(self, vault_root: Path, rel: str, snapshot_hash: str | None = None) -> ParsedPage | None:
        """The page this cache holds for `rel`, from memory only, or None when it holds none.

        Custody drops a row as soon as a governed write or a reconcile changes its page. An edit made
        outside Evermatter is not seen until the next reconcile, so a caller that must match the file's
        current bytes uses `get`. `snapshot_hash`, when given, pins the row to those exact bytes.
        """
        with self._lock:
            cached = self.entries.get(Path(vault_root) / rel)
        if cached is None or (snapshot_hash is not None and cached.snapshot_hash != snapshot_hash):
            return None
        return cached

    def clear(self) -> None:
        """Discard every row, and record it as a whole-cache re-derivation.

        The counter is what "rebuild counters unchanged" is asserted against,
        so a discard that a receipt did not ask for has to move it.
        """
        freshness.note_custody_rebuild(_CUSTODY_SEAM)
        self.release()

    def release(self) -> None:
        """Discard every row on the caller's explicit request, uncounted.

        A memory release is a policy decision, not drift: the reaper asked for
        this cache back and the next reader pays a re-parse it can predict.
        Counting it as a custody rebuild would put a reaper's noise into the
        one number that says whether a governed write discarded work.
        """
        with self._lock:
            self.entries.clear()
            self._signatures.clear()
            self._validated_at.clear()
            self._weights.clear()
            self._retained_bytes = 0

    def _discard(self, path: Path) -> bool:
        with self._lock:
            removed = self.entries.pop(path, None) is not None
            self._signatures.pop(path, None)
            self._validated_at.pop(path, None)
            self._retained_bytes -= self._weights.pop(path, 0)
            return removed

    def _evict_to_limits(self, byte_limit: int | None) -> None:
        with self._lock:
            while len(self.entries) > _page_cache_size() or (
                byte_limit is not None and self._retained_bytes > byte_limit
            ):
                self._discard(next(iter(self.entries)))

    def invalidate_paths(self, vault_root: Path, rel_paths: Iterable[str]) -> int:
        """Drop the entries a receipt names, and only those. Returns the count.

        Exact custody rather than a stat comparison. The signature check in
        `get` is the safety net, and its own docstring names the case it cannot
        see -- a same-size rewrite that preserves the whole stat tuple. A
        governed write knows exactly which pages it changed, so the row goes on
        the receipt's word rather than on a filesystem inference.
        """
        root = Path(vault_root)
        evicted = 0
        for rel in rel_paths:
            for candidate in _cache_key_candidates(root, rel):
                if self._discard(candidate):
                    evicted += 1
        return evicted

    def invalidate_scope(self, vault_root: Path, scope: str) -> int:
        """Drop every entry under one scope, for a change no receipt covers."""
        root = _scope_root(Path(vault_root), scope)
        try:
            anchor = root.resolve()
        except OSError:
            anchor = root
        dropped = 0
        with self._lock:
            paths = tuple(self.entries)
        for path in paths:
            try:
                resolved = path.resolve()
            except OSError:
                resolved = path
            if resolved == anchor or anchor in resolved.parents:
                self._discard(path)
                dropped += 1
        return dropped

    def stale_paths(
        self,
        vault_root: Path,
        rel_paths: Iterable[str],
        digests: Mapping[str, str | None] | None = None,
    ) -> tuple[str, ...]:
        """Which of these paths this cache holds a row that no longer describes.

        A path this cache holds no row for is not a mismatch: an absent row is
        re-parsed on the next read, which is exact by construction. Only a
        RESIDENT row can be wrong.

        `digests` is the batch's one read of each page (see
        `freshness.custody_digests`); it is hashed here only when a caller does
        not supply it.
        """
        root = Path(vault_root)
        stale: list[str] = []
        for rel in rel_paths:
            for candidate in _cache_key_candidates(root, rel):
                cached = self.entries.get(candidate)
                if cached is None:
                    continue
                if digests is not None and rel in digests:
                    digest = digests[rel]
                else:
                    content = _read_page_bytes(candidate, root)
                    digest = None if content is None else hashlib.sha256(content).hexdigest()
                if digest is None or cached.snapshot_hash != digest:
                    stale.append(rel)
                    break
        return tuple(stale)

    def get(self, path: Path, vault_root: Path) -> ParsedPage | None:
        stored = stored_relative(path, vault_root)
        if stored is not None:
            return self._get_stored(path, vault_root, stored)
        snapshot = read_page_snapshot(path, vault_root)
        if snapshot is None:
            self._discard(path)
            return None
        content = snapshot.data
        # Stat metadata is not content identity: on native Windows ctime is
        # creation time, so a same-size rewrite can preserve this whole tuple.
        # Hash the bytes already needed on a miss and reuse those exact bytes
        # for parsing, keeping the fingerprint and ParsedPage consistent.
        signature = (
            int(snapshot.mtime * 1_000_000_000),
            0,
            len(content),
            snapshot.identity.device,
            snapshot.identity.inode,
            hashlib.blake2b(content, digest_size=16).digest(),
        )
        cached = self._resident(path, signature)
        if cached is not None:
            return cached
        return self._admit(
            path, signature, parse_page(path, snapshot.mtime, vault_root, content=content)
        )

    def _get_stored(self, path: Path, vault_root: Path, rel: str) -> ParsedPage | None:
        """``get`` for a page that the store serves: the store's revision and hash decide, not a
        file's stat.

        One snapshot gives the store revision and the page. A page last checked at this revision is
        current, so it costs no query. Otherwise the page's revision and hash decide, and only a
        changed page reads its body. ``rel`` names the page, so a link at ``path`` never names its
        target.
        """
        from .vault_store import read

        with read.snapshot(vault_root) as view:
            with self._lock:
                held = self._signatures.get(path)
                current = held is not None and self._validated_at.get(path) == view.revision
            if current and held is not None:
                cached = self._resident(path, held)
                if cached is not None:
                    return cached
            meta = view.page_meta(rel)
            if meta is None:
                self._discard(path)
                return None
            signature = ("store", meta.revision, meta.sha256)
            cached = self._resident(path, signature)
            if cached is None:
                stored = view.page(rel)
                if stored is None:  # the page left between the two reads of one snapshot: it cannot
                    self._discard(path)
                    return None
                cached = self._admit(
                    path,
                    signature,
                    parse_page(
                        path,
                        meta.mtime,
                        vault_root,
                        content=stored.body,
                        resolved_relative=rel,
                    ),
                )
            if cached is not None:
                with self._lock:
                    if self.entries.get(path) is cached:
                        self._validated_at[path] = view.revision
            return cached

    def _resident(self, path: Path, signature: tuple) -> ParsedPage | None:
        """The cached page when its signature is ``signature``, counted as a hit and kept most
        recent.
        """
        with self._lock:
            if len(self._signatures) != len(self.entries):
                self._signatures = {
                    cached_path: self._signatures[cached_path]
                    for cached_path in self.entries
                    if cached_path in self._signatures
                }
            byte_limit = _page_cache_bytes()
            if byte_limit is not None and len(self._weights) != len(self.entries):
                self._weights = {key: _page_retained_bytes(page) for key, page in self.entries.items()}
                self._retained_bytes = sum(self._weights.values())
            cached = self.entries.get(path)
            if cached and self._signatures.get(path) == signature:
                if byte_limit is not None:
                    weight = _page_retained_bytes(cached)
                    self._retained_bytes += weight - self._weights.get(path, 0)
                    self._weights[path] = weight
                self.entries.move_to_end(path)
                self.hits += 1
                self._evict_to_limits(byte_limit)
                return cached
        return None

    def _admit(self, path: Path, signature: tuple, parsed: ParsedPage | None) -> ParsedPage | None:
        """Replace the row for ``path`` by ``parsed`` under ``signature``, within the cache's
        limits.
        """
        byte_limit = _page_cache_bytes()
        weight = _page_retained_bytes(parsed) if parsed is not None and byte_limit is not None else 0
        with self._lock:
            self._discard(path)
            if parsed is not None and (byte_limit is None or weight <= byte_limit):
                self.entries[path] = parsed
                self._signatures[path] = signature
                if byte_limit is not None:
                    self._weights[path] = weight
                    self._retained_bytes += weight
                self.entries.move_to_end(path)
                self._evict_to_limits(byte_limit)
        return parsed


def stored_relative(path: Path, vault_root: Path) -> str | None:
    """The vault-relative path of ``path`` when the store serves that page, else None: read the
    file.

    The mode comes first: a file-mode vault pays only that check, which costs 20 to 45
    microseconds a call (a stat of the manifest and the placement lookup), and the path rule then
    runs only in store mode.
    """
    from .vault_store import read

    if not store_serves(vault_root):
        return None
    rel = _vault_relative(path, vault_root)
    return rel if rel is not None and read.owned_as_page(vault_root, rel) else None


def stores_page(vault_root: Path, rel: str) -> bool:
    """`stored_relative` for a caller that holds the page's vault-relative path."""
    from .vault_store import read

    return store_serves(vault_root) and read.owned_as_page(vault_root, rel)


def _vault_relative(path: Path, vault_root: Path) -> str | None:
    """The vault-relative spelling of ``path``, or None when it lies outside the vault."""
    # `relative_to` compares spellings part by part. An absolute root that starts the path as text gives the same
    # answer at once, which a corpus build asks for once a page; any other spelling takes the full comparison.
    root = str(vault_root)
    if vault_root.is_absolute() and str(path).startswith(root + os.sep):
        return path.as_posix()[len(root) + 1 :]
    try:
        return path.absolute().relative_to(vault_root.absolute()).as_posix()
    except ValueError:
        return None


CACHE = FrontmatterCache()

_CUSTODY_SEAM = "frontmatter_cache"


def _scope_root(vault_root: Path, scope: str) -> Path:

    return managed_root(vault_root) if scope == "kb" else vault_root


def _cache_key_candidates(vault_root: Path, rel: str) -> tuple[Path, ...]:
    """Every spelling this cache could be keyed under for one relative path.

    Callers reach `get` with `vault_root / rel`, and a vault under a symlink
    resolves to a second absolute spelling for the same file. Both are dropped,
    because leaving either behind leaves a row a later read can still serve.
    """
    direct = vault_root.joinpath(*rel.split("/"))
    candidates = [direct]
    try:
        resolved = direct.resolve()
    except OSError:
        resolved = direct
    if resolved != direct:
        candidates.append(resolved)
    return tuple(candidates)


def _custody_apply(
    vault_root: Path,
    changed: tuple[str, ...],
    deleted: tuple[str, ...],
    _digests: Mapping[str, str | None],
) -> None:
    CACHE.invalidate_paths(vault_root, (*changed, *deleted))


def register_path_custody() -> None:
    """Register the frontmatter cache's per-path invalidation seam."""
    freshness.register_custody_seam(
        freshness.CustodySeam(
            name=_CUSTODY_SEAM,
            apply=_custody_apply,
            verify=CACHE.stale_paths,
            invalidate_scope=lambda root, scope: CACHE.invalidate_scope(root, scope),
        )
    )


def walk_freshness_key(paths, signature=None) -> tuple[int, int, str]:
    """(file count, max mtime_ns, digest of sorted path+metadata records).

    Digest-strength on purpose: count/max-mtime alone miss a delete paired
    with a create, a rename (mtime preserved), and a replacement carrying an
    older mtime. Every consumer that caches corpus-derived state (the hot
    find cache, BM25, the wikilink resolver, the inbound-link index) compares
    the whole triple, so those histories now invalidate correctly.

    ``signature`` reads one path's change signature; it defaults to the path's stat, or, for the
    corpus of a store-mode vault, to the store's row for a stored page (``signature_lookup``).
    """
    read_signature = signature or signature_lookup(paths)
    entries: list[tuple[str, freshness.FileSignature]] = []
    for p in paths:
        try:
            entries.append((str(p), read_signature(p)))
        except OSError:
            continue
    return freshness.triple_from_entries(entries)


@dataclass(frozen=True)
class StoreCorpus:
    """The pages of one scope in a store-mode vault, read from the store and not from a walk of the
    disk.

    It lists the pages that the store serves, then the Markdown files that the store does not own (a
    Records or Planning layer, a page outside the managed root folder), which a walk of the disk
    finds. A file that lies at a path that the store owns is the projection of a stored page, or a
    stray: the store decides, so the walk's copy of it is left out.
    """

    vault_root: Path
    #: The store revision that ``pages`` was listed at.
    revision: int
    #: The stored pages of the scope, in path order.
    pages: tuple[PageMeta, ...]
    #: The walk of the disk for this scope; it runs once for each pass over ``other_paths``, with
    #: the ``skip`` test that drops a stored page's projected file unstatted.
    disk: Callable[..., Iterable[Path]] = field(repr=False)
    #: The test of the open pages, or None where every page belongs to the corpus (``_open_pages``).
    opened: Callable[[str], bool] | None = field(default=None, repr=False)

    def __iter__(self):
        for meta in self.pages:
            yield self.vault_root.joinpath(*meta.path.split("/"))
        yield from self.other_paths()

    def other_paths(self):
        """The walk's files that the store does not own.

        The walk never stats the projected file of a stored page: the store decides that page, and
        its file may lag, be damaged or be absent.
        """
        _corpus_read_ran(self.vault_root)
        return _opened(self.disk(skip=self._owned), self.vault_root, self.opened)

    def _owned(self, path: str) -> bool:
        return _store_owned_path(path, self.vault_root)

    def signature_lookup(self) -> Callable[[Path], freshness.FileSignature]:
        """The change signature of each page: the store's row for a stored page, the stat of any
        other file.

        A stored page's signature is its mtime, its page revision and its size, so a rewrite of the
        page changes it. The lookup raises ``OSError`` for a file that cannot be stat'ed, as a stat
        does.
        """
        stored = {
            self.vault_root.joinpath(*rel.split("/")): signature
            for rel, signature in self.stored_signatures().items()
        }
        return lambda path: stored.get(path) or freshness.stat_signature(path)

    def stored_signatures(self) -> dict[str, freshness.FileSignature]:
        """The change signature of each stored page, by its vault-relative path."""
        return {meta.path: _stored_signature(meta) for meta in self.pages}


def _stored_signature(meta: PageMeta) -> freshness.FileSignature:
    """A stored page's change signature: its mtime, its page revision and its size."""
    return (meta.mtime_ns, meta.revision, meta.size)


def signature_lookup(paths) -> Callable[[Path], freshness.FileSignature]:
    """The change signature of one page of ``paths``: a file stat, or a stored page's row."""
    return paths.signature_lookup() if isinstance(paths, StoreCorpus) else freshness.stat_signature


def stored_signatures(paths) -> dict[str, freshness.FileSignature]:
    """The stored pages of ``paths`` and their change signatures, by vault-relative path.

    Empty for a file-mode walk, whose pages are all files: a caller that keys a page on its
    signature asks here first, and falls back to the file's stat for a page that is not listed.
    """
    return paths.stored_signatures() if isinstance(paths, StoreCorpus) else {}


def store_serves(vault_root: Path) -> bool:
    """Whether this vault is in store mode, so its pages come from the store and its files are a
    projection.
    """
    from .vault_store import mode

    return mode.store_mode_for_reads(vault_root)


def file_events_serve(vault_root: Path, scope: str) -> bool:
    """Whether ``scope``'s registry of file events names every change to this vault's pages.

    Never in store mode: the importer settles writes there and nothing maintains the registry, yet a
    worker promoted from standby rebaselines it live, so ``freshness.is_live`` alone says yes for ever.
    Every check of "do file events prove this" asks here, not ``is_live``.
    """
    return not store_serves(vault_root) and freshness.is_live(vault_root, scope)


def corpus_paths(
    vault_root: Path,
    scope: str,
    disk_walk: Callable[..., Iterable[Path]],
    *,
    member: Callable[[str], bool] | None = None,
    with_closed_pages: bool = False,
):
    """The page paths of ``scope`` ("kb" or "vault"): ``disk_walk()`` in file mode, a
    ``StoreCorpus`` in store mode.

    A page in an `excluded` folder of `_access.yaml` is not among them, for any caller. An index that keeps such a
    page's row apart, and work on the pages themselves, pass ``with_closed_pages=True`` and say why.

    A caller hands over its own walk of the disk, as a function, so that a file-mode vault pays only
    a read of the mode records and calls the walk it always called. In store mode the walk also
    takes ``skip=``, the test that drops a stored page's file unstatted (``walk_md``'s ``skip``), so
    a caller passes its keywords on: ``lambda **walk: walk_md(root, **walk)``.

    ``member`` replaces the scope's own test of which stored pages the corpus lists, for a caller
    whose walk admits pages by another rule: it takes a stored page's vault-relative path. Give it
    the path form of that walk's own rule, so a stored page is listed as its file would be.
    """
    from .vault_store import read

    opened = None if with_closed_pages else access.indexable_filter(vault_root)[1]
    if not store_serves(vault_root):
        return _opened(disk_walk(), vault_root, opened)
    with read.snapshot(vault_root) as view:
        listed = stored_page_lister(scope, member)
        members = tuple(
            meta for meta in view.pages() if listed(meta.path) and (opened is None or opened(meta.path))
        )
    return StoreCorpus(
        vault_root=Path(vault_root), revision=view.revision, pages=members, disk=disk_walk, opened=opened
    )


def _opened(paths: Iterable[Path], vault_root: Path, opened: Callable[[str], bool] | None) -> Iterable[Path]:
    """`paths` without the pages in an `excluded` folder; the walk itself where the policy excludes nothing."""
    return paths if opened is None else (path for path in paths if opened(relative_posix(path, vault_root)))


def stored_page_lister(scope: str, member: Callable[[str], bool] | None = None) -> Callable[[str], bool]:
    """The test of whether the store-mode corpus of ``scope`` lists the stored page at a
    vault-relative path (``corpus_paths``)."""
    from .vault_store import ownership, read

    admitted = member if member is not None else (lambda rel: read.corpus_member(rel, scope))
    page = ownership.Ownership.PAGE

    def listed(rel: str) -> bool:
        # Only a path the store owns: the walk lists a stored page's file whenever the store does
        # not own its path, so listing both would count the page twice.
        return admitted(rel) and ownership.classify(rel) is page

    return listed


def _corpus_read_ran(vault_root: Path) -> None:
    """Tell this process's listing cache that a store-mode corpus read ran, which may start its comparing read in a
    child process (`listing_cache.corpus_read_ran`). The read itself takes no listing cache in this release."""
    from . import listing_cache

    listing_cache.corpus_read_ran(vault_root)


def _store_owned_path(path: str | Path, vault_root: Path) -> bool:
    from .vault_store import ownership

    try:
        rel = relative_posix(path, vault_root)
    except ValueError:
        return False
    return ownership.classify(rel) is ownership.Ownership.PAGE


@dataclass(frozen=True)
class CorpusSource:
    """One corpus page: stored bytes and metadata, or its original file reader."""

    path: Path
    vault_root: Path
    stored: StoredPage | None = None

    def read_text(self) -> str:
        if self.stored is not None:
            return self.stored.body.decode("utf-8")
        from . import vault

        return vault.read_guarded_text(self.vault_root, self.path)[0]

    def read_bytes(self) -> bytes:
        if self.stored is not None:
            return self.stored.body
        from . import vault

        return vault.read_bytes_without_pinning(self.path, vault_root=self.vault_root)

    def parse(self, file_page: Callable[[Path], ParsedPage | None]) -> ParsedPage | None:
        if self.stored is None:
            return file_page(self.path)
        meta = self.stored.meta
        return parse_page(
            self.path, meta.mtime, self.vault_root,
            content=self.stored.body, resolved_relative=meta.path,
        )


#: The most page bytes that one batch of a bulk pass's corpus read holds. An allowance.
BULK_BATCH_BYTES = 8 * 1024 * 1024
#: How often a bulk pass lists the store's pages at most: once, then again for the pages that arrived under a new path
#: while it read. Without a bound, saves that keep arriving would keep the pass from ending.
BULK_LISTINGS = 4


def _page_key(meta: PageMeta) -> str:
    """What a page keeps when it moves: its identity, or its bytes where it has none."""
    from . import memory_refs

    fields = json.loads(meta.frontmatter_json) if meta.frontmatter_json else None
    return memory_refs.read_identity(fields).id or meta.sha256


def _bulk_sources(
    root: Path, scope: str, opened: Callable[[str], bool] | None
) -> Iterator[CorpusSource]:
    """The stored pages of a bulk pass, in batches, each read in a snapshot that closes before the pass gets it.

    A bulk pass parks for requests between its pages. A snapshot that stayed open meanwhile would keep the store's
    WAL from being copied back for as long as the whole pass takes. Each page has the bytes of its own batch's
    revision. A page that moves before its batch is read is gone from its old path, so the pass lists the store again
    until no new path is left, ``BULK_LISTINGS`` times at most. A page that moves after its batch keeps its old path:
    the pass got it once already, and under two paths it would read as two pages with one identity.
    """
    from .vault_store import read

    given: dict[str, str] = {}
    for _ in range(BULK_LISTINGS):
        stored, new = set(), []
        with read.snapshot(root) as view:
            for meta in view.pages():
                if read.corpus_member(meta.path, scope) and (opened is None or opened(meta.path)):
                    stored.add(meta.path)
                    if meta.path not in given:
                        new.append((meta.path, meta.size, _page_key(meta) if given else None))
        moved = {key for path, key in given.items() if path not in stored}
        listed = [(path, size) for path, size, key in new if key not in moved]
        if not listed:
            return
        start = 0
        while start < len(listed):
            batch, held = [], 0
            for path, size in listed[start:start + read.KEYS_PER_QUERY]:
                if batch and held + size > BULK_BATCH_BYTES:
                    break
                batch.append(path)
                held += size
            start += len(batch)
            with read.snapshot(root) as view:
                view.prefetch_pages(batch)
                sources = [source for path in batch if (source := view.page(path)) is not None]
            for source in sources:
                given[source.meta.path] = _page_key(source.meta)
                request_budget.checkpoint()
                yield CorpusSource(root / source.meta.path, root, source)


def corpus_sources(
    vault_root: Path, scope: str, disk_walk: Callable[..., Iterable[Path]], *, with_closed_pages: bool = False,
) -> Iterable[CorpusSource]:
    """Read a corpus's stored bytes and metadata, then its unowned files.

    A page in an `excluded` folder is no source; ``with_closed_pages`` is the exception, as in ``corpus_paths``.

    The stored pages come from one query at one revision, except in a bulk pass (``_bulk_sources``).
    File mode keeps the caller's walk. A source reads a file only when the consumer asks for it,
    so admission still precedes parsing and an unreadable file can still count as a link target.
    """
    from . import foreground_priority
    from .vault_store import read

    root = Path(vault_root)
    opened = None if with_closed_pages else access.indexable_filter(root)[1]
    if store_serves(root):
        if foreground_priority.in_bulk() and not read.snapshot_open():
            yield from _bulk_sources(root, scope, opened)
        else:
            with read.snapshot(root) as view:
                for source in view.page_sources():
                    request_budget.checkpoint()
                    if read.corpus_member(source.meta.path, scope) and (opened is None or opened(source.meta.path)):
                        yield CorpusSource(root / source.meta.path, root, source)
        _corpus_read_ran(root)
        paths = disk_walk(skip=lambda path: _store_owned_path(path, root))
    else:
        paths = disk_walk()
    for path in _opened(paths, root, opened):
        request_budget.checkpoint()
        yield CorpusSource(path, root)


def corpus_pages(
    vault_root: Path,
    scope: str,
    disk_walk: Callable[..., Iterable[Path]],
    file_page: Callable[[Path], ParsedPage | None],
    *,
    keep: Callable[[str, bytes | None], bool],
    replaced: source_corrections.Silence | None = None,
    on_unreadable: Callable[[], None] | None = None,
) -> Iterable[ParsedPage]:
    """Parse admitted corpus sources without a query or a file probe per stored page.

    A page in an `excluded` folder is not among them (``corpus_sources``).
    A replaced Source is not either: the walk asks for them itself. A caller that must read those
    pages too passes `source_corrections.READS_REPLACED_PAGES` and says why.
    """
    if replaced is None:
        from . import source_corrections

        replaced = source_corrections.silence(vault_root)
    for source in corpus_sources(vault_root, scope, disk_walk):
        content = source.stored.body if source.stored is not None else None
        if not keep(source.path.relative_to(vault_root).as_posix(), content):
            continue
        try:
            page = source.parse(file_page)
        except OSError:
            page = None
        if page is None:
            if on_unreadable is not None:
                on_unreadable()
        elif not replaced.covers_page(page):
            yield page


def kb_walk_member(rel: str) -> bool:
    """Whether ``walk_md`` over the managed root folder reaches the file at this vault-relative
    path, by path alone.

    The walk's entry rule (`_classify_walk_entry`) also lstat's each entry, and a stored page may
    have no file yet, so it cannot judge a page. That is the gap: this keeps the rule's path tests
    (the reserved registry, the excluded folders, the Markdown suffix, the conflict copy).
    """
    from .reserved_paths import classify_logical

    below = managed_split(rel)
    if below is None:
        return False
    parts = below.split("/")
    return (
        walk_name_admits(parts[-1], directory=False)
        and all(walk_name_admits(part, directory=True) for part in parts[:-1])
        and not classify_logical(rel).blocked
    )


class EntryKind(StrEnum):
    """What a walk makes of one directory entry, judged from its own ``lstat``."""

    SYMLINK = "symlink"
    JUNCTION = "junction"
    DIRECTORY = "directory"
    #: A regular file with no other hard link: the only kind that a walk reads as a file.
    REGULAR = "regular"
    HARD_LINKED = "hard-linked"
    #: A named pipe, a socket or a device.
    OTHER = "other"


def entry_kind(info: os.stat_result) -> EntryKind:
    """The entry rule that every managed root walk shares; ``info`` is the entry's ``lstat``.

    A junction is read from the reparse tag of that ``lstat``, on every Python version.
    ``os.path.isjunction`` exists only from Python 3.12, and it makes a second ``lstat``.
    """
    if stat.S_ISLNK(info.st_mode):
        return EntryKind.SYMLINK
    if install_names.is_junction(info):
        return EntryKind.JUNCTION
    if stat.S_ISDIR(info.st_mode):
        return EntryKind.DIRECTORY
    if not stat.S_ISREG(info.st_mode):
        return EntryKind.OTHER
    return EntryKind.REGULAR if info.st_nlink == 1 else EntryKind.HARD_LINKED


def is_sync_conflict_copy(name: str) -> bool:
    """Whether a file name is a Syncthing conflict copy, a transient duplicate that no walk keeps.

    The token is the marker that Syncthing documents for its conflict copies: a protocol token, not a vocabulary.
    """
    return ".sync-conflict-" in name


class WalkFolder(NamedTuple):
    """A folder that `walk_tree` lists, as an entry rule's name test sees it. The walk builds one per folder, so an
    entry that the name test or `skip` refuses costs no object."""

    #: What each entry's `rel` starts with: the folder's path below the anchor and a "/", or nothing in an anchor
    #: listed with no `prefix`. An entry's `rel` is `below + name`; a name test pays no call for it.
    below: str
    #: Whether the folder is the walk's anchor.
    top: bool


def _walk_folder(rel: str, top: bool) -> WalkFolder:
    return WalkFolder(f"{rel}/" if rel else "", top)


class WalkEntry(NamedTuple):
    """One entry of a folder that `walk_tree` lists, once its entry rule's name test admits it."""

    #: The path that the listing gives: the folder's path joined with the name.
    path: str
    name: str
    #: The path below the walk's anchor, with "/" between its parts; it starts with the walk's `prefix`.
    rel: str
    #: Whether the entry is in the anchor's own listing.
    top: bool
    #: Whether the listing says that the entry may be a folder: a directory (a Windows junction lists as one), a
    #: symbolic link, or an entry whose kind the listing could not say. Any other entry is a file.
    folder: bool


@dataclass(frozen=True, slots=True)
class EntryRule:
    """One walk's rule for its entries, in the three parts that each walk composes (`walk_tree`).

    `name` reads the entry's folder (`WalkFolder`) and name alone and says whether the entry may be a folder to
    enter (`directory=True`) or a page to yield. `reserved` says whether the reserved registry blocks the entry's path.
    `kind` reads the entry's `lstat` and answers "dir" to enter, "md" to yield or None to leave the entry out; it
    may raise to refuse the whole walk. The name and reserved tests run first, so an entry that they refuse costs
    no stat. The answer of `kind` stands only when the name rule admits that kind.

    `listed`, when a rule has it, judges an entry that the listing types as a directory from the listing alone,
    with no stat, and answers as `kind` does. It must give the answer that `kind` gives for such an entry. The
    census walks take it: their result keys no folder by its `lstat` until the listing cache serves them (design D1).
    """

    name: Callable[[WalkFolder, str, bool], bool]
    kind: Callable[[WalkEntry, os.stat_result], str | None]
    reserved: Callable[[str], bool] | None = None
    listed: Callable[[os.DirEntry], str | None] | None = None


def walk_kind(_entry: WalkEntry, info: os.stat_result) -> str | None:
    """The kind test of `walk_md` and `working_set_index._walk_kb` (`entry_kind`): a directory to enter, and a
    regular file with no other hard link to yield."""
    kind = entry_kind(info)
    if kind is EntryKind.DIRECTORY:
        return "dir"
    return "md" if kind is EntryKind.REGULAR else None


def reserved_test(reserved_paths) -> Callable[[str], bool]:
    """The reserved test that `walk_md` and `working_set_index._walk_kb` share, bound once for one walk: whether
    the reserved registry blocks a path below the managed root."""
    classify = reserved_paths.classify_logical

    def reserved(rel: str) -> bool:
        return classify(rel).blocked

    return reserved


def _walk_md_name(folder: WalkFolder, name: str, directory: bool) -> bool:
    # The anchor is the managed root. In a `root` vault that is the vault root, whose own entries include the ones
    # that sit outside the managed root; below them the walk is as in `nested`.
    if folder.top and outside_managed_root(name):
        return False
    return walk_name_admits(name, directory=directory)


def walk_md_rule(reserved_paths) -> EntryRule:
    """`walk_md`'s entry rule: its name rule (`walk_name_admits`), the shared reserved test and `walk_kind`."""
    return EntryRule(_walk_md_name, walk_kind, reserved_test(reserved_paths))


def judge_entry(
    rule: EntryRule,
    entry: WalkEntry,
    on_stat_error: Callable[[WalkEntry, OSError], None] | None = None,
) -> tuple[str | None, os.stat_result | None]:
    """What a walk makes of one lone entry by `rule`: "dir", "md" or None, with the `lstat` that decided it when the
    walk took one. `walk_tree` judges its listed entries the same way.

    `on_stat_error` hears of an entry that the walk could not stat; it returns to leave the entry out or raises to
    stop the walk.
    """
    folder = _walk_folder(entry.rel.rpartition("/")[0], entry.top)
    as_page = rule.name(folder, entry.name, False)
    as_folder = entry.folder and rule.name(folder, entry.name, True)
    if not (as_page or as_folder):
        return None, None
    # `walk_tree` judges a listed entry by these steps too, inline; a change here changes it there.
    if rule.reserved is not None and rule.reserved(entry.rel):
        return None, None
    try:
        info = os.lstat(entry.path)
    except OSError as error:
        if on_stat_error is not None:
            on_stat_error(entry, error)
        return None, None
    kind = rule.kind(entry, info)
    if kind == "md" and as_page:
        return kind, info
    # A file that the listing named a file is a folder by its `lstat` only after a swap; its folder name is judged now.
    if kind == "dir" and (as_folder if entry.folder else rule.name(folder, entry.name, True)):
        return kind, info
    return None, info


def walk_tree(
    anchor: Path | str,
    rule: EntryRule,
    *,
    prefix: str = "",
    skip: Callable[[str], bool] | None = None,
    sort_key: Callable[[os.DirEntry], Any] | None = None,
    stacked: bool = False,
    taken: Mapping[str, os.stat_result] | None = None,
    checkpoint: Callable[[], None] | None = None,
    on_list_error: Callable[[str, OSError], None] | None = None,
    on_stat_error: Callable[[WalkEntry, OSError], None] | None = None,
) -> Iterator[tuple[WalkEntry, os.stat_result]]:
    """Walk the tree below `anchor` by one entry rule, and yield each page that it admits with its `lstat`.

    This is the one walker of the corpus walks: `walk_md`, `vault.walk_vault_md`, `working_set_index._walk_kb`
    and the two census walks of `semantic_contract`, each with its own rule. It lists each folder that it enters
    once and judges each entry as `judge_entry` does: the name test first, then `skip` for a page name, asked with
    the entry's path string, then the reserved test, then one `lstat` of each entry that they admit, except a folder
    that the rule judges from the listing (`EntryRule.listed`) and an entry whose `lstat` the caller passes in
    `taken`, by its path, from an earlier walk of the same pass. An entry that the name test or `skip` refuses costs
    no object and no stat. The anchor itself is listed with no test. An entry's `rel` is its path below the anchor,
    after `prefix` when one is given.

    Each walk keeps its own order. A folder's entries come in the listing's order, or ordered by `sort_key` of
    each listed `os.DirEntry`. The walk enters a folder where it meets it, or, when `stacked`, walks from a stack
    as `_walk_kb` always did: a folder's pages first, then its folders, the last of them first. `checkpoint` runs
    before each listing and each entry. `on_list_error` hears of a folder that the walk could not list and
    `on_stat_error` of an entry that it could not stat; each returns to leave it out or raises to stop the walk.
    Without them the walk leaves such a folder or entry out silently.
    """
    name_test, kind_test, reserved, listed = rule.name, rule.kind, rule.reserved, rule.listed
    # Builds a `WalkEntry` without the NamedTuple's own `__new__`, the slower path on this hot loop.
    new_tuple = tuple.__new__

    def opened(directory: str, base: str, top: bool) -> tuple[Iterator[os.DirEntry], WalkFolder] | None:
        if checkpoint is not None:
            checkpoint()
        try:
            with os.scandir(directory) as listing:
                items = list(listing)
        except OSError as error:
            if on_list_error is not None:
                on_list_error(directory, error)
            return None
        if sort_key is not None:
            items.sort(key=sort_key)
        return iter(items), _walk_folder(base, top)

    # One generator walks every folder, so a page is yielded once, not once per level of the tree. `frames` holds
    # the open folders, the innermost last; a walk in the listing's order enters a folder where it meets it. A
    # stacked walk keeps one folder open and enters its folders from `later` once it is done, the last met first.
    later: list[tuple[str, str, bool]] = [(os.fspath(anchor), prefix, True)]
    frames: list[tuple[Iterator[os.DirEntry], WalkFolder]] = []
    while frames or later:
        if not frames:
            frame = opened(*later.pop())
            if frame is None:
                continue
            frames.append(frame)
        items, folder = frames[-1]
        below, top = folder
        entered = None
        for item in items:
            if checkpoint is not None:
                checkpoint()
            name = item.name
            as_page = name_test(folder, name, False)
            # In store mode most listed entries are pages that `skip` drops, so `skip` hears a string, not a Path.
            if as_page and skip is not None and skip(item.path):
                continue
            # `WalkEntry.folder`, inline because a call per listed entry costs as much as the test. The listing says
            # it with no stat, unless the filesystem leaves the entry's type out. A file that is a reparse point but
            # no link, such as a cloud placeholder, is a file: it is statted only when the name rule admits it.
            try:
                listed_directory = item.is_dir(follow_symlinks=False)
                listed_folder = listed_directory or item.is_symlink()
            except OSError:
                listed_directory, listed_folder = False, True
            as_folder = listed_folder and name_test(folder, name, True)
            if not (as_page or as_folder):
                continue
            # The rest is `judge_entry`'s, inline for the same reason as the listed-folder test; a change here
            # changes it there.
            rel = below + name
            if reserved is not None and reserved(rel):
                continue
            if listed_directory and listed is not None:
                if listed(item) != "dir" or not as_folder:
                    continue
            else:
                entry = new_tuple(WalkEntry, (item.path, name, rel, top, listed_folder))
                info = None if taken is None else taken.get(item.path)
                if info is None:
                    try:
                        info = os.lstat(item.path)
                    except OSError as error:
                        if on_stat_error is not None:
                            on_stat_error(entry, error)
                        continue
                kind = kind_test(entry, info)
                if kind == "md":
                    if as_page:
                        yield entry, info
                    continue
                # A file that the listing named a file is a folder by its `lstat` only after a swap; its folder name
                # is judged now.
                if kind != "dir" or not (as_folder if listed_folder else name_test(folder, name, True)):
                    continue
            if stacked:
                later.append((item.path, rel, False))
            else:
                entered = (item.path, rel)
                break
        if entered is None:
            frames.pop()
        else:
            frame = opened(*entered, False)
            if frame is not None:
                frames.append(frame)


def _walk_md_entry(
    anchor: Path,
    child: Path,
    reserved_paths,
    on_error: Callable[[OSError], None] | None = None,
) -> str | None:
    """How `walk_md` treats one directory entry: "dir" to descend, "md" to yield.

    None skips it. The walk's own entry rule decides (`walk_md_rule`), so `walk_md_admits` answers for one path by
    the walk's rule, not by a copy that can drift. Callers import `reserved_paths` once per walk and pass it in, as
    the walk always did.
    """
    return _classify_walk_entry(anchor, child, reserved_paths, on_error)[0]


def _classify_walk_entry(
    anchor: Path,
    child: Path,
    reserved_paths,
    on_error: Callable[[OSError], None] | None = None,
) -> tuple[str | None, os.stat_result | None]:
    """`_walk_md_entry`'s answer, with the `lstat` that decided it when there was one."""
    try:
        relative = relative_posix(child.absolute(), anchor.absolute())
    except ValueError:
        return None, None
    # No listing says what kind of entry a lone path is, so it is judged as one that may be a folder.
    entry = WalkEntry(os.fspath(child), child.name, relative, "/" not in relative, True)
    return judge_entry(walk_md_rule(reserved_paths), entry, _report_to(on_error))


def _report_to(on_error: Callable[[OSError], None] | None) -> Callable[[object, OSError], None] | None:
    """A walker's error handler that hands `walk_md`'s `on_error` the error alone."""
    if on_error is None:
        return None

    def report(_where: object, error: OSError) -> None:
        on_error(error)

    return report


def walk_name_admits(name: str, *, directory: bool) -> bool:
    """The walk's rule that reads an entry's name alone, for a folder to enter or a file to yield.

    A folder is entered unless it is excluded by name; a file is yielded when it is Markdown and
    not a sync conflict copy. The entry's kind and the reserved registry are the caller's to add.
    """
    if directory:
        return name not in EXCLUDED_DIR_NAMES and not name.startswith(EXCLUDED_DIR_PREFIXES)
    return is_markdown_name(name) and not is_sync_conflict_copy(name)


def walk_md(
    root: Path,
    *,
    on_error: Callable[[OSError], None] | None = None,
    skip: Callable[[str], bool] | None = None,
):
    """Yield every .md path under root, the managed root, skipping excluded subtrees.

    In a `root` vault the managed root is the vault root, so the walk also leaves out its top-level
    entries that `kbdir.outside_managed_root` names. A caller that walks a folder below the managed
    root would meet that rule on that folder's entries, so none does today.

    Skips Obsidian `*.sync-conflict-*.md` files — transient conflict
    duplicates that would otherwise pollute the index and search results.
    `on_error` receives every directory or entry the walk could not read, so a
    caller can tell an incomplete walk from a whole one; without it the walk
    stays best-effort. A file whose name the walk refuses is never stat'ed, so
    it never reaches `on_error`. `skip` is asked about each Markdown-named entry,
    by its path string, before the walk stats it, and an entry that it takes is
    dropped unstatted.
    """
    for path, _info in walk_md_with_stat(root, on_error=on_error, skip=skip):
        yield path


def walk_md_with_stat(
    root: Path,
    *,
    on_error: Callable[[OSError], None] | None = None,
    skip: Callable[[str], bool] | None = None,
):
    """`walk_md`, yielding `(path, lstat)`: the stat that admitted each page.

    A caller that keys on file identity takes it from here instead of statting
    every page a second time.
    """
    from . import foreground_priority, reserved_paths

    report = _report_to(on_error)
    for entry, info in walk_tree(
        Path(root),
        walk_md_rule(reserved_paths),
        skip=skip,
        checkpoint=foreground_priority.check_cancelled,
        on_list_error=report,
        on_stat_error=report,
    ):
        yield Path(entry.path), info


def walk_md_admits(
    root: Path, path: Path, listings: dict[Path, frozenset[str] | None]
) -> bool:
    """Whether `walk_md(root)` yields exactly `path`, by visiting only its ancestry."""
    from . import reserved_paths

    return walk_entry_admits(
        root, path, listings,
        lambda anchor, child: _walk_md_entry(anchor, child, reserved_paths),
    )


def walk_entry_admits(
    root: Path,
    path: Path,
    listings: dict[Path, frozenset[str] | None],
    entry_kind: Callable[[Path, Path], str | None],
) -> bool:
    """Apply a scanner's entry rule to exactly one listed path's ancestry.

    The walk yields a page when every directory above it lists (a directory it
    cannot list contributes nothing), every step is an entry its parent lists
    under exactly that name (the walk yields listed names, so on a
    case-insensitive filesystem a differently-cased spelling that would still
    stat is not one of them), each ancestor passes `entry_kind` as a
    directory and the page itself as Markdown. Admission is decided before a
    directory is listed, so a reserved tree is never enumerated -- the same
    order the walk keeps. `listings` memoizes directory listings (None for a
    directory the walk would not enter) across calls on one pass.
    """
    anchor = Path(root)
    try:
        parts = Path(path).relative_to(anchor).parts
    except ValueError:
        return False
    if not parts:
        return False
    if anchor not in listings:
        listings[anchor] = _listed_names(anchor)
    current = anchor
    names = listings[anchor]
    for depth, part in enumerate(parts):
        if names is None or part not in names:
            return False
        current = current / part
        if depth == len(parts) - 1:
            return entry_kind(anchor, current) == "md"
        if current not in listings:
            listings[current] = (
                _listed_names(current)
                if entry_kind(anchor, current) == "dir"
                else None
            )
        names = listings[current]
    return False


def _listed_names(directory: Path) -> frozenset[str] | None:
    try:
        return frozenset(os.listdir(directory))
    except OSError:
        return None


def read_page_snapshot(path: Path, vault_root: Path) -> GenericFileSnapshot | None:
    """Read the page at its physical spelling and keep the version of those bytes."""
    from . import reserved_paths

    try:
        relative = path.absolute().relative_to(vault_root.absolute()).as_posix()
        # The corpus reads pages a walk of the disk found, so it opens the
        # spelling the walk found: the freshness identity and the graph name a
        # macOS-origin NFD page that way, and its NFKC form names no file on a
        # byte-exact file system.
        return reserved_paths.read_generic_bytes(vault_root, relative, physical=True)
    except (OSError, ValueError, reserved_paths.ReservedPathLeafError) as error:
        if privacy_log.content_private_logging_enabled():
            log.warning("hosted content parse failed code=HOSTED_CONTENT_READ_FAILED")
        else:
            log.warning("could not read %s: %s", path, error)
        return None


def _read_page_bytes(path: Path, vault_root: Path) -> bytes | None:
    snapshot = read_page_snapshot(path, vault_root)
    return snapshot.data if snapshot is not None else None


def read_page_bytes(path: Path, vault_root: Path) -> bytes | None:
    """The bytes the parser reads for one page, or None when it cannot be read."""
    return _read_page_bytes(path, vault_root)


@dataclass(frozen=True, slots=True)
class PageStat:
    """The fields of a page's stat that a cache key reads."""

    st_mtime: float
    st_mtime_ns: int
    st_size: int


def page_stat(path: Path, vault_root: Path) -> PageStat:
    """What a stat of the page at ``path`` gives: the store's row when the store serves that page,
    else the file's own stat. A pooled original uses its bound object's held metadata.

    A stored page's file may lag a commit, be damaged or be absent, so a cache key built on its stat
    would key on the wrong bytes. A page that the store serves but lacks raises
    ``FileNotFoundError``, as a stat of a missing file does.
    """
    rel = stored_relative(path, vault_root)
    if rel is not None:
        from .vault_store import read

        meta = read.owned_meta(vault_root, rel)
        if meta is not None:
            return PageStat(meta.mtime, meta.mtime_ns, meta.size)
    try:
        found = path.stat()
    except FileNotFoundError:
        from . import held_fs, original_pool, originals, reserved_paths

        try:
            original = originals.original_state(vault_root, path)
            if original.local_path is None:
                raise
            assert original.binary_sha256 is not None and original.binary_size is not None
            with original_pool.open_object(vault_root, original.binary_sha256, original.binary_size) as source:
                version = source.version
                return PageStat(version.mtime_ns / 1e9, version.mtime_ns, version.size)
        except (ValueError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError) as error:
            raise OSError("original metadata is unavailable") from error
    return PageStat(found.st_mtime, found.st_mtime_ns, found.st_size)


def page_stats(paths: Iterable[Path], vault_root: Path) -> dict[Path, PageStat]:
    """``page_stat`` of each of ``paths``, read together: the pages the store serves share one mode read and one
    batched metadata read in one snapshot, and every other page keeps its own ``page_stat``.

    A path whose ``page_stat`` raises ``OSError`` is absent from the answer, as it is skipped wherever that error is
    caught; any other error still raises. A store that cannot be read leaves every stored page absent.
    ``tests/test_held_verdict_readability.py`` keeps each answer equal to ``page_stat``'s.
    """
    from .vault_store import read

    wanted = list(dict.fromkeys(paths))
    stored: dict[Path, str] = {}
    if store_serves(vault_root):
        relative = {path: rel for path in wanted if (rel := _vault_relative(path, vault_root)) is not None}
        served = read.serves_many(vault_root, relative.values())
        stored = {path: rel for path, rel in relative.items() if served[rel]}
    found: dict[Path, PageStat] = {}
    if stored:
        try:
            with read.snapshot(vault_root) as view:
                metas = view.page_metas(stored.values())
        except OSError:
            metas = {}
        for path, rel in stored.items():
            # A page that the store serves but holds no row for is a missing file: it stays absent, as
            # ``page_stat`` raises for it, and is never answered from the file.
            if (meta := metas.get(rel)) is not None:
                found[path] = PageStat(meta.mtime, meta.mtime_ns, meta.size)
    for path in wanted:
        if path in stored:
            continue
        try:
            found[path] = page_stat(path, vault_root)
        except OSError:
            continue
    return found


def stored_page_signature(path: Path, vault_root: Path) -> freshness.FileSignature | None:
    """The store's change signature for the page at ``path``, or None when a file answers for it.

    A page that the store serves but lacks raises ``FileNotFoundError``, as a stat of a missing file
    does.
    """
    rel = stored_relative(path, vault_root)
    if rel is None:
        return None
    from .vault_store import read

    meta = read.owned_meta(vault_root, rel)
    return None if meta is None else _stored_signature(meta)


def page_relative_path(path: Path, vault_root: Path) -> str:
    """The canonical path identity used by the page parser.

    A page that the store serves is known by its store key at the leaf: its projected file may be
    a link, and the target that a link resolves to is neither the page's path nor a path that scope
    membership or a governance decision may use for it.
    """
    stored = stored_relative(path, vault_root)
    if stored is not None:
        return stored
    try:
        return path.resolve().relative_to(vault_root.resolve()).as_posix()
    except ValueError:
        raise ValueError("page path is outside the vault") from None


def parse_page(
    path: Path,
    mtime: float,
    vault_root: Path,
    *,
    content: bytes | None = None,
    resolved_relative: str | None = None,
) -> ParsedPage | None:
    from .foreground_activity import checkpoint

    request_budget.checkpoint()
    checkpoint(vault_root)
    return _parse_page_after_checkpoint(
        path, mtime, vault_root, content=content, resolved_relative=resolved_relative
    )


def _parse_page_after_checkpoint(
    path: Path,
    mtime: float,
    vault_root: Path,
    *,
    content: bytes | None = None,
    resolved_relative: str | None = None,
) -> ParsedPage | None:
    """Parse one representation after the caller's foreground checkpoint."""
    if content is None:
        content = _read_page_bytes(path, vault_root)
        if content is None:
            return None
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as e:
        if privacy_log.content_private_logging_enabled():
            log.warning("hosted content parse failed code=HOSTED_CONTENT_READ_FAILED")
        else:
            log.warning("could not read %s: %s", path, e)
        return None

    # Markdown has a logical LF grammar even when editors persist CRLF on
    # Windows. Normalize for parsing while callers that need exact bytes keep
    # using the original `content`/PathGuard.
    text = markdown_lf(text)

    fm_match = FRONTMATTER_PATTERN.match(text)
    frontmatter_valid = True
    frontmatter_limit = None
    from .vault import with_kept_mark

    if fm_match:
        # Hot path: every page-cache miss parses here (warm-up walks the
        # whole vault through it). libyaml loader via the vault seam.
        from .vault import FRONTMATTER_PARSE_ERRORS, FrontmatterWorkLimit, yaml_safe_load

        try:
            frontmatter = yaml_safe_load(fm_match.group(1)) or {}
            if not isinstance(frontmatter, dict):
                frontmatter = {}
                frontmatter_valid = False
        except FRONTMATTER_PARSE_ERRORS as e:
            if privacy_log.content_private_logging_enabled():
                log.warning("hosted content parse failed code=HOSTED_CONTENT_PARSE_FAILED")
            else:
                log.warning("YAML parse error in %s: %s", path, e)
            frontmatter = {}
            frontmatter_valid = False
            frontmatter_limit = (e.cause, e.fix) if isinstance(e, FrontmatterWorkLimit) else None
        body = fm_match.group(2)
        # The FRONTMATTER_PATTERN consumes the closing `\n---\n` but not the
        # blank line that conventionally follows. Strip a single leading `\n`
        # so callers (notably `get`) can feed `body` back into `edit` without
        # accumulating blanks across round-trips.
        if body.startswith("\n"):
            body = body[1:]
    else:
        frontmatter = {}
        body = text
        if opens_frontmatter_fence(text):
            # An opening fence without the complete frontmatter grammar is
            # ambiguous metadata, not proof that the page has no metadata. The
            # grammar allows one byte-order mark, so a fence behind several is
            # ambiguous too.
            frontmatter_valid = False
    frontmatter = with_kept_mark(frontmatter, fm_match.group(1) if fm_match else None, text)

    if resolved_relative is not None:
        rel_path = resolved_relative
    else:
        rel_path = page_relative_path(path, vault_root)

    from . import provenance
    from .governance import kept_secrets
    from .vault import resolve_display_title

    if kept_secrets.marked(rel_path, frontmatter):
        body = ""  # no reader but the owner's `read_page` shows this text, so none gets it from here
    display_frontmatter = frontmatter
    authored_title = frontmatter.get("title")
    if authored_title is not None:
        # Titles are search fields every audience reads, like `search_body`.
        display_title = provenance.withheld_prose(str(authored_title), owner_path=rel_path)
        if display_title != str(authored_title):
            display_frontmatter = {**frontmatter, "title": display_title}
    # The vault-relative path, so a skill's name titles it only where `vault_skills.recognise` admits the path.
    title = resolve_display_title(
        display_frontmatter, provenance.withheld_prose(body, owner_path=rel_path), rel_path
    )

    return ParsedPage(
        path=path,
        rel_path=rel_path,
        frontmatter=frontmatter,
        body=body,
        title=title,
        mtime=mtime,
        snapshot_hash=hashlib.sha256(content).hexdigest(),
        frontmatter_valid=frontmatter_valid,
        frontmatter_limit=frontmatter_limit,
        vault_root=vault_root,
    )


def passes_filters(
    page: ParsedPage,
    *,
    type_basis: Basis | None = None,
    vault_root: Path | None = None,
    types: list[str] | None,
    projects: list[str] | None,
    tags: list[str] | None,
    speakers: list[str] | None = None,
    file_types: list[str] | None = None,
    exclude_file_types: list[str] | None = None,
) -> bool:
    # `excluded` tier (_access.yaml): never surfaced. Checked first — an excluded
    # page is invisible regardless of how well it matches. (vault_root omitted in
    # unit tests -> skip; real find paths always pass it.)
    if vault_root is not None:
        from . import access

        if not access.is_indexable(vault_root, page.rel_path):
            return False
    if types and page.listed_type not in types:
        return False
    if projects:
        page_projects = all_projects(page.frontmatter)
        if not any(p in page_projects for p in projects):
            return False
    if tags:
        page_tags = set(page.tags)
        if not any(t.lower() in page_tags for t in tags):
            return False
    if speakers:
        page_speakers = {s.lower() for s in page.speakers}
        if not any(s.lower() in page_speakers for s in speakers):
            return False
    # File-type scoping (opt-in; default None/None lets every kind through — a
    # search must never hide an artifact type by default).
    if file_types or exclude_file_types:
        if type_basis is None:
            # The caller builds its note-type basis once per request; one per page would load the
            # overlay once per page.
            raise TypeError("file-type filters need the caller's note-type basis")
        kind = page.file_kind_under(type_basis)
        if file_types and kind not in {ft.lower() for ft in file_types}:
            return False
        if exclude_file_types and kind in {ft.lower() for ft in exclude_file_types}:
            return False
    return True
