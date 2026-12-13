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
import json
import sqlite3
from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace

from .. import capabilities, cloud_cell, mode, vault
from .. import structured_collections as collections
from ..collection_store import capability, derived_rows, field_admission, ownership
from ..collection_store import connection as store_connection
from ..collection_store.types import reference_fields
from . import cursors, reference_resolution, runtime, sql_copy, sql_policy, sql_worker, validation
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
        #: The declared column types, to the index that a column's ``BLOB_<index>`` declaration names.
        self.types: dict[str, int] = {}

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
            with session._manifest(cid, visit_rows=False) as (manifest, _basis, _subjects, _uniform):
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
                replace(column, type="text") for column in columns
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
            return True
        if qualified is None:
            return False
        found = self.resolve(qualified, aliases_only=True)
        return found is not None and self._add_tables(conn, found[0])

    def _add_tables(self, conn, relation: Relation) -> bool:
        tables = {name: False for name in relation.names}
        if relation.text_columns:
            tables.update({f"{name}:text": True for name in relation.names})
        for column in (*relation.columns, *relation.text_columns):
            self.types.setdefault(column.type, len(self.types))
        added = False
        for table, text in tables.items():
            if table in self.tables:
                continue
            declared = relation.text_columns if text else relation.columns
            # BLOB_<index> keeps BLOB affinity, as the sandbox's untyped columns have, and names the column's type.
            conn.execute(f"CREATE TABLE {sql_policy.quote(table)}("
                         + ", ".join(f"{sql_policy.quote(column.name)} BLOB_{self.types[column.type]}"
                                     for column in declared) + ")")
            self.tables[table] = (relation, text)
            added = True
        return added

    def near(self, wanted: str, count: int = 5) -> list[str]:
        """The ``count`` table names the caller can read that are closest to ``wanted``, as a refusal's candidates.

        The whole ranking is walked until enough resolve, so a name the caller cannot read never displaces one
        it can: the candidates are those the caller would get if only its own relations existed.
        """
        found: list[str] = []
        if not wanted or not self.admitted:
            return found
        names = [*self._title_index().names, *(f"ref:{cid}" for cid in self.admitted)]
        pool = [*names, *(f"{name}:text" for name in names)]
        for name in difflib.get_close_matches(wanted, pool, n=len(pool), cutoff=0.6):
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
        columns.append(Column(name, "value", spec.type, field=name, projected=name in projected))
        if name in single:
            target, pending = _reference_target(session, cid, single[name])
            if target is not None or pending:
                columns.append(Column(f"{name}__ref", "ref", "item_key", field=name, reference=single[name].dotted,
                                      target=target))
        if spec.type == "datetime" and (spec.offset is None or spec.offset in plan.whole_fields):
            columns.append(Column(f"{name}__day", "day", "date", field=name, offset=spec.offset))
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
        name = f"{column.name}#{position}"
        while name.casefold() in used:
            position += 1
            name = f"{column.name}#{position}"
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

    @property
    def every_column(self) -> bool:
        """Whether the statement read every column of a relation, as ``SELECT *`` does."""
        return any(len(need.relation.columns) > 1 and need.columns == {column.name for column in need.relation.columns}
                   for need in self.needs.values())


def _program_too_large() -> Refusal:
    return sql_copy.refusal_at_sql(
        "QUERY_COST_LIMIT", "a statement that compiles to a smaller program",
        "Simplify the statement: use fewer nested common table expressions, subqueries or repeated expressions.")


class _Remote:
    """The worker's discovery connection as the catalogue sees it: it only creates tables on it."""

    def __init__(self, worker: sql_worker.Worker) -> None:
        self._worker = worker

    def execute(self, sql: str) -> None:
        self._worker.call("ddl", sql=sql)


def discover(found: Catalogue, statement: str, worker: sql_worker.Worker) -> Discovery:
    """Compile ``statement`` against the catalogue's empty tables and learn what it reads; run nothing.

    The worker process compiles, so a statement that compiles for long or for gigabytes ends with the worker.
    Each table SQLite cannot find is resolved in the catalogue and the statement compiled again, so the call
    builds only the relations the statement names.
    """
    if len(statement.encode("utf-8", "surrogatepass")) > sql_policy.STATEMENT_BYTES:
        raise _refuse("QUERY_VALUE_INVALID", "sql", f"one statement of at most {sql_policy.STATEMENT_BYTES} bytes",
                      "Shorten the statement.")
    remote = _Remote(worker)
    while True:
        reply = worker.call("compile", statement=statement,
                            tables={table: [column.name for column in found.columns(table)] for table in found.tables})
        if reply.get("too_large"):
            raise _program_too_large()
        message = reply.get("failure")
        if message is None:
            break
        if reply["denied"]:
            raise sql_copy.unsupported(reply["denied"][0])
        if message.startswith(_NO_SUCH_FUNCTION):
            raise sql_copy.unsupported("function " + message[len(_NO_SUCH_FUNCTION):])
        unresolved = message.removeprefix(sql_policy.NO_SUCH_TABLE_PREFIX)
        if not found.add(remote, unresolved if unresolved != message else None):
            raise _invalid(sqlite3.OperationalError(message), found)
    if not reply["selects"]:
        raise sql_copy.unsupported("a statement other than SELECT")
    # EXPLAIN compiles a statement into an eight-column program. Text that continues EXPLAIN itself
    # (``QUERY PLAN SELECT ...``) yields the plan's four columns instead and is no statement of its own.
    if reply["width"] != sql_policy.PROGRAM_COLUMNS:
        raise sql_copy.unsupported("EXPLAIN")
    tokens = {f"BLOB_{index}": name for name, index in found.types.items()}
    shape = None if reply["shape"] is None else [
        {"name": name, "type": tokens.get(declared, "expression")} for name, declared in reply["shape"]]
    needs: dict[str, Need] = {}
    for table, column in reply["reads"]:
        relation, text = found.tables[table]
        need = needs.setdefault(relation.collection_id, Need(relation))
        names, read = (need.text_names, need.text_columns) if text else (need.names, need.columns)
        if table not in names:
            names.append(table)
        if column and any(own.name == column for own in found.columns(table)):
            read.add(column)
    return Discovery(needs, shape)


def _invalid(error: Exception, found: Catalogue) -> Refusal:
    """QUERY_SQL_INVALID with SQLite's message and the closest relation or column names.

    SQLite ends a name error with the name (``no such column: calroies``), or quotes a double-quoted one and asks
    whether it was meant as a string (``no such column: "calroies" - should this be ...``); the name only ranks
    the candidates, so a message of another form just finds none.
    """
    message = str(error)
    detail = message.rpartition(": ")[2]
    if detail.startswith('"'):
        detail = detail[1:].partition('"')[0]
    wanted = detail.rpartition(".")[2].strip()
    pool = sorted({*found.tables, *found.near(wanted), *(column.name for relation, _ in found.tables.values()
                                                         for column in (*relation.columns, *relation.text_columns))})
    candidates = difflib.get_close_matches(wanted, pool, n=5, cutoff=0.6) if wanted else []
    return sql_copy.refusal_at_sql("QUERY_SQL_INVALID", message, _SQL_REPAIR, candidates)


# --- The call ---------------------------------------------------------------------------------------------------


def run(writer, raw, *, production: bool) -> dict:
    """Answer one SQL request: describe, or compose, preview, dry-run, explain or execute a statement."""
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
    cache = sql_copy.CopyCache(writer.handle.path)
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
                head = {"mode": request.mode, "execution_profile": limits.profile, "bounds": limits.bounds()}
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
            beside = wire_bytes({**head, "sources": sources}) + (LINKS_WITHOUT_PAGE_MAX_BYTES if link_text.held else 0)
            reply = {**head, **_statement(worker, sandbox, names, found, request, limits, beside=beside), "sources": sources}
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
        "names": list(names.tables), "unread": sorted(sandbox.unread), "shape": found.shape, "beside": beside,
        "row_cap": ROW_CAP, "reserve": _RESULT_RESERVE, "result_bytes": MAX_RESULT_BYTES,
        "temp_bytes": limits.max_temp_bytes,
    }
    reply = worker.call("execute", job=job)
    if reply["outcome"] == "refused":  # nosemgrep: ep-lexical-intent -- a tag of this module's own worker protocol
        if reply["refusal"]["kind"] == "program":  # nosemgrep: ep-lexical-intent -- same closed protocol
            raise _program_too_large()
        raise sql_worker.refusal_of(reply["refusal"], limits.profile)
    return reply["answer"]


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
        return {"mode": "describe", "relation": _relation(session, named[0], detail=True)}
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
        entry = built if relation is None else _relation(session, relation, detail=False)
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


def _relation(session, relation: Relation, *, detail: bool) -> dict:
    entry = {"ref": relation.alias, "names": list(relation.names), "title": relation.title,
             "rows": _rows(session, relation)}
    if relation.title_note is not None:
        entry["title_note"] = f"the title names no relation: {relation.title_note}"
    if relation.text_columns:
        entry["text"] = [f"{name}:text" for name in relation.names]
    if not detail:
        return entry
    entry["columns"] = [{"name": column.name, "type": column.type,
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
