"""The context catalogue: a derived sidecar of described entries and their raw declarations.

One row per entry (anchor, note, thread revision, collection) with the raw
declarations a page makes: its `topics` values, its project keys, its source
refs and the membership edges it authors. Nothing interpreted is stored. A
topic, a membership, a current state and every view are computed when read,
through the registries as they stand then, so a registry edit or a change to a
relation's target needs no invalidation fan-out. Topics have no rows at all.

The sidecar is disposable, machine-local and rebuildable from the vault alone.
It copies the activation index's pattern: a generation token bumped inside
each write transaction and only when a row changed, a wipe on a schema-version
change, incremental updates by per-source signature, and the activation kill
switch. Recall never reads it.

`ContextCatalogue.update` folds the paths a delta names. A path whose file
changed between its read and its commit is not published: the old row stays
and the path is recorded in `pending`, so a reader can say the entry may be
behind instead of serving a stale row as current.
"""

from __future__ import annotations

import contextvars
import hashlib
import heapq
import json
import logging
import secrets
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, closing, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    access,
    activation,
    build_record,
    call_spans,
    episode_capture,
    find_corpus,
    foreground_priority,
    freshness,
    lifecycle_statuses,
    note_types,
    page_fields,
    page_preview,
    recap_folder,
    relation_registry,
    request_budget,
    reserved_paths,
    sidecar_store,
    source_taxonomy,
    topic_carriers,
    vault,
    vault_skills,
    view_lag,
    working_set_index,
    working_set_runtime,
)
from .activation_result import DISABLED, UNAVAILABLE
from .activation_result import INDEX_WARMING as WARMING
from .kbdir import managed_split
from .state_paths import vault_state_dir
from .vocabulary import registry as vocabulary_registry
from .working_set_runtime import READY

log = logging.getLogger(__name__)

#: 2: titles and descriptions are stored without their wikilinks.
#: 3: the raw boolean stance mark narrows global-unit reads without a corpus walk.
#: 4: a skill page stores its frontmatter name and its authored description, so skill rows rebuild.
#: 5: a page of a profile note type carries a marker, so profile serving reads no corpus walk.
#: 6: the owner's self mark (a page field with the identity role) and the page's entity type are indexed, so the owner's page is read without a scan.
# Refresh project membership even when the page bytes have not changed.
SCHEMA_VERSION = 7
SIDECAR_NAME = ".context-catalogue.sqlite"

# The catalogue's entry kinds. A closed set the schema declares; topics are the
# fifth kind and have no rows, so they are not listed here.
KIND_ANCHOR = "anchor"
KIND_NOTE = "note"
KIND_THREAD = "thread"
KIND_COLLECTION = "collection"

# Where a description came from, best first. `registry` (a topic's) is applied
# at read time and `model` has no store yet, so neither is written here.
ORIGIN_AUTHORED = "authored"
ORIGIN_LEDE = "lede"
ORIGIN_NONE = "none"

# Why a path is in `pending`: its file moved between read and commit, or an
# inline update left it for the background pass.
PENDING_CHANGED = "changed_during_fold"
PENDING_DEFERRED = "deferred"

# `RelationEdgeResult.status` when the graph answered with its authoritative edge set,
# and when its sidecar is missing or still being built.
EDGES_AVAILABLE = "available"
EDGES_WARMING = "warming"

#: Folds one write retries when another writer commits first. A resource bound.
WRITE_ATTEMPTS = 3
#: How long a named fold waits on a locked sidecar, in milliseconds (the default is 5,000).
NAMED_FOLD_BUSY_MS = 500
#: Read an oversized page on its own so a bulk import holds only one body chunk at a time.
NAMED_FOLD_BODY_BATCH_BYTES = 8 * 1024 * 1024

#: Names bound in one SQL statement, below SQLite's lowest default limit of 999.
SQL_VARIABLE_CHUNK = 500

#: Rows a whole-table read of a background fold takes between two yields to a request in flight.
READ_BATCH_ROWS = 500

#: Entries `entries_sharing` loads at a time. A reader that stops at its own cap or budget leaves the rest of the subject
#: unloaded, so a subject larger than the cap costs the cap and one chunk, not the subject.
SHARING_CHUNK = 64

#: Most pages an inline update folds before leaving the rest to the background
#: pass. A resource bound: a request thread folds a burst, not a vault.
INLINE_FOLD_LIMIT = 200

#: How far `ensure_unlisted` may advance a warm catalogue on the calling thread.
#: `inline` folds a bounded burst and schedules the rest; `defer` folds nothing on a warm
#: catalogue (a cold one still schedules its build), so the caller serves what is stored and names the lag;
#: `background` is the one scheduled pass, which folds all of it and proves the graph.
FOLD_INLINE = "inline"
FOLD_DEFER = "defer"
FOLD_BACKGROUND = "background"
FOLD_MODES = (FOLD_INLINE, FOLD_DEFER, FOLD_BACKGROUND)

#: `_graph_token` when another reader's proof of the graph sidecar is running, or a managed request has handed it to the background.
GRAPH_UNPROVEN = "unproven"


@dataclass(frozen=True, slots=True)
class TaskEntry:
    """The stored identity and admission fields task discovery needs."""

    entry_id: str
    anchor_kind: str
    path: str
    ref: str | None
    title: str
    status: str
    #: The entry's kind (`KIND_ANCHOR`, `KIND_COLLECTION`, ...), so a task lead's link can tell a collection.
    kind: str = ""
    #: A thread revision's thread and its place in it (`Entry.thread_key`, `Entry.thread_order`); empty for any other kind.
    thread_key: str = ""
    thread_order: str = ""
    #: The page's signature when the catalogue read it (`Entry.source_signature`).
    source_signature: str = ""
    #: `Entry.corrections`.
    corrections: str = ""


@dataclass(frozen=True, slots=True)
class Entry:
    """One catalogue row and the raw declarations it carries."""

    entry_id: str
    kind: str
    anchor_kind: str
    path: str
    ref: str | None
    title: str
    description: str
    description_origin: str
    status: str
    lifecycle_class: str | None
    activity: str
    thread_key: str
    thread_order: str
    source_signature: str
    topics: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    #: The page's frontmatter tags in carrier form (`topic_carriers.tag_form`).
    tags: tuple[str, ...] = ()
    stance: bool = False
    #: Whether the page carries the raw boolean mark of an identity-role page field (the owner's `self: true`).
    #: Whether its type may carry it is judged when the owner's page is resolved (`owner_identity.resolve`), by
    #: this row's `entity_type`, never here.
    self_mark: bool = False
    #: The page's raw `entity_type` frontmatter value, empty when it has none. Which types may carry the mark is
    #: the entity-types registry's call, read when the owner's page is resolved.
    entity_type: str = ""
    #: The frontmatter `name` of an Agent Skills page (`vault_skills.recognise`), empty for any other page.
    skill: str = ""
    #: The invocation mode a skill page's keys set (`vault_skills.keys_mode`), before its status; empty for any other page.
    skill_mode: str = ""
    #: A skill page's `when_to_use` on one line (`vault_skills.when_to_use`), empty when it has none.
    skill_when: str = ""
    #: Whether the page's note type is a profile type. Which domain it covers is read from `topics` when served.
    profile: bool = False
    #: The manifest's semantic profile, carried only for collection entries.
    collection_profile: str = ""
    #: What the page corrected, for a reader that quotes one line of it (`page_preview.to_row`), empty for most pages.
    corrections: str = ""
    #: The replacements that the store held for the page when it was folded (`_replacement_state`). A commit that moves
    #: only such a relation changes no page, so neither the page's signature nor the store's page log tells of it.
    replacements: str = ""

    def digest(self) -> str:
        """Identity of everything this entry stores, to diff a stored row without loading it."""
        payload = json.dumps(
            [
                self.kind, self.anchor_kind, self.path, self.ref, self.title, self.description,
                self.description_origin, self.status, self.lifecycle_class, self.activity,
                self.thread_key, self.thread_order, self.source_signature,
                self.topics, self.projects, self.sources, self.tags, self.stance, self.skill, self.profile,
                self.self_mark, self.entity_type, self.collection_profile, self.skill_mode, self.skill_when,
                # Only where there is one, so that the rows of every other page keep their digest.
                *([self.corrections, self.replacements] if self.corrections or self.replacements else ()),
            ],
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Memberships:
    """What the declarations resolve to now. Owner-level: no caller's view applied."""

    #: entry id -> the topic keys the entry belongs to, sorted.
    topics: Mapping[str, tuple[str, ...]]
    #: entry id -> its own `topics` values the domains registry does not resolve.
    unresolved: Mapping[str, tuple[str, ...]]
    #: project key -> its registry `domain` values the domains registry does not resolve.
    unresolved_project_domains: Mapping[str, tuple[str, ...]]
    #: carrier key or home key -> its topics the domains registry does not resolve.
    unresolved_carriers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    unresolved_homes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: carrier key -> how many entries it files, for every active carrier.
    carrier_hits: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Stored:
    """The columns an update compares, without the entry's declarations."""

    entry_id: str
    kind: str
    anchor_kind: str
    path: str
    status: str
    lifecycle_class: str | None
    source_signature: str
    collection_profile: str
    replacements: str


def disabled() -> bool:
    """True under the activation kill switch: nothing is created, opened or read."""
    return working_set_index.disabled()


def sidecar_path(vault_root: Path) -> Path:
    return vault_state_dir(Path(vault_root)) / SIDECAR_NAME


def _skill_index_current(conn: sqlite3.Connection) -> bool:
    # The original index could seek a name but had to scan every retired skill with that name.
    return any(column == "lifecycle_class" for _, _, column in conn.execute("PRAGMA index_info(entries_skill)"))


class ContextCatalogue:
    """One vault's catalogue sidecar. Every write that changes a row bumps the token."""

    def __init__(self, vault_root: Path, *, path: Path | None = None) -> None:
        self.vault_root = Path(vault_root)
        # `path` builds a catalogue elsewhere, to compare it with the vault's own.
        self._path: Path | None = path
        self._conn: sqlite3.Connection | None = None

    # -- lifecycle ---------------------------------------------------------- #

    @property
    def path(self) -> Path:
        if self._path is None:
            self._path = sidecar_path(self.vault_root)
        return self._path

    def readable(self) -> bool:
        return self._connect() is not None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def reset(self) -> None:
        """Drop the sidecar: the disposability guarantee."""
        self.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(f"{self.path}{suffix}").unlink()
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("context catalogue could not be removed: %s", self.path, exc_info=True)

    def _opened(self) -> Callable[[str], bool] | None:
        """Which pages a read gives; None while the access policy closes no folder.

        The sidecar keeps a page's row until a fold takes it away, so each read leaves out the pages of a closed
        folder itself. The folds do not ask: they compare every stored row with the vault.
        """
        return access.request_indexable_filter(self.vault_root)[1]

    def _connect(self, *, named: bool = False) -> sqlite3.Connection | None:
        if disabled():
            return None
        if self._conn is not None:
            return self._conn
        # A named fold already holds the vault store's writer. Bound the very first sidecar operation.
        busy_ms = NAMED_FOLD_BUSY_MS if named else sidecar_store.BUSY_TIMEOUT_MS
        conn = None
        try:
            sidecar_store.ensure_sidecar_parent(self.path)
            conn = sqlite3.connect(self.path, timeout=busy_ms / 1000)
            sidecar_store.apply_sidecar_pragmas(conn, busy_timeout_ms=busy_ms)
            self._ensure_schema(conn)
        except (OSError, sqlite3.Error) as error:
            if conn is not None:
                conn.close()
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if named and code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise FoldFailed("the context catalogue is busy preparing the named fold") from error
            log.warning("context catalogue unavailable at %s", self.path, exc_info=True)
            return None
        self._conn = conn
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS entries (
                entry_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                anchor_kind TEXT NOT NULL,
                path TEXT NOT NULL,
                ref TEXT,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                description_origin TEXT NOT NULL,
                status TEXT NOT NULL,
                lifecycle_class TEXT,
                activity TEXT NOT NULL,
                thread_key TEXT NOT NULL,
                thread_order TEXT NOT NULL,
                source_signature TEXT NOT NULL,
                stance INTEGER NOT NULL DEFAULT 0,
                skill TEXT NOT NULL DEFAULT '',
                profile INTEGER NOT NULL DEFAULT 0,
                self_mark INTEGER NOT NULL DEFAULT 0,
                entity_type TEXT NOT NULL DEFAULT '',
                collection_profile TEXT NOT NULL DEFAULT '',
                skill_mode TEXT NOT NULL DEFAULT '',
                skill_when TEXT NOT NULL DEFAULT '',
                corrections TEXT NOT NULL DEFAULT '',
                replacements TEXT NOT NULL DEFAULT '',
                entry_digest TEXT NOT NULL
            )
            """
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(entries)")}
        if "stance" not in columns:
            conn.execute("ALTER TABLE entries ADD COLUMN stance INTEGER NOT NULL DEFAULT 0")
        if "skill" not in columns:
            conn.execute("ALTER TABLE entries ADD COLUMN skill TEXT NOT NULL DEFAULT ''")
        if "profile" not in columns:
            conn.execute("ALTER TABLE entries ADD COLUMN profile INTEGER NOT NULL DEFAULT 0")
        if "self_mark" not in columns:
            conn.execute("ALTER TABLE entries ADD COLUMN self_mark INTEGER NOT NULL DEFAULT 0")
        if "entity_type" not in columns:
            conn.execute("ALTER TABLE entries ADD COLUMN entity_type TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS entries_thread ON entries(thread_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS entries_stance ON entries(stance) WHERE stance = 1")
        if not _skill_index_current(conn):
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if not _skill_index_current(conn):
                    conn.execute("DROP INDEX IF EXISTS entries_skill")
                    conn.execute("CREATE INDEX entries_skill ON entries(skill, lifecycle_class, path) WHERE skill != ''")
        conn.execute("CREATE INDEX IF NOT EXISTS entries_profile ON entries(profile) WHERE profile = 1")
        conn.execute("CREATE INDEX IF NOT EXISTS entries_self_mark ON entries(self_mark) WHERE self_mark = 1")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS entries_collection ON entries(path, source_signature) "
            f"WHERE kind = '{KIND_COLLECTION}'"
        )
        for table, column in (
            ("declared_topics_raw", "raw"),
            ("entry_projects", "project_key"),
            ("membership_edges", "target_path"),
            ("source_refs", "ref"),
            # Added in place: a catalogue built before it keeps its rows and fills it by one background fold.
            ("entry_tags", "tag"),
        ):
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {table} "
                f"(entry_id TEXT NOT NULL, {column} TEXT NOT NULL, PRIMARY KEY (entry_id, {column}))"
            )
            conn.execute(f"CREATE INDEX IF NOT EXISTS {table}_{column} ON {table}({column})")
        conn.execute("CREATE TABLE IF NOT EXISTS pending (path TEXT PRIMARY KEY, reason TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS catalogue_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        if "collection_profile" not in columns:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if "collection_profile" not in {row[1] for row in conn.execute("PRAGMA table_info(entries)")}:
                    conn.execute("ALTER TABLE entries ADD COLUMN collection_profile TEXT NOT NULL DEFAULT ''")
                    conn.execute(
                        "INSERT OR IGNORE INTO pending (path, reason) SELECT path, ? FROM entries WHERE kind = ?",
                        (PENDING_DEFERRED, KIND_COLLECTION),
                    )
        if "skill_mode" not in columns:
            # Added in place: a skill row built before it reads as the default mode, so it is folded again by one
            # background fold before a recall offers it, and an explicit-only skill is never offered in the meantime.
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if "skill_mode" not in {row[1] for row in conn.execute("PRAGMA table_info(entries)")}:
                    conn.execute("ALTER TABLE entries ADD COLUMN skill_mode TEXT NOT NULL DEFAULT ''")
                    conn.execute("ALTER TABLE entries ADD COLUMN skill_when TEXT NOT NULL DEFAULT ''")
                    conn.execute(
                        "INSERT OR IGNORE INTO pending (path, reason) SELECT path, ? FROM entries WHERE skill != ''",
                        (PENDING_DEFERRED,),
                    )
        if "corrections" not in columns:
            # Added in place. The rows stay, and one background fold notes the corrections (`corrections_filled`).
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if "corrections" not in {row[1] for row in conn.execute("PRAGMA table_info(entries)")}:
                    conn.execute("ALTER TABLE entries ADD COLUMN corrections TEXT NOT NULL DEFAULT ''")
                    conn.execute("ALTER TABLE entries ADD COLUMN replacements TEXT NOT NULL DEFAULT ''")
        sidecar_store.ensure_meta_table(conn, "entries", self.path.name)
        stored = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if stored is None:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
            conn.commit()
        elif int(stored[0]) != SCHEMA_VERSION:
            self._wipe(conn)

    def _wipe(self, conn: sqlite3.Connection) -> None:
        """Scoped wipe: the rows go, the generation token keeps counting.

        Resetting the token would let a consumer that cached rows from the old
        schema believe its cache is current.
        """
        for table in (
            "entries", "declared_topics_raw", "entry_projects", "membership_edges",
            "source_refs", "entry_tags", "pending", "catalogue_meta",
        ):
            conn.execute(f"DELETE FROM {table}")
        sidecar_store.bump_meta(conn, "generation")
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        conn.commit()

    # -- reads -------------------------------------------------------------- #

    def token(self) -> tuple[int, int, int]:
        conn = self._connect()
        return (0, 0, 0) if conn is None else sidecar_store.read_meta_token(conn)

    def generation(self) -> int:
        return self.token()[1]

    def built(self) -> bool:
        """Whether one complete fold has finished: a cold catalogue is not a small one."""
        return self._meta("built") == _built_basis()

    def tags_filled(self) -> bool:
        """Whether one full fold has stored every entry's tags since `entry_tags` was added."""
        return self._meta("entry_tags_filled") in (TAGS_FILLED, CORRECTIONS_FILLED)

    def corrections_filled(self) -> bool:
        """Whether one full fold of this release has noted every page's corrections beside its description."""
        return self._meta("entry_tags_filled") == CORRECTIONS_FILLED

    def follows_rules(self) -> bool:
        """Whether the stored classes and kinds come from the status registry and the conventions of this release."""
        from . import activation_conventions

        conventions = activation_conventions.load_conventions(self.vault_root).conventions_hash
        return self._meta("conventions_hash") == conventions and _basis_state(
            lifecycle_statuses.Basis(self.vault_root), self._meta("status_dependency")
        ) != "moved"

    def freshness_stamp(self) -> str:
        return self._meta("freshness_key") or ""

    def edges_owed(self) -> bool:
        """Whether a rebuild met a graph without its edges, and no whole fold has pulled them since."""
        return self._meta("edges_owed") == "1"

    def built_at(self) -> tuple[str, str]:
        """The `freshness_stamp`, and the newest entry that the store's change log had at it (`read.log_entry_at`)."""
        conn = self._connect()
        found = {} if conn is None else dict(conn.execute(
            "SELECT key, value FROM catalogue_meta WHERE key IN ('freshness_key', 'freshness_entry')").fetchall())
        return str(found.get("freshness_key", "")), str(found.get("freshness_entry", ""))

    def project_registry_hash(self) -> str:
        """The project registry that the activation index of the last fold was built from."""
        return self._meta("project_registry_hash") or ""

    def mirrored_activation_token(self) -> str:
        return self._meta("activation_token") or ""

    def anchors_behind(self, index: working_set_index.WorkingSetIndex) -> list[Any]:
        """The anchors of `index` that the last fold did not mirror as they are: plans, projects and new collections.

        One that `index` has no more is not here. The page anchors are the pages' own lag.
        """
        conn = self._connect()
        if conn is None or self.mirrored_activation_token() == json.dumps(list(index.token())):
            return []
        held = {row[0]: tuple(row[1:]) for row in conn.execute(
            f"SELECT entry_id, path, ref, title, status FROM entries WHERE kind IN ('{KIND_ANCHOR}', '{KIND_COLLECTION}')")}
        return [
            row for row in index.anchors()
            if (row.anchor_id not in held if row.kind == KIND_COLLECTION
                else row.anchor_id != row.path
                and held.get(row.anchor_id) != (row.path, row.ref, _title(row.title), row.lifecycle))
        ]

    def graph_state(self) -> str:
        """What the last membership-edge pull saw: `available`, `warming` or `temporarily_unavailable`."""
        return self._meta("graph_state") or ""

    def _meta(self, key: str) -> str | None:
        conn = self._connect()
        if conn is None:
            return None
        row = conn.execute("SELECT value FROM catalogue_meta WHERE key = ?", (key,)).fetchone()
        return str(row[0]) if row else None

    def secret(self) -> bytes:
        """The key a continuation token is signed with, made on first use and kept in the sidecar.

        It lives in `catalogue_meta`, so a wipe or a rebuilt sidecar issues a new key and every
        token signed under the old one fails its check. Racing first calls settle on one key.
        """
        conn = self._connect()
        if conn is None:
            return b""
        try:
            conn.execute(
                "INSERT OR IGNORE INTO catalogue_meta (key, value) VALUES ('continuation_secret', ?)",
                (secrets.token_hex(32),),
            )
            conn.commit()
        except sqlite3.Error:
            return b""
        return (self._meta("continuation_secret") or "").encode("ascii")

    def entries(self, kind: str | None = None, *, yielding: bool = False) -> tuple[Entry, ...]:
        """Every entry with its raw declarations, ordered by id.

        `yielding` lets a background pass that holds no lock a request waits on pause the read for a request
        in flight (`foreground_priority.yield_in_bulk`).
        """
        conn = self._connect()
        if conn is None:
            return ()
        if not yielding or conn.in_transaction:
            # No pause inside the caller's transaction: it may hold the write lock, and a pause holds it as long.
            return _load(conn, opened=self._opened(), kind=kind)
        # One read snapshot for all five tables: a writer that commits while the read pauses would otherwise
        # pair one entry's row with another moment's declarations. In WAL mode the snapshot blocks no writer.
        conn.execute("BEGIN")
        try:
            return _load(conn, opened=self._opened(), kind=kind, yielding=True)
        finally:
            conn.rollback()

    def task_entries(self) -> tuple[TaskEntry, ...]:
        """Read admission fields without loading every entry's declarations."""
        conn = self._connect()
        if conn is None:
            return ()
        opened = self._opened()
        rows = (TaskEntry(*row) for row in conn.execute(
            "SELECT entry_id, anchor_kind, path, ref, title, status, kind, thread_key, thread_order, source_signature,"
            " corrections FROM entries ORDER BY entry_id",
        ))
        return tuple(row for row in rows if opened is None or not row.path or opened(row.path))

    def stance_ids(self) -> list[str]:
        """Only entries with the schema boolean mark, without loading declarations."""
        conn = self._connect()
        return [] if conn is None else [row[0] for row in conn.execute("SELECT entry_id FROM entries WHERE stance = 1")]

    def has_pending(self) -> bool:
        """Whether any page's entry may be behind the vault, without reading the table."""
        conn = self._connect()
        return conn is not None and conn.execute("SELECT EXISTS (SELECT 1 FROM pending)").fetchone()[0] == 1

    def self_mark_ids(self) -> list[str]:
        """Only entries that carry the owner's self mark, without loading declarations."""
        conn = self._connect()
        return [] if conn is None else [row[0] for row in conn.execute("SELECT entry_id FROM entries WHERE self_mark = 1")]

    def skill_ids(self) -> list[str]:
        """Only the entries recognised as skill pages, without loading declarations."""
        conn = self._connect()
        return [] if conn is None else [row[0] for row in conn.execute("SELECT entry_id FROM entries WHERE skill != ''")]

    def skill_file_rows(self) -> list[tuple[str, str, str | None]]:
        """Each `SKILL.md` page's `(path, skill name, status class)`, by path; the name is empty for a page that is no skill.

        One native filter over the stored paths reads no page, but it scans every row of the catalogue once, because no
        index serves the path pattern; the work grows with the catalogue, and the result with the skills. Only an audit
        calls it, so no turn pays for it. Add an index only after a measured need.
        """
        conn = self._connect()
        if conn is None:
            return []
        opened = self._opened()
        # GLOB is case-sensitive, as the format's file name is; `SKILL_FILE` holds no wildcard character.
        return [
            (str(path), str(skill), None if lifecycle_class is None else str(lifecycle_class))
            for path, skill, lifecycle_class in conn.execute(
                "SELECT path, skill, lifecycle_class FROM entries WHERE path GLOB ? ORDER BY path",
                (f"*/{vault_skills.SKILL_FILE}",),
            )
            if opened is None or opened(str(path))
        ]

    def skills_named(self, names: Iterable[str], *, limit: int) -> tuple[dict[str, list[str] | None], bool]:
        """Read live candidates without migrating the catalogue. None marks a name beyond the previous index's limit."""
        found: dict[str, list[str] | None] = {}
        if disabled() or not self.path.is_file():
            return found, False
        try:
            with closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=0)) as conn:
                conn.execute("BEGIN")
                if conn.execute("SELECT value FROM catalogue_meta WHERE key = 'built'").fetchone() != (_built_basis(),):
                    return found, False
                wanted = set(names)
                # The previous index can seek a name. Bound its whole range before filtering by status.
                if not _skill_index_current(conn):
                    for (name,) in conn.execute(
                        """
                        SELECT wanted.value FROM json_each(?) AS wanted
                        WHERE EXISTS (
                            SELECT 1 FROM entries INDEXED BY entries_skill
                            WHERE skill != '' AND skill = wanted.value LIMIT 1 OFFSET ?
                        )
                        """,
                        (json.dumps(sorted(wanted)), limit),
                    ):
                        found[name] = None
                complete = not found and conn.execute("SELECT 1 FROM pending LIMIT 1").fetchone() is None
                eligible = [key for key in (None, *sorted(lifecycle_statuses.CLASSES)) if not vault_skills.switched_off(key)]
                # IS also seeks the NULL class when the registry could not classify a skill.
                for name, encoded in conn.execute(
                    """
                    SELECT wanted.value, (
                        SELECT json_group_array(path) FROM (
                            SELECT entries.path FROM json_each(?) AS eligible
                            CROSS JOIN entries INDEXED BY entries_skill
                            WHERE skill != '' AND skill = wanted.value AND lifecycle_class IS eligible.value
                            AND NOT EXISTS (SELECT 1 FROM pending WHERE pending.path = entries.path)
                            LIMIT ?
                        )
                    )
                    FROM json_each(?) AS wanted
                    """,
                    (json.dumps(eligible), limit + 1, json.dumps(sorted(wanted.difference(found)))),
                ):
                    rows = json.loads(encoded)
                    complete = complete and len(rows) <= limit
                    found[name] = [path for path in rows[:limit] if vault_skills.is_skill_file(path)]
        except sqlite3.Error:
            return found, False
        return found, complete

    def current_skill_rows(self, paths: Iterable[str]) -> dict[str, tuple[str, str | None, str]]:
        """`path -> (skill name, page ref, invocation mode)` for the named skill pages whose row still matches the file.

        The mode is `vault_skills.mode` of the row's keys and status class.

        One query reads the rows and one stat per page checks them, so a page the file has outrun, a page the catalogue
        names as pending and a page held in the store (whose signature is not a file's) are left out for the caller to
        read itself.
        """
        conn = self._connect()
        wanted = sorted(set(paths))
        if conn is None or not wanted:
            return {}
        rows: dict[str, tuple[str, str | None, str]] = {}
        for path, skill, ref, lifecycle_class, skill_mode, signature in _selected(
            conn, "SELECT path, skill, ref, lifecycle_class, skill_mode, source_signature FROM entries", "path", wanted,
            where="skill != '' AND path NOT IN (SELECT path FROM pending)",
        ):
            if signature == working_set_index._source_signature(self.vault_root / path):  # noqa: SLF001 - the signature the catalogue's own fold stored
                rows[str(path)] = (str(skill), ref, vault_skills.mode(
                    str(skill_mode), None if lifecycle_class is None else str(lifecycle_class),
                ))
        return rows

    def read_again(self, paths: Iterable[str]) -> tuple[dict[str, Entry], frozenset[str]]:
        """The named pages' entries as a fold would write them now, and those that are no entry any more.

        A request that serves rows from before a write asks here for the text of the pages that the write changed. It
        stores nothing: the background fold brings the rows forward. A page in neither answer could not be read now.
        """
        conn = self._connect()
        named = sorted(set(paths))
        if conn is None or not named:
            return {}, frozenset()
        fold = _Fold(self.vault_root, conn, only=named)
        if fold.page_anchor_kinds is None:
            return {}, frozenset()  # what each page is cannot be read, so an anchor would come back as a note
        manifests = set(named) - set(fold.only)
        wanted = fold._eligible(set(fold.only), None) | manifests  # noqa: SLF001 - the fold of this module
        for rel in sorted(wanted):
            fold._fold_path(rel, manifest=rel in manifests)  # noqa: SLF001
        return fold.new, frozenset((set(named) - wanted) | fold.removed)

    def profile_ids(self) -> list[str]:
        """Only the entries of a profile note type, without loading declarations."""
        conn = self._connect()
        return [] if conn is None else [row[0] for row in conn.execute("SELECT entry_id FROM entries WHERE profile = 1")]

    def paths_without_entry(self, paths: Iterable[str]) -> set[str]:
        """Those of `paths` that no fold has stored yet, so nothing here knows their type or topics."""
        wanted = set(paths)
        conn = self._connect()
        if conn is None or not wanted:
            return wanted
        return wanted - {str(row[0]) for row in _selected(conn, "SELECT path FROM entries", "path", sorted(wanted))}

    def paths_declaring(self, accepts: Callable[[str], bool]) -> set[str] | None:
        """The paths of the entries whose own `topics` declare a value that `accepts` takes; None when unreadable.

        Both reads use the `raw` index: the distinct declared values, then the entries of the accepted ones.
        """
        conn = self._connect()
        if conn is None:
            return None
        declared = (str(row[0]) for row in conn.execute("SELECT DISTINCT raw FROM declared_topics_raw"))
        values = [value for value in declared if accepts(value)]
        opened = self._opened()
        return {str(row[0]) for row in _selected(
            conn, "SELECT e.path FROM declared_topics_raw t JOIN entries e ON e.entry_id = t.entry_id", "t.raw", values,
        ) if opened is None or opened(str(row[0]))}

    def entries_sharing(
        self, accepts: Callable[[str], bool], *, projects: Iterable[str] = (), reached: Iterable[tuple[str, str]] = (),
    ) -> Iterator[Entry] | None:
        """The entries that declare a topic `accepts` takes, name one of `projects`, or are filed by a carrier in `reached`.

        They come newest first (by `activity`), `SHARING_CHUNK` loaded at a time as the caller takes them, so a caller
        that stops early never loads the rest of the subject. `reached` holds `(kind, match)` pairs as `reached_ids`
        takes them. Each read uses an index (`raw`, `project_key`, `tag`) and the order comes from SQLite, so a lookup
        costs its matches and not the catalogue. Every loop checks the request's budget. A relation to a page that joins
        a topic, and a home, file nothing here. None when the catalogue is unreadable.
        """
        conn = self._connect()
        if conn is None:
            return None
        values = []
        for index, row in enumerate(conn.execute("SELECT DISTINCT raw FROM declared_topics_raw")):
            # `accepts` resolves each spelling, so a vault with many distinct topics ends soon after its deadline.
            if index % request_budget.CHECKPOINT_EVERY == 0:
                request_budget.checkpoint()
            if accepts(str(row[0])):
                values.append(str(row[0]))
        streams = [
            *_newest(conn, "declared_topics_raw", "raw", values),
            *_newest(conn, "entry_projects", "project_key", list(projects)),
        ]
        carried: list[str] = []
        for kind, match in reached:
            request_budget.checkpoint()
            carried.extend(self.reached_ids(kind, match))
        streams.extend(_newest(conn, None, "entry_id", carried))
        return _loaded_newest_first(conn, self._opened(), heapq.merge(*streams, key=lambda row: row[0], reverse=True))

    def reached_ids(self, kind: str, match: str) -> list[str]:
        """The ids of the entries one carrier reaches: a project key, a folder (by `folder_reaches`) or a tag form."""
        conn = self._connect()
        if conn is None:
            return []
        opened = self._opened()
        if kind in (topic_carriers.KIND_PROJECT, topic_carriers.KIND_TAG):
            table, column = (
                ("entry_projects", "project_key") if kind == topic_carriers.KIND_PROJECT else ("entry_tags", "tag")
            )
            ids = [row[0] for row in conn.execute(f"SELECT entry_id FROM {table} WHERE {column} = ?", (match,))]
            if opened is None or not ids:
                return ids
            held = {row[0]: row[1] for row in _selected(conn, "SELECT entry_id, path FROM entries", "entry_id", ids)}
            return [entry_id for entry_id in ids if not held.get(entry_id) or opened(held[entry_id])]
        folder = topic_carriers.fold_folder(match)
        return [
            entry_id for entry_id, path in conn.execute("SELECT entry_id, path FROM entries")
            if folder_reaches(folder, path) and (opened is None or opened(path))
        ]

    def entries_reached(self, kind: str, match: str) -> tuple[Entry, ...]:
        """The entries one carrier reaches, with their declarations."""
        conn = self._connect()
        return () if conn is None else _load(conn, opened=self._opened(), ids=self.reached_ids(kind, match))

    def membership_edges_of(self, ids: Iterable[str]) -> dict[str, tuple[str, ...]]:
        """`membership_edges` for the named entries only."""
        conn = self._connect()
        return {} if conn is None else _grouped(conn, "membership_edges", "target_path", list(ids))

    def entries_by_id(self, ids: Iterable[str]) -> tuple[Entry, ...]:
        """The named entries with their declarations, ordered by id; an unknown id is skipped."""
        conn = self._connect()
        return () if conn is None else _load(conn, opened=self._opened(), ids=list(ids))

    def membership_edges(self) -> dict[str, tuple[str, ...]]:
        """Entry id -> the page paths its authored membership relations name."""
        conn = self._connect()
        return {} if conn is None else _grouped(conn, "membership_edges", "target_path")

    def pending(self) -> dict[str, str]:
        """Path -> why the entry for it may be behind the vault."""
        conn = self._connect()
        if conn is None:
            return {}
        return {str(path): str(reason) for path, reason in conn.execute("SELECT path, reason FROM pending")}

    def collection_signatures(self) -> dict[str, str]:
        """Each collection's entry signature, by its manifest's path."""
        conn = self._connect()
        return {} if conn is None else dict(conn.execute(
            f"SELECT path, source_signature FROM entries WHERE kind = '{KIND_COLLECTION}'"
        ).fetchall())

    # -- owner-only reads --------------------------------------------------- #

    def memberships(
        self,
        among: Iterable[Entry] | None = None,
        *,
        projects: bool = True,
        carriers: bool = True,
        homes: bool = True,
    ) -> Memberships:
        """Resolve each entry's declarations through the registries as they stand now.

        `among` limits the join to the entries a reader may see (default: every entry),
        so a relation to an entry outside it adds nothing. `projects=False` is for a
        reader who may not read the project registry: no project key files an entry.
        `carriers` and `homes` are the same admission for the `topic-carriers` and
        `homes` overlays: a reader denied one gets no membership from it.

        An entry belongs to the topics its own `topics` values resolve to, the
        domains of its project keys (hand-written, or from a project carrier),
        the topics of the folder carriers and the home that hold it, the topics of
        the tag carriers that match its frontmatter tags, and the topics its
        membership-relation targets declare through any of those. It is not
        transitive: a target's own relations add nothing. A page's `domain`
        field is never read, and a mention or a citation is not an edge.
        """
        from . import homes as homes_module
        from . import project_keys, vocabulary_resolution

        taxonomy = source_taxonomy.load_taxonomy(self.vault_root)
        project_registry = (
            project_keys.load_project_registry(self.vault_root) if projects else project_keys.ProjectRegistry({}, {})
        )
        entries = tuple(self.entries() if among is None else among)
        # A relation to an entry outside `among` adds nothing, so only the edges of `among` are read.
        edges = self.membership_edges() if among is None else self.membership_edges_of(entry.entry_id for entry in entries)
        carrier_set = topic_carriers.load(self.vault_root) if carriers else topic_carriers.CarrierSet()
        home_set = homes_module.load(self.vault_root) if homes else homes_module.HomeSet()
        carrier_topics = {
            carrier.key: vocabulary_resolution.resolve_topics(taxonomy, carrier.topics)
            for carrier in carrier_set.carriers if carrier.active
        }
        home_topics = {
            home.key: vocabulary_resolution.resolve_topics(taxonomy, home.topics) for home in home_set.homes if home.active
        }
        by_project = {carrier.match: carrier for carrier in carrier_set.of_kind(topic_carriers.KIND_PROJECT)}
        by_folder = {carrier.folder_parts: carrier for carrier in carrier_set.of_kind(topic_carriers.KIND_FOLDER)}
        by_tag = {carrier.match: carrier for carrier in carrier_set.of_kind(topic_carriers.KIND_TAG)}
        parent = tuple(part.casefold() for part in note_types.compiled_parent())
        hits = dict.fromkeys(carrier_topics, 0)
        project_topics: dict[str, vocabulary_resolution.TopicResolution] = {}

        def of_project(key: str) -> vocabulary_resolution.TopicResolution:
            if key not in project_topics:
                project_topics[key] = vocabulary_resolution.resolve_topics(
                    taxonomy, project_registry.domains_for(key)
                )
            return project_topics[key]

        own: dict[str, frozenset[str]] = {}
        unresolved: dict[str, tuple[str, ...]] = {}
        for entry in entries:
            declared = vocabulary_resolution.resolve_topics(taxonomy, entry.topics)
            keys = set(declared.resolved)
            reached: list[topic_carriers.Carrier] = []
            for key in entry.projects:
                keys.update(of_project(key).resolved)
                if key in by_project:
                    reached.append(by_project[key])
            # An entry sits in its own folder and every folder above it, so each folder carrier on that path files it.
            folder = folder_of(entry.path)
            reached.extend(by_folder[folder[:depth]] for depth in range(1, len(folder) + 1) if folder[:depth] in by_folder)
            reached.extend(by_tag[tag] for tag in entry.tags if tag in by_tag)
            for carrier in reached:
                keys.update(carrier_topics[carrier.key].resolved)
                hits[carrier.key] += 1
            # A home is the placement rule of the compiled folder it names, so its folder is searched below the
            # compiled parent (`Notes/` in `nested`, the managed root in `root`).
            home = home_set.containing(folder[len(parent):]) if folder[: len(parent)] == parent else None
            if home is not None:
                keys.update(home_topics[home.key].resolved)
            own[entry.entry_id] = frozenset(keys)
            if declared.unresolved:
                unresolved[entry.entry_id] = declared.unresolved
        topics: dict[str, tuple[str, ...]] = {}
        for entry in entries:
            joined = set(own[entry.entry_id])
            for target in edges.get(entry.entry_id, ()):
                joined.update(own.get(target, ()))
            topics[entry.entry_id] = tuple(sorted(joined))
        unresolved_domains = {
            key: resolution.unresolved
            for key in project_registry.project_to_domains
            if (resolution := of_project(key)).unresolved
        }
        return Memberships(
            topics,
            unresolved,
            unresolved_domains,
            {key: found.unresolved for key, found in carrier_topics.items() if found.unresolved},
            {key: found.unresolved for key, found in home_topics.items() if found.unresolved},
            hits,
        )

    def owner_coverage(self) -> dict[str, Any]:
        """Description coverage and unresolved-declaration counts, for the owner only.

        These reduce every entry, so no filter on the result could remove what a
        page the caller may not see contributed. No tool, resource or packet
        serves them; the refusal below is the aggregate guard every
        whole-vault count passes.
        """
        from .governance import egress

        refusal = egress.owner_only_aggregate(self.vault_root)
        if refusal is not None:
            return refusal
        conn = self._connect()
        if conn is None:
            return {"available": False, "reason": "catalogue_unavailable"}
        by_kind: dict[str, int] = {}
        descriptions: dict[str, dict[str, int]] = {}
        opened = self._opened()
        counted = conn.execute(
            "SELECT kind, description_origin, COUNT(*) FROM entries GROUP BY kind, description_origin"
        ) if opened is None else [(*key, count) for key, count in Counter(
            (kind, origin) for kind, origin, path in conn.execute("SELECT kind, description_origin, path FROM entries")
            if not path or opened(path)
        ).items()]
        for kind, origin, count in counted:
            by_kind[kind] = by_kind.get(kind, 0) + count
            descriptions.setdefault(kind, {})[origin] = count
        joined = self.memberships()
        taxonomy = source_taxonomy.load_taxonomy(self.vault_root)
        topic_keys = {key for keys in joined.topics.values() for key in keys}
        registry_described = sum(
            1 for key in topic_keys if (definition := taxonomy.domains.get(key)) and definition.description
        )
        return {
            "available": True,
            "generation": self.generation(),
            "built": self.built(),
            "graph": self.graph_state(),
            "pending": len(self.pending()),
            "entries": by_kind,
            "descriptions": descriptions,
            "topics": {
                "count": len(topic_keys),
                "described_by_registry": registry_described,
                "undescribed": len(topic_keys) - registry_described,
            },
            "unfiled_entries": sum(1 for keys in joined.topics.values() if not keys),
            "carriers": self._carrier_coverage(joined),
            "unresolved_declarations": {
                "topics": sum(len(values) for values in joined.unresolved.values()),
                "project_domains": sum(len(values) for values in joined.unresolved_project_domains.values()),
                "carrier_topics": sum(len(values) for values in joined.unresolved_carriers.values()),
                "home_topics": sum(len(values) for values in joined.unresolved_homes.values()),
            },
        }

    def _carrier_coverage(self, joined: Memberships) -> dict[str, Any]:
        """What the declared carriers reach. A tag carrier is `unknown` until the tag fill has stored every entry's tags."""
        filled = self.tags_filled()
        declared = [carrier for carrier in topic_carriers.load(self.vault_root).carriers if carrier.active]
        unknown = [carrier for carrier in declared if carrier.kind == topic_carriers.KIND_TAG and not filled]
        known = [carrier for carrier in declared if carrier not in unknown]
        hit = [carrier for carrier in known if joined.carrier_hits.get(carrier.key, 0)]
        # A carrier files entries only when it matches some and at least one of its topics resolves.
        filing = [carrier for carrier in hit if len(carrier.topics) > len(joined.unresolved_carriers.get(carrier.key, ()))]
        # The four buckets partition `declared`.
        return {
            "declared": len(declared),
            "filing": len(filing),
            "no_resolved_topic": len(hit) - len(filing),
            "dangling": len(known) - len(hit),
            "unknown": len(unknown),
        }

    # -- writes ------------------------------------------------------------- #

    def rebuild(self, *, freshness_stamp: str | None = None) -> dict[str, Any]:
        """Fold every page and replace what is stored.

        `freshness_stamp` is the vault's stamp from before this call. Without it the next reader cannot
        know that the build is current, and walks the vault again to bring it forward. A build that met a graph
        without its edges owes them (`edges_owed`), and the next reader has them pulled once more.
        """
        return self._write(full=True, freshness_stamp=freshness_stamp)

    def update(
        self,
        changed: Iterable[str] | None = None,
        deleted: Iterable[str] | None = None,
        *,
        expected: Mapping[str, freshness.FileSignature] | None = None,
        limit: int | None = None,
        freshness_stamp: str | None = None,
        fill_tags: bool = False,
        prove: bool | str = True,
    ) -> dict[str, Any]:
        """Bring the catalogue to the current vault state, bumping only on change.

        With no `changed`, every page's signature is compared against its row,
        so a small change costs a stat walk plus the changed pages. With
        `changed`, only those paths (vault-relative, or absolute under the
        vault), the pending ones and the pages whose kind moved are folded.
        `expected` binds a path to the file signature a freshness delta
        observed; a file that differs is left in `pending`. `limit` folds that
        many pages and leaves the rest in `pending`. `fill_tags` runs one full fold when the
        entries' tags were never stored: only a background pass sets it, since a full fold ignores `limit`.
        `prove` is the graph's cold-proof mode: a request passes `SINGLE_FLIGHT`, so a graph
        proof another reader is running, or one a managed request starts in the background,
        leaves the stored edges as they are and the catalogue reports them `warming`.
        """
        return self._write(
            full=False,
            changed=None if changed is None else list(changed),
            deleted=() if deleted is None else list(deleted),
            expected=expected,
            limit=limit,
            freshness_stamp=freshness_stamp,
            fill_tags=fill_tags,
            prove=prove,
        )

    def _write(
        self,
        *,
        full: bool,
        changed: list[str] | None = None,
        deleted: Iterable[str] = (),
        expected: Mapping[str, freshness.FileSignature] | None = None,
        limit: int | None = None,
        freshness_stamp: str | None = None,
        fill_tags: bool = False,
        prove: bool | str = True,
        named: list[str] | None = None,
    ) -> dict[str, Any]:
        foreground_priority.check_cancelled()
        if disabled():
            return {"entries": 0, "generation": 0, "disabled": True}
        started = _behind_seq()
        deleted = list(deleted)
        conn = self._connect(named=named is not None)
        if conn is None:
            # A named fold runs inside the store's derivation transaction: a sidecar that cannot open leaves the
            # pages owed to the whole fold instead of failing the page's own derived rows for as long as it stays shut.
            return {"generation": 0, "changed": False, "folded": 0, "owed": True} if named is not None else {
                "entries": 0, "generation": 0, "unavailable": True,
            }
        for _attempt in range(WRITE_ATTEMPTS):
            token = sidecar_store.read_meta_token(conn)
            try:
                plan = _Fold(self.vault_root, conn, prove=prove, only=named)
            except working_set_index.ManifestReadBudgetExhausted:
                # The budget cut the collection set off, so nothing is folded or committed; a caller serves the stored rows as behind.
                return {"entries": 0, "generation": 0, "unavailable": True}
            if named is None:
                plan.decide(
                    full=full or not self.built(),
                    changed=changed,
                    deleted=list(deleted),
                    expected=expected,
                    limit=limit,
                    fill_tags=fill_tags,
                )
            elif not plan.decide_named():
                return {"generation": token[1], "changed": False, "folded": 0, "owed": True}
            foreground_priority.check_cancelled()
            log_entry = working_set_index.log_entry_at(self.vault_root, freshness_stamp)
            try:
                conn.execute("BEGIN IMMEDIATE")
                if sidecar_store.read_meta_token(conn) != token:
                    # Another writer committed while this fold read the vault: its rows are newer than the ones read here.
                    conn.rollback()
                    continue
                # Rows of a named fold keep the edges as they are, so they also keep what a rebuild owes.
                owed = None if named is not None else full and plan.edge_state != EDGES_AVAILABLE
                moved = plan.commit(conn, freshness_stamp=freshness_stamp, log_entry=log_entry, edges_owed=owed)
                generation = (
                    sidecar_store.bump_meta(conn, "generation") if moved else sidecar_store.read_meta_token(conn)[1]
                )
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
                log.warning("context catalogue write failed", exc_info=True)
                return {"entries": 0, "generation": 0, "unavailable": True}
            if named is not None or changed is None:
                # The fold read the vault after every mark issued before it began; a page it left pending stays marked.
                _settle_behind(self.vault_root, named, started, plan.pending)
            else:
                _settle_behind(self.vault_root, [plan._relative(rel) for rel in (*changed, *deleted)], started, plan.pending)  # noqa: SLF001
            if named is not None:
                # A named fold counts the rows it judged, not the catalogue's.
                return {"generation": generation, "changed": moved, "folded": plan.folded, "pending": len(plan.pending)}
            return {
                "entries": plan.entry_count,
                "generation": generation,
                "changed": moved,
                "folded": plan.folded,
                "pending": len(plan.pending),
                "deferred": plan.deferred,
                "edges_read": int(plan.edges_read),
            }
        return {"entries": 0, "generation": 0, "unavailable": True}


_ENTRY_COLUMNS = (
    "entry_id", "kind", "anchor_kind", "path", "ref", "title", "description", "description_origin",
    "status", "lifecycle_class", "activity", "thread_key", "thread_order", "source_signature", "stance", "skill",
    "profile", "self_mark", "entity_type", "collection_profile", "skill_mode", "skill_when", "corrections",
    "replacements",
)

#: The values of the meta key `entry_tags_filled`: how much the last full fold stored. A release from before the
#: corrections knows `TAGS_FILLED` only, so it folds again and leaves that value, and this release then folds again.
TAGS_FILLED = "1"
CORRECTIONS_FILLED = "2"


def _grouped(
    conn: sqlite3.Connection, table: str, column: str, ids: list[str] | None = None, *, yielding: bool = False
) -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}
    rows = _selected(
        conn, f"SELECT entry_id, {column} FROM {table}", "entry_id", ids,
        yielding=yielding, order_by=("entry_id", column),
    )
    for entry_id, value in rows:
        out.setdefault(entry_id, []).append(value)
    return {entry_id: tuple(values) for entry_id, values in out.items()}


def _load(
    conn: sqlite3.Connection, *, opened: Callable[[str], bool] | None, kind: str | None = None,
    ids: list[str] | None = None, yielding: bool = False,
) -> tuple[Entry, ...]:
    """Rows with their declarations: all of them, one kind, or the named ids, each only where `opened` gives its page.

    `yielding` pauses a read of whole tables for a request in flight (`_scanned`).
    """
    columns = _ENTRY_COLUMNS
    declared = {
        table: _grouped(conn, table, column, ids, yielding=yielding)
        for table, column in (
            ("declared_topics_raw", "raw"), ("entry_projects", "project_key"), ("source_refs", "ref"),
            ("entry_tags", "tag"),
        )
    }
    rows: Iterable[tuple[Any, ...]]
    if ids is None:
        sql = f"SELECT {', '.join(columns)} FROM entries" + ("" if kind is None else " WHERE kind = ?")
        # Streamed, so a pause between batches also covers the entries built from the rows before it.
        rows = _scanned(conn.execute(sql + " ORDER BY entry_id", () if kind is None else (kind,)), yielding)
    else:
        rows = sorted(_selected(conn, f"SELECT {', '.join(columns)} FROM entries", "entry_id", ids), key=lambda row: row[0])
    out = []
    for row in rows:
        values = dict(zip(columns, row, strict=True))
        if opened is not None and values["path"] and not opened(values["path"]):
            continue
        values["stance"] = bool(values["stance"])
        values["profile"] = bool(values["profile"])
        values["self_mark"] = bool(values["self_mark"])
        entry_id = values["entry_id"]
        out.append(
            Entry(
                **values,
                topics=declared["declared_topics_raw"].get(entry_id, ()),
                projects=declared["entry_projects"].get(entry_id, ()),
                sources=declared["source_refs"].get(entry_id, ()),
                tags=declared["entry_tags"].get(entry_id, ()),
            )
        )
    return tuple(out)


class _Fold:
    """One update's decisions: what to fold, what to remove, what stays pending.

    Built outside any write transaction from the vault and the stored rows, where
    a fold of the vault pauses for a request in flight; `commit` then applies it
    inside one `BEGIN IMMEDIATE`, diffing the digests of the rows the fold touched
    and the pending set against the rows as they are at that moment. The edge diff
    is decided in the read phase (`_diff_edges`); the token check in `_write` makes
    a concurrent writer send the fold back to decide again, so none is overwritten.
    """

    def __init__(
        self, vault_root: Path, conn: sqlite3.Connection, *, prove: bool | str = True, only: Iterable[str] | None = None
    ) -> None:
        from . import activation_conventions, record_governance, structured_collections

        self.root = vault_root
        #: The paths a named fold judges, each alone; None for a fold of the vault. A collection's manifest,
        #: known by its fixed file name, is left to the whole fold, as only that fold reads the collection set.
        self.only = None if only is None else sorted({
            rel for rel in map(self._relative, only) if rel.rpartition("/")[2] != structured_collections.MANIFEST_FILENAME
        })
        # The frontmatter keys of the identity role, read once: a fold judges every page by them.
        self.identity_fields = page_fields.identity_fields(vault_root)
        self.prove = prove
        self.registry = activation_conventions.load_conventions(vault_root)
        self.skip_folders = self.registry.conventions.skip_folders
        self.in_walk = working_set_index._kb_walk_member(self.skip_folders)  # noqa: SLF001 - the one KB walk's rule
        # Whether the store holds the pages: the fold then keys a stored page on the store's
        # signature, as its file may lag, or be absent.
        self.store = find_corpus.store_serves(vault_root)
        #: A stored page's signature as this fold read it, listed or asked of the store; None for
        #: a page that a file answers for.
        self.signatures: dict[str, freshness.FileSignature | None] = {}
        self.basis = lifecycle_statuses.Basis(vault_root)
        self.types = note_types.Basis(vault_root)
        index = working_set_index.WorkingSetIndex(vault_root)
        anchor_rows: Iterable[tuple[str, str, str]] | None
        if self.only is None:
            #: The projects that the mirrored anchors are of. Read before them, so that it is never newer than they are.
            self.project_registry_hash = index.project_registry_hash()
            self.activation_token = index.token()
            anchors = index.anchors()
            # A page anchor's id is its page; plan and project anchors have no page of their own.
            # Records manifests are anchors too, but they enter as collections below.
            anchor_rows = ((row.anchor_id, row.path, row.kind) for row in anchors)
            self.other_anchors = [row for row in anchors if row.anchor_id != row.path and row.kind != KIND_COLLECTION]
            self.collections = _collections(vault_root, self.activation_token)
        else:
            anchor_rows = index.anchor_rows_by_id(self.only)
            self.other_anchors = []
            self.collections = {}
        self.page_anchor_kinds = None if anchor_rows is None else {
            path: kind for anchor_id, path, kind in anchor_rows if anchor_id == path and kind != KIND_COLLECTION
        }
        self.thread_folders = recap_folder.recap_folders(vault_root)
        #: Whether this fold's read phase may pause for a request in flight. A named fold runs inside the
        #: store's derivation transaction and holds its writer, which requests wait on, so it never pauses.
        self.paced = self.only is None
        self.conn = conn
        self.stored = {row.entry_id: row for row in _stored(conn, self.only, yielding=self.paced)}
        self.stored_pending = {
            str(path) for (path,) in _selected(conn, "SELECT path FROM pending", "path", self.only, yielding=self.paced)
        }
        self.meta = {str(key): str(value) for key, value in conn.execute("SELECT key, value FROM catalogue_meta")}
        self.new: dict[str, Entry] = {}
        self.removed: set[str] = set()
        self.pending: dict[str, str] = {}
        self.folded = 0
        self.deferred = 0
        self.entry_count = 0
        #: The replacements that the store holds, by page; None asks for each page (`_replacements_of`).
        self.replacements: Mapping[str, Sequence[tuple[str, str]]] | None = None
        #: The relation registry of each instance whose pages a whole fold reads, loaded once.
        self.relations: dict[str | None, relation_registry.RelationRegistry] | None = {} if self.only is None else None
        self.full = False
        self.edge_state = ""
        self.edges_read = False
        self.graph_token = ""
        self.expected: dict[str, freshness.FileSignature] = {}
        self.edges: list[tuple[str, str]] = []
        #: The entry ids a commit compares digests for; None compares every stored row.
        self.touched: list[str] | None = None
        #: The edge rows the commit deletes and inserts, decided in the read phase (`_diff_edges`).
        self.edge_changes: tuple[list[tuple[str, str]], list[tuple[str, str]]] = ([], [])
        self._kinds: dict[str, tuple[str, str] | None] = {}
        #: The manifests that `hold_manifest` read from the store, parsed: their files are written later.
        self.manifest_pages: dict[str, find_corpus.ParsedPage | None] = {}
        # The set is the activation index's, which a new manifest in the store does not move by itself.
        stored = record_governance.stored_manifest_hashes(vault_root) if self.collections else {}
        for rel in [rel for rel, (_, held) in self.collections.items() if stored.get(rel, held) != held]:
            self.hold_manifest(rel)

    def hold_manifest(self, rel: str) -> bool:
        """Read one collection's manifest as it is now, for the fold of its page; False when it cannot be read now.

        The set that a whole fold judges by may be older than the manifest. A manifest that is gone or no longer parses
        is no collection, as in that set.
        """
        from . import record_governance, structured_collections
        from .cli_ops import OpError
        from .collection_store.connection import CollectionStoreError
        from .governance import principal

        # Every audience shares what a whole fold stores, so the owner reads for it, as for the set (`collection_manifests`).
        reader = principal.owner_local_producer(self.root, "context_catalogue") if self.only is None else nullcontext()
        try:
            with reader:
                manifest, text = record_governance.manifest_now(self.root, rel)
        except structured_collections.CollectionError as error:
            if error.code == structured_collections.STORE_UNAVAILABLE:
                return False
            self.collections.pop(rel, None)
        except (CollectionStoreError, OpError, OSError):
            return False
        else:
            self.collections[rel] = manifest, manifest.manifest_version.hash
            if text is not None:
                self.manifest_pages[rel] = find_corpus.parse_page(
                    self.root / rel, 0.0, self.root, content=text.encode("utf-8")
                )
        self._kinds.pop(rel, None)
        return True

    # -- deciding ----------------------------------------------------------- #

    def decide(
        self,
        *,
        full: bool,
        changed: list[str] | None,
        deleted: list[str],
        expected: Mapping[str, freshness.FileSignature] | None,
        limit: int | None,
        fill_tags: bool = False,
    ) -> None:
        basis = _basis_state(self.basis, self.meta.get("status_dependency"))
        self.expected = {self._relative(path): signature for path, signature in (expected or {}).items()}
        self.full = full or self._owes_full(basis, fill_tags=fill_tags)
        # Read before the pages: a replacement that moves from here on differs from its row at the next fold.
        self.replacements = self._stored_replacements()
        walked: dict[str, Path] | None = None
        if self.full or changed is None:
            # The activation index's listing: the store's pages in store mode, as that index lists them.
            corpus = find_corpus.corpus_paths(
                self.root,
                "kb",
                lambda **walk: working_set_index._walk_kb(self.root, skip_folders=self.skip_folders, **walk),  # noqa: SLF001 - the one KB walk
                member=self.in_walk,
                with_closed_pages=True,  # The catalogue keeps a row of each page. `context_views` leaves them out.
            )
            self.signatures.update(find_corpus.stored_signatures(corpus))
            walked = {self._relative(path): path for path in corpus}
        gone = {self._relative(path) for path in deleted}
        if self.full:
            candidates = set(walked or ()) | set(self.collections)
        elif changed is None:
            candidates = self._diff_candidates(walked or {})
        else:
            candidates = self._delta_candidates(changed)
        if not self.full:
            candidates |= self._replacement_candidates()
        if basis == "unclassified":
            # The status registry was unreadable at the last fold: retry the entries it left unclassified.
            candidates.update(row.path for row in self.stored.values() if row.lifecycle_class is None and row.path)
        candidates -= gone
        self.removed.update(gone & set(self.stored))
        wanted = self._eligible(candidates, walked)
        if walked is not None and not self.full:
            present = {rel for rel in {*walked, *self.collections} if self._kind(rel) is not None}
            self.removed.update(
                entry_id for entry_id, row in self.stored.items() if entry_id == row.path and entry_id not in present
            )
        ordered = sorted(wanted)
        # A full fold is the background job: the bound is for inline bursts, and a half-built catalogue is not built.
        to_fold = ordered if limit is None or self.full else ordered[:limit]
        for rel in ordered[len(to_fold):]:
            self.pending[rel] = PENDING_DEFERRED
            self.deferred += 1
        for rel in foreground_priority.yielding_in_bulk(to_fold):
            foreground_priority.check_cancelled()
            self._fold_path(rel)
        self._mirror_other_anchors()
        if self.full:
            self.removed.update(
                entry_id for entry_id in self.stored if entry_id not in self.new and entry_id not in self.pending
            )
        self.removed.difference_update(self.new)
        self._read_edges()
        self._diff_edges()
        self.entry_count = len((set(self.stored) - self.removed) | set(self.new))
        # The commit consults the digests of these rows alone. A full fold touches nearly every row,
        # so it reads the table at once instead of naming every id.
        self.touched = None if self.full else sorted(set(self.new) | self.removed)

    def decide_named(self) -> bool:
        """Fold the named paths alone; False, deciding nothing, while the catalogue owes a full fold.

        A named fold judges no other row or pending path and mirrors no anchor. It reads no graph
        either: it runs inside the store transaction that derives the graph rows of its pages, which
        a reader cannot see yet. It leaves the stored graph token behind, so the next fold pulls.
        """
        if (
            self.page_anchor_kinds is None
            or self.meta.get("built") != _built_basis()
            or self._owes_full(_basis_state(self.basis, self.meta.get("status_dependency")), fill_tags=True)
        ):
            # An unreadable anchor projection leaves the paths to the whole fold along with the catalogue's other rows.
            return False
        for rel in sorted(self._eligible(set(self.only or ()), None)):
            self._fold_path(rel)
        self.removed.difference_update(self.new)
        return True

    def _as_producer(self) -> AbstractContextManager[None]:
        """A whole fold reads as the owner, as every audience shares its rows (`hold_manifest`)."""
        from .governance import principal

        return principal.owner_local_producer(self.root, "context_catalogue") if self.only is None else nullcontext()

    def _stored_replacements(self) -> Mapping[str, Sequence[tuple[str, str]]] | None:
        """Every replacement that the store holds, by page, read at once; None when it cannot be read."""
        from . import unit_edges

        try:
            with self._as_producer():
                return unit_edges.current_supersessions(self.root, None, relation_registry.load_registry(self.root))
        except Exception:  # noqa: BLE001 - each page that is folded then asks for itself
            log.warning("context catalogue: the stored replacements could not be read at once", exc_info=True)
            return None

    def _replacements_of(self, rel: str) -> Sequence[tuple[str, str]] | None:
        """The replacements that the store holds for one page; None when they cannot be read."""
        from . import unit_edges

        if self.replacements is not None:
            return self.replacements.get(rel, ())
        try:
            with self._as_producer():
                return unit_edges.current_supersessions(
                    self.root, (rel,), relation_registry.load_registry(self.root),
                ).get(rel, ())
        except Exception:  # noqa: BLE001 - the row says that they were not read, and a later fold reads them
            log.warning("context catalogue: the stored replacements of a page could not be read", exc_info=True)
            return None

    def _replacement_candidates(self) -> set[str]:
        """Pages whose stored replacements are not the ones that their row was made with."""
        if self.replacements is None:
            return set()
        return {
            row.path for entry_id, row in self.stored.items()
            if entry_id == row.path and row.replacements != _replacement_state(self.replacements.get(row.path, ()))
        }

    def _corrections(
        self, rel: str, frontmatter: Mapping[str, Any], body: str, replacements: Sequence[tuple[str, str]] | None,
    ) -> tuple[page_preview.Correction, ...]:
        with self._as_producer():
            return page_preview.of_page(
                self.root, rel, frontmatter, body, stored={rel: replacements or ()}, registries=self.relations,
            )

    def _owes_full(self, basis: str, *, fill_tags: bool) -> bool:
        """Whether only a fold of every page brings the rows to the vault."""
        return (
            # A moved status registry or conventions file can change any row's class or kind.
            basis == "moved"
            or self.meta.get("conventions_hash") != self.registry.conventions_hash
            # Rows from before `entry_tags` or `corrections` lack them: one full fold stores them, with no wipe.
            or (fill_tags and self.meta.get("entry_tags_filled") != CORRECTIONS_FILLED)
        )

    def _read_edges(self) -> None:
        """Pull the membership edges from the graph, unless it has not moved since the last pull.

        The graph's generation token is read first, so a graph write between the
        token and the pull leaves an older token stored and the next fold pulls
        again. A page entry the catalogue does not hold yet is pulled for
        whatever the token says: the graph may have indexed it before the
        catalogue did.
        """
        with call_spans.span("recall.working_set.catalogue.graph"):
            self._pull_edges()

    def _pull_edges(self) -> None:
        token = _graph_token(self.root, self.prove)
        if token == GRAPH_UNPROVEN:
            # Another reader's proof, or the background proof a managed request started, is running: keep the stored edges and pull at the next fold.
            self.edge_state, self.graph_token = EDGES_WARMING, ""
            return
        new_source = any(entry_id == entry.path and entry_id not in self.stored for entry_id, entry in self.new.items())
        if (
            token
            and not new_source
            and self.meta.get("graph_state") == EDGES_AVAILABLE
            and self.meta.get("graph_token") == token
        ):
            self.edge_state, self.graph_token = EDGES_AVAILABLE, token
            return  # the stored edges are the graph's edges at this token
        self.edge_state, self.edges = _membership_edges(self.root, self.prove)
        self.edges_read = True
        self.graph_token = token if self.edge_state == EDGES_AVAILABLE else ""

    def _diff_edges(self) -> None:
        """Compare the pulled edges with every stored edge, as the commit will leave the entries.

        It runs in the read phase, where it may pause, and not under the commit's write lock, which a named fold
        waits on. It is exact: every commit to the sidecar bumps its generation, so when the fold's token check
        passes, the rows read here are the rows its commit writes over.
        """
        if not self.edges_read or self.edge_state != EDGES_AVAILABLE:
            return  # a graph miss, or a graph that has not moved, leaves the stored edges as they were
        # A removed entry's edges go with its row; a replaced entry keeps its edges for this compare.
        dropped = self.removed & self.stored.keys()
        paths = {entry_id: row.path for entry_id, row in self.stored.items() if entry_id not in dropped}
        paths.update((entry_id, entry.path) for entry_id, entry in self.new.items())
        sources = {entry_id for entry_id, path in paths.items() if entry_id == path}
        desired = {(src, dst) for src, dst in self.edges if src in sources}
        stored = {
            (str(src), str(dst))
            for src, dst in _selected(
                self.conn, "SELECT entry_id, target_path FROM membership_edges", "entry_id", None, yielding=self.paced
            )
            if str(src) not in dropped
        }
        self.edge_changes = (sorted(stored - desired), sorted(desired - stored))

    def _relative(self, path: str | Path) -> str:
        candidate = Path(path)
        if candidate.is_absolute():
            try:
                return vault.relative_posix(candidate, self.root)
            except ValueError:
                return candidate.as_posix()
        return candidate.as_posix()

    def _kind(self, rel: str) -> tuple[str, str] | None:
        if rel not in self._kinds:
            self._kinds[rel] = self._kind_of(rel)
        return self._kinds[rel]

    def _paced(self, items: Iterable[str]) -> Iterable[str]:
        """`items`, with a pause for a request in flight before each one when this fold may pause."""
        return foreground_priority.yielding_in_bulk(items) if self.paced else items

    def _diff_candidates(self, walked: dict[str, Path]) -> set[str]:
        """Pages whose signature, kind or pending state says their row is behind."""
        out = set(self.stored_pending)
        for rel in self._paced((*walked, *(rel for rel in self.collections if rel not in walked))):
            kind = self._kind(rel)
            if kind is None:
                continue
            row = self.stored.get(rel)
            if (
                row is None
                or (row.kind, row.anchor_kind) != kind
                or row.source_signature != self._signature(rel)
                or (kind[0] == KIND_COLLECTION and row.collection_profile != self._collection_profile(rel))
            ):
                out.add(rel)
        return out

    def _delta_candidates(self, changed: list[str]) -> set[str]:
        out = {self._relative(path) for path in changed}
        out.update(self.stored_pending)
        for rel in self.collections:
            row = self.stored.get(rel)
            if (
                row is None
                or row.source_signature != self._signature(rel)
                or row.collection_profile != self._collection_profile(rel)
            ):
                out.add(rel)
        if self.meta.get("activation_token") != json.dumps(list(self.activation_token)):
            # Anchors moved, so a stored page may have become or stopped being one.
            for entry_id in self._paced(self.stored):
                row = self.stored[entry_id]
                if entry_id == row.path and self._kind(row.path) != (row.kind, row.anchor_kind):
                    out.add(row.path)
        return out

    def _eligible(self, candidates: set[str], walked: dict[str, Path] | None) -> set[str]:
        """The candidates that are entries; a candidate that is not one loses any row it had."""
        wanted: set[str] = set()
        for rel in self._paced(candidates):
            reachable = (rel in walked) if walked is not None else self.in_walk(rel)
            if (reachable or rel in self.collections) and self._kind(rel) is not None and self._holds(rel):
                wanted.add(rel)
            elif rel in self.stored:
                self.removed.add(rel)
        return wanted

    def _holds(self, rel: str) -> bool:
        """Whether the page exists: for a page the fold listed, its listing; else the store's answer, or the file's."""
        if not self.store:
            return (self.root / rel).is_file()
        from .vault_store import read

        return self.signatures.get(rel) is not None or read.holds_file(self.root, rel)

    def _kind_of(self, rel: str) -> tuple[str, str] | None:
        """`(kind, anchor_kind)` a page is, or None when it is not an entry. Anchor, collection, thread, then note."""
        if self.page_anchor_kinds and (anchor_kind := self.page_anchor_kinds.get(rel)) is not None:
            return KIND_ANCHOR, anchor_kind
        if rel in self.collections:
            return KIND_COLLECTION, ""
        folder, _, name = rel.rpartition("/")
        if folder in self.thread_folders:
            return (KIND_THREAD, "") if episode_capture.filename_parts(name) is not None else None
        from . import recall_policy

        if (
            working_set_index.is_navigation_page(rel)
            or vault.in_excluded_scan_dir(rel)
            or vault.in_append_only_tree(rel) is not None
            or recall_policy.is_structured_only_path(self.root, rel)
        ):
            return None
        return KIND_NOTE, ""

    def _collection_profile(self, rel: str) -> str:
        manifest = self.collections.get(rel)
        return manifest[0].semantic_profile if manifest is not None else ""

    def _stored_signature(self, rel: str) -> freshness.FileSignature | None:
        """The store's signature for a page it serves, None for a page a file answers for.

        A page the store serves but lacks raises `FileNotFoundError`, as a stat of a missing file does.
        """
        if not self.store:
            return None
        if rel not in self.signatures:
            self.signatures[rel] = find_corpus.stored_page_signature(self.root / rel, self.root)
        return self.signatures[rel]

    def _signature(self, rel: str) -> str:
        """The page's signature, joined with its manifest's when it is a collection manifest."""
        try:
            stored = self._stored_signature(rel)
        except OSError:
            stored = None  # the page is gone: the file's stat gives the empty signature
        file_signature = working_set_index._source_signature(self.root / rel, stored)  # noqa: SLF001 - the activation index's own page signature
        manifest = self.collections.get(rel)
        return file_signature if manifest is None or not manifest[1] else f"{manifest[1]}|{file_signature}"

    # -- folding ------------------------------------------------------------ #

    def _fold_path(self, rel: str, *, manifest: bool = False) -> None:
        absolute = self.root / rel
        try:
            stored = self._stored_signature(rel)
            before = freshness.stat_signature(absolute) if stored is None else stored
        except OSError:
            self.removed.add(rel)
            return
        pinned = self.expected.get(rel)
        if pinned is not None and tuple(pinned) != before:
            self.pending[rel] = PENDING_CHANGED
            return
        # Read after `before`, so a manifest that changes from here on leaves the page pending like any other page.
        if (manifest or rel in self.collections) and not self.hold_manifest(rel):
            self.pending[rel] = PENDING_CHANGED
            return
        kind = self._kind(rel)
        if kind is None:
            self.removed.add(rel)
            return
        signature = self._signature(rel)
        page = self.manifest_pages[rel] if rel in self.manifest_pages else _read_page(absolute, self.root)
        if stored is not None:
            # The read takes its own store snapshot. A read that lands on a newer revision leaves
            # this fold's signature behind the next listing's, so the next fold folds the page again.
            unchanged = True
        else:
            try:
                unchanged = freshness.stat_signature(absolute) == before
            except OSError:
                unchanged = False
        if not unchanged:
            # Publishing the parse would present bytes the file no longer has as current.
            self.pending[rel] = PENDING_CHANGED
            return
        if page is None:
            self.removed.add(rel)
            return
        self.new[rel] = self._page_entry(rel, page, kind, signature)
        self.folded += 1

    def _page_entry(self, rel: str, page: Any, kind: tuple[str, str], signature: str) -> Entry:
        frontmatter = page.frontmatter if isinstance(page.frontmatter, dict) else {}
        entry_kind, anchor_kind = kind
        stem = rel.rpartition("/")[2].removesuffix(".md")
        manifest = self.collections.get(rel)
        titles = [frontmatter.get("title"), page.title, stem]
        status = str(page.status or "").strip()
        if manifest is not None:
            titles.insert(0, getattr(manifest[0], "title", ""))
            status = str(getattr(manifest[0], "lifecycle", "") or status).strip()
        title = _title(*titles)
        skill = vault_skills.recognise(rel, frontmatter)
        # A skill's description says what the page is for; its observations do not correct that.
        replacements = self._replacements_of(rel)
        corrections = () if skill else self._corrections(rel, frontmatter, page.body, replacements)
        # A skill's authored description is what the page says it is for, so it leads the row.
        description, origin = _describe(
            skill.description if skill else frontmatter.get("summary"),
            page.body,
            rel,
            limit=vault_skills.DESCRIPTION_MAX_CHARS if skill else working_set_index.LEDE_MAX_CHARS,
            corrections=corrections,
        )
        thread_key = thread_order = ""
        if entry_kind == KIND_THREAD:
            parts = episode_capture.filename_parts(rel.rpartition("/")[2])
            if parts is not None:  # _kind_of matched this name
                thread_key, thread_order = parts[0], parts[1]
        return Entry(
            entry_id=rel,
            kind=entry_kind,
            anchor_kind=anchor_kind,
            path=rel,
            ref=working_set_index._page_ref(frontmatter),  # noqa: SLF001 - activation's page-ref rule
            title=title,
            description=description,
            description_origin=origin,
            status=status,
            lifecycle_class=self.basis.classify(status, path=rel, frontmatter=frontmatter).lifecycle_class,
            activity=str(page.updated or ""),
            thread_key=thread_key,
            thread_order=thread_order,
            source_signature=signature,
            topics=_sorted_values(frontmatter.get("topics")),
            projects=tuple(sorted(find_corpus.all_projects(frontmatter))),
            sources=_sorted_values(frontmatter.get("sources")),
            tags=_tags(frontmatter.get("tags")),
            stance=frontmatter.get("stance") is True,
            self_mark=any(frontmatter.get(name) is True for name in self.identity_fields),
            entity_type=str(frontmatter.get("entity_type") or "").strip(),
            skill=skill.name if skill else "",
            skill_mode=vault_skills.keys_mode(frontmatter) if skill else "",
            skill_when=vault_skills.when_to_use(frontmatter) if skill else "",
            profile=self.types.selects(activation.normalized_page_type(frontmatter.get("type")), note_types.profile),
            collection_profile=self._collection_profile(rel),
            corrections=page_preview.to_row(corrections),
            replacements=_replacement_state(replacements),
        )

    def _mirror_other_anchors(self) -> None:
        """Plan and project anchors have no page: their row is the activation row, rebuilt every update."""
        wanted = set()
        for row in self.other_anchors:
            wanted.add(row.anchor_id)
            self.new[row.anchor_id] = Entry(
                entry_id=row.anchor_id,
                kind=KIND_ANCHOR,
                anchor_kind=row.kind,
                path=row.path,
                ref=row.ref,
                title=_title(row.title),
                description="",
                description_origin=ORIGIN_NONE,
                status=row.lifecycle,
                lifecycle_class=self.basis.classify(row.lifecycle).lifecycle_class,
                activity="",
                thread_key="",
                thread_order="",
                source_signature="",
                # Activation names a project anchor `project:<key>`; the key is its membership declaration.
                projects=(row.anchor_id.partition(":")[2],) if row.kind == working_set_index.PROJECT_ANCHOR_KIND else (),
            )
        self.removed.update(
            entry_id for entry_id, row in self.stored.items() if entry_id != row.path and entry_id not in wanted
        )

    # -- committing --------------------------------------------------------- #

    def commit(
        self, conn: sqlite3.Connection, *, freshness_stamp: str | None, log_entry: str, edges_owed: bool | None
    ) -> bool:
        """Apply the fold inside the caller's write transaction. True when any row changed."""
        moved = False
        digests = {
            str(entry_id): str(digest)
            for entry_id, digest in _selected(
                conn,
                "SELECT entry_id, entry_digest FROM entries",
                "entry_id",
                self.only if self.only is not None else self.touched,
            )
        }
        for entry_id in sorted(self.removed & set(digests)):
            _delete_entry(conn, entry_id)
            moved = True
        for entry_id, entry in sorted(self.new.items()):
            digest = entry.digest()
            if digests.get(entry_id) == digest:
                continue
            # A replaced entry keeps its edges: the edge commit below diffs them against the graph, and a fold that did not read the graph must not drop them.
            _delete_entry(conn, entry_id, keep_edges=True)
            _insert_entry(conn, entry, digest)
            moved = True
        moved |= self._commit_pending(conn)
        moved |= self._commit_edges(conn)
        if self.only is not None:
            # The state the meta records is the last full or delta fold's: a named fold judged a few rows of it.
            return moved
        for key, value in self._meta_updates(freshness_stamp, log_entry, edges_owed).items():
            conn.execute("INSERT OR REPLACE INTO catalogue_meta (key, value) VALUES (?, ?)", (key, value))
        return moved

    def _commit_pending(self, conn: sqlite3.Connection) -> bool:
        """An update re-examines every pending path, and a named fold its own, so the new set replaces those."""
        stored = {
            str(path): str(reason)
            for path, reason in _selected(conn, "SELECT path, reason FROM pending", "path", self.only)
        }
        if self.pending == stored:
            return False
        if self.only is None:
            conn.execute("DELETE FROM pending")
        else:
            conn.executemany("DELETE FROM pending WHERE path = ?", [(path,) for path in self.only])
        conn.executemany("INSERT INTO pending (path, reason) VALUES (?, ?)", sorted(self.pending.items()))
        return True

    def _commit_edges(self, conn: sqlite3.Connection) -> bool:
        deleted, inserted = self.edge_changes
        if not deleted and not inserted:
            return False
        conn.executemany("DELETE FROM membership_edges WHERE entry_id = ? AND target_path = ?", deleted)
        conn.executemany("INSERT INTO membership_edges (entry_id, target_path) VALUES (?, ?)", inserted)
        return True

    def _meta_updates(self, freshness_stamp: str | None, log_entry: str, edges_owed: bool | None) -> dict[str, str]:
        updates = {
            "built": _built_basis(),
            "conventions_hash": self.registry.conventions_hash,
            "status_dependency": json.dumps(list(self.basis.dependency)),
            "activation_token": json.dumps(list(self.activation_token)),
            "project_registry_hash": self.project_registry_hash,
            "graph_state": self.edge_state,
            "graph_token": self.graph_token,
        }
        if self.full:
            updates["entry_tags_filled"] = CORRECTIONS_FILLED
        if edges_owed is not None:
            updates["edges_owed"] = "1" if edges_owed else ""
        if freshness_stamp is not None:
            updates |= {"freshness_key": freshness_stamp, "freshness_entry": log_entry}
        return updates


#: Bump when a fold reads page bytes differently in a way a served answer depends on.
#: Kept apart from `semantic_index.PARSER_VERSION`, which moves for index-only reasons: each bump
#: here empties the catalogue for one full fold, while map, domain, topic and profile views abstain.
#: Still 1 under the bounded YAML merge reader: the only rows it would refuse are headers past its
#: merge budget, and the skills extension re-reads every served header through that reader anyway.
FOLD_BASIS = 1


def _same_page(held: str, now: str) -> bool:
    """Whether two signatures that the catalogue keeps of a page stand for one state of it.

    The store writes a page's file after the commit, and then gives the page the time of that file. So where the store
    has the page, its revision and size decide, and the time does not.
    """
    if held == now:
        return True
    return held.startswith("store:") and now.startswith("store:") and held.split(":")[2:] == now.split(":")[2:]


def pages_behind(vault_root: Path, held: Mapping[str, str]) -> dict[str, bool]:
    """The pages that the vault has moved past since they were read: True for a changed one, False for one that is gone.

    `held` is each page's entry signature by path. A collection that the store holds is compared by its manifest alone,
    as the store has a new manifest before its file does.
    """
    from . import record_governance

    stored = record_governance.stored_manifest_hashes(vault_root)
    now = working_set_index.page_signatures(vault_root, (path for path in held if path not in stored))
    behind = {}
    for path, signature in held.items():
        manifest, _, page = signature.rpartition("|")  # a collection's signature joins its manifest's in front
        if path in stored:
            if stored[path] != manifest:
                behind[path] = True
        elif not _same_page(page, now[path]):
            behind[path] = bool(now[path])
    return behind


def pages_gone(vault_root: Path, paths: Collection[str]) -> frozenset[str]:
    """Those of these pages that the vault has no more."""
    # No page has this signature, so each one is behind, and says whether it is there.
    behind = pages_behind(vault_root, dict.fromkeys(paths, "unread")) if paths else {}
    return frozenset(path for path, there in behind.items() if not there)


def _built_basis() -> str:
    """Make updates and rollbacks refold entries that another fold basis read; basis 1 keeps the stored "1"."""
    return str(FOLD_BASIS)


def _basis_state(basis: lifecycle_statuses.Basis, raw: str | None) -> str:
    """Whether the status registry that the stored classes came from (`status_dependency`) still holds."""
    try:
        stored = tuple(json.loads(raw)) if raw is not None else None
    except (TypeError, ValueError):
        stored = None
    if stored is None:
        return "moved"
    if basis.matches(stored):  # type: ignore[arg-type]  # a two-string dependency
        return "holds"
    return "unclassified" if vocabulary_registry.dependency_unavailable(stored) else "moved"


def _read_page(absolute: Path, vault_root: Path) -> Any:
    """The one page read of a fold: a seam a test wraps to change a file after it is parsed."""
    return find_corpus.CACHE.get(absolute, vault_root)


def _sorted_values(value: object) -> tuple[str, ...]:
    return tuple(sorted(set(working_set_index._strings(value))))  # noqa: SLF001 - activation's frontmatter string reader


def page_tags(frontmatter: Mapping[str, Any]) -> tuple[str, ...]:
    """A page's tags in carrier form: the rule the fold stores, for a page not yet folded."""
    return _tags(frontmatter.get("tags"))


def page_projects(frontmatter: Mapping[str, Any]) -> frozenset[str]:
    """A page's project keys: the rule the fold stores, for a page not yet folded."""
    return frozenset(find_corpus.all_projects(dict(frontmatter)))


def _folder_segments(path: str) -> list[str]:
    """The folders an entry sits in below the knowledge base, top down, spelled as its path spells them.

    The one rule for folder reach: a folder carrier reaches exactly the entries whose segments start with its own.
    """
    below = managed_split(path)
    return below.split("/")[:-1] if below is not None else []


def folder_of(path: str) -> tuple[str, ...]:
    """An entry's folder segments casefolded, as a folder carrier compares them."""
    return tuple(part.casefold() for part in _folder_segments(path))


def folder_reaches(folder: tuple[str, ...], path: str) -> bool:
    """Whether a folder carrier with these casefolded segments reaches the entry at `path`."""
    return bool(folder) and folder_of(path)[: len(folder)] == folder


def carrier_keys(path: str, *, projects: Iterable[str], tags: Iterable[str]) -> list[tuple[str, str]]:
    """Every carrier a page reaches as `(kind, match)`: each project key, each folder from the top down, each tag.

    The folders are spelled as the path spells them. Whether a carrier may carry a topic is the registry's rule, not this.
    """
    found = [(topic_carriers.KIND_PROJECT, key) for key in projects]
    segments = _folder_segments(path)
    found.extend((topic_carriers.KIND_FOLDER, "/".join(segments[:depth])) for depth in range(1, len(segments) + 1))
    found.extend((topic_carriers.KIND_TAG, tag) for tag in tags)
    return found


def _tags(value: object) -> tuple[str, ...]:
    """The page's frontmatter tags in the form a tag carrier matches; no other field is read."""
    return tuple(sorted({form for tag in _sorted_values(value) if (form := topic_carriers.tag_form(tag))}))


def _title(*candidates: object) -> str:
    """The first candidate that has text once its wikilinks are removed, else empty.

    A title is stored without its links, as a description is (`_describe`).
    """
    from .governance import egress

    for candidate in candidates:
        title = " ".join(egress.without_wikilinks(str(candidate)).split()) if candidate else ""
        if title:
            return title
    return ""


def _plain_lede(body: str, rel: str) -> str:
    """The page's first paragraph on one line, without carriers or links."""
    from . import provenance
    from .governance import egress

    # Read withheld, as the activation signature does: an origin carrier is never a lede.
    prose = egress.without_wikilinks(provenance.withheld_prose(body, owner_path=rel)) if body else ""
    return " ".join(working_set_index.lede(prose).split())


def _describe(
    summary: object, body: str, rel: str, *, limit: int = working_set_index.LEDE_MAX_CHARS,
    corrections: Sequence[page_preview.Correction] = (),
) -> tuple[str, str]:
    """A one-line description and its origin: the authored `summary`, else the page's lede, else none.

    Where the page corrected a claim later, the description says so (`page_preview`). The origin stays that
    of the words before the notice.

    Every wikilink is removed whole before the text is normalised and cut, so no cut
    can fall inside one. A link the egress guard reads would make the description's
    fate depend on whether the linked page exists and is withheld, which tells a
    caller that it exists.
    """
    from .governance import egress

    if isinstance(summary, str):
        summary = " ".join(egress.without_wikilinks(summary).split())
        if summary:
            mark = page_preview.notice(corrections, summary)
            return (page_preview.noted(summary, mark, limit) if mark else summary[:limit]), ORIGIN_AUTHORED
    lede = _plain_lede(body, rel)
    if not lede:
        return "", ORIGIN_NONE
    return page_preview.noted(lede, page_preview.notice(corrections, lede), limit), ORIGIN_LEDE


def _collections(vault_root: Path, token: tuple[int, int, int]) -> dict[str, tuple[Any, str]]:
    """Records and Planning collections by manifest path, each with the hash of the manifest as it was read.

    An entry's signature carries the hash: the store holds a manifest before its file does, and the set published here
    can be older than the file.
    """
    try:
        manifests = working_set_index.collection_manifests(vault_root, token[1], token=token)
    except working_set_index.ManifestReadBudgetExhausted:
        # The fold removes every stored collection that this set lacks, and commits. A set that the budget cut off
        # is unknown, not empty, so the fold stops here, before it opens a transaction.
        raise
    except Exception:  # noqa: BLE001 - an unreadable manifest costs its collection entry, not the fold
        log.debug("context catalogue: collection discovery failed", exc_info=True)
        return {}
    return {
        rel: (manifest, manifest.manifest_version.hash)
        for manifest in manifests if (rel := str(getattr(manifest, "path", "") or ""))
    }


def _graph_token(vault_root: Path, prove: bool | str = True) -> str:
    """The graph sidecar's content generation as a string, `GRAPH_UNPROVEN` while another reader or the background proves it, or "" when it has none to read."""
    from . import epistemic_graph

    try:
        token = epistemic_graph.cache_token(vault_root, prove=prove)
    except Exception:  # noqa: BLE001 - an unreadable graph token means the edges are pulled
        log.debug("context catalogue: graph token unavailable", exc_info=True)
        return ""
    if token == epistemic_graph.UNPROVEN_TOKEN:
        return GRAPH_UNPROVEN
    return json.dumps(list(token)) if token else ""


def _membership_edges(vault_root: Path, prove: bool | str = True) -> tuple[str, list[tuple[str, str]]]:
    """The authored edges of every relation kind with the membership behaviour, or why there are none to read."""
    from . import epistemic_graph

    registry = relation_registry.load_registry(vault_root)
    keys = sorted(registry.keys_with("membership"))
    try:
        result = epistemic_graph.EpistemicGraphIndex(vault_root, prove_cold_snapshots=prove).relation_edges(keys)
    except Exception:  # noqa: BLE001 - a graph miss leaves the stored edges as they were
        log.debug("context catalogue: membership edges unavailable", exc_info=True)
        return "temporarily_unavailable", []
    return result.status, list(result.edges)


def _replacement_state(replacements: Sequence[tuple[str, str]] | None) -> str:
    """Identity of the replacements that the store holds for a page: empty for none, and a mark of its own for unread."""
    if replacements is None:
        return "unread"
    return hashlib.sha256(json.dumps(sorted(replacements)).encode("utf-8")).hexdigest()[:16] if replacements else ""


def _stored(conn: sqlite3.Connection, ids: list[str] | None = None, *, yielding: bool = False) -> list[_Stored]:
    sql = (
        "SELECT entry_id, kind, anchor_kind, path, status, lifecycle_class, source_signature, collection_profile,"
        " replacements FROM entries"
    )
    return [_Stored(*row) for row in _selected(conn, sql, "entry_id", ids, yielding=yielding)]


def _newest(conn: sqlite3.Connection, table: str | None, column: str, keys: list[str]) -> list[Iterator[tuple[str, str]]]:
    """One cursor per chunk of `keys`: the `(activity, entry_id)` of the entries that `table` files under them, newest first.

    A `table` of None names the entries themselves, by `column` (`entry_id`). SQLite orders each chunk, and Python
    takes only the rows a reader asks for.
    """
    cursors: list[Iterator[tuple[str, str]]] = []
    for start in range(0, len(keys), SQL_VARIABLE_CHUNK):
        chunk = keys[start : start + SQL_VARIABLE_CHUNK]
        marks = ", ".join("?" * len(chunk))
        if table is None:
            sql = f"SELECT activity, entry_id FROM entries WHERE {column} IN ({marks}) ORDER BY activity DESC, entry_id"
        else:
            sql = (
                f"SELECT e.activity, e.entry_id FROM {table} t JOIN entries e ON e.entry_id = t.entry_id "
                f"WHERE t.{column} IN ({marks}) ORDER BY e.activity DESC, e.entry_id"
            )
        cursors.append(iter(conn.execute(sql, chunk)))
    return cursors


def _loaded_newest_first(
    conn: sqlite3.Connection, opened: Callable[[str], bool] | None, rows: Iterable[tuple[str, str]],
) -> Iterator[Entry]:
    """The entries of `rows`, newest first and each once, loaded `SHARING_CHUNK` at a time."""
    seen: set[str] = set()
    chunk: list[str] = []
    for _activity, entry_id in rows:
        if entry_id in seen:
            continue
        seen.add(entry_id)
        chunk.append(entry_id)
        if len(chunk) == SHARING_CHUNK:
            yield from _loaded_chunk(conn, opened, chunk)
            chunk = []
    if chunk:
        yield from _loaded_chunk(conn, opened, chunk)


def _loaded_chunk(
    conn: sqlite3.Connection, opened: Callable[[str], bool] | None, ids: list[str],
) -> list[Entry]:
    request_budget.checkpoint()
    # `_load` returns its entries by id; the chunk keeps the order of the read that named them.
    return sorted(_load(conn, opened=opened, ids=ids), key=lambda entry: entry.activity, reverse=True)


def _selected(
    conn: sqlite3.Connection, sql: str, column: str, keys: list[str] | None, *, yielding: bool = False,
    where: str = "", order_by: tuple[str, ...] = (),
) -> Iterable[tuple[Any, ...]]:
    """The rows of `sql`, a query with no WHERE clause; only those whose `column` is in `keys` when given.

    `where`, a fixed condition with no parameters, narrows every read. `order_by`, column names, orders the whole
    read, or each chunk of `keys` (the order within one key holds).
    `yielding` pauses a read of the whole table for a request in flight (`_scanned`).
    """
    narrowed = f" AND ({where})" if where else ""
    ordered = f" ORDER BY {', '.join(order_by)}" if order_by else ""
    if keys is None:
        return _scanned(conn.execute(f"{sql}{f' WHERE ({where})' if where else ''}{ordered}"), yielding)
    return [
        row
        for start in range(0, len(keys), SQL_VARIABLE_CHUNK)
        for row in conn.execute(
            f"{sql} WHERE {column} IN ({', '.join('?' * len(keys[start : start + SQL_VARIABLE_CHUNK]))}){narrowed}{ordered}",
            keys[start : start + SQL_VARIABLE_CHUNK],
        )
    ]


def _scanned(cursor: sqlite3.Cursor, yielding: bool) -> Iterable[tuple[Any, ...]]:
    """The cursor's rows; with `yielding`, `READ_BATCH_ROWS` at a time, with a yield to a request in flight between.

    Only a read outside any write transaction passes `yielding`: a scan paused there holds a WAL read
    snapshot, which no writer waits on. The yield acts only inside a `foreground_priority.bulk` pass.
    """
    if not yielding:
        return cursor
    return _batched(cursor)


def _batched(cursor: sqlite3.Cursor) -> Iterator[tuple[Any, ...]]:
    while batch := cursor.fetchmany(READ_BATCH_ROWS):
        yield from batch
        foreground_priority.yield_in_bulk()


def _delete_entry(conn: sqlite3.Connection, entry_id: str, *, keep_edges: bool = False) -> None:
    for table in ("entries", "declared_topics_raw", "entry_projects", "membership_edges", "source_refs", "entry_tags"):
        if keep_edges and table == "membership_edges":
            continue
        conn.execute(f"DELETE FROM {table} WHERE entry_id = ?", (entry_id,))


def _insert_entry(conn: sqlite3.Connection, entry: Entry, digest: str) -> None:
    values = [getattr(entry, column) for column in _ENTRY_COLUMNS]
    conn.execute(
        f"INSERT INTO entries ({', '.join(_ENTRY_COLUMNS)}, entry_digest) "
        f"VALUES ({', '.join('?' * (len(_ENTRY_COLUMNS) + 1))})",
        (*values, digest),
    )
    for table, column, rows in (
        ("declared_topics_raw", "raw", entry.topics),
        ("entry_projects", "project_key", entry.projects),
        ("source_refs", "ref", entry.sources),
        ("entry_tags", "tag", entry.tags),
    ):
        conn.executemany(f"INSERT INTO {table} (entry_id, {column}) VALUES (?, ?)", [(entry.entry_id, value) for value in rows])


# -- ensure ------------------------------------------------------------------ #

_LOCK = threading.Lock()
_INLINE_LOCKS: dict[Path, threading.Lock] = {}
_CHECKPOINTS: dict[Path, freshness.FreshnessCheckpoint] = {}


class _StoreBasis(NamedTuple):
    """What a store-mode fold reads besides the pages that the change log names. A change to any of
    them can move rows that no page change names, so the advance then diffs the whole vault."""

    lineage: tuple[str | None, str | None]
    overlay: str | None
    registry: str | None
    policy: tuple[str, str]


#: A store-mode vault's audit point at its catalogue's last fold, with the basis that the fold read.
_STORE_POINTS: dict[Path, tuple[int, _StoreBasis]] = {}

#: The vaults whose stored rows this process has found to follow this release's rules (`_rules_hold`).
_RULES_HELD: set[Path] = set()


def keep_current(vault_root: Path) -> bool:
    """Bring a built catalogue to the vault as it is now; False when a retry is owed.

    The derived-sync component calls this once its batch's graph work is done.
    It diffs the whole KB against the stored rows, not only the paths the batch
    names: a move or a delete runs the synchronous fan-out and its old path is
    in no receipt, so the diff is what drops the old entry, and a rename
    arrives as a removed row plus a new one. The activation index comes up to
    date first, because the fold mirrors its anchors and reads the collection
    manifests it publishes. Nothing is owed when the catalogue is switched off
    or was never built: the first read builds it from the vault, and a build in
    flight is caught up by the read path's own freshness delta. The calling
    drain is the background owner here, so this folds inline and schedules
    nothing.
    """
    root = Path(vault_root)
    if disabled() or not sidecar_path(root).exists():
        return True
    catalogue = ContextCatalogue(root)
    try:
        if not catalogue.built():
            return True
        refreshed = working_set_index.WorkingSetIndex(root).update()
        if refreshed.get("unavailable"):
            log.info("context catalogue keep_current retry owed: working-set index unavailable")
            return False
        result = catalogue.update(fill_tags=True)
        if result.get("unavailable") or result.get("pending"):
            log.info(
                "context catalogue keep_current retry owed: update unavailable=%s pending=%s",
                bool(result.get("unavailable")),
                bool(result.get("pending")),
            )
            return False
        # A graph still being built owes the membership edges; its own pipeline publishes them and a retry reads them.
        if catalogue.graph_state() == EDGES_WARMING:
            log.info("context catalogue keep_current retry owed: graph edges still warming")
            return False
        return True
    finally:
        catalogue.close()


def ensure(
    vault_root: Path, *, freshness_stamp: str = ""
) -> tuple[str, ContextCatalogue | None, bool]:
    """Return a usable catalogue, or say why there is not one yet: `(state, catalogue, stale)`.

    `stale` is True when the catalogue may be behind the vault and this call
    could not bring it forward. A managed runtime never walks the vault on the
    calling thread: a cold catalogue answers WARMING while one background pass
    builds it, and a warm one folds only the freshness delta, a bounded burst
    inline and the rest in the background. An unmanaged process has no
    background worker, so it updates inline.
    """
    state, catalogue, unlisted = ensure_unlisted(vault_root, freshness_stamp=freshness_stamp)
    return state, catalogue, unlisted or (catalogue is not None and bool(catalogue.pending()))


def ensure_unlisted(
    vault_root: Path,
    *,
    freshness_stamp: str = "",
    visible: Callable[[str], bool] | None = None,
    registry_visible: bool = True,
    fold: str = FOLD_INLINE,
    abstains_on_lag: bool = False,
) -> tuple[str, ContextCatalogue | None, bool]:
    """`ensure`, naming only the lag that has no list: `(state, catalogue, unlisted)`.

    `unlisted` is True when the catalogue may be behind by work that
    `pending()` does not name: an unbridged freshness delta, a lagging
    activation index, or an update that failed. The paths `pending()` does
    name are the other kind of lag. A reader that serves only some callers
    needs the two apart, because a caller can ask whether a listed path is
    one it may see, and can ask nothing of an unlisted one.

    For a restricted reader (`visible` given), an activation index that lags
    only by pages that reader may not see is not a lag for it (`view_lag`). A
    reader whose map omits the project entries (`registry_visible=False`) is
    not told of a project-registry edit either.

    `fold` says how far a managed runtime advances a warm catalogue here
    (`FOLD_MODES`). A reader that can serve the rows it has, and has another
    thread to bring them forward, passes `defer`: any movement of the vault
    then answers unlisted with no fold and no scheduling, apart from the edges
    that a rebuild owes. The scheduled pass itself passes `background`.

    `abstains_on_lag` says the reader answers warming while the catalogue is
    behind by unlisted work, so a background build scheduled for that lag
    starts without waiting out its gap. When its request holds back the index
    build that it needs too, the fold follows that build.
    """
    if fold not in FOLD_MODES:
        raise ValueError(f"unknown fold mode: {fold!r}")
    if disabled():
        return DISABLED, None, False
    root = Path(vault_root)
    # Anchors are mirrored from the activation index, so it is built and current first.
    state, index, index_stale = working_set_runtime.ensure_index(
        root, freshness_stamp=freshness_stamp, visible=visible, registry_visible=registry_visible,
        abstains_on_lag=abstains_on_lag,
    )
    if state != READY or index is None:
        return state, None, False
    catalogue = ContextCatalogue(root)
    if not catalogue.readable():
        return UNAVAILABLE, None, False
    if not catalogue.built():
        if _managed() and fold != FOLD_BACKGROUND:
            _schedule(root, freshness_stamp, "not_built", cold=True)
            build_record.note_warming(
                build_record.WAITING_ON_CONTEXT_CATALOGUE, working_set_runtime.background_build_state(root)
            )
            return WARMING, None, False
        with _inline_lock(root.absolute()):
            if not catalogue.built():
                # With no state recorded, the next recall would call these new rows older than the vault.
                keep = _point_of_fold(root)
                result = catalogue.rebuild(freshness_stamp=freshness_stamp or None)
                keep(result)
                if result.get("unavailable"):
                    return UNAVAILABLE, None, False
        return READY, catalogue, index_stale
    if not _managed():
        if (
            freshness_stamp and catalogue.freshness_stamp() == freshness_stamp
            # A new project moves the activation index and no page, so the stamp alone does not tell of it.
            and catalogue.mirrored_activation_token() == json.dumps(list(index.token()))
            and not catalogue.pending() and catalogue.corrections_filled() and not catalogue.edges_owed()
            and _rules_hold(root, catalogue)
        ):
            return READY, catalogue, index_stale
        with _inline_lock(root.absolute()):
            result = catalogue.update(freshness_stamp=freshness_stamp or None, fill_tags=True)
        return READY, catalogue, index_stale or bool(result.get("unavailable"))
    if index_stale and abstains_on_lag and working_set_runtime.fold_after_held_index(root):
        return READY, catalogue, True  # its reader needs that index build too, and a fold before it would not mirror it
    unlisted = _advance(root, catalogue, index, freshness_stamp, fold, visible, registry_visible, cold=abstains_on_lag)
    return READY, catalogue, unlisted or index_stale


def _advance(
    root: Path, catalogue: ContextCatalogue, index: working_set_index.WorkingSetIndex, freshness_stamp: str, fold: str,
    visible: Callable[[str], bool] | None = None, registry_visible: bool = True, *, cold: bool = False,
) -> bool:
    """Fold the freshness delta of a warm catalogue; True when it may be behind by work `pending()` cannot list.

    `cold` starts a pass scheduled for such work without its gap, for a reader that abstains until it lands. A reader
    with `visible` is not told of a movement that shows nothing it may see (`view_lag.catalogue_only_withheld`): it
    would learn that something else changed. The two folds that every row needs, moved by no page, are told to all.
    """
    # A catalogue from before `entry_tags` or the corrections serves its rows, marked stale, while one background fold
    # stores them.
    if not catalogue.corrections_filled():
        # The fill is a full fold, so it also brings in the freshness delta.
        return _catch_up(root, freshness_stamp, fold, "corrections_not_filled", cold=cold)
    if not _rules_hold(root, catalogue):
        return _catch_up(root, freshness_stamp, fold, "rules_moved", cold=cold)
    if fold == FOLD_BACKGROUND and _graph_arrived(root, catalogue):
        return _catch_up(root, freshness_stamp, fold, "graph_published", cold=cold)
    if catalogue.edges_owed():
        # One more pull, as the reader after a rebuild has always made. The page rows are current, so no reader is told.
        # A deferring reader asks for it too: its map matches the stamp, so no other pass would ever pay this debt.
        _catch_up(root, freshness_stamp, FOLD_INLINE if fold == FOLD_DEFER else fold, "edges_owed", cold=cold)
    return _advance_delta(root, catalogue, index, freshness_stamp, fold, cold=cold) and (
        visible is None
        or not view_lag.catalogue_only_withheld(root, catalogue, index, visible, registry_visible=registry_visible)
    )


def _graph_arrived(root: Path, catalogue: ContextCatalogue) -> bool:
    """Whether the last fold found no graph to read membership edges from, and one can be read now.

    A graph that a publication brings moves no page, so the freshness delta alone never asks for its edges.
    """
    return catalogue.graph_state() == EDGES_WARMING and _graph_token(root) not in ("", GRAPH_UNPROVEN)


def _rules_hold(root: Path, catalogue: ContextCatalogue) -> bool:
    """Whether the stored rows follow the status registry and the conventions, asked until they do, once a process.

    An edit of either moves the freshness stamp. A release that ships another status pack or other conventions moves
    nothing, so its first request asks: the rows would otherwise keep the earlier classes until the next whole fold.
    """
    key = root.absolute()
    if key not in _RULES_HELD:
        if not catalogue.follows_rules():
            return False
        _RULES_HELD.add(key)
    return True


def _catch_up(root: Path, freshness_stamp: str, fold: str, reason: str, *, cold: bool = False) -> bool:
    """The full fold a catalogue owes: run it here for the scheduled pass, else leave it to that pass.

    `reason` names the trigger that the fold logs. True when the catalogue stays behind by work
    `pending()` cannot list.
    """
    if fold == FOLD_BACKGROUND:
        return bool(_fold_all(root, freshness_stamp, reason).get("unavailable"))
    if fold == FOLD_INLINE:
        _schedule(root, freshness_stamp, reason, cold=cold)
    return True


def _advance_delta(
    root: Path, catalogue: ContextCatalogue, index: working_set_index.WorkingSetIndex, freshness_stamp: str, fold: str,
    *, cold: bool = False,
) -> bool:
    """The freshness-delta half of `_advance`."""
    pending = catalogue.pending()
    mirrored = catalogue.mirrored_activation_token() == json.dumps(list(index.token()))
    if (
        freshness_stamp and catalogue.freshness_stamp() == freshness_stamp and mirrored and not pending
        # A store's key covers its pages. No collection's manifest is one, so each is compared by itself.
        and not (find_corpus.store_serves(root) and pages_behind(root, catalogue.collection_signatures()))
    ):
        return False  # the vault has not moved since the last fold
    if fold == FOLD_DEFER:
        return True  # the rows stored now are served as they are, and the scheduled pass folds the movement
    key = root.absolute()
    if find_corpus.store_serves(root):
        # Only the vault's one background job may write both the rows and their audit point.
        # An older request snapshot could otherwise publish its rows after a newer fold.
        if fold == FOLD_INLINE:
            _schedule(root, freshness_stamp, None, cold=cold)
            return True
        return _advance_by_store_log(root, catalogue, freshness_stamp)
    checkpoint = _CHECKPOINTS.get(key)
    if checkpoint is None or not _kb_delta_bridges(root):
        reason = "no_checkpoint" if checkpoint is None else "kb_registry_not_live"
        return _catch_up(root, freshness_stamp, fold, reason, cold=cold)
    delta = freshness.delta_since(root, "kb", checkpoint)
    if not delta.complete:
        return _catch_up(root, freshness_stamp, fold, "delta_incomplete", cold=cold)
    # An earlier request's pass may have folded this delta already, under its own key. The pass then stores this one's:
    # a reader that defers compares the keys alone, and would take the catalogue for behind until the next change.
    unnamed = fold == FOLD_BACKGROUND and freshness_stamp and catalogue.freshness_stamp() != freshness_stamp
    if delta.changed or delta.deleted or pending or not mirrored or unnamed:
        if _fold_delta(
            root, catalogue, delta.changed, delta.deleted, dict(delta.target_signatures), freshness_stamp, fold
        ):
            return True
        _CHECKPOINTS[key] = delta.to
    return False


def _advance_by_store_log(root: Path, catalogue: ContextCatalogue, freshness_stamp: str) -> bool:
    """Fold the store's change log in the background slot shared with whole-vault folds."""
    from .collection_store import connection
    from .vault_store import read

    key = root.absolute()
    since = _STORE_POINTS.get(key)
    if since is None:
        return _catch_up(root, freshness_stamp, FOLD_BACKGROUND, "no_point")
    try:
        with read.snapshot(root) as view:
            basis = _store_basis(root, view)
            named = view.pages_changed_since(since[0]) if basis == since[1] else None
            if named is not None:
                reached, changed = named
                # A relationship can move the graph token without naming any page in the log.
                view.prime_page_metadata(changed)
                with read.pinned(root, view):
                    if _fold_delta(root, catalogue, sorted(changed), (), None, freshness_stamp, FOLD_BACKGROUND):
                        return True
                _STORE_POINTS[key] = (reached, basis)
                return False
            fields = zip(_StoreBasis._fields, since[1], basis, strict=True)
            reason = next((f"{name}_changed" for name, was, now in fields if was != now), "log_cannot_name_pages")
    except (connection.CollectionStoreError, sqlite3.Error):
        log.debug("context catalogue could not fold the store's change log", exc_info=True)
        reason = "store_unreadable"
    return _catch_up(root, freshness_stamp, FOLD_BACKGROUND, reason)


def _store_basis(root: Path, view: Any) -> _StoreBasis:
    """The `_StoreBasis` of a store-mode vault, read through `view`."""
    from . import recall_policy
    from .collection_store.views import store_identity
    from .vault_store import rederive

    store = store_identity(view.connection)
    revisions = rederive.recorded_revisions(view.connection)
    return _StoreBasis(
        lineage=(store.get("store_id"), store.get("instance_id")),
        overlay=revisions[rederive.OVERLAY_REVISION],
        registry=revisions[rederive.REGISTRY_REVISION],
        policy=recall_policy.recall_policy_identity(root),
    )


def fold_basis_holds(root: Path) -> bool:
    """Whether a store has what this process last folded its catalogue from, besides the pages that its log names.

    A process that folded nothing yet knows of no other basis, and the change log alone then answers for the pages.
    """
    from .vault_store import read

    since = _STORE_POINTS.get(root.absolute())
    if since is None:
        return True
    with read.snapshot(root) as view:
        return _store_basis(root, view) == since[1]


def _store_point(root: Path) -> tuple[int, _StoreBasis] | None:
    """The audit point and basis that a whole-vault fold starting now covers; None for a file-mode vault."""
    if not find_corpus.store_serves(root):
        return None
    from .collection_store import connection
    from .vault_store import read

    try:
        with read.snapshot(root) as view:
            return view.audit_point(), _store_basis(root, view)
    except (connection.CollectionStoreError, sqlite3.Error):
        log.debug("context catalogue could not read the store's audit point", exc_info=True)
        return None  # the next advance finds no point and diffs the whole vault again


def _fold_delta(
    root: Path,
    catalogue: ContextCatalogue,
    changed: Iterable[str],
    deleted: Iterable[str],
    expected: Mapping[str, freshness.FileSignature] | None,
    freshness_stamp: str,
    fold: str,
) -> bool:
    """Fold the pages that a delta names; True when the update was unavailable, so the catalogue stays behind."""
    from . import epistemic_graph

    background = fold == FOLD_BACKGROUND
    # The span counts a background fold's waits for requests as work; `waited_ms` takes them apart.
    with (
        call_spans.span("recall.working_set.catalogue.fold", {}) as measured,
        foreground_priority.recording_waits(measured),
    ):
        result = catalogue.update(
            changed,
            deleted,
            expected=expected,
            limit=None if background else INLINE_FOLD_LIMIT,
            freshness_stamp=freshness_stamp or None,
            prove=True if background else epistemic_graph.SINGLE_FLIGHT,
        )
        _measure_fold(measured, result)
    if result.get("unavailable"):
        return True
    if result.get("deferred"):
        _schedule(root, freshness_stamp, "more_pages_than_limit")
    return False


def _kb_delta_bridges(root: Path) -> bool:
    """Whether the `kb` freshness registry names every change, so a fold may bridge its delta.

    Otherwise only the signature diff of `_fold_all` sees a store write.
    """
    return find_corpus.file_events_serve(root, "kb")


def _measure_fold(measured: dict[str, Any], result: Mapping[str, Any]) -> None:
    """Fill a `catalogue.fold` span with what one update did."""
    measured.update(
        folded=int(result.get("folded", 0)),
        deferred=int(result.get("deferred", 0)),
        edges_read=int(result.get("edges_read", 0)),
    )


def _managed() -> bool:
    try:
        from . import readiness

        return bool(readiness.runtime_managed())
    except Exception:  # noqa: BLE001 - an unknown runtime is treated as unmanaged
        return False


def _inline_lock(root: Path) -> threading.Lock:
    with _LOCK:
        return _INLINE_LOCKS.setdefault(root, threading.Lock())


def _schedule(root: Path, freshness_stamp: str, reason: str | None, *, cold: bool = False) -> None:
    """Schedule a whole-vault pass for a named reason, otherwise advance by the store log.

    The activation index's scheduler owns the slot, the shutdown binding and the
    thread, so a vault never runs both passes at once and a stopping runtime
    waits for either one. `reason` names the trigger that the pass logs. `cold`
    starts the pass without its gap, for a catalogue that has no rows to serve
    or a reader that answers warming until the pass lands. A later trigger
    replaces a pending pass, so the pass that runs records its newer key.
    """
    def advance() -> None:
        if reason == "edges_owed":
            with closing(ContextCatalogue(root)) as catalogue:
                if not catalogue.edges_owed() and catalogue.freshness_stamp() == freshness_stamp:
                    return  # asked for while the pass before it ran, which has paid the debt
        if reason is not None:
            _fold_all(root, freshness_stamp, reason)
        else:
            with closing(ContextCatalogue(root)) as catalogue:
                _advance_by_store_log(root, catalogue, freshness_stamp)

    working_set_runtime._schedule_build(
        root,
        freshness_stamp=freshness_stamp,
        job=advance,
        label="context catalogue",
        cold=cold,
    )


def follow_index_build(root: Path, *, cold: bool = False) -> None:
    """Fold the catalogue to the activation index build that just landed, as the catalogue's own job in the slot.

    `cold` asks for it without its gap, for a request that waits for both; of the builds that are ready the slot runs
    the index first (`working_set_runtime._schedule_build`).
    The fold reads the key the index records when it runs, since a later build may have recorded a newer one.
    A catalogue that has no sidecar yet is left to the first request that reads it.
    """
    if disabled() or not sidecar_path(root).exists():
        return

    def fold() -> None:
        index = working_set_index.WorkingSetIndex(root)
        try:
            freshness_stamp = index.freshness_stamp()
        finally:
            index.close()
        _state, catalogue, _unlisted = ensure_unlisted(root, freshness_stamp=freshness_stamp, fold=FOLD_BACKGROUND)
        if catalogue is not None:
            catalogue.close()

    working_set_runtime._schedule_build(root, job=fold, label="context catalogue", cold=cold)


def _fold_all(root: Path, freshness_stamp: str, reason: str) -> dict[str, Any]:
    """One signature diff of the whole KB against the stored rows, with blocking graph proofs.

    The freshness checkpoint, or a store-mode vault's audit point, is taken before the fold, so a
    write during it is in the next delta. Runs on the scheduled pass, never on a request thread.
    """
    log.info("context catalogue folds the whole vault reason=%s", reason)
    keep = _point_of_fold(root)
    with (
        call_spans.span("recall.working_set.catalogue.fold", {}) as measured,
        foreground_priority.recording_waits(measured),
    ):
        result = ContextCatalogue(root).update(freshness_stamp=freshness_stamp or None, fill_tags=True)
        _measure_fold(measured, result)
    keep(result)
    return result


def _point_of_fold(root: Path) -> Callable[[Mapping[str, Any]], None]:
    """Take the point that a fold of the whole vault covers, before the fold. The result keeps it once the fold landed.

    The next change is named from that point. A fold that records its freshness key and keeps no point leaves the
    catalogue current until the first change, which then has no list, whoever may see the changed page.
    """
    key = root.absolute()
    checkpoint = freshness.consumer_checkpoint(root, "kb") if _kb_delta_bridges(root) else None
    point = _store_point(root)

    def keep(result: Mapping[str, Any]) -> None:
        if result.get("unavailable"):
            return
        if checkpoint is not None:
            _CHECKPOINTS[key] = checkpoint
        if point is not None:
            _STORE_POINTS[key] = point

    return keep


class FoldFailed(RuntimeError):
    """A named fold that the sidecar could not commit. Its pages stay owed to the caller's retry."""


def fold_paths(vault_root: Path, paths: Iterable[str]) -> dict[str, Any]:
    """Fold the named pages into a built catalogue. Every other stored row and pending path stays as it is.

    The store's derivation calls this for the skill pages that each batch writes, moves or removes.
    A recall only schedules the whole fold, so without this call it lists a skill one recall late.
    The call folds nothing when the catalogue is off, unbuilt, or owes a full fold, which covers these
    pages. It runs beside a whole fold, as the sidecar's token check orders their commits. It raises
    `FoldFailed` when the sidecar write gives up, and lets any other failure propagate.
    """
    named = sorted(set(paths))
    if not named or disabled():
        return {"generation": 0, "changed": False, "folded": 0}
    try:
        # The catalogue's own scope, the one its background fold runs in. The caller's scope can hold a
        # bound writer, whose open transaction a read would join, or a restricted view that hides pages.
        result = contextvars.Context().run(_fold_named, Path(vault_root), named)
    except BaseException:
        _mark_behind(vault_root, named)
        raise
    if result.get("unavailable") or result.get("owed"):
        # The stored rows still hold these pages as they stood before the write, so a recall says its listing may be behind.
        _mark_behind(vault_root, named)
    if result.get("unavailable"):
        raise FoldFailed(f"the context catalogue could not fold {len(named)} page(s)")
    return result


def fold_written_skills(vault_root: Path, paths: Iterable[str]) -> None:
    """Fold the skill pages among `paths` that a committed file-mode write created, changed, moved or removed.

    A recall in the managed runtime serves the stored rows as they stand, so without this call it lists a skill
    write a background pass later. Call it after the write commits, with every path the write touched; other
    paths are left alone. A fold that fails never fails the write: `fold_paths` marks the pages, and the next
    recall says its skills listing may be behind until a later fold covers them.
    """
    named = sorted({rel for rel in paths if vault_skills.is_skill_file(rel)})
    if not named or disabled():
        return
    root = Path(vault_root)
    # Marked from the commit until a fold covers the pages: a recall in between, or after a fold that never ran,
    # says its listing may be behind instead of claiming it is current.
    _mark_behind(root, named)

    def fold() -> None:
        try:
            fold_paths(root, named)
        except Exception:  # noqa: BLE001 - the write has committed; the mark tells the next recall
            log.warning("context catalogue skill fold failed after a write", exc_info=True)

    from . import writer_lease

    # Inside a governed command the fold runs once the command's terminal record is durable, before its reply;
    # a bare primitive call has no such record, so it folds here.
    if not writer_lease.defer_housekeeping_until_terminal_persisted(fold):
        fold()


# -- skill rows the server cannot confirm ------------------------------------ #

_BEHIND_LOCK = threading.Lock()
#: Per vault, each skill page that waits on a fold, whose fold failed or that a whole fold owes, with its mark's number.
_BEHIND: dict[Path, dict[str, int]] = {}
_BEHIND_SEQ = [0]


def _behind_seq() -> int:
    with _BEHIND_LOCK:
        return _BEHIND_SEQ[0]


def _mark_behind(vault_root: Path, rels: Iterable[str]) -> None:
    with _BEHIND_LOCK:
        _BEHIND_SEQ[0] += 1
        marks = _BEHIND.setdefault(Path(vault_root).absolute(), {})
        for rel in rels:
            marks[rel] = _BEHIND_SEQ[0]


def _settle_behind(vault_root: Path, rels: Iterable[str] | None, started: int, pending: Collection[str]) -> None:
    """Clear the marks that a fold started after them covered: the named pages, or every page for a whole fold."""
    key = Path(vault_root).absolute()
    with _BEHIND_LOCK:
        marks = _BEHIND.get(key)
        if not marks:
            return
        covered = marks.keys() if rels is None else set(rels) & marks.keys()
        for rel in [rel for rel in covered if marks[rel] <= started and rel not in pending]:
            del marks[rel]
        if not marks:
            del _BEHIND[key]


def skill_rows_unconfirmed(vault_root: Path, seen: Callable[[str], bool] | None = None) -> bool:
    """Whether a skill page written in this process waits on a fold, so the stored rows may not show it yet.

    For a restricted reader, only the pages that it has `seen` count. It is told of no others.

    A marked vault also schedules the background whole fold in a managed runtime, which clears the mark: a recall
    that only serves stored rows would otherwise report the lag until the next write moved the vault.
    """
    with _BEHIND_LOCK:
        marked = tuple(_BEHIND.get(Path(vault_root).absolute(), ()))
    if marked and _managed():
        _schedule(Path(vault_root), "", "skill_rows_behind")
    return any(seen is None or seen(rel) for rel in marked)


def unfolded(vault_root: Path, catalogue: ContextCatalogue) -> frozenset[str] | None:
    """Every page whose stored row may be behind the vault, or None when they cannot be named. It folds nothing.

    For a reader that must say when its rows do not cover the vault and cannot wait for a fold. The names are the
    pending pages and what moved since this process's last fold. When they cannot be named, a managed runtime gets the
    whole fold that makes the next answer possible.
    """
    root = Path(vault_root)
    moved = _moved_since_fold(root)
    if moved is None:
        if _managed():
            _schedule(root, "", "unfolded_not_named")
        return None
    return moved | catalogue.pending().keys()


def _moved_since_fold(root: Path) -> frozenset[str] | None:
    """The pages that the store's change log, or the file events, name after the last fold; None when neither can."""
    key = root.absolute()
    if find_corpus.store_serves(root):
        from .collection_store import connection
        from .vault_store import read

        since = _STORE_POINTS.get(key)
        if since is None:
            return None
        try:
            with read.snapshot(root) as view:
                named = view.pages_changed_since(since[0]) if _store_basis(root, view) == since[1] else None
        except (connection.CollectionStoreError, sqlite3.Error):
            log.debug("context catalogue could not read the store's change log", exc_info=True)
            return None
        return None if named is None else named[1]
    checkpoint = _CHECKPOINTS.get(key)
    if checkpoint is None or not _kb_delta_bridges(root):
        return None
    delta = freshness.delta_since(root, "kb", checkpoint)
    if not delta.complete:
        return None
    return frozenset(
        Path(path).relative_to(root).as_posix() if Path(path).is_absolute() else Path(path).as_posix()
        for path in (*delta.changed, *delta.deleted)
    )


@dataclass(frozen=True, slots=True)
class Declared:
    """What one page declares about its subject, read from the page itself as the fold reads it."""

    path: str
    ref: str | None
    topics: tuple[str, ...]
    projects: frozenset[str]
    tags: tuple[str, ...]

    def reached_by(self, kind: str, match: str) -> bool:
        """Whether a carrier reaches the page, by the rules of `ContextCatalogue.reached_ids`."""
        if kind == topic_carriers.KIND_PROJECT:
            return match in self.projects
        if kind == topic_carriers.KIND_TAG:
            return match in self.tags
        return folder_reaches(topic_carriers.fold_folder(match), self.path)


def declared(vault_root: Path, path: str) -> Declared | None:
    """The subject declarations of a page that is not folded yet; None when no page is there now."""
    page = _read_page(Path(vault_root) / path, Path(vault_root))
    if page is None:
        return None
    frontmatter = page.frontmatter if isinstance(page.frontmatter, dict) else {}
    return Declared(
        path, working_set_index._page_ref(frontmatter),  # noqa: SLF001 - activation's page-ref rule
        _sorted_values(frontmatter.get("topics")), page_projects(frontmatter), page_tags(frontmatter),
    )


def reset_behind_for_tests() -> None:
    with _BEHIND_LOCK:
        _BEHIND.clear()


def _fold_named(root: Path, named: list[str]) -> dict[str, Any]:
    if not sidecar_path(root).is_file():
        return {"generation": 0, "changed": False, "folded": 0, "owed": True}  # a cold catalogue: its first fold covers these pages
    catalogue = ContextCatalogue(root)
    try:
        # The isolated scope sees committed pages; one snapshot supplies existence, signature and body for the batch.
        with reserved_paths.prefetch_generic_pages(root, named, max_bytes=NAMED_FOLD_BODY_BATCH_BYTES):
            return catalogue._write(full=False, named=named)  # noqa: SLF001 - the one sidecar write, in its named mode
    finally:
        catalogue.close()
