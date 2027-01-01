"""Prior-path claims for link resolution: the derived index, read once per index state.

The resolver's prior-path and prior-stem steps, and its guard against a file that sits at
a reserved path, read the derived `prior_paths` table (`memory_refs`). The table holds
only the paths that pages left, so it is small, and a vault without moves pays one empty
read. A page that another was merged into also claims that page's names there
(`memory_refs.merge_claim_rows`). `current(vault_root)` reads the table once and keeps the answer until the index file
changes, as `collection_store.aliases.LinkTargets` keeps a collection's rows for a query:
every link after the first is answered from memory.

The table is read from the store in store mode and from the reference sidecar otherwise.
An unavailable or older index claims nothing: no read scans the vault for lineage.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from itertools import islice
from pathlib import Path
from typing import Any, TypeVar

from . import access, request_budget
from .governance import trusted_views

_T = TypeVar("_T")
_CLAIMANT_BATCH = 32


class _AdmissionError(Exception):
    """Keep admission failures outside the prior index's unavailable-index handling."""


def _index_files(vault_root: Path) -> tuple[bool, Path]:
    """Whether the store serves this vault, and the database file that holds its index."""
    from . import memory_refs
    from .collection_store import connection
    from .vault_store import mode

    if mode.store_mode_for_reads(vault_root):
        return True, connection.store_path(vault_root)
    return False, memory_refs.ReferenceIndex(vault_root).path


def _signature(database: Path) -> tuple[object, ...]:
    """A cheap token that changes with every commit to `database` (its file and its WAL)."""
    marks: list[object] = []
    for path in (database, database.with_name(database.name + "-wal")):
        try:
            info = path.stat()
        except OSError:
            marks.append(None)
            continue
        marks.append((info.st_ino, info.st_size, info.st_mtime_ns))
    return tuple(marks)


def _read(
    vault_root: Path,
    stored: bool,
    query: Callable[[sqlite3.Connection], _T],
    *,
    newest: bool = False,
) -> _T | None:
    """`query` on the index that serves this vault, or None when no current index exists.

    It reads at the revision of this thread's store request unless `newest` asks for the newest
    commit.
    """
    from . import memory_refs
    from .collection_store import connection
    from .vault_store import read

    if stored:
        try:
            with read.snapshot(vault_root, join_request=not newest) as view:
                return query(view.connection)
        except sqlite3.OperationalError:
            # A store an older build set up has no prior-path table until its registry pass runs.
            return None
        except connection.CollectionStoreError:
            return None
    conn = memory_refs.ReferenceIndex(vault_root)._current_readonly_connection()
    if conn is None:
        # A cold or older sidecar claims nothing now; a service builds it once in the background.
        if memory_refs._managed_runtime():
            memory_refs.request_rebuild(vault_root)
        return None
    try:
        return query(conn)
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _name_key(path: str) -> str:
    from .held_fs import vault_name_key

    return vault_name_key(path.replace("\\", "/").strip("/"))


def reservation_key(rel: str) -> str:
    """The key under which a path is reserved: the vault's name identity, without `.md`.

    Two spellings that differ only in case or Unicode form name one file on Windows and macOS,
    so a reservation holds for every spelling (`held_fs.vault_name_key`).
    """
    return _name_key(rel).removesuffix(".md")


class PriorClaims:
    """Which pages claim each prior path and prior stem, and each name of a merged page, at one state of the index."""

    def __init__(
        self,
        vault_root: Path,
        stored: bool,
        rows: list[tuple[str, str, str]],
        connection: sqlite3.Connection | None = None,
    ) -> None:
        from . import memory_refs

        self.root = Path(vault_root)
        self._stored = stored
        self._connection = connection
        #: Every row, and the rows of paths alone; the others claim a merged page's name (`memory_refs.PriorRow`).
        self._rows = rows
        self._path_rows = [row for row in rows if not row[2].startswith(memory_refs.CLAIM_MARK)]
        by_key: dict[str, list[str]] = {}
        by_stem: dict[str, list[str]] = {}
        for prior, path, stem in self._path_rows:
            by_key.setdefault(prior.removesuffix(".md"), []).append(path)
            by_stem.setdefault(stem, []).append(path)
        self._by_key = {key: tuple(dict.fromkeys(value)) for key, value in by_key.items()}
        self._by_stem = {key: tuple(dict.fromkeys(value)) for key, value in by_stem.items()}
        self._merged: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
        if len(self._path_rows) != len(rows):
            for key, path, mark in rows:
                if merged := memory_refs.claim_paths(mark):
                    self._merged.setdefault(key, []).append((path, merged))
        self._fronts: dict[str, Mapping[str, Any]] = {}
        self._identified: dict[str, bool] = {}
        self._reserved: dict[str, tuple[str, ...]] | None = None
        self._names: dict[str, frozenset[str]] | None = None
        self._keepers: frozenset[str] | None = None
        self._by_page: dict[str, tuple[str, ...]] | None = None

    def with_pages(self, pages: Mapping[str, bytes | None]) -> PriorClaims:
        """These claims once each page in `pages` holds its bytes, or is gone where they are None.

        A derivation of the state a commit will leave binds them before the index has refreshed,
        as a store commit binds its own transaction's claims (`from_connection`).
        """
        from . import memory_refs, page_lineage, relayout_record

        relayout = relayout_record.load(self.root)
        rows = [row for row in self._rows if row[1] not in pages]
        for rel, raw in pages.items():
            if raw is not None:
                rows.extend(memory_refs.prior_path_rows(rel, raw, relayout))
        claims = PriorClaims(self.root, self._stored, rows, self._connection)
        claims._identified.update(self._identified)
        claims._fronts = {
            rel: page_lineage.read_front_of_bytes(raw)[0] for rel, raw in pages.items() if raw is not None and claims.keeps(rel)
        }
        for rel, raw in pages.items():
            row = None if raw is None else memory_refs.identity_row(self.root, rel, raw)
            claims._identified[rel] = row is not None and row[4] == "valid"
        return claims

    def names_in(self, folder: str, indexable: Callable[[str], bool] | None = None) -> frozenset[str]:
        """The name keys (`reservation_key`) of the prior paths claimed directly in `folder`.

        With `indexable`, only those that a page outside every `excluded` folder claims."""
        if indexable is not None:
            within = _name_key(folder)
            return frozenset(
                leaf + ".md" for key, pages in self._reservations().items()
                for parent, _, leaf in (key.rpartition("/"),) if parent == within and any(map(indexable, pages))
            )
        if self._names is None:
            names: dict[str, set[str]] = {}
            for key in self._reservations():
                parent, _, leaf = key.rpartition("/")
                names.setdefault(parent, set()).add(leaf + ".md")
            self._names = {parent: frozenset(leaves) for parent, leaves in names.items()}
        return self._names.get(_name_key(folder), frozenset())

    def __bool__(self) -> bool:
        return bool(self._by_key)

    def claimants(self, key: str) -> tuple[str, ...]:
        """The pages, by current path, whose lineage or relayout rows claim the link key `key`.

        A link key is a vault-relative path without `.md`, as the resolver keys paths.
        """
        return self._by_key.get(key, ())

    def reserving(self, rel: str) -> tuple[str, ...]:
        """The pages that claim `rel` in any spelling of its name (`reservation_key`)."""
        return self._reservations().get(reservation_key(rel), ())

    def _reservations(self) -> dict[str, tuple[str, ...]]:
        if self._reserved is None:
            reserved: dict[str, list[str]] = {}
            # From the raw prior paths, through the one function that `reserving` looks up with: the `_by_key`
            # keys have lost one case-sensitive `.md` already, so a second strip made `X.md.md` reserve `X.md`.
            for prior, path, _stem in self._path_rows:
                reserved.setdefault(reservation_key(prior), []).append(path)
            self._reserved = {key: tuple(dict.fromkeys(value)) for key, value in reserved.items()}
        return self._reserved

    def priors_of(self, path: str) -> tuple[str, ...]:
        """The prior paths that the page at `path` claims."""
        if self._by_page is None:
            by_page: dict[str, list[str]] = {}
            for prior, page, _stem in self._rows:
                by_page.setdefault(page, []).append(prior)
            self._by_page = {page: tuple(priors) for page, priors in by_page.items()}
        return self._by_page.get(path, ())

    def stem_claimants(self, stem: str) -> tuple[str, ...]:
        """The pages that claim a prior path whose file name is `stem`."""
        return self._by_stem.get(stem, ())

    def merged_named(self, axis: str, key: str) -> tuple[str, ...]:
        """The pages that a page was merged into which a link's file name (`stem`) or title key (`title`) named,
        or which held the id `key` (`memory`).

        By `path` it answers for a page that stood at that link key: its file name's claim lists the path.
        """
        from . import memory_refs

        if axis == "memory":
            claims = self._merged.get(memory_refs.MEMORY_CLAIM + key, ())
        elif axis == "title":
            claims = self._merged.get(memory_refs.TITLE_CLAIM + key, ())
        else:
            claims = self._merged.get(memory_refs.STEM_CLAIM + memory_refs.prior_stem(key), ())
        return tuple(dict.fromkeys(
            page for page, paths in claims if axis != "path" or any(path.removesuffix(".md") == key for path in paths)
        ))

    def merged_in_group(self, key: str) -> dict[str, tuple[str, ...]]:
        """The paths that merged pages with the base name `key` (`obsidian_links.basename_key`) stood at, each
        with the pages that they were merged into."""
        from . import memory_refs

        found: dict[str, dict[str, None]] = {}
        for page, paths in self._merged.get(memory_refs.BASE_CLAIM + key, ()):
            for path in paths:
                found.setdefault(path, {})[page] = None
        return {path: tuple(pages) for path, pages in found.items()}

    def names_of(self, paths: Collection[str]) -> set[str]:
        """Each name by which a link reaches a page at one of `paths` through a claim (`memory_refs.claimed_names`)."""
        from . import memory_refs

        return {name for prior, path, stem in self._rows if path in paths for name in memory_refs.claimed_names(prior, stem)}

    def merged_ids(self) -> list[tuple[str, tuple[str, ...]]]:
        """The id of each page that was merged, with the paths at which it stood when it was."""
        from . import memory_refs

        return [
            (key.removeprefix(memory_refs.MEMORY_CLAIM), tuple(path for _page, paths in claims for path in paths))
            for key, claims in self._merged.items() if key.startswith(memory_refs.MEMORY_CLAIM)
        ]

    def ids_merged_into(self, path: str) -> tuple[str, ...]:
        """The id of each page that was merged into the page at `path`."""
        from . import memory_refs

        return tuple(
            prior.removeprefix(memory_refs.MEMORY_CLAIM) for prior, page, stem in self._rows
            if page == path and stem.startswith(memory_refs.CLAIM_MARK) and prior.startswith(memory_refs.MEMORY_CLAIM)
        )

    def merged_names(self) -> frozenset[str]:
        """Each file name and title key by which a link named a page that was merged."""
        from . import memory_refs

        prefixes = (memory_refs.STEM_CLAIM, memory_refs.TITLE_CLAIM)
        return frozenset(key.partition(":")[2] for key in self._merged if key.startswith(prefixes))

    def keeps(self, path: str) -> bool:
        """Whether another page was merged into the page at `path`."""
        if self._keepers is None:
            self._keepers = frozenset(page for claims in self._merged.values() for page, _paths in claims)
        return path in self._keepers

    def fact(self, path: str, address: str, fragment: str) -> str | None:
        """The fragment that names on the page at `path` the fact that `address#fragment` names (`fact_through_merge`)."""
        from . import memory_refs, page_lineage, vault

        if not fragment or not self.keeps(path):
            return fragment
        if path not in self._fronts:
            if self._connection is not None:
                pages = trusted_views.source(self._connection, "store_pages")
                row = self._connection.execute(f"SELECT body FROM {pages} WHERE path = ?", (path,)).fetchone()  # noqa: S608
                raw = None if row is None else bytes(row[0])
            else:
                raw = vault.served_page_bytes(self.root, path)
            self._fronts[path] = {} if raw is None else page_lineage.read_front_of_bytes(raw)[0]
        return memory_refs.fact_through_merge(path, self._fronts[path], address, fragment)

    def has_identity(self, path: str) -> bool:
        """Whether the page at `path` holds a well-formed `exomem_id`, from the identity index."""
        if path not in self._identified:

            def query(conn: sqlite3.Connection) -> object:
                identities = trusted_views.source(conn, "identities")
                return conn.execute(
                    f"SELECT 1 FROM {identities} WHERE path = ? AND status = 'valid'", (path,)  # noqa: S608
                ).fetchone()

            row = (
                query(self._connection)
                if self._connection is not None
                else _read(self.root, self._stored, query)
            )
            self._identified[path] = row is not None
        return self._identified[path]




def _rows(conn: sqlite3.Connection) -> list[tuple[object, object, object]]:
    prior_paths = trusted_views.source(conn, "prior_paths")
    return conn.execute(
        f"SELECT prior_path, path, prior_stem FROM {prior_paths} ORDER BY prior_path, path"  # noqa: S608
    ).fetchall()


def changed_priors(before: PriorClaims, after: PriorClaims, paths: Iterable[str]) -> set[str]:
    """The names claimed differently in `after` than in `before`, with each name a page at one of
    `paths` claims in either (`memory_refs.claimed_names`): a link by one of them may resolve anew."""
    from . import memory_refs

    pages = set(paths)
    before_rows, after_rows = set(before._rows), set(after._rows)
    moved = (before_rows ^ after_rows) | {row for row in before_rows | after_rows if row[1] in pages}
    return {name for prior, _path, stem in moved for name in memory_refs.claimed_names(prior, stem)}


def from_connection(vault_root: Path, conn: sqlite3.Connection) -> PriorClaims:
    """The claims that `conn`'s transaction holds, for a derivation inside that transaction.

    A store commit derives graph rows against the claims it is writing, not the last commit's.
    """
    rows = _rows(conn)
    return PriorClaims(vault_root, True, [(str(a), str(b), str(c)) for a, b, c in rows], conn)


def keyed_from_connection(
    vault_root: Path, conn: sqlite3.Connection, keys: Iterable[str], waiting: Iterable[tuple[str, str, str]] = (),
) -> PriorClaims:
    """`from_connection` with only the rows that claim one of the link keys `keys`, each read by its key.

    It answers `claimants` for those keys and `has_identity`, whatever number of paths the vault's pages left.
    `waiting` holds the rows of pages whose own rows wait to be derived.
    """
    # A lineage entry can omit the Markdown suffix, as in `claimants_for_keys`.
    priors = {prior for key in keys for prior in (key, f"{key}.md")}
    rows = conn.execute(
        f"SELECT p.prior_path, p.path, p.prior_stem FROM json_each(?) AS r "  # noqa: S608
        f"CROSS JOIN {trusted_views.source(conn, 'prior_paths')} AS p WHERE p.prior_path = r.value "
        "ORDER BY p.prior_path, p.path", (json.dumps(sorted(priors)),),
    ).fetchall()
    rows = [(str(a), str(b), str(c)) for a, b, c in rows]
    return PriorClaims(vault_root, True, [*rows, *(row for row in waiting if row[0] in priors)], conn)


def claimants_for_keys(
    vault_root: Path,
    keys: Iterable[str],
    visible: Callable[[set[str]], set[str]],
) -> dict[str, set[str]]:
    """Read two live, visible claimants per key at most, in bounded batches."""
    from . import memory_refs
    from .collection_store.connection import CollectionStoreError

    spellings = {key + ".md": key for key in keys}
    # Older lineage entries can omit the Markdown suffix. A key ending in .md names a doubled suffix.
    spellings.update((key, key) for key in tuple(spellings.values()) if not key.endswith(".md"))
    if not spellings:
        return {}

    def query(conn: sqlite3.Connection) -> dict[str, set[str]]:
        paths = trusted_views.source(conn, "prior_paths")
        if not conn.in_transaction:
            conn.execute("BEGIN")
        witnesses = {key: set() for key in spellings.values()}
        active = dict.fromkeys(sorted(spellings), "")
        while active:
            request_budget.checkpoint()
            window = dict(islice(active.items(), _CLAIMANT_BATCH))
            rows = conn.execute(  # noqa: S608 - the table is a trusted schema source.
                f"SELECT p.prior_path,p.path FROM json_each(?) r CROSS JOIN {paths} p "
                f"WHERE p.prior_path = json_extract(r.value, '$[0]') AND {memory_refs.PATH_ROWS} "
                f"AND p.path IN (SELECT w.path FROM {paths} w "
                "WHERE w.prior_path = json_extract(r.value, '$[0]') "
                "AND w.path > json_extract(r.value, '$[1]') ORDER BY w.path LIMIT ?) "
                "ORDER BY p.prior_path,p.path",
                (json.dumps(list(window.items())), _CLAIMANT_BATCH),
            ).fetchall()
            try:
                admitted = visible({path for _prior, path in rows}) if rows else set()
            except (sqlite3.Error, CollectionStoreError) as error:
                raise _AdmissionError from error
            grouped = {prior: [] for prior in window}
            for prior, path in rows:
                grouped[prior].append(path)
                found = witnesses[spellings[prior]]
                if path in admitted and len(found) < 2:
                    found.add(path)
            for prior in window:
                del active[prior]
            active.update({
                prior: max(batch)
                for prior, batch in grouped.items()
                if len(batch) == _CLAIMANT_BATCH and len(witnesses[spellings[prior]]) < 2
            })
        return witnesses

    stored, _ = _index_files(vault_root)
    try:
        return _read(vault_root, stored, query) or {}
    except _AdmissionError as error:
        raise error.__cause__ or error from None


_CACHE: dict[str, tuple[tuple[object, ...], PriorClaims]] = {}
_CACHE_LOCK = threading.Lock()


_MEMO_KEY = "prior_claims"


def current(vault_root: Path, *, newest: bool = False) -> PriorClaims:
    """The claims at the index's current state, read once until the index changes.

    A store request reads them once at its own revision, which the file token of the process
    cache cannot name. `newest` reads the newest commit instead.
    """
    from .vault_store import read

    root = Path(vault_root)
    stored, database = _index_files(root)
    memo = read.request_memo(root) if stored and not newest else None
    if memo is not None:
        claims = memo.get(_MEMO_KEY)
        if claims is None:
            rows = _read(root, True, _rows)
            claims = memo[_MEMO_KEY] = PriorClaims(
                root, True, [(str(a), str(b), str(c)) for a, b, c in rows or ()]
            )
        return claims
    # Taken before the read, so a commit that lands during it changes the token and forces a reread.
    token = (stored, *_signature(database))
    key = str(root)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None and cached[0] == token:
        return cached[1]
    rows = _read(root, stored, _rows, newest=True)
    claims = PriorClaims(root, stored, [(str(a), str(b), str(c)) for a, b, c in rows or ()])
    with _CACHE_LOCK:
        _CACHE[key] = (token, claims)
    return claims


def _live(vault_root: Path, rel: str) -> bool:
    from . import vault

    return vault.served_page_bytes(vault_root, rel) is not None


def reserved_claimants(
    vault_root: Path, rel: str, *, own: str | Iterable[str] | None = None, newest: bool = False
) -> tuple[str, ...]:
    """The live pages that claim `rel`, in any spelling of its name, as a prior path.

    None when `own` is one of them: `own` is the current path of a page that moves to `rel`, or of
    each page that one move carries, and a move back into their own lineage takes the path it left.
    A page in an `excluded` folder claims nothing, like one that is gone: the refusal would tell of it.
    """
    claimants = current(vault_root, newest=newest).reserving(rel)
    owned = {reservation_key(path) for path in ((own,) if isinstance(own, str) else own or ())}
    if not claimants or owned & {reservation_key(path) for path in claimants}:
        return ()
    return tuple(path for path in claimants if not access.refuse_if_excluded(vault_root, path) and _live(vault_root, path))


class ReservedPathError(ValueError):
    """A create or move names a path that a live page's lineage still claims."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def require_unreserved(
    vault_root: Path, rel: str, *, own: str | Iterable[str] | None = None, newest: bool = True
) -> None:
    """Refuse a write that would take `rel` while a live page claims it as a prior path.

    The reservation covers every spelling of `rel` that names the same file: case and Unicode
    form variants (`reservation_key`). A caller that may see a claimant hears which page holds
    the path. A caller that may see none gets the refusal that any unavailable target gets,
    which names no claimant, path or content.

    Under path-based scopes, admission refuses a create at a hidden page's current path before
    anything is disclosed. A create at its former path refuses here in one vault and succeeds in
    a twin vault without the claim. So the reservation does disclose something new: that a live page
    the writer cannot see once lived at that exact path, or a spelling variant of it, in a folder
    the writer can write to. It never says which page. The reservation stands for integrity:
    without it, the writer's page would win exact-path resolution and take the owner's old links.

    A commit reads the newest claims, because no commit guard rechecks a reservation made after
    its request began; a validation passes `newest=False` and reads its request's revision.
    """
    from .governance import egress

    claimants = reserved_claimants(vault_root, rel, own=own, newest=newest)
    if not claimants:
        return
    visible = egress.restricted_release_filter(vault_root)
    shown = [path for path in claimants if visible is None or visible(path)]
    if not shown:
        raise ReservedPathError("WRITE_REFUSED", "target is unavailable")
    raise ReservedPathError(
        "FILE_EXISTS",
        f"{rel} is reserved: {', '.join(shown)} moved from it and links to it still resolve there",
    )


def reserved_names(vault_root: Path, folder_rel: str) -> frozenset[str]:
    """The name keys (`reservation_key` plus `.md`) of claimed prior paths in `folder_rel`.

    `unique_path` folds these keys to NFKC, as it does a candidate's, before it compares them.
    """
    return current(vault_root).names_in(folder_rel, access.indexable_filter(vault_root)[1])


def issues(vault_root: Path) -> list[dict[str, object]]:
    """The audit's prior-path findings, from the derived index in one read.

    `prior_path_conflict`: two live pages claim one prior path, so its links stay unresolved.
    `reserved_path_occupied`: a page without a valid `exomem_id` sits at a claimed prior path;
    links to that path keep resolving to the claimant.
    `reserved_path_identified`: a page with a valid `exomem_id` sits at a claimed prior path,
    for example after a create raced the move or a sync brought the page in. Exact-path
    resolution sends the old links to that page, not to the claimant, so nothing else shows it.
    """
    from . import memory_refs

    root = Path(vault_root)
    stored, _database = _index_files(root)
    rows = _read(
        root,
        stored,
        lambda conn: conn.execute(
            f"SELECT p.prior_path, p.path, i.status FROM {trusted_views.source(conn, 'prior_paths')} p "  # noqa: S608
            f"LEFT JOIN {trusted_views.source(conn, 'identities')} i ON i.path = p.prior_path "
            # A page of an `excluded` folder claims nothing and occupies nothing.
            + (f"AND {kept} " if (kept := access.open_rows(conn, root, "i.path")) else "")
            + f"WHERE {memory_refs.PATH_ROWS} "
            + (f"AND {kept.replace('i.path', 'p.path')} " if kept else "")
            + "ORDER BY p.prior_path, p.path"
        ).fetchall(),
    ) or []
    claimants: dict[str, list[str]] = {}
    occupied: dict[str, str] = {}
    for prior, path, status in rows:
        claimants.setdefault(str(prior), []).append(str(path))
        if status is not None:
            occupied[str(prior)] = str(status)
    found: list[dict[str, object]] = []
    for prior, paths in claimants.items():
        if len(paths) > 1:
            found.append({"kind": "prior_path_conflict", "path": prior, "paths": paths})
        if prior in occupied:
            kind = "reserved_path_identified" if occupied[prior] == "valid" else "reserved_path_occupied"
            found.append({"kind": kind, "path": prior, "paths": paths})
    return found
