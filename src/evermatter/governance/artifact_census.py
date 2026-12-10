"""The census of a vault's files that the artifact reference gate resolves against.

`egress` replaces a reference to a withheld artifact in free text. To find
one, it needs every file path in the vault and the aliases that name each
file. This module keeps that census per vault and lists again only the
directories that changed, so its cost does not grow with the vault while
the vault's names stay the same. It also finds the literal aliases in a
text with set lookups, with the matches of the alternation pattern of every
alias that it replaces.

A background owner can publish the census as a base. Writers and file
events then add the aliases of each new file to an overlay. A request reads
both and checks directory entries only to settle equivalent spellings. The overlay only
adds names: a removed name stays until a rebuilt base proves the removal,
because a removed longer alias could expose a shorter withheld name inside
it. Without a published base a request walks the vault, as it always did.
"""

from __future__ import annotations

import bisect
import functools
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

# The stdlib's own table of the extra IGNORECASE pairs. If a future Python drops
# it, the import fails loudly: matching without it would miss case variants.
from re._casefix import _EXTRA_CASES as _SRE_EXTRA_CASES
from types import MappingProxyType
from urllib.parse import unquote

from .. import (
    context_refs,
    foreground_priority,
    held_fs,
    obsidian_links,
    originals,
    request_budget,
    vault,
)
from ..kbdir import (
    managed_join,
    managed_root_key,
    managed_root_rel,
    managed_split,
    managed_splitter,
)

#: A literal alias starts and ends where the text does not continue a path.
_NOT_PATH_CHARACTER = re.compile(r"[^\w./-]")
#: A run of path characters. The same closed set as `_NOT_PATH_CHARACTER`, so a
#: run ends exactly where a literal alias match ends.
_PATH_RUN = re.compile(r"[\w./-]+")


class _CaseClasses(dict):
    """Each character's representative under `re.IGNORECASE`, built on demand.

    `re` compares two characters case-insensitively by their simple
    lowercase mapping (`str.lower()[:1]`), and also equates the lowercase
    pairs listed in `re._casefix._EXTRA_CASES`, such as `s` and long `s`.
    Mapping each character to the smallest member of that class makes two
    strings equal exactly when `re` would match one against the other.
    """

    def __missing__(self, code: int) -> str:
        lowered = chr(code).lower()[:1] or chr(code)
        group = _SRE_EXTRA_CASES.get(ord(lowered))
        representative = chr(min(ord(lowered), *group)) if group else lowered
        self[code] = representative
        return representative


_CASE_CLASSES = _CaseClasses()


def _case_key(text: str) -> str:
    # Every ASCII character's class representative is its lowercase.
    return text.lower() if text.isascii() else text.translate(_CASE_CLASSES)


def _scan_stops(alias: str) -> Iterator[int]:
    """Where a text that matches `alias` case-insensitively may hold a non-path character.

    That is wherever `alias` holds one, and wherever it holds a cased
    non-ASCII character: a few case classes mix both kinds, such as Greek iota
    with the combining ypogegrammeni. ASCII case classes hold letters only.
    """
    yield from (match.start() for match in _NOT_PATH_CHARACTER.finditer(alias))
    if not alias.isascii():
        for index, character in enumerate(alias):
            if not character.isascii() and (
                character.lower() != character
                or character.upper() != character
                or ord(_CASE_CLASSES[ord(character)]) in _SRE_EXTRA_CASES
            ):
                yield index


@dataclass(frozen=True, slots=True)
class LiteralAliases:
    """Literal artifact aliases, as case keys, for the literal pass of `gate_text`.

    `prefixes` holds each alias's case key cut at each of its `_scan_stops`,
    so a scan stops as soon as no alias can continue. Lookups replace the
    single alternation of every alias, whose pattern grew with the vault and
    cost seconds to build and scan.
    """

    keys: frozenset[str] = frozenset()
    prefixes: frozenset[str] = frozenset()
    longest: int = 0

    @classmethod
    def build(cls, aliases: Iterable[str]) -> LiteralAliases:
        keys: set[str] = set()
        prefixes: set[str] = set()
        longest = 0
        for alias in aliases:
            key = _case_key(alias)
            keys.add(key)
            longest = max(longest, len(key))
            prefixes.update([key[:stop] for stop in _scan_stops(alias) if stop])
        return cls(frozenset(keys), frozenset(prefixes), longest)


def _span_ends(text: str, breaks: list[int]) -> tuple[list[int], list[bool]]:
    """Every position where a literal span may end, ascending, and whether each one ends a run.

    A run ends at a non-path character or at the end of the text. Each position inside a run's
    trailing full stops may end a span too, because those stops are sentence punctuation, as
    `with_path_spans` reads them. Built in one pass over the run ends, so the list is sorted as built.
    """
    ends: list[int] = []
    run_end: list[bool] = []
    for end in [*breaks, len(text)]:
        stop = end
        while stop and text[stop - 1] == ".":
            stop -= 1
        ends.extend(range(stop, end))
        run_end.extend([False] * (end - stop))
        ends.append(end)
        run_end.append(True)
    return ends, run_end


def literal_alias_spans(
    text: str, aliases: Sequence[LiteralAliases]
) -> list[tuple[int, int]]:
    r"""The spans of `text` that name a literal alias, leftmost and longest first.

    This is the match set of the pattern
    `(?<![\w./-])(?:alias|...)(?=\.*(?![\w./-]))` under `re.IGNORECASE`, with
    its alternatives ordered longest first: a span starts where no path
    character precedes it and ends where none follows but full stops, the
    longest alias wins at each start, and the scan resumes after a match.
    """
    longest = max((index.longest for index in aliases), default=0)
    if not longest:
        return []
    key = _case_key(text)
    breaks = [match.start() for match in _NOT_PATH_CHARACTER.finditer(text)]
    starts = [0, *(position + 1 for position in breaks)]
    ends, run_end = _span_ends(text, breaks)
    spans: list[tuple[int, int]] = []
    resume = 0
    for start in starts:
        if start < resume or start >= len(text):
            continue
        best = None
        # Indexing, not a slice: a slice copies the list's tail for every start.
        for at in range(bisect.bisect_right(ends, start), len(ends)):
            end = ends[at]
            if end - start > longest:
                break
            candidate = key[start:end]
            if any(candidate in index.keys for index in aliases):
                best = end
            # Only a run end stops the scan: inside trailing full stops a longer alias may still match.
            if run_end[at] and not any(candidate in index.prefixes for index in aliases):
                break
        if best is not None:
            spans.append((start, best))
            resume = best
    return spans


#: A directory stamped this close to a walk may change again within the same
#: timestamp tick, unseen. Its listing is used once and read again on the next
#: walk. The margin covers coarse filesystem timestamps and the small backward
#: steps of a virtualized clock.
_CENSUS_RACY_NS = vault.GENERATION_RACY_WINDOW_NS
#: Censuses kept per process, one per vault, least recently used first out.
#: A process serves one vault; tests and tools that open several stay bounded.
_CENSUS_LIMIT = 8

_Stamp = tuple[int, int, int, int]


def _directory_stamp(directory: str) -> _Stamp:
    """Change detection for one directory's entries.

    Creating, removing or renaming an entry changes the directory's
    modification time. The change time is in the stamp too, because a tool
    that restores an old modification time cannot restore it.
    """
    status = os.stat(directory)
    return (status.st_dev, status.st_ino, status.st_mtime_ns, status.st_ctime_ns)


@dataclass(frozen=True, slots=True)
class _Listing:
    """One directory's file and subdirectory names, as of `stamp`.

    `stamp` is `None` when the listing must be read again on the next walk:
    the directory changed too recently to trust its stamp, or it was
    unreadable.
    """

    stamp: _Stamp | None
    files: tuple[str, ...]
    directories: tuple[str, ...]


def _list_directory(path: str, racy_after: int) -> _Listing:
    # The stamp comes first: a change made while the entries are read moves it.
    try:
        stamp: _Stamp | None = _directory_stamp(path)
        files: list[str] = []
        directories: list[str] = []
        with os.scandir(path) as entries:
            for entry in entries:
                request_budget.checkpoint()
                try:
                    # Like the former `rglob("*")`: a symlinked directory is not walked.
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(entry.name)
                    elif entry.is_file():
                        files.append(entry.name)
                except OSError:
                    continue
    except OSError:
        return _Listing(None, (), ())
    if stamp is not None and max(stamp[2:]) >= racy_after:
        stamp = None
    return _Listing(stamp, tuple(sorted(files)), tuple(sorted(directories)))


def _walk_listings(
    root: str,
    previous: Mapping[str, _Listing],
    racy_after: int,
    *,
    relist: Collection[str] = (),
    between: Callable[[], object] | None = None,
    start: str = "",
) -> dict[str, _Listing]:
    """List every directory under `root`, or under its relative `start`, reading again only those that changed.

    A directory in `relist` is read again whatever its stamp says. `between`
    runs before each directory, so a background owner can yield to requests.
    """
    listings: dict[str, _Listing] = {}
    pending = [start]
    while pending:
        request_budget.checkpoint()
        relative = pending.pop()
        if between is not None:
            between()
        path = os.path.join(root, relative) if relative else root
        listing = None if relative in relist else previous.get(relative)
        if listing is not None and listing.stamp is not None:
            try:
                if _directory_stamp(path) != listing.stamp:
                    listing = None
            except OSError:
                listing = None
        else:
            listing = None
        if listing is None:
            listing = _list_directory(path, racy_after)
        listings[relative] = listing
        pending.extend(f"{relative}/{name}" if relative else name for name in listing.directories)
    return listings


@dataclass(frozen=True, slots=True)
class ArtifactCensus:
    """Every artifact path in a vault, with the aliases the gate resolves.

    The aliases depend on the file names only, so a walk that finds the same
    names keeps them, as when a write replaces a file in place.
    """

    by_path: Mapping[str, tuple[str, ...]]
    by_name: Mapping[str, tuple[str, ...]]
    by_stem: Mapping[str, tuple[str, ...]]
    literals: LiteralAliases
    listings: Mapping[str, _Listing]
    #: The same aliases of the originals that pages named like companions may bind (`_Tables.add_file`). Their
    #: literal aliases are in `literals`.
    filings: ArtifactCensus | None = None
    #: Store pages whose projection was absent from the walk.
    unprojected: frozenset[str] = frozenset()

    @classmethod
    def empty(cls) -> ArtifactCensus:
        return cls(
            MappingProxyType({}), MappingProxyType({}), MappingProxyType({}), LiteralAliases(), {}
        )

    def same_names(self, listings: Mapping[str, _Listing]) -> bool:
        return listings.keys() == self.listings.keys() and all(
            listing.files == self.listings[relative].files for relative, listing in listings.items()
        )


_CENSUSES: OrderedDict[tuple[str, str], ArtifactCensus] = OrderedDict()
_CENSUS_LOCK = threading.Lock()


def _alias_table(rows: Mapping[str, list[str]]) -> Mapping[str, tuple[str, ...]]:
    return MappingProxyType({key: tuple(values) for key, values in rows.items()})


def add_alias(table: dict[str, list[str]], alias: str, rel: str) -> None:
    rows = table.setdefault(held_fs.vault_name_key(alias), [])
    if rel not in rows:
        rows.append(rel)


class _Tables:
    """The alias tables of a census as they are built, file by file."""

    def __init__(self) -> None:
        self.under = managed_splitter()
        self.by_path: dict[str, list[str]] = {}
        self.by_name: dict[str, list[str]] = {}
        self.by_stem: dict[str, list[str]] = {}
        self.filings: tuple[dict[str, list[str]], dict[str, list[str]], dict[str, list[str]]] = ({}, {}, {})
        self.literal_aliases: set[str] = set()

    def add_file(self, rel: str) -> None:
        suffix = self._add(rel, self.by_path, self.by_name, self.by_stem)
        # A page `<name>.md` whose `<name>` has a suffix of its own has the shape of the companion of an original at
        # `<name>`, which a pooled archive keeps no file for. Its aliases are listed with no file read; the gate keeps
        # that original only where the page binds it (`egress._ArtifactReferenceGate._filing`).
        if suffix == ".md" and originals.may_share_bytes(rel[:-3]):
            self._add(rel[:-3], *self.filings)

    def _add(
        self,
        rel: str,
        by_path: dict[str, list[str]],
        by_name: dict[str, list[str]],
        by_stem: dict[str, list[str]],
    ) -> str:
        name = rel.rpartition("/")[2]
        aliases = {rel, unquote(rel)}
        below = self.under(rel)
        if below is not None:
            aliases.add(below)
        # The posix spelling throughout: an alias with backslash separators
        # never matches the forward-slash token `resolve` normalises to, so a
        # reference to a withheld page would survive redaction on Windows.
        suffix = PurePosixPath(name).suffix
        stem = name[: -len(suffix)] if suffix else name
        aliases.add(rel[: -len(suffix)] if suffix else rel)
        for alias in aliases:
            add_alias(by_path, alias, rel)
            if len(alias) >= 3:
                self.literal_aliases.add(alias)
        add_alias(by_name, name, rel)
        add_alias(by_stem, stem, rel)
        if len(name) >= 3:
            self.literal_aliases.add(name)
        return suffix

    def census(self, listings: Mapping[str, _Listing]) -> ArtifactCensus:
        by_path, by_name, by_stem = self.filings
        return ArtifactCensus(
            by_path=_alias_table(self.by_path),
            by_name=_alias_table(self.by_name),
            by_stem=_alias_table(self.by_stem),
            literals=LiteralAliases.build(self.literal_aliases),
            listings=MappingProxyType(listings),
            filings=ArtifactCensus(
                _alias_table(by_path), _alias_table(by_name), _alias_table(by_stem),
                LiteralAliases(), MappingProxyType({}),
            ),
        )


def _census_from(
    listings: Mapping[str, _Listing], unprojected: frozenset[str],
) -> ArtifactCensus:
    tables = _Tables()
    for directory, listing in listings.items():
        request_budget.checkpoint()
        for name in listing.files:
            request_budget.checkpoint()
            tables.add_file(f"{directory}/{name}" if directory else name)
    for path in sorted(unprojected):
        request_budget.checkpoint()
        tables.add_file(path)
    return replace(tables.census(listings), unprojected=unprojected)


def _census_from_rels(rels: Iterable[str]) -> ArtifactCensus:
    tables = _Tables()
    for rel in rels:
        request_budget.checkpoint()
        tables.add_file(rel)
    return tables.census({})


@functools.lru_cache(maxsize=32)
def _resolved_root(root: str) -> str:
    try:
        return str(Path(root).resolve())
    except OSError:
        return root


def _vault_key(vault_root: Path | str) -> tuple[str, str]:
    # One spelling per vault: the writers, the file watcher and the gate each
    # hold the root as their caller spelled it.
    return (_resolved_root(os.fspath(vault_root)), managed_root_rel())


def _listed_file(listings: Mapping[str, _Listing], path: str) -> bool:
    directory, _, name = path.rpartition("/")
    listing = listings.get(directory)
    if listing is None:
        return False
    index = bisect.bisect_left(listing.files, name)
    return index < len(listing.files) and listing.files[index] == name


def _walk_census(
    vault_root: Path,
    *,
    relist: Collection[str] = (),
    forget: bool = False,
    between: Callable[[], object] | None = None,
    store_paths: Collection[str] = (),
) -> ArtifactCensus:
    key = _vault_key(vault_root)
    with _CENSUS_LOCK:
        previous = _CENSUSES.get(key)
    racy_after = time.time_ns() - _CENSUS_RACY_NS
    if not os.path.isdir(vault_root):
        return ArtifactCensus.empty()
    listings = _walk_listings(
        str(vault_root),
        {} if forget or previous is None else previous.listings,
        racy_after,
        relist=relist,
        between=between,
    )
    pending = set()
    for path in store_paths:
        request_budget.checkpoint()
        if not _listed_file(listings, path):
            pending.add(path)
    unprojected = frozenset(pending)
    if previous is not None and previous.unprojected == unprojected and previous.same_names(listings):
        census = replace(previous, listings=MappingProxyType(listings))
    else:
        census = _census_from(listings, unprojected)
    with _CENSUS_LOCK:
        _CENSUSES.pop(key, None)
        _CENSUSES[key] = census
        while len(_CENSUSES) > _CENSUS_LIMIT:
            _CENSUSES.popitem(last=False)
    return census


#: Whether this platform's file names differ by case, decided as `pathlib` decides it for `rglob`.
_CASE_SENSITIVE = os.path.normcase("Aa") == "Aa"


@dataclass(frozen=True, slots=True)
class VaultListing:
    """Every directory's file and subdirectory names under one vault directory, as of one walk.

    It builds none of the census's alias tables, so a walk after a file is added
    or removed costs the changed directories, not a pass over every name.
    """

    listings: Mapping[str, _Listing]

    def files_named(self, name: str) -> tuple[str, ...]:
        """The vault-relative files called `name`, by the platform's case rule as `rglob` matches."""
        if _CASE_SENSITIVE:
            return tuple(f"{directory}/{name}" if directory else name
                         for directory, listing in self.listings.items() if name in listing.files)
        wanted = os.path.normcase(name)
        return tuple(f"{directory}/{found}" if directory else found
                     for directory, listing in self.listings.items()
                     for found in listing.files if os.path.normcase(found) == wanted)

    def files_under(self, directory: str) -> Iterator[str]:
        """The vault-relative files in `directory` and in the directories below it, as of the walk.

        A walk lists a symlinked directory as neither file nor directory, so none is entered.
        """
        pending = [directory]
        while pending:
            current = pending.pop()
            listing = self.listings.get(current)
            if listing is not None:
                yield from (f"{current}/{name}" for name in listing.files)
                pending.extend(f"{current}/{name}" for name in listing.directories)


_LISTINGS: OrderedDict[tuple[tuple[str, str], str], Mapping[str, _Listing]] = OrderedDict()


def vault_listing(vault_root: Path, directory: str | None = None) -> VaultListing:
    """The listings under a vault directory (the managed root unless named), read again only where one changed.

    `directory` is vault-relative with forward slashes; each directory walked keeps its own listings.
    """
    directory = managed_root_key() if directory is None else directory
    key = (_vault_key(vault_root), directory)
    with _CENSUS_LOCK:
        previous = _LISTINGS.get(key, {})
    racy_after = time.time_ns() - _CENSUS_RACY_NS
    if not os.path.isdir(os.path.join(vault_root, directory)):
        return VaultListing(MappingProxyType({}))
    listings = MappingProxyType(_walk_listings(str(vault_root), previous, racy_after, start=directory))
    with _CENSUS_LOCK:
        _LISTINGS.pop(key, None)
        _LISTINGS[key] = listings
        while len(_LISTINGS) > _CENSUS_LIMIT:
            _LISTINGS.popitem(last=False)
    return VaultListing(listings)


def _joined(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    if not second:
        return first
    if not first:
        return second
    return tuple(dict.fromkeys((*first, *second)))


@dataclass(frozen=True, slots=True)
class CensusView:
    """What one request resolves references against: a base and the names added since."""

    base: ArtifactCensus
    overlay: ArtifactCensus | None = None
    #: A published view lists no directory, so a file it lacks may still exist.
    #: A view from a walk holds every file that the walk found.
    published: bool = False

    @classmethod
    def empty(cls) -> CensusView:
        return cls(ArtifactCensus.empty())

    def paths(self, key: str) -> tuple[str, ...]:
        rows = self.base.by_path.get(key, ())
        return rows if self.overlay is None else _joined(rows, self.overlay.by_path.get(key, ()))

    def names(self, key: str) -> tuple[str, ...]:
        rows = self.base.by_name.get(key, ())
        return rows if self.overlay is None else _joined(rows, self.overlay.by_name.get(key, ()))

    def stems(self, key: str) -> tuple[str, ...]:
        rows = self.base.by_stem.get(key, ())
        return rows if self.overlay is None else _joined(rows, self.overlay.by_stem.get(key, ()))

    def link_group(self, key: str, *, markdown: bool) -> tuple[str, ...]:
        # A link keeps an attachment's full name and uses a Markdown page's basename.
        visible = obsidian_links.visible if markdown else obsidian_links.visible_attachment
        return tuple(
            path for path in _joined(self.names(key), self.stems(key))
            if visible(path) and obsidian_links.basename_key(path) == key
        )

    @property
    def literals(self) -> tuple[LiteralAliases, ...]:
        if self.overlay is None:
            return (self.base.literals,)
        return (self.base.literals, self.overlay.literals)

    @property
    def filings(self) -> CensusView:
        """The originals that pages named like companions may bind, as candidates that the gate confirms."""
        empty = ArtifactCensus.empty()
        base = self.base.filings or empty
        overlay = None if self.overlay is None else self.overlay.filings or empty
        return CensusView(base, overlay, self.published)


#: Files the overlay may hold before the published census is withdrawn. A
#: larger burst, such as a repository pull, is cheaper to walk than to track.
_OVERLAY_LIMIT = 4096
#: Directories named by events before the next rebuild lists every directory again.
_DIRTY_LIMIT = 4096


@dataclass(slots=True)
class _Feed:
    """One vault's published census and the changes noted since its walk began.

    `sequence` orders the notes. A rebuild that began at sequence N reads the
    store and files after N, so publishing it drops notes at or before N.
    """

    base: ArtifactCensus | None = None
    overlay: ArtifactCensus | None = None
    added: dict[str, int] = field(default_factory=dict)
    dirty: dict[str, int] = field(default_factory=dict)
    relist_all_after: int = 0
    sequence: int = 0
    #: Changes when the published census is withdrawn, so a walk begun earlier
    #: cannot publish a census that misses what the withdrawal dropped.
    epoch: int = 0
    #: Changes with `added` and `base`, so a stale overlay snapshot is never stored.
    version: int = 0
    collecting: bool = False
    rebuilding: bool = False
    demanded: bool = False
    demand_wake: threading.Event | None = None
    observing: Callable[[], bool] | None = None


_FEEDS: OrderedDict[tuple[str, str], _Feed] = OrderedDict()


def _feed_locked(key: tuple[str, str]) -> _Feed:
    feed = _FEEDS.get(key)
    if feed is None:
        feed = _FEEDS[key] = _Feed()
        while len(_FEEDS) > _CENSUS_LIMIT:
            _FEEDS.popitem(last=False)
    return feed


def _withdraw_locked(feed: _Feed) -> None:
    feed.base = None
    feed.overlay = None
    feed.added.clear()
    feed.dirty.clear()
    feed.relist_all_after = 0
    feed.collecting = False
    feed.rebuilding = False
    feed.epoch += 1
    feed.version += 1


def withdraw(vault_root: Path) -> None:
    """Stop serving the published census, so requests walk the vault again."""
    with _CENSUS_LOCK:
        feed = _FEEDS.get(_vault_key(vault_root))
        if feed is not None:
            _withdraw_locked(feed)


def register_demand_wake(
    vault_root: Path, wake: threading.Event, observing: Callable[[], bool],
) -> None:
    """Wake the observing watcher for the first demand, including earlier requests."""
    key = _vault_key(vault_root)
    with _CENSUS_LOCK:
        feed = _feed_locked(key)
        feed.demand_wake = wake
        feed.observing = observing
        if feed.demanded:
            wake.set()


def unregister_demand_wake(vault_root: Path, wake: threading.Event) -> None:
    key = _vault_key(vault_root)
    with _CENSUS_LOCK:
        feed = _FEEDS.get(key)
        if feed is not None and feed.demand_wake is wake:
            feed.demand_wake = None
            feed.observing = None
            _withdraw_locked(feed)


def _observation_current(feed: _Feed, observing: Callable[[], bool] | None) -> bool:
    if observing is None or observing():
        return True
    with _CENSUS_LOCK:
        if feed.observing is observing:
            _withdraw_locked(feed)
            if feed.demand_wake is not None:
                feed.demand_wake.set()
    return False


def published_view(vault_root: Path) -> CensusView | None:
    """The published base and overlay, or `None` while the vault has none."""
    key = _vault_key(vault_root)
    with _CENSUS_LOCK:
        feed = _FEEDS.get(key)
        if feed is None or feed.base is None:
            return None
        base = feed.base
        observing = feed.observing
        overlay = feed.overlay
        rels = tuple(feed.added) if overlay is None else ()
        version = feed.version
    if not _observation_current(feed, observing):
        return None
    if rels:
        overlay = _census_from_rels(rels)
        with _CENSUS_LOCK:
            if feed.version == version:
                feed.overlay = overlay
    return CensusView(base, overlay, published=True)


def _demand_publication(vault_root: Path) -> None:
    """Wake the publisher, once per vault, after a request found no published census."""
    key = _vault_key(vault_root)
    with _CENSUS_LOCK:
        feed = _feed_locked(key)
        if not feed.demanded:
            feed.demanded = True
            if feed.demand_wake is not None:
                feed.demand_wake.set()


#: The allowance a caller that handles a cut gives the cold walks of its block (`walks_within_request_budget`).
#: A context variable and not a bound checkpoint: `postfilter` rebinds the checkpoint to its own argument, and a bound
#: one would also make every other checkpoint inside the filter live.
_WALK_ALLOWANCE: ContextVar[request_budget.ReadCheckpoint | None] = ContextVar(
    "exomem_census_walk_allowance", default=None
)


@contextmanager
def walks_within_request_budget() -> Iterator[None]:
    """Stop a cold census walk made inside this block at the request's deadline, unless a checkpoint is bound already.

    A tool call binds a budget but no read checkpoint, so every `request_budget.checkpoint()` in a walk is inert and a
    cold walk of a large vault runs past the deadline. The cut is a `BaseException`: open this block only where the
    caller turns `ReadBudgetExhausted` into its own refusal, as a read's terminal filter does. A write's reply and a
    write's error filter treat a bare cut as an escape, so they keep the unbounded walk.
    """
    budget = request_budget.current()
    if budget is None or request_budget.current_checkpoint() is not None:
        yield
        return
    token = _WALK_ALLOWANCE.set(request_budget.ReadCheckpoint(budget))
    try:
        yield
    finally:
        _WALK_ALLOWANCE.reset(token)


def request_census(vault_root: Path) -> CensusView:
    """What a request resolves against: the published census, else a walk of the vault."""
    published = published_view(vault_root)
    if published is not None:
        return published
    check = request_budget.current_checkpoint() or _WALK_ALLOWANCE.get()
    if check is not None:
        # A walk the deadline cuts stores no census (`_walk_census` stores only a completed one), so wake the publisher
        # now: a cut request leaves nothing behind, and the publisher is the walk that can finish.
        _demand_publication(vault_root)
    try:
        with request_budget.checking(check):
            return CensusView(_walk_census(vault_root, store_paths=_store_page_paths(vault_root)))
    finally:
        if check is None:
            # Wake the publisher after the first fallback. It can reuse the walk's
            # listings and aliases, and it cannot compete with that first walk.
            _demand_publication(vault_root)


def rebuild_published(
    vault_root: Path,
    *,
    eager: bool = False,
    between: Callable[[], object] | None = None,
    stop: threading.Event | None = None,
) -> bool:
    """Walk the vault and publish the census as the base; the background owner's one call.

    It publishes for a vault that a request needed, or when `eager`, and keeps
    a published base current. A walk that a withdrawal overtook publishes
    nothing. `between` runs before each directory so the owner can yield.
    Returns whether a base is published.
    """
    if not os.path.isdir(vault_root):
        return False
    key = _vault_key(vault_root)
    with _CENSUS_LOCK:
        if stop is not None and stop.is_set():
            return False
        feed = _feed_locked(key)
        if not (eager or feed.demanded or feed.base is not None):
            return False
        if feed.rebuilding:
            return feed.base is not None
        started, epoch = feed.sequence, feed.epoch
        feed.collecting = True
        feed.rebuilding = True
        relist = frozenset(feed.dirty)
        forget = feed.relist_all_after > 0
        observing = feed.observing
    try:
        if not _observation_current(feed, observing):
            return False
        store_paths = _store_page_paths(vault_root)
        census = _walk_census(
            vault_root, relist=relist, forget=forget, between=between, store_paths=store_paths,
        )
        if not _observation_current(feed, observing):
            return False
        with _CENSUS_LOCK:
            if feed.epoch != epoch or (stop is not None and stop.is_set()):
                return False
            feed.base = census
            feed.added = {rel: seq for rel, seq in feed.added.items() if seq > started}
            feed.dirty = {rel: seq for rel, seq in feed.dirty.items() if seq > started}
            if feed.relist_all_after <= started:
                feed.relist_all_after = 0
            feed.overlay = None
            feed.version += 1
        return True
    finally:
        with _CENSUS_LOCK:
            if feed.epoch == epoch:
                feed.rebuilding = False
                if feed.base is None:
                    feed.collecting = False


class _PendingPageCheckpoint(request_budget.ReadCheckpoint):
    # A busy store can still answer within the release check's time allowance.
    waits_for_store_locks = True


def _store_page_paths(vault_root: Path) -> Collection[str]:
    """Keep acknowledged page names even while their Markdown projection is pending."""
    from ..collection_store import connection
    from ..vault_store import mode, read

    # A projection leaves the queue only after the file exists, so read the queue
    # before the walk. A request joins its own snapshot, which keeps the one-snapshot
    # read contract; a write committed after that snapshot reaches the census
    # through the publisher thread, which reads under its own snapshot.
    check = request_budget.current_checkpoint()
    if check is not None and not check.bound_store_reads:
        check = _PendingPageCheckpoint(check.budget, bound_store_reads=True)
    with request_budget.checking(check):
        try:
            if not mode.store_mode_for_reads(vault_root):
                return ()
            with read.snapshot(vault_root, holder="artifact-census") as view:
                paths = []
                for path in view.page_paths_pending_projection():
                    foreground_priority.check_cancelled()
                    paths.append(path)
                request_budget.checkpoint()
                return paths
        except sqlite3.OperationalError as error:
            if check is not None:
                check()
                connection.refuse_locked_release(error)
            raise


def _relatives(vault_root: Path, paths: Iterable[os.PathLike[str] | str]) -> list[str]:
    root = Path(vault_root)
    relatives: list[str] = []
    for value in paths:
        spelling = os.fspath(value)
        if os.path.isabs(spelling):
            path = Path(spelling)
            try:
                relative = path.relative_to(root).as_posix()
            except ValueError:
                try:
                    relative = path.resolve().relative_to(root.resolve()).as_posix()
                except (ValueError, OSError):
                    continue
        else:
            relative = spelling.replace("\\", "/").strip("/")
        if relative and relative != "." and not relative.startswith("../"):
            relatives.append(relative)
    return relatives


def _note(
    vault_root: Path, paths: Iterable[os.PathLike[str] | str], *, created: bool
) -> None:
    key = _vault_key(vault_root)
    try:
        with _CENSUS_LOCK:
            feed = _FEEDS.get(key)
            if feed is None or not feed.collecting:
                return
        relatives = _relatives(vault_root, paths)
        with _CENSUS_LOCK:
            if not feed.collecting:
                return
            feed.sequence += 1
            sequence = feed.sequence
            known = feed.base.by_path if feed.base is not None else {}
            for relative in relatives:
                if created:
                    # The old base can know a name that this walk did not see.
                    # Keep an acknowledged recreation across the pending swap.
                    if not feed.rebuilding and relative in known.get(held_fs.vault_name_key(relative), ()):
                        continue
                    if relative not in feed.added:
                        feed.version += 1
                        feed.overlay = None
                    feed.added[relative] = sequence
                else:
                    feed.dirty[relative] = sequence
                feed.dirty[relative.rpartition("/")[0]] = sequence
            if len(feed.added) > _OVERLAY_LIMIT:
                _withdraw_locked(feed)
            elif len(feed.dirty) > _DIRTY_LIMIT:
                feed.dirty.clear()
                feed.relist_all_after = sequence
    except Exception:  # noqa: BLE001 - a note that fails must not leave the census short
        withdraw(vault_root)


def note_created(vault_root: Path, paths: Iterable[os.PathLike[str] | str]) -> None:
    """Add the aliases of files that now exist, before the caller acknowledges.

    Paths are absolute or vault-relative. Never raises: a note that fails
    withdraws the published census, so requests walk the vault again.
    """
    _note(vault_root, paths, created=True)


def note_touched(vault_root: Path, paths: Iterable[os.PathLike[str] | str]) -> None:
    """Name paths that were removed or are directories, so the next rebuild lists them again.

    This adds no alias. A removal waits for a rebuilt base to prove it.
    """
    _note(vault_root, paths, created=False)


def _probe_failed(error: held_fs.HeldFsError | None) -> str:
    # A missing leaf, a non-file leaf (a link or a directory) and a malformed
    # path are not a file. Any other refusal leaves the question open.
    return "absent" if error is not None and error.code in {"MISSING", "UNSAFE_PATH"} else "unknown"


def _probe(vault_root: Path, relative: str) -> held_fs.StableIdentity | str:
    """The held file's identity, `absent` or `unknown` for one vault-relative spelling."""
    parent_path, _, leaf = relative.rpartition("/")
    try:
        acquired = held_fs.acquire(Path(vault_root))
        if not acquired.ok:
            return _probe_failed(acquired.error)
        with acquired.require() as filesystem:
            parent = filesystem.parent(parent_path or ".")
            if not parent.ok:
                return _probe_failed(parent.error)
            with parent.require() as directory:
                found = filesystem.file(directory, leaf)
                if not found.ok:
                    return _probe_failed(found.error)
                with found.require() as file:
                    return file.identity
    except (OSError, held_fs.HeldFsError):
        return "unknown"


class DiskSpellings:
    """Held directory entries reused during one artifact gate pass."""

    def __init__(self) -> None:
        self._directories: dict[str, tuple[held_fs.FileVersion, dict[str, list[str]]]] = {}

    def _names(self, fs: held_fs.HeldFilesystem, parent: str, name: str) -> list[str] | None:
        with fs.parent(parent or ".").require() as directory:
            version = fs.directory_version(directory).require()
            saved = self._directories.get(parent)
            if saved is not None and saved[0] == version:
                names = saved[1]
            else:
                names = {}
                with closing(fs.iter_names(directory)) as entries:
                    for entry in entries:
                        request_budget.checkpoint()
                        names.setdefault(held_fs.vault_name_key(entry), []).append(entry)
                if fs.directory_version(directory).require() != version:
                    return None
                self._directories[parent] = version, names
        return names.get(held_fs.vault_name_key(name), [])

    def verify(self, vault_root: Path, requested: str, indexed: str) -> str | None:
        """Verify differing path components when both spellings opened the same file."""
        parts: list[str] = []
        try:
            with held_fs.acquire(vault_root).require() as fs:
                for name, known in zip(requested.split("/"), indexed.split("/"), strict=True):
                    if name != known:
                        matches = self._names(fs, "/".join(parts), name)
                        if matches is None:
                            return None
                        if name not in matches:
                            if len(matches) != 1:
                                return None
                            (name,) = matches
                    parts.append(name)
        except (OSError, held_fs.HeldFsError):
            return None
        return "/".join(parts)


@dataclass(frozen=True, slots=True)
class DiskMatches:
    paths: tuple[str, ...]
    retired: frozenset[str]


def _stored_paths(vault_root: Path, paths: set[str]) -> frozenset[str]:
    from ..vault_store import mode, read

    if not paths or not mode.store_mode_for_reads(vault_root):
        return frozenset()
    # A store commit can add a name to the overlay before any file holds it. Check the same store revision as release.
    with read.snapshot(vault_root, holder="artifact-census") as view:
        return view.held_pages(paths).union(view.binary_records(paths))


def direct_paths(vault_root: Path, token: str, census: CensusView, spellings: DiskSpellings) -> DiskMatches | None:
    """The vault paths that a path-shaped token names on disk, by one no-follow check each.

    The token is vault-relative, or relative to the knowledge base folder. A
    path that cannot be ruled out, such as an unreadable one, counts as
    present, because a gate that misses a withheld name leaks it. A file that
    the check finds joins the overlay, so the next request resolves it. An
    alternative spelling that opens an indexed file uses the verified directory
    entries. Return None if those entries cannot prove a spelling. A new exact
    name can retire a disappeared equivalent from the request's index only.
    """
    candidates = tuple(dict.fromkeys((token, managed_join(token))))
    present, created = [], []
    retired: set[str] = set()
    for relative in candidates:
        outcome = _probe(vault_root, relative)
        if outcome == "absent":
            continue
        if isinstance(outcome, held_fs.StableIdentity):
            key = held_fs.vault_name_key(relative)
            indexed = tuple(path for path in census.paths(key) if held_fs.vault_name_key(path) == key)
            observed = {path: _probe(vault_root, path) for path in indexed if path != relative}
            equivalent = next((path for path in observed if observed[path] == outcome), None)
            if equivalent is not None:
                # The same inode can have different directory entries or have been renamed since publication.
                if (spelling := spellings.verify(vault_root, relative, equivalent)) is None:
                    return None
                relative = spelling
            if relative not in indexed:
                created.append(relative)
            for old, previous in observed.items():
                if old == relative:
                    continue
                if previous == "absent" or (
                    previous == outcome and spellings.verify(vault_root, old, relative) == relative
                ):
                    retired.add(old)
        present.append(relative)
    note_created(vault_root, created)
    return DiskMatches(tuple(dict.fromkeys(present)), frozenset(retired - _stored_paths(vault_root, retired)))


def with_path_spans(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """`spans` plus the runs of `text` that have the shape of a vault path.

    A published census lacks a file that appeared a moment ago, so its name
    is not a literal alias yet. A run of path characters that holds a slash
    is a candidate, and so is a knowledge base folder name with the run that
    follows it, because that name holds a space. A candidate that overlaps a
    literal span is dropped, and the earlier of two candidates wins.
    """
    candidates: list[tuple[int, int]] = []
    key = _case_key(text)
    prefix = _case_key(managed_join(""))
    at = key.find(prefix)
    while at != -1:
        if at == 0 or _NOT_PATH_CHARACTER.match(text, at - 1):
            run = _PATH_RUN.match(text, at + len(prefix))
            if run is not None and run.group().rstrip("."):
                candidates.append((at, run.start() + len(run.group().rstrip("."))))
        at = key.find(prefix, at + 1)
    for run in _PATH_RUN.finditer(text):
        value = run.group().rstrip(".")
        if "/" in value:
            candidates.append((run.start(), run.start() + len(value)))
    starts = [start for start, _end in spans]
    accepted: list[tuple[int, int]] = []
    resume = 0
    for start, end in sorted(candidates):
        if start < resume:
            continue
        neighbour = bisect.bisect_right(starts, end - 1) - 1
        if neighbour >= 0 and spans[neighbour][1] > start:
            continue
        accepted.append((start, end))
        resume = end
    return sorted([*spans, *accepted])


@functools.lru_cache(maxsize=4)
def tombstone_aliases(
    tombstones: frozenset[str], kb_name: str
) -> tuple[Mapping[str, tuple[str, ...]], LiteralAliases]:
    """The aliases of the paths a lifecycle operation tombstoned, cached by that set.

    The lifecycle returns the same set until its state changes, so a request
    builds these once per generation. `kb_name` is part of the cache key
    because the knowledge base folder name changes the aliases; the body reads it again
    through `managed_split`.
    """
    del kb_name
    table: dict[str, list[str]] = {}
    literal_aliases: set[str] = set()
    for rel in tombstones:
        if context_refs.parse_ref(rel) is not None or rel.startswith("sha256:"):
            continue
        path = PurePosixPath(rel)
        aliases = {rel, unquote(rel), path.name, path.stem}
        below = managed_split(rel)
        if below is not None:
            aliases.add(below)
        for alias in aliases:
            add_alias(table, alias, rel)
            if len(alias) >= 3:
                literal_aliases.add(alias)
    return _alias_table(table), LiteralAliases.build(literal_aliases)


def clear() -> None:
    """Forget every census, for a test that rebuilds a vault in place."""
    with _CENSUS_LOCK:
        _CENSUSES.clear()
        _LISTINGS.clear()
        _FEEDS.clear()
    _resolved_root.cache_clear()
    tombstone_aliases.cache_clear()
