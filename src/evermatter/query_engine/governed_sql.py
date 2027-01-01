"""Read-only SQL over governed copies of the caller's collections (OpenSpec add-governed-sql-queries).

``record_memory(action="query", query={"version": 1, "sql": ...})`` reaches `run` through the store dispatch.
The call compiles the statement against empty tables of the caller's catalogue to learn what it reads, adding
each relation the statement names as SQLite asks for it (one per collection the caller can read, with only its
released columns). It copies those columns of the admitted current rows into a sandbox under one store
snapshot, releases the snapshot, and runs the statement in the sandbox. `sql_copy` owns the sandbox and the copy; this module owns the catalogue,
discovery, the modes and the reply.
"""

from __future__ import annotations

import difflib
import functools
import hashlib
import json
import sqlite3
from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace

from .. import capabilities, cloud_cell, measurement_units, mode, vault
from .. import structured_collections as collections
from ..collection_store import capability, derived_rows, field_admission, ownership
from ..collection_store import connection as store_connection
from ..collection_store.types import reference_fields
from . import (
    cursors,
    reference_resolution,
    runtime,
    sql_copy,
    sql_policy,
    sql_views,
    sql_worker,
    validation,
)
from .route import Refusal
from .runtime import MAX_RESULT_BYTES, Deadline, QueryError, QueryLimits, wire_bytes
from .sql_copy import Column, Need, Relation

SETTING = "collections.sql_queries"
_SECTION, _KEY = SETTING.split(".")
#: The rows one reply returns at most: a JSON grammar row page's bound, as the byte cap is the query route's.
ROW_CAP = validation.LIMITS["row_page"]
#: Relations one describe page lists at most: each costs its decision, its columns and its row count.
DESCRIBE_PAGE = 25
#: The share of the CPU budget a describe page may spend listing before it ends with ``has_more``.
_DESCRIBE_SHARE = 0.5
#: SQLite reports an unresolved function before it calls the authorizer.
_NO_SUCH_FUNCTION = "no such function: "
#: SQLite's words for a column name that no relation in reach has.
_NO_SUCH_COLUMN = "no such column: "
#: Slack for what the sized parts leave out: the digits ``returned`` grows by and the separators that join them.
_RESULT_RESERVE = 256
#: Refusals of a lookup that a later call can pass, as the JSON grammar reports them; any other refusal is final.
_RETRYABLE = frozenset({derived_rows.QUERY_REBUILDING, "QUERY_BUSY"})
#: Refusals that say a reference cannot be resolved for this caller, so its relation has no ``__ref`` column.
_NO_REFERENCE = frozenset({"COLLECTION_NOT_FOUND", "QUERY_FIELD_UNAVAILABLE", "QUERY_UNAVAILABLE"})
_SQL_REPAIR = "Revise the statement; describe lists the relations, columns and functions it can use."
#: When an agent should write SQL rather than the JSON grammar; the route contract and the chapter both say it.
WHEN = ("Use SQL for joins, computed values, windows and set operations. Use the JSON grammar for paged listing, "
        "saved views and telling a null from a missing field.")
#: How deep saved views nest: a statement that reads a view is one level, a view that view reads another.
VIEW_DEPTH = 4
_VIEW_REPAIR = "Name a saved view as <view>@ref:<collection id>; inspecting the collection lists its saved views."


def _default_enabled() -> bool:
    return sql_policy.STRICT_NAMES and sql_worker.ENFORCES_LIMITS and cloud_cell.store_identity()["kind"] == "personal"


def _state() -> tuple[bool, str | None]:
    """Whether SQL is on, and why the owner's choice cannot be read when it cannot."""
    config, problem = mode.config_state()
    if config is None:
        return False, f"this machine's Evermatter config file cannot be read: {problem}"
    section = config.get(_SECTION, {})
    if not isinstance(section, dict):
        return False, f"the {json.dumps(_SECTION)} entry in this machine's Evermatter config file is not an object"
    if _KEY not in section:
        return _default_enabled(), None
    value = section[_KEY]
    return value is True or value == "on", None


def enabled() -> bool:
    """Honor the owner's choice, including an opt-out that a damaged config could hide."""
    return _state()[0]


def setting() -> dict:
    """The SQL mode's setting as the contract states it: its name, its state and how to turn it on."""
    warning = ("" if sql_worker.ENFORCES_LIMITS else
               " This platform lacks verified resource limits. One SQL statement can exhaust the service's memory.")
    on, problem = _state()
    found = {"name": SETTING, "on": on, "default": "on" if _default_enabled() else "off",
             "turn_on": f"The machine's owner sets {json.dumps({_SECTION: {_KEY: True}})} in this machine's "
                        f"Evermatter config file.{warning}"}
    if problem is not None:
        # Unknown stays visible: an unreadable file is not an owner's "off", and setting the key cannot repair it.
        found["unreadable"] = problem
        found["turn_on"] = (f"SQL stays off because {problem}. The machine's owner repairs that file; the setting "
                            f"then applies.{warning}")
    return found


def availability_error() -> QueryError | None:
    """Return the SQL setting or runtime refusal without opening a store."""
    on, problem = _state()
    if not on:
        reason = problem if problem is not None else f"the setting {SETTING} turns it on"
        return QueryError("QUERY_UNAVAILABLE", f"the SQL mode is off: {reason}",
                          repair=f"Read with the JSON query grammar. {setting()['turn_on']}")
    if not sql_policy.STRICT_NAMES:
        return QueryError("QUERY_UNAVAILABLE", "the SQL mode needs Python 3.12 or later: this Python's SQLite reads "
                          "a misspelled double-quoted name as text and cannot be told not to",
                          repair="Read with the JSON query grammar. The machine's owner runs Evermatter on Python "
                                 "3.12 or later to use SQL.")
    return None


def _refuse(code: str, at: str, expected: str, repair: str, allowed=()) -> Refusal:
    return Refusal(validation.Finding(code, at, expected, tuple(allowed), repair))


# --- The catalogue ----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Built:
    """A collection the caller can read, with the columns its field plan releases."""

    cid: str
    manifest: object
    columns: tuple[Column, ...]
    collisions: tuple[tuple[str, str], ...]


class Catalogue:
    """What a caller can name, resolved one name at a time, for one call.

    Discovery adds a relation when the statement names it: an alias by its collection id, a title through the
    title index. Only a named collection is decided, built and charged for, and a collection the caller cannot
    read resolves like a name that names nothing. Nothing outlives the call, so a relation's columns always
    follow the caller's current field plan.
    """

    def __init__(self, session, proof, *, root, production: bool) -> None:
        self._session, self._root, self._production = session, root, production
        #: The ownership proof's admitted collections, in alias order: the only ones a name can resolve to.
        self.admitted = tuple(sorted(proof.admitted))
        self._ids = {cid.casefold(): cid for cid in self.admitted}
        self._proof = proof
        self._titles = None
        self._built: dict[str, _Built | dict | None] = {}
        self._relations: dict[tuple[str, bool], Relation] = {}
        #: Every table discovery holds: a relation's names and their ``:text`` companions, to the relation and
        #: whether it is text.
        self.tables: dict[str, tuple[Relation, bool]] = {}
        #: The declared column types, to the index that a column's ``BLOB_<index>`` declaration names. A measured
        #: column's type includes its unit, so a result column that SQLite reports with that declaration (a bare
        #: column, never a computed one) names the unit too, without a read of the statement's text.
        self.types: dict[tuple[str, str | None], int] = {}
        #: Each saved view discovery created, by the relation name the statement used, to its body, in the order
        #: they were created: a view is created after every view its body reads.
        self.views: dict[str, str] = {}
        #: Each saved view discovery created, as (host collection id, stored name), however the statement spelled it.
        self.read_views: dict[tuple[str, str], None] = {}
        #: Each name that resolved through a title rather than an alias, to the alias that names the same relation.
        self.titled: dict[str, str] = {}
        self._stored: dict[str, object] = {}

    def compile_tables(self) -> dict[str, list[str]]:
        """What a compile may read: every table discovery holds, and every saved view it created."""
        return {**{table: [column.name for column in self.columns(table)] for table in self.tables},
                **{name: [] for name in self.views}}

    def exists(self, cid: str) -> bool:
        """Whether the store still holds the collection ``cid``, whoever may read it."""
        return self._session.connection.execute(
            "SELECT 1 FROM collections WHERE collection_id=?", (cid,)).fetchone() is not None

    def stored(self, cid: str):
        """The whole stored manifest of ``cid`` whatever the caller reads, or None when it cannot be read."""
        if cid not in self._stored:
            try:
                self._stored[cid] = self._session._authorization.field_manifest(cid)
            except (collections.CollectionError, QueryError, ValueError):
                self._stored[cid] = None
        return self._stored[cid]

    def reads_whole(self, cid: str) -> bool:
        """Whether the caller reads the collection ``cid`` as a relation with every field it declares."""
        manifest = self.stored(cid)
        return (manifest is not None and isinstance(self.build(cid), _Built)
                and self._session._authorization.holds_every_field(manifest))

    def unrestricted(self) -> bool:
        """Whether nothing in the vault is withheld from the caller."""
        from ..governance import egress
        from ..governance.principal import effective_principal

        return egress.unrestricted_content_access(self._root, effective_principal())

    @property
    def root(self):
        """The vault root, which holds the vocabulary that names a column's unit."""
        return self._root

    def columns(self, name: str) -> tuple[Column, ...]:
        relation, text = self.tables[name]
        return relation.text_columns if text else relation.columns

    def prefetch_manifest_subjects(self, ids: tuple[str, ...]) -> None:
        marker = self._proof.marker
        if marker is not None:
            self._session._authorization.prime_manifest_subjects(
                ids, store_id=marker["store_id"], check=self._session.check)

    def build(self, cid: str) -> _Built | dict | None:
        """The collection as the caller reads it: its columns, an entry saying why it is no relation, or None
        when the caller cannot read it."""
        if cid not in self._built:
            self._built[cid] = self._build(cid)
        return self._built[cid]

    def _build(self, cid: str) -> _Built | dict | None:
        session = self._session
        session.check()
        operation = session._authorization
        try:
            if operation.decision(operation.manifest_subject(cid)).level < 6:
                return None  # a collection the caller cannot read gets no relation and no mention
        except collections.CollectionError:
            return None
        alias = f"ref:{cid}"
        try:
            with session._manifest(cid, visit_rows=False) as (manifest, _basis, _uniform):
                plan = session._field_plans[cid]
        except QueryError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                raise
            # Decided readable above, so its manifest is what failed.
            cause = error.__cause__
            reason = (f"its manifest does not parse: {cause.reason}" if isinstance(cause, collections.CollectionError)
                      else "its manifest could not be read")
            return {"ref": alias, "title": self._title_of(cid), "reason": reason}
        if self._production and not capability.summary_route_open(self._root, manifest):
            return {"ref": alias, "title": manifest.title,
                    "reason": f"this release has not enabled {capability.RECORDS_SUMMARY_V1}"}
        columns = _columns(session, cid, manifest, plan)
        if not columns:
            return {"ref": alias, "title": manifest.title,
                    "reason": "it has no released column whose name SQLite can use"}
        columns, collisions = _distinct(columns)
        return _Built(cid, manifest, tuple(columns), collisions)

    def relation(self, cid: str, *, aliases_only: bool = False) -> Relation | None:
        """The relation of a collection the caller reads with at least one column, with its names."""
        built = self.build(cid)
        if not isinstance(built, _Built):
            return None
        key = (cid, aliases_only)
        found = self._relations.get(key)
        if found is None:
            alias, title, columns = f"ref:{cid}", built.manifest.title or "", built.columns
            note = None if aliases_only else self._title_note(built)
            text = () if columns[0].kind != "item_key" else (columns[0], *(
                replace(column, type="text", unit=None) for column in columns
                if column.kind in ("value", "member") and not column.projected))
            names = (alias,) if aliases_only or note else (alias, title)
            found = self._relations[key] = Relation(cid, title, alias, names, note, columns, tuple(text),
                                                    built.manifest, built.collisions)
        return found

    def _title_note(self, built: _Built) -> str | None:
        """Why a relation's title names no relation, or None when the title names it alone."""
        title = built.manifest.title or ""
        folded = title.casefold()
        if not title:
            return "it has no title"
        if not _sql_text(title):
            return "SQL text cannot hold its title"
        if any(cid != built.cid for cid in self._readable_titled(folded)):
            return "another collection you can read has the same title"
        if folded.startswith("sqlite_"):
            return "SQLite reserves names that start with sqlite_"
        if sql_views.HOST_MARK in title:
            return f"a relation name with {sql_views.HOST_MARK} names a saved view"
        if self._alias(folded) is not None:
            return "it spells a relation's alias"
        if folded.endswith(":text") and (self._alias(folded[:-5]) is not None or self._readable_titled(folded[:-5])):
            return "it spells a relation's :text name"
        if sql_policy.virtual_table_name(folded):
            return "SQLite reserves it for a virtual table or table-valued function"
        return None

    def _alias(self, folded: str) -> str | None:
        """The collection whose alias a folded name spells, when it is a relation the caller can read."""
        cid = self._ids.get(folded[4:]) if folded.startswith("ref:") else None
        return cid if cid is not None and isinstance(self.build(cid), _Built) else None

    def _readable_titled(self, folded: str) -> list[str]:
        """The collections with this folded title that are relations the caller can read."""
        if not self.admitted:
            return []
        return [cid for cid in self._title_index().matches.get(folded, ())
                if cid in self._proof.admitted and isinstance(self.build(cid), _Built)]

    def resolve(self, name: str, *, aliases_only: bool = False) -> tuple[Relation, bool] | None:
        """The relation a table name names and whether it is the ``:text`` one, or None for any other name."""
        folded = name.casefold()
        cid = self._alias(folded)
        if cid is not None:
            return self.relation(cid, aliases_only=aliases_only), False
        if name[-5:].casefold() == ":text":
            found = self.resolve(name[:-5], aliases_only=aliases_only)
            if found is not None and not found[1] and found[0].text_columns:
                return found[0], True
        titled = self._readable_titled(folded)
        if len(titled) == 1:
            relation = self.relation(titled[0])
            if relation.title_note is None and relation.title.casefold() == folded:
                return relation, False
        return None

    def add(self, conn, name: str | None) -> bool:
        """Create the tables of the relation ``name`` names in discovery's connection; False when it names none
        or one already there."""
        if name is None:
            return False
        qualified = name[5:] if name[:5].casefold() == "main." else None
        if qualified is not None and self._alias(qualified.casefold().removesuffix(":text")) is not None:
            found = self.resolve(qualified, aliases_only=True)
            # SQLite reports main."ref:…" and "main.ref:…" alike. Try the alias before resolving a literal title.
            if found is not None and self._add_tables(conn, found[0]):
                return True
        found = self.resolve(name, aliases_only=True)
        if found is not None and self._add_tables(conn, found[0]):
            self._note_title(name, found)
            return True
        if qualified is None:
            return False
        found = self.resolve(qualified, aliases_only=True)
        if found is not None and self._add_tables(conn, found[0]):
            self._note_title(qualified, found)
            return True
        return False

    def _note_title(self, name: str, found: tuple[Relation, bool]) -> None:
        """Remember ``name`` when it named its relation by title, with the alias that names it instead."""
        relation, text = found
        if self._alias(name.casefold().removesuffix(":text")) is None:
            self.titled[name] = relation.alias + (":text" if text else "")

    def _add_tables(self, conn, relation: Relation) -> bool:
        tables = {name: False for name in relation.names}
        if relation.text_columns:
            tables.update({f"{name}:text": True for name in relation.names})
        for column in (*relation.columns, *relation.text_columns):
            self.types.setdefault((column.type, column.unit), len(self.types))
        added = False
        for table, text in tables.items():
            if table in self.tables:
                continue
            declared = relation.text_columns if text else relation.columns
            # BLOB_<index> keeps BLOB affinity, as the sandbox's untyped columns have, and names the column's type.
            conn.execute(f"CREATE TABLE {sql_policy.quote(table)}("
                         + ", ".join(f"{sql_policy.quote(column.name)} BLOB_{self.types[column.type, column.unit]}"
                                     for column in declared) + ")")
            self.tables[table] = (relation, text)
            added = True
        return added

    def near(self, wanted: str, count: int = 5) -> list[str]:
        """The ``count`` table names the caller can read that are closest to ``wanted``, as a refusal's candidates.

        The whole ranking is walked until enough resolve, so a name the caller cannot read never displaces one
        it can: the candidates are those the caller would get if only its own relations existed.
        """
        from ..governance import egress

        found: list[str] = []
        if not wanted or not self.admitted:
            return found
        names = [*self._title_index().names, *(f"ref:{cid}" for cid in self.admitted)]
        pool = [*names, *(f"{name}:text" for name in names)]
        by_view = egress.stored_values_by_view(self._root)
        for name in difflib.get_close_matches(wanted, pool, n=len(pool), cutoff=0.6):
            if by_view is not None and by_view([name]) != [name]:
                continue  # The ranking read the stored title, so naming it would confirm the letters in `wanted`.
            resolved = None if name in found else self.resolve(name)
            if resolved is None:
                continue
            relation, text = resolved
            # Only the relation's own spelling counts: a pool name can be another collection's title in another case.
            if name in (f"{own}:text" if text else own for own in relation.names):
                found.append(name)
                if len(found) == count:
                    break
        return found

    def _title_of(self, cid: str) -> str | None:
        row = self._session.connection.execute(
            "SELECT m.manifest_text FROM collections c JOIN collection_manifests m "
            "ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version "
            "WHERE c.collection_id=?", (cid,),
        ).fetchone()
        try:
            front = vault.parse_frontmatter(row[0], strict=True)[0] if row is not None else {}
        except vault.FrontmatterError:
            return None
        title = front.get("title") if isinstance(front, dict) else None
        return title if isinstance(title, str) and title.strip() else None

    def _title_index(self):
        if self._titles is None:
            current = self._proof
            self._titles = current.titles_at(self._session.connection, check=self._session.check)
            if self._titles is None:
                # The queue can inherit an earlier proof after an unrelated write. Refresh against the pinned reader.
                current = ownership.resolve(self._root, conn=self._session.connection, private=not self._production,
                                            check=self._session.check)
                if current.binding != self._proof.binding or current.titles is None:
                    raise QueryError("QUERY_BUSY", "collection ownership changed before title resolution")
                self._titles = current.titles
            # A rename can introduce a collision without touching the previously selected collection.
            store_connection.track_release_titles(self._session.connection, current)
        return self._titles


def _sql_text(name: str) -> bool:
    """Whether ``name`` can be spelled in a statement: the sqlite3 module sends UTF-8 text without a NUL."""
    return "\x00" not in name and sql_copy._encodes(name)


def _columns(session, cid: str, manifest, plan) -> list[Column]:
    """A relation's columns under the caller's field plan."""
    from ..record_governance import _LinkProjector

    fields = manifest.schema.fields
    projected = {name for name, spec in fields.items() if _LinkProjector.carries_links(spec)} | reference_fields(manifest)
    single = {reference.path[0]: reference for reference in collections.declared_references(manifest.schema)
              if not reference.many and len(reference.path) == 1}
    columns = [] if plan.item_key_withheld else [Column("item_key", "item_key", "item_key")]
    for name, spec in fields.items():
        if not _sql_text(name):
            continue
        selection = plan.fields.get(name)
        if isinstance(selection, Mapping):
            columns.extend(_members(name, spec, selection, ()))
            continue
        if not field_admission.whole_value(selection):
            continue  # a partly released array has no column: its members are not a value of their own
        columns.append(Column(name, "value", spec.type, field=name, projected=name in projected, unit=spec.unit))
        if name in single:
            target, pending = _reference_target(session, cid, single[name])
            if target is not None or pending:
                columns.append(Column(f"{name}{sql_views.REF_SUFFIX}", "ref", "item_key", field=name,
                                      reference=single[name].dotted,
                                      target=target))
        if spec.type == "datetime" and (spec.offset is None or spec.offset in plan.whole_fields):
            columns.append(Column(f"{name}{sql_views.DAY_SUFFIX}", "day", "date", field=name, offset=spec.offset))
    return columns


def _members(name: str, spec, selection: Mapping, path: tuple[str, ...]):
    """The member columns of a partly released object: each released member path, named with dots."""
    from ..record_governance import _LinkProjector

    for child, chosen in selection.items():
        child_spec = spec.properties.get(child)
        if child_spec is None or not _sql_text(child):
            continue
        if field_admission.whole_value(chosen):
            yield Column(".".join((name, *path, child)), "member", child_spec.type, field=name, path=(*path, child),
                         projected=_LinkProjector.carries_links(child_spec))
        elif isinstance(chosen, Mapping):
            yield from _members(name, child_spec, chosen, (*path, child))


def _reference_target(session, cid: str, reference) -> tuple[str | None, bool]:
    """The target collection a single-valued reference resolves into for this caller, and whether that waits."""
    try:
        # Admitted without visiting rows first, so `bind` never streams a summary collection's rows to prove it.
        session.admit_lookup(cid, visit_rows=False)
        session.admit_lookup(reference.collection, visit_rows=False)
        return reference_resolution.bind(session, cid, reference.dotted).collection_id, False
    except QueryError as error:
        if error.code in _RETRYABLE:
            return None, True
        if error.code in _NO_REFERENCE:
            return None, False
        raise


def _distinct(columns: list[Column]) -> tuple[list[Column], tuple[tuple[str, str], ...]]:
    """Columns whose names match case-insensitively, as SQLite compares them, named ``<name>#<position>``,
    and each such renaming."""
    folded = Counter(column.name.casefold() for column in columns)
    used = set(folded)
    renamed, aliases = [], []
    for position, column in enumerate(columns, start=1):
        if folded[column.name.casefold()] == 1:
            renamed.append(column)
            continue
        name = f"{column.name}{sql_views.COLLISION_MARK}{position}"
        while name.casefold() in used:
            position += 1
            name = f"{column.name}{sql_views.COLLISION_MARK}{position}"
        used.add(name.casefold())
        renamed.append(replace(column, name=name))
        aliases.append((column.name, name))
    return renamed, tuple(aliases)


# --- Discovery --------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Discovery:
    """What one statement reads, by collection in the order discovery met them, and its result columns."""

    needs: dict[str, Need]
    shape: list[dict] | None
    #: The unit key that each result column declares, by position: None for a computed column and an unmeasured one.
    measured: list[str | None] | None = None

    @property
    def every_column(self) -> bool:
        """Whether the statement read every column of a relation, as ``SELECT *`` does."""
        return any(len(need.relation.columns) > 1 and need.columns == {column.name for column in need.relation.columns}
                   for need in self.needs.values())


def _program_too_large(views=()) -> Refusal:
    repair = "Simplify the statement: use fewer nested common table expressions, subqueries or repeated expressions."
    if views:
        repair += f" It compiled the saved views {', '.join(dict.fromkeys(views))}."
    return sql_copy.refusal_at_sql("QUERY_COST_LIMIT", "a statement that compiles to a smaller program", repair)


class UnknownView(Refusal):
    """The one reply for a view that does not exist, the caller cannot read, or whose body fails for the caller.

    It carries no SQLite message and no candidates, so it tells none of those apart.
    """


def _unknown_view(name: str) -> UnknownView:
    return UnknownView(validation.Finding("QUERY_SQL_INVALID", "sql", f"{name} names no saved view", (), _VIEW_REPAIR))


class _UnknownView(Exception):
    """A failure inside a saved view's body, which its outermost view reports as `_unknown_view`."""


class _Remote:
    """The worker's discovery connection as the catalogue sees it: it only creates tables on it."""

    def __init__(self, worker: sql_worker.Worker) -> None:
        self._worker = worker

    def execute(self, sql: str) -> None:
        self._worker.call("ddl", sql=sql)


def discover(found: Catalogue, statement: str, worker: sql_worker.Worker, *, saving=()) -> Discovery:
    """Compile ``statement`` against the catalogue's empty tables and learn what it reads; run nothing.

    The worker process compiles, so a statement that compiles for long or for gigabytes ends with the worker.
    Each table SQLite cannot find is resolved in the catalogue and the statement compiled again, so the call
    builds only the relations the statement names. ``saving`` is the view a save compiles this statement as.
    """
    if len(statement.encode("utf-8", "surrogatepass")) > sql_policy.STATEMENT_BYTES:
        raise _refuse("QUERY_VALUE_INVALID", "sql", f"one statement of at most {sql_policy.STATEMENT_BYTES} bytes",
                      "Shorten the statement.")
    reply = _compiled(found, statement, worker, saving, nested=False)
    tokens = {f"BLOB_{index}": declared for declared, index in found.types.items()}
    # SQLite reports a declared type only for a bare column (a view over `SELECT a * 2` or `max(a)` has none), and
    # a compound SELECT reports one branch's. No branch's own expressions are visible here, so a statement that
    # combines SELECTs names no unit: a gap rather than grams on another branch's kilograms, counts or products.
    declared_shape = None if reply["shape"] is None else [
        (name, tokens.get(declared, ("expression", None))) for name, declared in reply["shape"]]
    shape = None if declared_shape is None else [{"name": name, "type": kind} for name, (kind, _) in declared_shape]
    measured = None if declared_shape is None else [
        None if reply["compound"] else unit for _, (_, unit) in declared_shape]
    needs: dict[str, Need] = {}
    for table, column in reply["reads"]:
        if table in found.views:
            continue  # a view's own columns; the reads of its body name the tables under it
        relation, text = found.tables[table]
        need = needs.setdefault(relation.collection_id, Need(relation))
        names, read = (need.text_names, need.text_columns) if text else (need.names, need.columns)
        if table not in names:
            names.append(table)
        if column and any(own.name == column for own in found.columns(table)):
            read.add(column)
    return Discovery(needs, shape, measured)


def _compiled(found: Catalogue, statement: str, worker: sql_worker.Worker, chain, *, nested: bool) -> dict:
    """Compile ``statement``, resolving each relation and saved view it names, and return the compile's reply.

    ``chain`` holds the saved views whose bodies are compiling, outermost first, as (identity, name) pairs; a save
    starts it with the view it saves. Inside a body (``nested``) every failure is `_UnknownView`, so the outermost
    view reads as one that does not exist.
    """
    def fail(refusal: Refusal):
        if nested:
            raise _UnknownView
        raise refusal

    remote = _Remote(worker)
    while True:
        reply = worker.call("compile", statement=statement, tables=found.compile_tables())
        if reply.get("too_large"):
            raise _program_too_large([*found.views, *(name for _, name in chain)])
        message = reply.get("failure")
        if message is None:
            break
        if reply["denied"]:
            fail(sql_copy.unsupported(reply["denied"][0]))
        if message.startswith(_NO_SUCH_FUNCTION):
            fail(sql_copy.unsupported("function " + message[len(_NO_SUCH_FUNCTION):]))
        unresolved = message.removeprefix(sql_policy.NO_SUCH_TABLE_PREFIX)
        if unresolved != message and sql_views.HOST_MARK in unresolved:
            # A name with the host mark is only ever a saved view, so no title can stand in for one.
            _add_view(found, unresolved, worker, chain, nested=nested)
            continue
        if not found.add(remote, unresolved if unresolved != message else None):
            # Only a save's own statement has a chain outside a body: its first link is the view and its host.
            host = chain[0][0][0] if chain and unresolved != message else None
            fail(_invalid(sqlite3.OperationalError(message), found, saved_on=host))
    if not reply["selects"]:
        fail(sql_copy.unsupported("a statement other than SELECT"))
    # EXPLAIN compiles a statement into an eight-column program. Text that continues EXPLAIN itself
    # (``QUERY PLAN SELECT ...``) yields the plan's four columns instead and is no statement of its own.
    if reply["width"] != sql_policy.PROGRAM_COLUMNS:
        fail(sql_copy.unsupported("EXPLAIN"))
    return reply


def _add_view(found: Catalogue, name: str, worker: sql_worker.Worker, chain, *, nested: bool) -> None:
    """Resolve the relation ``name``, ``<view>@<host title or alias>``, to a saved view the caller can run: compile
    its body under the caller's admission, then create it as a temporary view of the discovery connection."""
    def unknown():
        if nested:
            raise _UnknownView
        raise _unknown_view(name)

    view, _, host = name.partition(sql_views.HOST_MARK)
    resolved = found.resolve(host) if host else None
    if resolved is None or resolved[1]:
        unknown()
    relation = resolved[0]
    matches = [key for key in relation.manifest.sql_views if key.casefold() == view.casefold()]
    if len(matches) != 1:
        unknown()
    definition = relation.manifest.sql_views[matches[0]]
    identity = (relation.collection_id, matches[0].casefold())
    if any(step == identity for step, _ in chain):
        cycle = " -> ".join([*(spelled for _, spelled in chain), name])
        raise _refuse("QUERY_UNSUPPORTED", "sql", "saved views that never read themselves",
                      f"The saved views read each other in a cycle: {cycle}. Save one of them without reading the "
                      "other.")
    if len(chain) >= VIEW_DEPTH:
        raise _refuse("QUERY_UNSUPPORTED", "sql", f"saved views nested at most {VIEW_DEPTH} deep",
                      f"Read fewer saved views inside one another: {' -> '.join([*(n for _, n in chain), name])}.")
    if found._alias(host.casefold()) is None:
        found.titled[name] = sql_views.relation(matches[0], relation.collection_id)
    stale = _stale(found, name, relation, definition)
    if stale is not None:
        if nested:
            raise _UnknownView
        raise stale
    try:
        _compiled(found, definition["sql"], worker, (*chain, (identity, name)), nested=True)
    except _UnknownView:
        unknown()
    created = worker.call("view", name=name, body=definition["sql"])
    if created.get("too_large"):
        raise _program_too_large([*found.views, *(spelled for _, spelled in chain), name])
    if "failure" in created:
        unknown()
    found.views[name] = definition["sql"]
    found.read_views[(relation.collection_id, matches[0])] = None


def _stale(found: Catalogue, name: str, relation: Relation, definition) -> Refusal | None:
    """None when every collection, column and saved view the view reads still exists; else the reply this caller gets.

    Only a caller from whom nothing that survives in the host or the read set is withheld learns that the view is
    stale, and only one from whom nothing in the vault is withheld learns it after a delete or reads a deleted name:
    no one else can tell what was withheld from what was deleted.

    The read set is checked against what the caller reads before anything is checked against the store: a read set
    names fields of the whole stored manifest, so a check of their existence first would tell a caller whether a
    withheld field exists.
    """
    if not found.unrestricted() and not all(_reads_readable(found, key, columns)
                                            for key, columns in definition["reads"].items()):
        return _unknown_view(name)
    deleted, lost, lost_views = sql_views.lost_reads(definition, found.exists, found.stored)
    if not deleted and not lost and not lost_views:
        return None
    whole_vault = found.unrestricted()
    surviving = dict.fromkeys(
        cid for cid in (relation.collection_id, *sql_views.collections_read(definition)) if cid not in deleted)
    if not whole_vault and (deleted or not all(found.reads_whole(cid) for cid in surviving)):
        return _unknown_view(name)
    if whole_vault:
        gone = [*(f"ref:{cid}" for cid in deleted),
                *(f"ref:{cid}.{column}" for cid, columns in lost.items() for column in columns),
                *(key for keys in lost_views.values() for key in keys)]
        why = f"what it reads no longer exists: {', '.join(gone)}"
    else:
        parts = [f"a {kind} it read in {', '.join(f'ref:{cid}' for cid in where)} no longer exists"
                 for kind, where in (("column", lost), ("saved view", lost_views)) if where]
        why = "; ".join(parts)
    return _refuse("SAVED_VIEW_STALE", "sql", "a saved view whose collections still hold every column it reads",
                   f"The saved view {name} does not run: {why}. Save it again with records.save_view, or remove it "
                   "in a revise of its collection.")


def _reads_readable(found: Catalogue, key: str, columns) -> bool:
    """Whether the caller reads the collection a read-set entry names, and each column it names there: released to the
    caller, or one the caller cannot be withheld because it reads that collection with every field it declares."""
    built = found.build(sql_views.read_key(key)[0])
    if not isinstance(built, _Built):
        return False
    released = {column.name for column in built.columns}
    return all(column in released for column in columns) or found.reads_whole(built.cid)


def _lacking(message: str, wanted: str, found: Catalogue) -> list[str]:
    """The relations discovery holds without the column ``wanted``, at most five, for a column SQLite cannot find.

    It reads only the columns released to the caller, so a withheld column is told like one never declared.
    """
    if not message.startswith(_NO_SUCH_COLUMN):
        return []
    # SQLite offers a double-quoted name as a possible text; it is a column where some relation has it.
    if "should this be a string literal" in message and not any(
            wanted.casefold() == column.name.casefold()
            for relation, _ in found.tables.values() for column in relation.columns):
        return []
    named = {alias: name for name, alias in found.titled.items()}
    without = dict.fromkeys(
        relation.alias for relation, _ in found.tables.values()
        if wanted.casefold() not in {column.name.casefold() for column in relation.columns})
    return [sql_policy.quote(named.get(alias) or named.get(f"{alias}:text") or alias) for alias in list(without)[:5]]


def _invalid(error: Exception, found: Catalogue, *, saved_on: str | None = None) -> Refusal:
    """QUERY_SQL_INVALID with SQLite's message and the closest relation or column names.

    SQLite ends a name error with the name (``no such column: calroies``), or quotes a double-quoted one and asks
    whether it was meant as a string (``no such column: "calroies" - should this be ...``); the name only ranks
    the candidates, so a message of another form just finds none. ``saved_on`` is the collection a save puts the
    view on: a saved statement names it only by its alias, so that alias leads and the repair names its title. A
    syntax error at a token that starts with a colon is an alias written without quotes: the repair quotes it.
    A column that a relation simply lacks is no misspelling: the repair names that relation.
    """
    message = str(error)
    detail = message.rpartition(": ")[2]
    if detail.startswith('"'):
        detail = detail[1:].partition('"')[0]
    wanted = detail.rpartition(".")[2].strip()
    pool = sorted({*found.tables, *found.near(wanted), *(column.name for relation, _ in found.tables.values()
                                                         for column in (*relation.columns, *relation.text_columns))})
    candidates = difflib.get_close_matches(wanted, pool, n=5, cutoff=0.6) if wanted else []
    others = [name for name in candidates if name.casefold() != wanted.casefold()]
    # Discovery stops at the first name it misses, so a relation named later in the statement is not known here. A
    # close name is a misspelling, unless a relation has the very column.
    if (len(others) < len(candidates) or not others) and (lacking := _lacking(message, wanted, found)):
        return sql_copy.refusal_at_sql(
            "QUERY_SQL_INVALID", message,
            f"No column {wanted} in {', '.join(lacking)}. To combine it with a relation that has the column, select "
            f"NULL AS {sql_policy.quote(wanted)} there. {_SQL_REPAIR}", others)
    # SQLite names the token it stopped at (`near "<token>": syntax error`) and reads an unquoted alias's `:<id>`
    # as a parameter there, so the aliases whose id starts with that token are the ones the statement meant.
    token, _, tail = message.removeprefix('near "').rpartition('": ')
    if message.startswith('near ":') and tail == "syntax error":
        meant = [f"ref:{cid}" for cid in found.admitted if len(token) > 1
                 and cid.casefold().startswith(token[1:].casefold()) and found.resolve(f"ref:{cid}") is not None][:5]
        return sql_copy.refusal_at_sql(
            "QUERY_SQL_INVALID", message,
            f'Quote each ref: alias, as "{meant[0] if meant else "ref:<collection id>"}": unquoted, SQLite reads its '
            f"colon as the start of a parameter. {_SQL_REPAIR}", dict.fromkeys([*meant, *candidates]))
    if saved_on is None:
        return sql_copy.refusal_at_sql("QUERY_SQL_INVALID", message, _SQL_REPAIR, candidates)
    alias = f"ref:{saved_on}"
    host = found.resolve(alias)
    named = f"{host[0].title} as " if host is not None else ""
    return sql_copy.refusal_at_sql(
        "QUERY_SQL_INVALID", message,
        f'Name the collection this view is saved on, {named}"{alias}": a saved view names every collection by its '
        f"ref: alias, never by its title. {_SQL_REPAIR}", dict.fromkeys([alias, *candidates]))


# --- The call ---------------------------------------------------------------------------------------------------


def run(writer, raw, *, production: bool, paged: bool = False) -> dict:
    """Answer one SQL request: describe, or compose, preview, dry-run, explain or execute a statement.

    ``paged`` adds ``read_state``, the state of every collection the statement read, taken in the same snapshot as
    the rows, so a continuation can tell that the rows under its pages moved.
    """
    from ..record_governance import LINKS_WITHOUT_PAGE_MAX_BYTES, LinkText, links_without_page

    if (error := availability_error()) is not None:
        raise error
    request = validation.normalize_sql(raw)
    if isinstance(request, validation.Finding):
        raise Refusal(request)
    limits = QueryLimits(profile=request.profile)
    # As in the JSON grammar, the ownership proof precedes the query deadline.
    proof = writer.collection_proof()
    # A queue fallback runs on another thread. Its request checkpoint carries the remaining wall allowance,
    # but its CPU clock must start on that thread.
    inherited = runtime.current_deadline() if isinstance(writer.handle, store_connection.SnapshotHandle) else None
    deadline = inherited or Deadline(limits.timeout_ms)
    link_text = LinkText(writer.root)
    from ..governance import egress

    cache = sql_copy.CopyCache(writer.handle.path, by_view=egress.stored_values_by_view(writer.root) is not None)
    found = None
    phase = _RESOLVING if request.describe is None else (
        _DESCRIBING if request.describe.get("relation") is not None else _LISTING)
    try:
        with ExitStack() as permits, ExitStack() as outer:
            outer.callback(cache.discard)
            worker = outer.enter_context(sql_worker.Worker(limits, deadline))
            with store_connection.session_at_pin(
                writer.handle, writer.root, limits=limits, deadline=deadline,
                worker_scope=permits,
            ) as session:
                session.link_text = link_text
                names = Catalogue(session, proof, root=writer.root, production=production)
                if request.describe is not None:
                    return describe(session, names, request.describe, deadline)
                found = discover(names, request.statement, worker)
                head = {"mode": request.mode, "execution_profile": limits.profile, "bounds": limits.bounds(),
                        **({"read_state": _read_state(session, found, names)} if paged else {})}
                if request.mode == "compose":
                    return {**head, "columns": "unknown" if found.shape is None else found.shape,
                            "sources": _sources(found)}
                phase = _COPYING
                if request.mode in ("preview", "dry_run"):
                    return {**head, **_charge(session, found, cache), "sources": _sources(found),
                            **({"admitted": True} if request.mode == "dry_run" else {})}
                sandbox = outer.enter_context(sql_copy.Sandbox(limits, deadline, worker.directory))
                copied = {cid: sql_copy.copy(session, sandbox, need, root=writer.root, cache=cache)
                          for cid, need in found.needs.items()}
            # Release the copy reader here. The serving snapshot still has to verify the result before disclosure.
            cache.publish(deadline)
            sources = _sources(found, copied)
            # The rows get what the head, the sources and the largest note on links shown as text leave of the
            # cap, so a page cut short says has_more instead of passing the cap once those parts join it.
            # The most the unit notes add: every column of the statement, named as discovery named it.
            units = _measured_members(writer.root, found.shape, found.measured)
            beside = (wire_bytes({**head, **units, "sources": sources})
                      + (LINKS_WITHOUT_PAGE_MAX_BYTES if link_text.held else 0))
            answer = _statement(worker, sandbox, names, found, request, limits, beside=beside)
            # The units follow the columns the statement returned, which can repeat or rename a name that discovery saw.
            reply = {**head, **answer, **_measured_members(writer.root, answer.get("columns"), found.measured),
                     "sources": sources}
        shown_links = _shown_links(link_text, reply)
        reply = {**reply, **({"links_without_page": links_without_page(shown_links)} if shown_links else {})}
        result_size = wire_bytes(reply)
        sandbox.check_deadline()
        if result_size > MAX_RESULT_BYTES:
            raise sql_copy.refusal_at_sql("QUERY_RESULT_TOO_LARGE", "the reply exceeds the result size cap",
                                          "Select fewer or shorter columns, or add LIMIT.")
        return reply
    except sql_worker.WorkerUnavailable as unavailable:
        raise _refuse("QUERY_UNAVAILABLE", "sql", "the service to start its SQL worker process",
                      "Retry the call later; the service could not start the process that runs SQL.") from unavailable
    except sql_worker.WorkerLimit as limit:
        raise sql_copy.cost_limit("the statement ran past the profile's wall-clock, CPU or memory bound",
                                  profile=limits.profile) from limit
    except QueryError as error:
        fixed = _with_fix(error, phase=phase, profile=limits.profile,
                          every_column=found is not None and found.every_column)
        if fixed is error:
            raise
        raise fixed from error


def _measured_members(root, columns: list[dict] | None, measured: list[str | None] | None) -> dict:
    """The `units` and `unresolved_units` of a result, from its columns and the unit key each one declares.

    A column that computes anything has no key, and a name that two columns share is left out unless both declare
    the same unit, so a unit never lands on a column it was not read from.
    """
    if not columns or not measured or len(columns) != len(measured):
        return {}
    declared: dict[str, str | None] = {}
    for column, unit in zip(columns, measured, strict=True):
        declared[column["name"]] = unit if declared.get(column["name"], unit) == unit else None
    return measurement_units.shown(root, {name: unit for name, unit in declared.items() if unit})


def compose_view(writer, *, collection_id: str, name: str, sql: str, production: bool) -> dict:
    """Compile the body of the view ``name`` that its saver would save on ``collection_id``, as a statement reads it.

    The statement is compiled under the saver's admission, as one that reads the view would compile its body, with
    the view itself open so a body that reads it back is a cycle. The reply holds each relation the body names by
    title with the alias discovery resolved it to, and the columns it reads of each collection. Nothing runs.
    """
    if (error := availability_error()) is not None:
        raise error
    request = validation.normalize_sql({"version": 1, "sql": sql, "mode": "compose"})
    if isinstance(request, validation.Finding):
        raise Refusal(request)
    limits = QueryLimits(profile=request.profile)
    proof = writer.collection_proof()
    deadline = Deadline(limits.timeout_ms)
    saving = (((collection_id, name.casefold()), sql_views.relation(name, collection_id)),)
    try:
        with ExitStack() as permits, ExitStack() as outer:
            worker = outer.enter_context(sql_worker.Worker(limits, deadline))
            with store_connection.session_at_pin(writer.handle, writer.root, limits=limits, deadline=deadline,
                                                 worker_scope=permits) as session:
                names = Catalogue(session, proof, root=writer.root, production=production)
                found = discover(names, request.statement, worker, saving=saving)
    except sql_worker.WorkerUnavailable as unavailable:
        raise _refuse("QUERY_UNAVAILABLE", "sql", "the service to start its SQL worker process",
                      "Retry the call later; the service could not start the process that runs SQL.") from unavailable
    except sql_worker.WorkerLimit as limit:
        raise sql_copy.cost_limit("the statement ran past the profile's wall-clock, CPU or memory bound",
                                  profile=limits.profile) from limit
    except QueryError as error:
        fixed = _with_fix(error, phase=_RESOLVING, profile=limits.profile, every_column=False)
        if fixed is error:
            raise
        raise fixed from error
    reads = {cid: sorted(need.columns | need.text_columns) for cid, need in found.needs.items()}
    # A nested view's host and the view itself are read too, so both the inspect predicate and stale detection cover
    # them, even when the body reads no column of its host.
    for host, view in names.read_views:
        reads.setdefault(host, [])
        reads[sql_views.relation(view, host)] = []
    return {"titled": dict(names.titled), "reads": reads,
            "columns": "unknown" if found.shape is None else found.shape}


def _shown_links(link_text, reply):
    if not link_text.held:
        return ()
    rows = reply.get("rows", ())
    # Only declared structured columns carry projected values encoded as JSON. Expressions can be plain text.
    structured = [i for i, column in enumerate(reply.get("columns", ())) if column["type"] in ("array", "object")]
    values = [rows]
    for row in rows:
        for index in structured:
            if isinstance(row[index], str):
                try:
                    values.append(json.loads(row[index]))
                except (ValueError, RecursionError):
                    # A compound SELECT can also return plain text in this column.
                    continue
    return link_text.shown_in(values)


@dataclass(frozen=True, slots=True)
class _Phase:
    """A step of the call that a cost refusal names, and the fix of a request shape without execution_profile."""

    doing: str
    repair: str | None = None


_RESOLVING = _Phase("resolving the relations the statement names")
_COPYING = _Phase("admitting and copying the referenced columns")
_LISTING = _Phase("listing the relations", 'Describe one relation by name: {"describe": {"relation": "<name or ref>"}}.')
_DESCRIBING = _Phase("describing the relation", "Retry the detail request or use the alias from the relation list.")


def _with_fix(error: QueryError, *, phase: _Phase, profile: str, every_column: bool) -> QueryError:
    """A cost refusal that names the step that ran out and a fix the request accepts; every other refusal as is."""
    if error.code == "QUERY_TIMEOUT":
        why = f"{phase.doing} ran past the profile's time limit"
    elif error.code == "QUERY_COST_LIMIT" and getattr(error, "finding", None) is None:
        why = f"{phase.doing} passed one of the profile's bounds"
    else:
        return error
    if phase is _DESCRIBING and profile == "interactive":
        return _refuse("QUERY_COST_LIMIT", "describe", why, 'Retry with "execution_profile": "analytics".')
    if phase.repair is not None:
        return _refuse("QUERY_COST_LIMIT", "describe", why, phase.repair)
    return sql_copy.cost_limit(why, profile=profile, every_column=every_column, copying=True)


def _charge(session, found: Discovery, cache) -> dict:
    """What the copy would charge: admission's row visits, nothing for a relation the cache holds."""
    visits, references = 0, False
    for cid, need in found.needs.items():
        columns, text = need.copied()
        slots = cache.slots(session, need, columns, text)
        if slots is not None and cache.holds(slots) is not None:
            continue
        before = session._estimated_visits
        session.admit(cid)
        visits += session._estimated_visits - before
        references = references or any(column.kind == "ref" for column in columns)
    # A reference lookup is charged per distinct value, which only the copy reads.
    return {"visit_charge": visits, "cpu_ms": "unknown", **({"reference_visits": "unknown"} if references else {})}


def _statement(worker: sql_worker.Worker, sandbox, names: Catalogue, found: Discovery, request, limits, *,
               beside: int) -> dict:
    """Run the statement, or its plan, on the sandbox's copies in the worker; the rows fit the cap less ``beside``."""
    job = {
        "path": str(sandbox.hand_over()), "statement": request.statement, "mode": request.mode,
        "tables": {name: list(columns) for name, columns in sandbox.tables.items()},
        # Every relation of the catalogue, for one that the statement names but never reads.
        "catalogue": {name: [column.name for column in names.columns(name)] for name in names.tables},
        "names": [*names.tables, *names.views], "unread": sorted(sandbox.unread), "shape": found.shape,
        "beside": beside, "views": [[name, body] for name, body in names.views.items()],
        "row_cap": ROW_CAP, "reserve": _RESULT_RESERVE, "result_bytes": MAX_RESULT_BYTES,
        "temp_bytes": limits.max_temp_bytes,
    }
    reply = worker.call("execute", job=job)
    if reply["outcome"] == "refused":  # nosemgrep: ep-lexical-intent -- a tag of this module's own worker protocol
        if reply["refusal"]["kind"] == "program":  # nosemgrep: ep-lexical-intent -- same closed protocol
            raise _program_too_large(names.views)
        raise sql_worker.refusal_of(reply["refusal"], limits.profile)
    return reply["answer"]


def _read_state(session, found: Discovery, names: Catalogue) -> str:
    """A digest of the generation and audit head of every collection ``found`` reads and of every host of a saved
    view it ran: a committed write to one of them, a revise of a view's statement included, changes it."""
    ids = sorted({*found.needs, *(host for host, _name in names.read_views)})
    marks = ",".join("?" * len(ids))
    rows = session.connection.execute(
        f"SELECT collection_id, generation, audit_head FROM collections WHERE collection_id IN ({marks}) "  # noqa: S608 - placeholders only
        "ORDER BY collection_id", ids).fetchall()
    return hashlib.sha256(json.dumps([list(row) for row in rows]).encode()).hexdigest()


def _sources(found: Discovery, copied: dict | None = None) -> list[dict]:
    """Each collection the statement read: the name it used, its ref, the columns read and, once copied, the
    values that read NULL because SQLite cannot hold them and the rows whose reference did not resolve."""
    out = []
    for cid, need in found.needs.items():
        relation = need.relation
        entry = {"relation": (need.names or need.text_names)[0], "ref": relation.alias,
                 "columns": [column.name for column in need.value_columns()]}
        if need.text_names:
            entry["text_columns"] = [column.name for column in need.read_text_columns()]
        report = None if copied is None else copied.get(cid)
        if report is not None:
            # A column copied only to give a table a column, as for count(*), is no read to report.
            inexact = {name: count for name, count in report.inexact.items() if name in need.columns}
            entry.update({"rows": report.rows, "inexact": inexact, "cached": report.cached})
            if report.unresolved:
                entry["unresolved"] = report.unresolved
        out.append(entry)
    return out


# --- Describe ---------------------------------------------------------------------------------------------------


def describe(session, found: Catalogue, request: dict, deadline: Deadline) -> dict:
    """The query route's relations, a page at a time, or one relation's columns."""
    name = request.get("relation")
    if name is not None:
        named = found.resolve(name)
        if named is None:
            raise _refuse("QUERY_VALUE_INVALID", "describe.relation", "a relation name that describe lists",
                          "Use a name or ref from describe.", found.near(name))
        return {"mode": "describe", "relation": _relation(session, named[0], detail=True, root=found.root)}
    after = None if request.get("after") is None else _listing_after(session, request["after"])
    # The contract comes once, on the first page; each page lists the relations left out in its stretch of refs.
    page = {"mode": "describe", **(sql_contract() if after is None else {}), "relations": [],
            "unavailable_relations": [], "has_more": False}
    # The reserve keeps room for the next_cursor a page that ends early adds.
    used, listed, walked = wire_bytes(page) + _RESULT_RESERVE + cursors._MAX_TOKEN_BYTES, 0, None
    start = 0 if after is None else bisect_right(found.admitted, after)
    for index in range(start, len(found.admitted)):
        # A relation's cost varies with its references and the machine, so the page also ends at a share of the
        # budget, even before it lists anything: collections the caller cannot read still cost their decision,
        # and a reader who cannot read many of them gets a continuation instead of a time-limit refusal.
        if walked is not None and deadline.elapsed_ms() >= deadline.cpu_ms * _DESCRIBE_SHARE:
            page["has_more"] = True
            break
        if (index - start) % DESCRIBE_PAGE == 0:
            found.prefetch_manifest_subjects(found.admitted[index:index + DESCRIBE_PAGE])
        cid = found.admitted[index]
        built = found.build(cid)
        if built is None:
            walked = cid
            continue
        # A full page says has_more only once a collection the caller reads follows it: hidden ones alone after
        # the page must read as the end of the list.
        if listed == DESCRIBE_PAGE:
            page["has_more"] = True
            break
        relation = found.relation(cid, aliases_only=True)
        entry = built if relation is None else _relation(session, relation, detail=False, root=found.root)
        size = wire_bytes(entry) + 2
        if used + size > MAX_RESULT_BYTES:
            if listed:
                page["has_more"] = True
                break
            # A cursor before an oversized first entry would visit it again. Keep its ref and advance.
            entry = {**entry, "title": None}
            if relation is not None:
                entry["title_note"] = "the display title does not fit on this page"
            size = wire_bytes(entry) + 2
            if relation is None and used + size > MAX_RESULT_BYTES:
                entry["reason"] = "the full unavailability reason does not fit on this page"
                size = wire_bytes(entry) + 2
            if used + size > MAX_RESULT_BYTES:
                raise _refuse("QUERY_RESULT_TOO_LARGE", "describe", "the listing exceeds the result size cap",
                              "Describe a collection by its ref.")
        page["unavailable_relations" if relation is None else "relations"].append(entry)
        used, listed, walked = used + size, listed + 1, cid
    if page["has_more"]:
        # The cursor can stop on a collection the caller cannot read, so it is sealed to this caller and store
        # and names none of them; issued, it passes egress as the JSON grammar's next_cursor does.
        page["next_cursor"] = cursors._codec(session).seal({"listing": "sql-describe", "after": walked,
                                                            **_listing_binding(session)})
    return page


def _listing_binding(session) -> dict[str, str]:
    digests = cursors.binding_digests(session, [])
    return {"principal": digests["principal"], "lineage": digests["lineage"]}


def _listing_after(session, token: str) -> str:
    """The collection id a describe page's ``next_cursor`` ended on, for this caller and store only."""
    try:
        payload = cursors._codec(session).unseal(token)
        if payload.get("listing") != "sql-describe" or not isinstance(payload.get("after"), str) or any(
                payload.get(name) != value for name, value in _listing_binding(session).items()):
            raise QueryError("QUERY_CURSOR_INVALID")
    except QueryError as error:
        if error.code != "QUERY_CURSOR_INVALID":
            raise
        raise _refuse("QUERY_CURSOR_INVALID", "describe.after", "next_cursor from this caller's previous describe page",
                      'Send next_cursor unchanged, or start again with {"describe": {}}.') from error
    return payload["after"]


def _relation(session, relation: Relation, *, detail: bool, root) -> dict:
    entry = {"ref": relation.alias, "names": list(relation.names), "title": relation.title,
             "rows": _rows(session, relation)}
    if relation.title_note is not None:
        entry["title_note"] = f"the title names no relation: {relation.title_note}"
    if relation.text_columns:
        entry["text"] = [f"{name}:text" for name in relation.names]
    if not detail:
        return entry
    measured = measurement_units.shown(root, {column.name: column.unit for column in relation.columns if column.unit})
    symbols, unresolved = measured.get("units", {}), measured.get("unresolved_units", {})
    entry["columns"] = [{"name": column.name, "type": column.type,
                         **({"unit": symbols[column.name]} if column.name in symbols else {}),
                         **({"unresolved_unit": unresolved[column.name]} if column.name in unresolved else {}),
                         **({"joins": f"ref:{column.target}"} if column.kind == "ref" and column.target else {})}
                        for column in relation.columns]
    if relation.text_columns:
        entry["text_columns"] = [column.name for column in relation.text_columns]
    if relation.collisions:
        entry["collisions"] = [{"column": original, "name": renamed} for original, renamed in relation.collisions]
    return entry


def _rows(session, relation: Relation):
    """Count uniform rows within one result page's row allowance."""
    try:
        lookup = session.admit_lookup(relation.collection_id, visit_rows=False)
    except QueryError as error:
        if error.code in _RETRYABLE:
            return "unknown"
        raise
    if not lookup.uniform:
        return "unknown"
    # One large relation must leave enough budget to list the next relation.
    count = session.connection.execute(
        f"SELECT count(*) FROM (SELECT 1 FROM {lookup.source.items} WHERE collection_id=? LIMIT ?)",  # noqa: S608
        (relation.collection_id, ROW_CAP + 1),
    ).fetchone()[0]
    return count if count <= ROW_CAP else "unknown"


# --- The contract -----------------------------------------------------------------------------------------------


@functools.cache
def features() -> tuple[str, ...]:
    """The SQL features the running SQLite provides, by the version or function that brings each."""
    present = {name for names in sql_policy.available_functions().values() for name in names}
    found = ["window functions", "recursive common table expressions", "json_each and json_tree"]
    if sqlite3.sqlite_version_info >= (3, 39, 0):  # SQLite 3.39 adds RIGHT and FULL OUTER JOIN
        found.append("RIGHT and FULL OUTER JOIN")
    if "->>" in present:
        found.append("-> and ->> JSON operators")
    if "string_agg" in present:
        found.append("string_agg")
    return tuple(found)


def sql_contract() -> dict:
    """The SQL mode's contract: its route, dialect, functions, bounds and value rules."""
    return {
        "route": capabilities.active_call_route(
            "record_memory", {"action": "query", "query": {"version": 1, "sql": "<one SELECT statement>"}}),
        "describe": capabilities.active_call_route(
            "record_memory", {"action": "query", "query": {"version": 1, "describe": {}}}),
        "dialect": {"name": "sqlite", "version": sqlite3.sqlite_version},
        "features": list(features()),
        "function_groups": sql_policy.available_functions(),
        "modes": {"compose": "the relations and columns the statement reads; copies and runs nothing",
                  "explain": "SQLite's query plan over the copies", "preview": "the row visits the copy would charge",
                  "dry_run": "preview, after admission", "execute": "the default; the result rows"},
        "execution_profiles": {name: {**bounds, **({"concurrent_per_store": runtime.MAX_ANALYTICS_SESSIONS}
                                                   if name == "analytics" else {})}
                               for name, bounds in runtime.PROFILES.items() if name in validation.PROFILES},
        "relations": "Each collection you can read has a stable SQL alias ref:<collection id>. "
                     "A describe page gives display titles and stable aliases. A title can also name a relation. "
                     "Describe one relation to see its usable SQL names and columns. Use execution_profile analytics "
                     "if that detail exceeds the interactive allowance. When you can read item_key, describe lists "
                     "the <name>:text table and its text_columns for exact stored values. "
                     "A describe page with has_more returns "
                     'next_cursor; send {"describe": {"after": <next_cursor>}} for the next page.',
        "columns": "item_key; each released field; <field>.<member> for released members of an object; "
                   "<field>__ref, the item_key of the row a single-valued reference names; <field>__day, an "
                   "instant's local day where the record gives its offset.",
        "values": "An instant reads as UTC text, YYYY-MM-DDTHH:MM:SS.ffffffZ. A value SQLite cannot hold exactly "
                  "reads NULL and is counted in sources[].inexact. A link reads as its page ref, a list of links "
                  "as a JSON array that json_each can unnest.",
        "totals": "sum, avg and total refuse a text that is not a number, such as 1:30:00 or 45 min, and avg refuses a "
                  "blank text. Not checked, so possibly wrong: arithmetic that the statement itself does on text, such "
                  "as sum(length * 1.0), avg(round(length, 1)) or CAST, and min, max and comparisons over text. A note "
                  "says when the totals of a statement could not be checked.",
        "null_rule": "A present null and a missing field both read as NULL; the JSON grammar keeps them apart.",
        "references": "sources[].unresolved counts copied rows with a reference that names no readable row. "
                      "It excludes absent references and precedes filters. To count unmatched rows, use a left "
                      "join and count rows where the target item_key is NULL.",
        "results": f"execute returns at most {ROW_CAP} rows and {MAX_RESULT_BYTES // 1024} KiB; has_more says "
                   "more rows exist: narrow the statement, aggregate it or add LIMIT and OFFSET.",
        "when": WHEN,
        "setting": setting(),
        "unavailable": [
            "writes, schema changes, PRAGMA, ATTACH and transactions: QUERY_UNSUPPORTED",
            "a function outside function_groups: QUERY_UNSUPPORTED",
            "bound parameters (?): QUERY_SQL_INVALID; write the values into the statement",
            "file-mode collections: QUERY_UNAVAILABLE; they are no relations",
            "continuation: narrow the statement or page it with LIMIT and OFFSET",
        ],
    }
