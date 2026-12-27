"""The record of removed Sources, and the checks that keep one from coming back.

OpenSpec remove-saved-source, D3 and D5. One store commit deletes a confirmed set of pages and originals and writes
a marker and its keys (``take_rows``, ``record``). The marker names the work that is left, which ``removal_work``
does after the commit. The keys are digests of what was removed, and every way into the store asks for them:

- the store commit (``admit``), for pages, binary records and imports;
- the record of a held outside edit and the importer (``returned_page``, ``returned_binary``);
- the migration into store mode, a pool hydration, a fetch of an address, and the search rows of a file that the
  store does not hold, through the same functions.

Each of them answers at once, with one read, in a store that holds no marker.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING, Any

from .. import kbdir, memory_refs, originals
from ..cli_ops import OpError
from ..collection_store import schema
from . import path_keys

if TYPE_CHECKING:
    from .removal_stays import Survey
    from .write import PagePut, StoreChange

MARKERS, KEYS = schema.REMOVAL_TABLES
#: A marker's two states, which the table's CHECK fixes: work is left, or none is.
PURGING, REMOVED = "purging", "removed"
#: What a key digests, which the table's CHECK fixes.
PATH, PAGE, ORIGINAL, ADDRESS, REFERENCE = "path", "page", "original", "address", "reference"

CODE_REMOVED = "SOURCE_REMOVED"
CODE_CHANGED = "REMOVAL_SET_CHANGED"
CODE_OPEN = "REMOVAL_LIFECYCLE_OPEN"


class SourceRemoved(OpError):
    """Content of a removed Source came from outside, or from a save or a job that began before the removal."""

    def __init__(self, path: str) -> None:
        super().__init__(
            CODE_REMOVED, f"{path}: this content belongs to a Source that the owner removed",
            "Nothing was saved. Save it again if it is wanted: a new save makes a new Source.",
        )


@dataclass(frozen=True, slots=True)
class Confirmed:
    """The set that the owner confirmed, as the store held it when it was shown.

    ``pages`` and ``originals`` map each path to the hash of its stored bytes. ``rewrites`` are the pages that stay and
    lose copied text; their expected revisions are in ``expect``. ``addresses`` are the saved addresses, none when the
    Source itself stays. ``citing`` holds the citing pages' IDs and the path digests of the pages that they cite.
    ``parts`` are page files of the set that the store does not hold, with their hash and memory id: the further parts
    of a long text lie in a dot folder, which no store page can.
    """

    reference: str | None
    pages: Mapping[str, str]
    originals: Mapping[str, str] = field(default_factory=dict)
    addresses: tuple[str, ...] = ()
    rewrites: tuple[PagePut, ...] = ()
    expect: Mapping[str, Any] = field(default_factory=dict)
    citing: tuple[tuple[str, tuple[str, ...]], ...] = ()
    parts: Mapping[str, tuple[str, str | None]] = field(default_factory=dict)

    def content(self) -> tuple:
        """What the owner confirmed: the set that goes, and the pages that lose copied text."""
        parts = {path: sha256 for path, (sha256, _) in self.parts.items()}
        return {**self.pages, **parts}, dict(self.originals), {put.rel: put.body for put in self.rewrites}


@dataclass(frozen=True, slots=True)
class Member:
    """The removal member of a store change: the confirmed set, what stays of it, and how the commit reads the set
    again."""

    confirmed: Confirmed
    survey: Survey
    reread: Callable[[Connection], Confirmed] | None = None


@dataclass(frozen=True, slots=True)
class Marker:
    id: int
    reference: str | None
    removed_at: float
    revision: int
    state: str
    returned: bool
    work: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _Accepted:
    at: float
    address: str | None


_ACCEPTED: ContextVar[_Accepted | None] = ContextVar("evermatter_accepted", default=None)


@contextmanager
def accepted(at: float, *, address: str | None = None) -> Iterator[None]:
    """Run work that the service accepted at ``at`` (epoch seconds), for the saved ``address`` when it has one.

    The store commit compares that time with each removal. A request's work reaches the store thread in its caller's
    context, so the time follows a replayed save, a job and an import without an argument on every writer between.
    """
    token = _ACCEPTED.set(_Accepted(at, address))
    try:
        yield
    finally:
        _ACCEPTED.reset(token)


def accepted_at(now: float) -> float:
    """When the running work was accepted: the start of the job or replay around it, or ``now``."""
    work = _ACCEPTED.get()
    return now if work is None else min(now, work.at)


def ensure(raw: sqlite3.Connection) -> None:
    """Create the marker and key tables when absent. They are not a revision of the store's schema."""
    for statement in schema.STORE_REMOVALS:
        raw.execute(statement)


def present(conn: Connection) -> bool:
    """Whether the store holds a marker. A store that no writer of this release has opened has no table."""
    try:
        # Every id is above 0. The bound makes this a lookup by key, which a store-mode reader has to show for each read.
        return conn.execute(f"SELECT 1 FROM {MARKERS} WHERE id > 0 LIMIT 1").fetchone() is not None  # noqa: S608 - a fixed name
    except sqlite3.OperationalError:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (MARKERS,)).fetchone():
            raise
        return False


def carry(live: Connection, staged: Connection) -> None:
    """Copy the markers and the keys into a migration's staged store, whose load and derivations ask them.

    The install never copies them back: the live file kept its own through file mode.
    """
    ensure(staged)
    if not present(live):
        return
    for table, columns in ((MARKERS, _COLUMNS), (KEYS, "kind, digest, removal")):
        marks = ", ".join("?" * len(columns.split(",")))
        staged.executemany(
            f"INSERT INTO {table}({columns}) VALUES ({marks})",  # noqa: S608 - fixed names
            live.execute(f"SELECT {columns} FROM {table}"),  # noqa: S608 - fixed names
        )


# ---------------------------------------------------------------------------------------------------- keys


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def path_digest(rel: str) -> str:
    return digest(path_keys.key(rel))


def names_of(rel: str, identity: str | None) -> list[str]:
    """The digests of the names that lead to a removed page or file: its path, its file name and its memory id."""
    own = reference_digest(identity)
    return [path_digest(rel), path_digest(rel.rpartition("/")[2]), *([own] if own else ())]


def reference_digests(reference: str) -> tuple[str, ...]:
    """The digest of the memory id that a memory reference names."""
    own = reference_digest(reference.rpartition("/")[2])
    return (own,) if own else ()


def reference_digest(identity: str | None) -> str | None:
    normalized = memory_refs.normalize_id(identity) if identity else None
    return None if normalized is None else digest(normalized)


def _identity(fields: Mapping[str, Any]) -> str | None:
    return memory_refs.read_identity(fields).id


def _address(fields: Mapping[str, Any]) -> str | None:
    from ..duplicates import canonical_url

    url = fields.get("url")
    return canonical_url(url) if isinstance(url, str) else None


def _fields(body: bytes) -> dict[str, Any]:
    from .write import frontmatter_json

    raw = frontmatter_json(body)
    return json.loads(raw) if raw else {}


def _matches(conn: Connection, wanted: Iterable[tuple[str, str]]) -> dict[tuple[str, str], float]:
    """The keys among ``wanted`` (kind and digest) that a removal holds, with the time of the latest one."""
    pairs = list(dict.fromkeys(wanted))
    if not pairs:
        return {}
    return {
        (kind, key): at
        for kind, key, at in conn.execute(
            f"SELECT k.kind, k.digest, MAX(m.removed_at) FROM json_each(?) j "  # noqa: S608 - fixed names
            f"CROSS JOIN {KEYS} k ON k.kind = j.value->>0 AND k.digest = j.value->>1 "
            f"JOIN {MARKERS} m ON m.id = k.removal GROUP BY k.kind, k.digest",
            (json.dumps(pairs),),
        )
    }


def _import_key(sha256: str) -> str:
    # A new save can retire an outside-file key without reopening an older import.
    return digest(f"staged-import:{sha256}")


def refused_imports(conn: Connection, *, began: float, digests: Iterable[str]) -> set[str]:
    """The staged payloads removed since this import began."""
    keys = {_import_key(sha256): sha256 for sha256 in digests}
    found = _matches(conn, ((PAGE, key) for key in keys))
    return {keys[key] for (_, key), removed_at in found.items() if removed_at >= began}


def returned_page(conn: Connection, rel: str, body: bytes, *, sha256: str | None = None) -> bool:
    """Whether these bytes at ``rel`` are a page of a removed Source.

    They match by bytes, or by the removed page's own reference inside, at any path and whatever else changed in them.
    A new save has a new reference, so another file at the same path is an ordinary file. An edit of a page that the
    store holds brings nothing back, so there only the bytes count.
    """
    from ..governance import trusted_views

    if not present(conn):
        return False
    found = _matches(conn, _page_keys(body, sha256 or hashlib.sha256(body).hexdigest()))
    return any(kind == PAGE for kind, _ in found) or bool(found) and conn.execute(
        f"SELECT 1 FROM {trusted_views.source(conn, 'store_pages')} WHERE path = ?", (rel,)  # noqa: S608 - a trusted name
    ).fetchone() is None


def _page_keys(body: bytes | None, sha256: str) -> list[tuple[str, str]]:
    own = reference_digest(_identity(_fields(body))) if body else None
    return [(PAGE, sha256), *([(REFERENCE, own)] if own else ())]


def file_keys(rel: str, sha256: str, body: bytes | None) -> list[tuple[str, str]]:
    """Each key that a file on the disk can match."""
    return [*_page_keys(body, sha256), (ORIGINAL, sha256), (PATH, path_digest(rel))]


def returned_binary(conn: Connection, sha256: str) -> bool:
    """Whether these are the bytes of an original that a removal deleted."""
    return present(conn) and (ORIGINAL, sha256) in _matches(conn, ((ORIGINAL, sha256),))


def returned_file(conn: Connection, rel: str, sha256: str, body: bytes | None) -> bool:
    """Whether a file on the disk is a removed Source's. ``body`` is None for an original, and for a page that is too
    large to read, which only its bytes can name."""
    from . import ownership

    source = ownership.relation_source(rel)
    if source is not None:
        # A relations file names its page by path alone, so it is the removed page's while no new page is there.
        return vacated(conn, source)
    if ownership.classify(rel) is ownership.Ownership.BINARY:
        return returned_binary(conn, sha256)
    return returned_page(conn, rel, body or b"", sha256=sha256)


def vacated(conn: Connection, rel: str) -> bool:
    """Whether a removal took the file at ``rel`` away and the store holds no new one there."""
    key = (PATH, path_digest(rel))
    return present(conn) and key in _matches(conn, (key,)) and not conn.execute(
        "SELECT 1 FROM store_pages WHERE path = ?1 UNION ALL SELECT 1 FROM store_binaries WHERE path = ?1", (rel,)
    ).fetchone()


@contextmanager
def reader(root: Path) -> Iterator[Connection | None]:
    """A read of the store from any thread, or None where files are the vault's truth."""
    from ..collection_store import connection
    from . import mode

    if not mode.store_mode_for_reads(root):
        yield None
        return
    with connection.store_reader(connection.store_path(root)) as conn:
        yield conn


def address_gone(root: Path, address: str, at: float) -> bool:
    """Whether the Source of ``address`` was removed at or after ``at``: a fetch that began before that stops."""
    key = (ADDRESS, digest(address))
    with reader(root) as conn:
        return conn is not None and present(conn) and _matches(conn, (key,)).get(key, -1.0) >= at


def original_gone(root: Path, sha256: str) -> bool:
    """Whether a removal deleted the original with these bytes: a replica does not bring it back."""
    with reader(root) as conn:
        return conn is not None and returned_binary(conn, sha256)


def note_returned(conn: Connection, keys: list[tuple[str, str]]) -> None:
    """Record on each marker that one of a file's ``keys`` matches (``file_keys``) that a file returned. The marker
    never holds the file's path."""
    conn.execute(
        f"UPDATE {MARKERS} SET returned = 1 WHERE returned = 0 AND id IN ("  # noqa: S608 - fixed names
        f"SELECT removal FROM {KEYS} WHERE (kind, digest) IN (SELECT value->>0, value->>1 FROM json_each(?)))",
        (json.dumps(keys),),
    )


def retire(conn: Connection, keys: Iterable[tuple[str, str]]) -> None:
    """Drop keys: the owner saved the same thing again, or kept a returned file as new."""
    conn.execute(
        f"DELETE FROM {KEYS} WHERE (kind, digest) IN "  # noqa: S608 - a fixed name
        "(SELECT value->>0, value->>1 FROM json_each(?))",
        (json.dumps(list(dict.fromkeys(keys))),),
    )


# ---------------------------------------------------------------------------------------------------- the store commit


def admit(tx: Connection, change: StoreChange) -> None:
    """Refuse content of a removed Source in ``change``, or retire the keys that a new save matches.

    Content from outside and from a migration is refused whatever its age. A governed save is refused only when the
    service accepted it before the removal (``accepted``); a later one is the owner's change of mind.
    """
    from .write import Origin

    if change.removal is not None or not (change.puts or change.binaries or _ACCEPTED.get()) or not present(tx):
        return
    if change.origin is not Origin.GOVERNED:
        for put in change.puts:
            if returned_page(tx, put.rel, put.body):
                raise SourceRemoved(put.rel)
        for record in change.binaries:
            if returned_binary(tx, record.sha256):
                raise SourceRemoved(record.rel)
        return
    work = _ACCEPTED.get()
    stored = path_keys.held(tx, (put.rel for put in change.puts))
    named: dict[tuple[str, str], str] = {}
    for put in change.puts:
        named.setdefault((PATH, path_digest(put.rel)), put.rel)
        named.setdefault((PAGE, hashlib.sha256(put.body).hexdigest()), put.rel)
        if put.rel in stored:
            continue  # an edit of a page that the store holds is no new save of its address or its original
        fields = _fields(put.body)
        if (address := _address(fields)) is not None:
            named.setdefault((ADDRESS, digest(address)), put.rel)
        # An import writes the original's file itself, and its record comes later. Only the page names it here.
        if (original := originals.binary_binding(fields)) is not None:
            named.setdefault((ORIGINAL, original.sha256), put.rel)
    for record in change.binaries:
        named.setdefault((ORIGINAL, record.sha256), record.rel)
        named.setdefault((PATH, path_digest(record.rel)), record.rel)
    if work is not None and work.address is not None:
        named.setdefault((ADDRESS, digest(work.address)), next(iter(change.paths), work.address))
    found = _matches(tx, named)
    if work is not None:
        for key, at in found.items():
            if at >= work.at:
                raise SourceRemoved(named[key])
    if found:
        retire(tx, found)


@dataclass(frozen=True, slots=True)
class Taken:
    """What the commit read about the set before it deleted the rows."""

    keys: tuple[tuple[str, str], ...]
    #: The path, the stored hash and the memory id of each page, and the path and hash of each original.
    pages: tuple[tuple[str, str, str | None], ...]
    originals: tuple[tuple[str, str], ...]
    #: The pages that stay and had a relationship to the set, whose projected files lose its line.
    related: tuple[str, ...]
    #: The pages that stay and link to the set by an earlier path, which no row names after the commit.
    linking: tuple[str, ...]
    #: The projected relations files of the removed pages, which an ordinary delete leaves on the disk.
    relations: tuple[str, ...]
    #: The paths that the removed pages had before a move. The activity log still names them.
    earlier: tuple[str, ...]
    #: The copies in media stores that the removed pages name: the store, the object and the original's digest.
    copies: tuple[tuple[str, ...], ...]
    #: The digests of the texts and originals, and of the external identities, that a waiting save would bring again.
    payloads: tuple[str, ...]
    captures: tuple[str, ...]


def take_rows(tx: Connection, member: Member) -> Taken:
    """Read the set again, then delete the rows that an ordinary delete keeps for a page that may come back.

    Each statement clears one table for the whole set, so their number does not grow with its units or links.
    """
    from .. import vault, write_intake_removal
    from ..governance import trusted_views
    from . import relationship_files, removal_replicas

    confirmed = member.confirmed
    if member.reread is not None:
        if member.reread(tx).content() != confirmed.content():
            raise OpError(CODE_CHANGED, "the set changed after it was shown", "Show the new set and confirm it again.")
    removed = {*confirmed.pages, *confirmed.parts}
    paths = json.dumps(sorted(removed))
    files = json.dumps(sorted({*removed, *confirmed.originals}))
    tables = {name for (name,) in tx.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    copies: list[tuple[str, ...]] = []
    payloads: list[str | None] = []
    captures: list[str | None] = []
    pages, keys = [], [(PATH, path_digest(rel)) for rel in (*confirmed.parts, *confirmed.originals)]
    # A link in a page that cites the Source can name it by its file name alone (`find`).
    keys.extend((PATH, name) for rel in confirmed.pages for name in names_of(rel, None))
    for rel, sha256, fields, on_disk, body in tx.execute(
        "SELECT p.path, p.sha256, p.frontmatter_json, m.sha256, p.body FROM json_each(?) j "
        "CROSS JOIN store_pages p ON p.path = j.value LEFT JOIN store_manifest m ON m.path = p.path", (paths,),
    ).fetchall():
        payload = write_intake_removal.payload(rel, bytes(body))
        payloads.append(payload.sha256 if payload else None)
        fields = json.loads(fields) if fields else {}
        copies.extend(removal_replicas.copies_named(fields, confirmed.originals))
        captures.append(write_intake_removal.capture_digest(fields.get("source_identity")))
        pages.append((rel, sha256, _identity(fields)))
        # The file holds the page with its relations block, so its bytes return under their own hash.
        keys.extend((PAGE, value) for value in {sha256, on_disk} - {None})
    for rel, (sha256, identity) in confirmed.parts.items():
        pages.append((rel, sha256, identity))
        keys.append((PAGE, sha256))
    keys.extend((REFERENCE, own) for *_, identity in pages if (own := reference_digest(identity)) is not None)
    keys.extend(
        (ADDRESS, digest(address))
        for url in confirmed.addresses if (address := _address({"url": url})) is not None
    )

    related = related_pages(tx, confirmed.pages)
    linking: tuple[str, ...] = ()
    priors: list[str] = []
    if "prior_paths" in tables:
        priors = [path for (path,) in tx.execute(
            f"SELECT DISTINCT prior_path FROM {trusted_views.source(tx, 'prior_paths')} "  # noqa: S608
            "WHERE path IN (SELECT value FROM json_each(?))", (paths,),
        )]
        if priors:
            # The derivation finds these pages through the earlier paths, which this commit deletes.
            linking = tuple(sorted({
                link.path for links in vault.store_inbound_wikilinks(tx, priors).values() for link in links
            } - set(confirmed.pages)))
    statements = [
        ("store_relationship_history",
         f"relationship_id IN ({_EDGES}) OR successor_id IN ({_EDGES})"),
        ("store_relationships", f"id IN ({_EDGES})"),
        ("store_unit_aliases", f"unit_id IN ({_UNITS})"),
        ("store_unit_ids", "parent_path IN (SELECT value FROM json_each(?1))"),
        ("store_unit_block_names", "path IN (SELECT value FROM json_each(?1))"),
        ("store_unit_block_conflicts", "path IN (SELECT value FROM json_each(?1))"),
        ("store_unit_referrer_reviews",
         "source_path IN (SELECT value FROM json_each(?1)) OR target_path IN (SELECT value FROM json_each(?1))"),
        ("identities", "path IN (SELECT value FROM json_each(?1))"),
        ("prior_paths", "path IN (SELECT value FROM json_each(?1))"),
    ]
    if "store_unit_anchor_requests" in tables:
        refs = json.dumps([
            prefix for _, _, identity in pages if identity is not None for prefix in _unit_prefixes(identity)
        ])
        tx.execute(
            "DELETE FROM store_unit_anchor_requests WHERE rowid IN (SELECT r.rowid FROM json_each(?) j "
            "CROSS JOIN store_unit_anchor_requests r ON r.unit_ref >= j.value AND r.unit_ref < j.value || ?)",
            (refs, "\U0010ffff"),
        )
    for table, where in statements:
        if table in tables:
            tx.execute(f"DELETE FROM {table} WHERE {where}", (paths,))  # noqa: S608 - a closed set of table names
    tx.execute("DELETE FROM store_held WHERE path IN (SELECT value FROM json_each(?))", (files,))
    relations = tuple(path for (path,) in tx.execute(
        "SELECT path FROM store_manifest WHERE path IN (SELECT value FROM json_each(?))",
        (json.dumps([relationship_files.path_for(rel) for rel in confirmed.pages]),),
    ))
    return Taken(tuple(keys), tuple(pages), tuple(confirmed.originals.items()), related, linking, relations,
                 tuple(priors), tuple(dict.fromkeys(copies)), tuple(filter(None, dict.fromkeys(payloads))),
                 tuple(filter(None, dict.fromkeys(captures))))


#: The units of a set of pages, and the relationships that name one of them. The set is the first parameter.
_UNITS = "SELECT id FROM store_unit_ids WHERE parent_path IN (SELECT value FROM json_each(?1))"
_EDGES = (
    f"SELECT id FROM store_relationships WHERE source_unit_id IN ({_UNITS}) OR target_unit_id IN ({_UNITS}) "  # noqa: S608
    "OR target_page_path IN (SELECT value FROM json_each(?1))"
)


def related_pages(conn: Connection, pages: Iterable[str], *, incoming: bool = False) -> tuple[str, ...]:
    """The pages outside ``pages`` that have a relationship to one of them, or with ``incoming`` those that state it."""
    return tuple(sorted({path for path, _ in related_page_pairs(conn, pages, incoming=incoming)}))


def related_page_pairs(conn: Connection, pages: Iterable[str], *, incoming: bool = False) -> tuple[tuple[str, str], ...]:
    """Each retained page and the removed page that its relationship is about."""
    from ..governance import trusted_views
    from . import relationships

    units, edges = relationships.unit_source(conn), relationships.edge_source(conn)
    ends, targets = ("r.source_unit_id", "t.parent_path, r.target_page_path") if incoming else (
        "r.source_unit_id, r.target_unit_id", "s.parent_path, t.parent_path, r.target_page_path")
    return tuple(conn.execute(
        "WITH going AS (SELECT value FROM json_each(?)), "  # noqa: S608 - trusted source names
        f"own AS (SELECT id, parent_path FROM {units} WHERE parent_path IN going) "
        f"SELECT DISTINCT u.parent_path, g.value FROM {edges} r JOIN {units} u ON u.id IN ({ends}) "
        "LEFT JOIN own s ON s.id = r.source_unit_id LEFT JOIN own t ON t.id = r.target_unit_id "
        f"JOIN json_each(json_array({targets})) g "
        "WHERE r.retired_revision IS NULL AND g.value IN going AND u.parent_path NOT IN going "
        f"AND u.parent_path IN (SELECT path FROM {trusted_views.source(conn, 'store_pages')})",
        (json.dumps(sorted(pages)),),
    ))


def filing(conn: Connection, digests: Iterable[str]) -> dict[str, list[str]]:
    """What files each original among ``digests`` that the store still files: its pages first, then its own record.

    The store's own pages and records decide: the derived media ledger can answer "unknown". An original that lives in
    the pool, or that was evicted, has no record of its own, so the page that names its digest is its only filing.
    """
    from ..governance import trusted_views

    pages = trusted_views.source(conn, "store_pages")
    wanted = json.dumps(sorted(set(digests)))
    named = " UNION ".join(
        f"SELECT {expr} AS sha256, 0 AS own, path FROM {pages} "  # noqa: S608 - fixed expressions and names
        f"WHERE {expr} IN (SELECT value FROM json_each(?1))" for _, expr in schema.STORE_ORIGINAL_DIGESTS
    )
    record = " UNION SELECT sha256, 1, path FROM store_binaries WHERE sha256 IN (SELECT value FROM json_each(?1))"
    found: dict[str, list[str]] = {}
    for sha256, _, path in conn.execute(f"{named}{record} ORDER BY own, path", (wanted,)):  # noqa: S608
        found.setdefault(sha256, []).append(path)
    return found


def _unit_prefixes(identity: str) -> tuple[str, ...]:
    from .. import context_refs

    reference = memory_refs.memory_ref(identity)
    return tuple({f"{reference}#", f"{context_refs.stored(reference)}#"})


def record(tx: Connection, member: Member, taken: Taken, revision: int) -> int:
    """Write the marker, its work and its keys, after the commit has deleted the set's records."""
    from . import removal_replicas, removal_stays

    confirmed, survey = member.confirmed, member.survey
    stays = [*removal_stays.in_store(tx, survey.files, survey.identities, replicas=survey.replicas), *survey.disk]
    shared = {entry["at"] for entry in stays if entry["kind"] == removal_stays.SHARED}
    inherited = removal_replicas.last_filing(tx, (sha256 for _, sha256 in survey.files if sha256 not in shared))
    tracked = {tuple(entry["at"]) for entry in stays if entry["kind"] == removal_stays.REPLICA}
    stays.extend(removal_replicas.stay(copy, removal_replicas.WAITING)
                 for copy in inherited if tuple(copy[:2]) not in tracked)
    copies = dict.fromkeys((*taken.copies, *(tuple(copy) for copy in inherited)))
    work = {
        "pages": [list(page) for page in taken.pages],
        "originals": [list(original) for original in taken.originals],
        "rewritten": [put.rel for put in confirmed.rewrites],
        "related": list(taken.related),
        "earlier": list(taken.earlier),
        "copies": [list(copy) for copy in copies],
        "citing": list(confirmed.citing),
        # A later save retires the keys below, so the work on waiting saves, uploads and links has its own list.
        "addresses": [value for kind, value in taken.keys if kind == ADDRESS],
        "payloads": list(taken.payloads),
        "captures": list(taken.captures),
        "contents": dict(survey.contents),
        "stays": stays,
        "where": dict(survey.where),
        "places": {},
    }
    cursor = tx.execute(
        f"INSERT INTO {MARKERS}(reference, removed_at, revision, state, work) "  # noqa: S608 - a fixed name
        "VALUES (?, ?, ?, ?, ?)",
        (confirmed.reference, time.time(), revision, PURGING, json.dumps(work, separators=(",", ":"))),
    )
    marker = cursor.lastrowid
    assert marker is not None
    keys = [
        *taken.keys,
        *((ORIGINAL, value) for value in sorted({sha256 for _, sha256 in taken.originals} - shared)),
        *((PAGE, _import_key(value)) for value in survey.contents),
    ]
    tx.executemany(
        f"INSERT OR IGNORE INTO {KEYS}(kind, digest, removal) VALUES (?, ?, ?)",  # noqa: S608 - a fixed name
        [(kind, key, marker) for kind, key in keys],
    )
    return marker


# ---------------------------------------------------------------------------------------------------- the marker


def _marker(row: tuple) -> Marker:
    return Marker(*row[:5], bool(row[5]), json.loads(row[6]))


_COLUMNS = "id, reference, removed_at, revision, state, returned, work"


def markers(conn: Connection, *, state: str | None = None) -> list[Marker]:
    """The markers, oldest first, or those in one state."""
    if not present(conn):
        return []
    where, values = ("", ()) if state is None else (" WHERE state = ?", (state,))
    return [_marker(row) for row in conn.execute(
        f"SELECT {_COLUMNS} FROM {MARKERS}{where} ORDER BY id", values,  # noqa: S608 - fixed names
    )]


def find(conn: Connection, named: str, *, closed: frozenset[str] | None = frozenset()) -> Marker | None:
    """The latest removal of the page that ``named`` led to: a memory reference, a path, or what a link holds.

    With ``closed`` (``removal_stays.closed_now``), a page that lay in a folder that is closed now is no answer.
    """
    from .removal_stays import seen

    if not present(conn):
        return None
    target = named.strip().removeprefix("[[").removesuffix("]]").partition("|")[0].partition("#")[0].strip()
    if (own := reference_digest(target.rpartition("/")[2])) is not None:
        kind, digests = REFERENCE, {own}
    else:
        paths = (target, f"{target}.md")
        kind, digests = PATH, {path_digest(rel) for path in paths for rel in (path, kbdir.managed_join(path))}
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM {MARKERS} WHERE id IN (SELECT removal FROM {KEYS} "  # noqa: S608 - fixed names
        "WHERE kind = ? AND digest IN (SELECT value FROM json_each(?))) ORDER BY id DESC",
        (kind, json.dumps(sorted(digests))),
    )
    return next((marker for marker in map(_marker, rows) if seen(marker.work["where"], digests, closed)), None)


def latest(conn: Connection) -> int:
    """The id of the latest removal, or 0. An index writer compares it around its read (``sidecar_store.indexing``)."""
    if not present(conn):
        return 0
    return conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {MARKERS}").fetchone()[0]  # noqa: S608 - a fixed name


# ---------------------------------------------------------------------------------------------------- the removal


def remove(
    root: Path, confirmed: Confirmed, *, reread: Callable[[Connection], Confirmed] | None = None,
) -> int:
    """Remove the confirmed set in one commit and return the marker's id. The service finishes the rest by itself.

    ``reread`` reads the set again inside the commit. The commit refuses with ``REMOVAL_SET_CHANGED`` when it differs,
    and when a page or an original no longer holds the confirmed bytes. While a governed deletion or recovery is open on
    one of the paths it refuses with ``REMOVAL_LIFECYCLE_OPEN``. A refusal changes nothing.
    """
    from ..collection_store import preview
    from ..governance import lifecycle
    from . import media, removal_stays, write

    root = Path(root).resolve()
    # Before the commit and outside the store thread, because it reads files.
    with reader(root) as conn:
        survey = None if conn is None else removal_stays.survey(root, conn, confirmed)

    def work() -> int:
        writer = preview.bound_writer(root)
        if writer is None or survey is None:
            raise OpError("VAULT_STORE_NOT_ACTIVE", "a Source can be removed only where the service runs the vault store")
        # The lifecycle holds the vault boundary while it opens a transition, and this work holds it too.
        if lifecycle.open_on(root, (*confirmed.pages, *confirmed.parts, *confirmed.originals)):
            raise OpError(
                CODE_OPEN, "a deletion or a recovery of one of these pages has not finished",
                "Nothing was removed. Confirm again once it has finished.",
            )
        recorded = {rel: sha256 for rel, sha256 in confirmed.originals.items() if writer.connection.execute(
            "SELECT 1 FROM store_binaries WHERE path = ?", (rel,)).fetchone()}
        change = write.StoreChange(
            write.Origin.GOVERNED, "source removal",
            puts=confirmed.rewrites,
            deletes=tuple(write.PageDelete(rel) for rel in confirmed.pages),
            # The keys of this commit keep the file's text out of the rows, and a step deletes the file.
            refresh=tuple(confirmed.parts),
            binary_deletes=tuple(write.BinaryDelete(rel) for rel in recorded),
            expect={
                **confirmed.expect,
                **{rel: write.Expect(sha256=sha256)
                   for rel, sha256 in (*confirmed.pages.items(), *recorded.items())},
            },
            removal=Member(confirmed, survey, reread),
        )
        try:
            write.commit(writer, change)
        except write.StoreConflict as conflict:
            # Without the conflict's own reason: it can tell of a page in a folder that the access file closes.
            raise OpError(CODE_CHANGED, "the set changed after it was shown",
                          "Show the new set and confirm it again.") from conflict
        return latest(writer.connection)

    return media.holding_boundary(root, "source_removal", work, lambda: _guard(root))


def _guard(root: Path):
    from ..writer_lease import active_manager

    return active_manager().mutation_guard(root, operation="source_removal")


# ---------------------------------------------------------------------------------------------------- a file that returned


@dataclass(frozen=True, slots=True)
class Returned:
    """A removed Source's file that is on the disk again. The store holds none of it."""

    path: str
    sha256: str


def returned_files(root: Path) -> list[Returned]:
    """The files of removed Sources that are on the disk now, for the owner to delete or to keep.

    A marker never holds their paths, so this walks the files that the store does not hold, and only while a marker
    records that a file returned.
    """
    from .. import held_fs, lexstore, recall_policy, vault
    from . import ownership, projector

    root = Path(root)
    with reader(root) as conn:
        if conn is None or not any(marker.returned for marker in markers(conn)):
            return []
        # A file whose deletion is still queued has not returned: it has not gone yet.
        held = {path for (path,) in conn.execute(
            "SELECT path FROM store_pages UNION ALL SELECT path FROM store_binaries "
            "UNION ALL SELECT path FROM store_projection_queue"
        )}
    owned = [file.rel for file in ownership.iter_owned(root, include_relations=True)]
    with recall_policy.held_pass(root):
        unowned = [vault.relative_posix(path, root) for path in lexstore.corpus_paths(root)]
    found = []
    with held_fs.acquire(projector.anchor(root)).require() as filesystem:
        for rel in dict.fromkeys((*owned, *unowned)):
            if rel in held:
                continue
            disk = projector.observe(filesystem, rel, keep_body=True)
            with reader(root) as conn:
                if disk is not None and conn is not None and returned_file(conn, rel, disk.sha256, disk.body):
                    found.append(Returned(rel, disk.sha256))
    return found


def delete_returned(root: Path, file: Returned) -> None:
    """The owner's choice to delete a returned file, while it still holds the bytes that were shown."""
    from .. import held_fs
    from . import media, projector

    root = Path(root).resolve()

    def work() -> None:
        with held_fs.acquire(projector.anchor(root)).require() as filesystem:
            projector.unlink_exact(filesystem, file.path, _shown(root, filesystem, file))

    media.holding_boundary(root, "source_removal", work, lambda: _guard(root))
    _forget_return(root)


def keep_returned(root: Path, file: Returned) -> None:
    """The owner's choice to keep a returned file as a new Source.

    The page gets a new identity, so that an old reference still answers that its Source was removed.
    """
    from .. import held_fs
    from ..collection_store import preview
    from . import media, ownership, projector, write

    root = Path(root).resolve()

    def work() -> None:
        writer = preview.bound_writer(root)
        assert writer is not None
        with held_fs.acquire(projector.anchor(root)).require() as filesystem:
            disk = _shown(root, filesystem, file)
        kind = ownership.classify(file.path)
        if kind is ownership.Ownership.PAGE:
            assert disk.body is not None
            put, seen = write.outside_page(writer.connection, file.path, disk.body, disk.sha256, disk.mtime_ns)
            if (body := _with_new_identity(put.body)) != put.body:
                put = write.PagePut(file.path, body)
                seen = (write.FileSeen(file.path, disk.sha256, disk.size, disk.mtime_ns),)
            change = write.StoreChange(write.Origin.GOVERNED, "kept a returned file", puts=(put,), files_seen=seen,
                                       expect={file.path: write.Expect(absent=True)})
        elif kind is ownership.Ownership.BINARY:
            change = write.StoreChange(
                write.Origin.GOVERNED, "kept a returned file", expect={file.path: write.Expect(absent=True)},
                binaries=(write.BinaryRecord(file.path, disk.sha256, disk.size),),
            )
        else:
            # The store does not own the path: the file only becomes searchable again.
            if disk.body is not None and (body := _with_new_identity(disk.body)) != disk.body:
                with held_fs.acquire(projector.anchor(root)).require() as filesystem:
                    projector.replace_exact(filesystem, file.path, body, disk)
            change = write.StoreChange(write.Origin.GOVERNED, "kept a returned file", refresh=(file.path,))
            with writer.handle.transaction(collection_free=True) as tx:
                retire(tx, ((PAGE, disk.sha256),))
        write.commit(writer, change)

    media.holding_boundary(root, "source_removal", work, lambda: _guard(root))
    _forget_return(root)


def _with_new_identity(body: bytes) -> bytes:
    """A returned page under a new memory id, which every mention of the page inside itself follows."""
    old = _identity(_fields(body))
    return body if old is None else body.replace(old.encode(), memory_refs.new_id().encode())


def _shown(root: Path, filesystem, file: Returned):
    """The file as it was shown to the owner, or a refusal when it changed since or is no removed Source's."""
    from . import projector

    disk = projector.observe(filesystem, file.path, keep_body=True)
    with reader(root) as conn:
        if disk is None or conn is None or disk.sha256 != file.sha256 or not returned_file(
            conn, file.path, disk.sha256, disk.body
        ):
            raise OpError(CODE_CHANGED, f"{file.path}: the file changed after it was shown", "Look at it again.")
    return disk


def _forget_return(root: Path) -> None:
    """Clear the record of a return once no returned file is left. The importer's next sweep sets it again if one is."""
    from ..collection_store import preview
    from . import media

    if returned_files(root):
        return

    def work() -> None:
        writer = preview.bound_writer(root)
        assert writer is not None
        with writer.handle.transaction(collection_free=True) as tx:
            tx.execute(f"UPDATE {MARKERS} SET returned = 0 WHERE returned = 1")  # noqa: S608 - a fixed name

    media.holding_boundary(root, "source_removal", work, lambda: _guard(root))
