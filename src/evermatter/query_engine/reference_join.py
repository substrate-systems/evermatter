"""A row page through declared references, answered by SQL joins under the caller's view.

`reference_rows` scans every admitted base row and resolves its references in Python, so a page costs a decode
per base row and a lookup per distinct value before its first row. Once each named declaration's reference
index is built, the same page runs where the rows are: the base rows outer-join their ``item_references``
entries, the target rows the caller may read, and the typed operands of both sides. The filter, the order,
``combined`` and the continuation run in SQL, and Python decodes and resolves only the rows of the page.

The join answers exactly as the scan does. A reference that names no row, or a row the caller may not read,
leaves its path fields unknown: a predicate on one is NULL, as `row_predicates` reads ``UNRESOLVED``, and an
order key sorts it past missing. `plan` falls back to the scan for every shape the join does not express,
and says why at each return.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from contextlib import closing

from ..collection_store import (
    derived_rows,
    index_migrations,
    native_projections,
    query_freshness,
    reference_index,
    typed_storage,
)
from ..collection_store.native_projections import NativeProjectionPlan
from ..collection_store.query_indexes import ScalarProjection
from . import cursors, ir, native_sql, reductions, typed_rows, typed_sql
from .errors import QueryError
from .reference_resolution import release_sql, row_filter
from .scalars import SCALAR_TYPES, STRING_TAG, ScalarValueError

ACCESS = "reference_join"
# A field type whose stored operand compares and sorts as the scan's `scalar_key` does. A link is shown
# through the caller's projection, and a container is no scalar, so a filter or sort on either stays on the scan.
_JOINED_TYPES = SCALAR_TYPES - {"link"}
# The operand of a path field whose reference resolved to no row: missing, as `native_projections` writes it.
_MISSING = ("2", "0", "0", "''")


@dataclasses.dataclass(slots=True)
class _Node:
    """One hop the query names: its chain name, its parent hop and the reference it follows."""

    name: str
    parent: int | None
    bound: object
    collection_id: str  # the collection that declares the reference: the base or the parent hop's target
    release: object  # the target's `governance.RowFilter`, or None when every row is released
    ready: NativeProjectionPlan  # the target's published typed projection
    fields: list  # the target fields the join reads as operands, in operand order
    binds: tuple  # the target fields a continuation binds: what the scan reads of a target, and what it shows
    cells: bool  # whether those fields bind by their stored cells, because the caller does not read every field


def plan(execution, manifest):
    """The join for ``execution``'s row page, or None where the scan must answer it."""
    session, query = execution.session, execution.query
    cid, conn = execution.collection_id, execution.session.connection
    if query.aggregate is not None or not execution.chains or query.order_by.last_change:
        return None  # a reduction groups in Python, an inverse alone resolves nothing, last_change reads row ages
    if session.row_source(cid) is not derived_rows.STORE:
        return None
    base = index_migrations.ready_plan(conn, cid)
    if not isinstance(base, NativeProjectionPlan):
        return None
    leaves, keys = _leaves(query.where), [key.field for key in query.order_by.keys]
    if leaves is None:
        return None
    evaluated = [leaf.field for leaf in leaves] + keys
    base_whole = session._field_plans[cid].whole_fields
    schemas = {None: manifest.schema}
    base_fields: dict[str, str] = {}
    for field in evaluated:
        if field.alias is not None or field.path == ir.ITEM_KEY_FIELD:
            continue
        spec = manifest.schema.fields.get(field.path)
        # The scan compares a projected field (a link or a reference) as the caller's projection shows it.
        if (spec is None or spec.type not in _JOINED_TYPES or field.path not in base_whole
                or field.path in session._projected_fields):
            return None
        base_fields[field.path] = spec.type
    nodes: list[_Node] = []
    by_name: dict[str, int] = {}
    for name, hops in execution.chains:
        bound = hops[-1]
        declaration = bound.declaration
        # A many-valued, composite or member reference gives a row several values or keys; the scan reads those.
        if bound.many or declaration.key or len(declaration.path) != 1 or len(hops) > 2:
            return None
        parent = by_name.get(name.rpartition(".")[0]) if len(hops) == 2 else None
        if len(hops) == 2 and parent is None:
            return None
        owner = cid if parent is None else nodes[parent].bound.collection_id
        schema = schemas[parent]
        source = declaration.path[0]
        spec = schema.fields.get(source)
        whole = base_whole if parent is None else nodes[parent].bound._target.plan.whole_fields
        if spec is None or spec.type != "string" or source not in whole or not _indexed(conn, owner, bound):
            return None  # a warming index, or a value the index does not hold as text, resolves on the scan
        target = bound._target
        ready = index_migrations.ready_plan(conn, bound.collection_id)
        if target.source is not derived_rows.STORE or not isinstance(ready, NativeProjectionPlan):
            return None
        release = None if target.uniform else row_filter(session, target)
        if not target.uniform and release is None:
            return None  # a release the store cannot test in one statement is decided row by row on the scan
        fields = {}
        for field in evaluated:
            if field.alias != name:
                continue
            spec = bound.manifest.schema.fields.get(field.path)
            if spec is None or spec.type not in _JOINED_TYPES or field.path not in target.plan.whole_fields:
                return None
            fields[field.path] = spec.type
        # A continuation binds what the scan reads of each target, and every field a related row shows.
        binds = set(execution._needed.get(bound, ()))
        if bound in execution._related_bounds:
            binds |= set(bound.manifest.schema.fields)
        cells = not session.reads_every_field(bound.collection_id)
        if cells and not (binds <= target.plan.whole_fields and binds <= set(ready.layout.fields)):
            return None  # a field the caller reads only in part, or one the projection does not hold
        by_name[name] = len(nodes)
        nodes.append(_Node(name, parent, bound, owner, release, ready, sorted(fields.items()), tuple(sorted(binds)),
                           cells))
        schemas[len(nodes) - 1] = bound.manifest.schema
        if parent is None:
            base_fields[source] = "string"
        else:
            nodes[parent].fields = sorted({**dict(nodes[parent].fields), source: "string"}.items())
    if any(field.alias is not None and field.alias not in by_name for field in evaluated):
        return None  # a field read through an inverse, which only the scan reads
    if any(leaf.op == ir.FOLDED_EQ or (leaf.op in ("eq", "ne", "in", "nin")  # nosemgrep: ep-word-membership -- The query IR fixes its equality operators.
                                       and any(isinstance(value, ir.RelativeDate) for value in _literals(leaf)))
           for leaf in leaves):
        # The scan compares a folded key by title fold, and never resolves a relative date in an equality.
        return None
    return _Plan(execution, base, sorted(base_fields.items()), nodes)


def _leaves(node):
    """Every comparison leaf of a filter tree, or None for a node that is neither a leaf nor all, any or not."""
    if node is None:
        return []
    if node.op in ("all", "any", "not"):  # nosemgrep: ep-word-membership -- The query IR fixes its boolean operators.
        found = []
        for child in node.children:
            leaves = _leaves(child)
            if leaves is None:
                return None
            found += leaves
        return found
    return [node] if node.field is not None else None


def _literals(leaf):
    return leaf.value if leaf.op in ("in", "nin") else (leaf.value,)  # nosemgrep: ep-word-membership -- The query IR fixes its set operators.


def _indexed(conn, collection_id: str, bound) -> bool:
    """Whether the reference index holds every value of the declaration, for the target it names now."""
    try:
        row = conn.execute("SELECT target_id, ready FROM item_reference_state WHERE collection_id=? AND field_path=?",
                           (collection_id, bound.declaration.dotted)).fetchone()
    except sqlite3.OperationalError:
        return False  # a store older than the index has no state table
    return row is not None and row[0] == bound.collection_id and bool(row[1])


def _operands(ready, schema: str, alias: str, fields) -> tuple[str, dict]:
    """The table of ``ready`` read as ``alias``, and each of ``fields`` as its (rank, tag, band, key) SQL."""
    projected = dataclasses.replace(ready, scalars=tuple(ScalarProjection(name, kind, (name,)) for name, kind in fields),
                                    indexes=())
    table, columns = native_projections.joined_operands(projected, schema, alias)
    return table, {name: tuple(columns[f"k{ordinal}_{part}"] for part in ("rank", "tag", "band", "key"))
                   for ordinal, (name, _) in enumerate(fields)}


class _Plan:
    """A row page the join can answer; `compile` writes its statements for one instant."""

    def __init__(self, execution, base, base_fields, nodes):
        self.execution, self.base, self.base_fields, self.nodes = execution, base, base_fields, nodes

    def compile(self, instant):
        """The join's statements at ``instant``, or None for a literal the store cannot compare (the scan reads it)."""
        try:
            return _Join(self, instant)
        except ScalarValueError:
            return None


class _Join:
    """The statements of one row page through references, and the reads that answer it."""

    def __init__(self, plan: _Plan, instant):
        execution = self.execution = plan.execution
        session, query = execution.session, execution.query
        admitted = execution.admitted
        self.nodes = plan.nodes
        params: list = []
        table, base_ops = _operands(plan.base, session.row_source(execution.collection_id).schema, "b",
                                    plan.base_fields)
        joins = [f"{admitted.items} AS i JOIN {table} ON b.row_id=i.row_id"]
        joins_params: list = []
        self.has, self.unresolved, self.value, node_ops = [], [], [], []
        prefix = reference_index.ROW_MATCH
        for n, node in enumerate(self.nodes):
            target = node.bound._target
            owner_ops = base_ops if node.parent is None else node_ops[node.parent]
            rank, tag, _, key = owner_ops[node.bound.declaration.path[0]]
            # The index holds an entry only for a value that names a row, so an entry proves a value, and only a
            # row without one decodes its operand.
            has = f"(r{n}.row_id IS NOT NULL OR ({rank}=0 AND {tag}={STRING_TAG} AND {key}<>''))"
            parent_row = "i.row_id" if node.parent is None else f"t{node.parent}.row_id"
            joins.append(f"LEFT JOIN item_references AS r{n} ON r{n}.collection_id=? AND r{n}.field_path=? "
                         f"AND r{n}.row_id={parent_row}")
            joins_params += [node.collection_id, node.bound.declaration.dotted]
            # A match names its row by item key or by natural key, as `reference_index.match` writes it.
            found = (f"(CASE WHEN substr(r{n}.match,1,?)=? THEN (SELECT x.row_id FROM {target.source.items} AS x "
                     f"WHERE x.collection_id=? AND x.item_key=substr(r{n}.match,?)) ELSE (SELECT x.row_id FROM "
                     f"{target.source.items} AS x WHERE x.collection_id=? AND x.natural_key=r{n}.match) END)")
            release, release_params = ("1", ()) if node.release is None else release_sql(node.release, f"t{n}")
            joins.append(f"LEFT JOIN {target.source.items} AS t{n} ON t{n}.collection_id=? AND t{n}.row_id={found} "
                         f"AND {release}")
            joins_params += [node.bound.collection_id, len(prefix), prefix, node.bound.collection_id, len(prefix) + 1,
                             node.bound.collection_id, *release_params]
            target_table, ops = _operands(node.ready, target.source.schema, f"p{n}", node.fields)
            joins.append(f"LEFT JOIN {target_table} ON p{n}.row_id=t{n}.row_id")
            # An unmatched row reads as missing, not as the operands of an empty row.
            node_ops.append({name: tuple(f"(CASE WHEN p{n}.row_id IS NULL THEN {missing} ELSE {part} END)"
                                         for part, missing in zip(parts, _MISSING, strict=True))
                             for name, parts in ops.items()})
            unresolved = f"(t{n}.row_id IS NULL AND {has})"
            if node.parent is not None:
                unresolved = f"({self.unresolved[node.parent]} OR {unresolved})"
            self.has.append(has)
            self.unresolved.append(unresolved)
            self.value.append(key)
        self.from_sql = " ".join(joins) + f" WHERE i.collection_id=? AND {admitted.membership_sql}"
        self.from_params = (*joins_params, execution.collection_id)
        by_name = {node.name: n for n, node in enumerate(self.nodes)}

        def columns(field, fold=None):
            if field.alias is None:
                if field.path == ir.ITEM_KEY_FIELD:
                    return native_sql._Field("0", str(STRING_TAG), ("0", "i.item_key"), "string")
                rank, tag, band, key = base_ops[field.path]
                return native_sql._Field(rank, tag, (band, key), field.value_type)
            n = by_name[field.alias]
            rank, tag, band, key = node_ops[n][field.path]
            return native_sql._Field(rank, tag, (band, key), field.value_type, unknown=self.unresolved[n])

        compiler = native_sql.Predicates(columns, instant=instant, identity=None, params=params)
        where = compiler(query.where)
        self.where_params = tuple(params)
        self.order = []
        for key in query.order_by.keys:
            field = columns(key.field)
            rank = field.rank if field.unknown is None else f"(CASE WHEN {field.unknown} THEN 3 ELSE {field.rank} END)"
            direction = key.direction.upper()
            self.order += [(rank, "ASC" if key.nulls == "last" else "DESC"), (field.tag, "ASC"),
                           *((part, direction) for part in field.keys)]
        self.order.append(("i.item_key", "ASC"))
        heads = [n for n, node in enumerate(self.nodes) if node.parent is None]
        # A row's unresolved pairs name each head reference whose chain did not resolve, with the head's own value.
        self.heads = [(self.nodes[n].name, self.nodes[n].bound.declaration.path[0],
                       " OR ".join(self.unresolved[m] for m, node in enumerate(self.nodes) if self._head(m) == n),
                       self.value[n]) for n in heads]
        self.where = where
        execution.resolution_digest = self.digest

    def _head(self, n: int) -> int:
        while self.nodes[n].parent is not None:
            n = self.nodes[n].parent
        return n

    def _rows(self, columns: list[str], *, once: bool = False) -> tuple[str, tuple]:
        """A relation of every admitted base row with ``w``, the filter's three-valued outcome, and ``columns``.

        With ``once``, the relation computes each column once per row for an outer query that reads it more
        than once: SQLite never flattens a subquery with a LIMIT into an aggregate, and a flattened one would
        evaluate the filter again at each use of ``w``.
        """
        listed = "".join(f",{column} AS c{position}" for position, column in enumerate(columns))
        return (f"SELECT i.row_id AS row_id,i.item_key AS item_key,{self.where} AS w{listed} FROM {self.from_sql}"
                f"{' LIMIT -1' if once else ''}", (*self.where_params, *self.from_params))

    def _execute(self, sql: str, params) -> list[tuple]:
        session = self.execution.session
        session.check()
        with closing(session.connection.execute(sql, params)) as cursor:
            rows = cursor.fetchall()
        session.check()
        return rows

    def rows(self) -> list:
        """The page's candidate rows past the continuation, at most one more than the page limit, in order.

        It sets the execution's counters, so ``combined`` reads as the scan's, and charges a visit for each
        distinct value each reference resolves, as the scan's lookups do.
        """
        execution = self.execution
        session = execution.session

        def text(op, payload, value):
            session.check()
            found = typed_sql.text_predicate(op, payload, value)
            session.check()
            return found

        session.connection.create_function(typed_sql.TEXT_FUNCTION, 3, text)
        self._combine()
        after = ()
        if execution.payload is not None:
            execution.codec.verify(execution.payload, execution.binding())
            after = self._boundary(execution.payload["boundary"])
        relation, params = self._rows([column for column, _ in self.order])
        keyset, keyset_params = "", []
        if after:
            branches = []
            for position, (_, direction) in enumerate(self.order):
                equal = [f"c{previous}=?" for previous in range(position)]
                branches.append("(" + " AND ".join([*equal, f"c{position}{'>' if direction == 'ASC' else '<'}?"]) + ")")
                keyset_params += [*after[:position], after[position]]
            keyset = " AND (" + " OR ".join(branches) + ")"
        ordered = ",".join(f"c{position} {direction}" for position, (_, direction) in enumerate(self.order))
        page = self._execute(f"SELECT row_id FROM ({relation}) WHERE w IS 1{keyset} ORDER BY {ordered} LIMIT ?",
                             (*params, *keyset_params, execution.query.page.limit + 1))
        return self._decoded([row_id for (row_id,) in page])

    def _combine(self) -> None:
        """Fill the execution's counters from one aggregate, and charge the scan's lookups as visits.

        The scan looks up each distinct value of each reference once, so the join charges the distinct values
        it follows. The unresolved values are read in a second aggregate, only when a combined row has one.
        """
        execution = self.execution
        unresolved = " OR ".join(flag for _, _, flag, _ in self.heads)
        # The match an entry holds, else the value itself: one key per distinct value the scan would look up.
        followed = [f"CASE WHEN r{n}.row_id IS NOT NULL THEN r{n}.match WHEN {has} THEN {value} END"
                    for n, (has, value) in enumerate(zip(self.has, self.value, strict=True))]
        relation, params = self._rows([f"({unresolved})", *followed], once=True)
        counted = ",".join(f"count(DISTINCT c{position})" for position in range(1, len(followed) + 1))
        totals = self._execute(f"SELECT sum(w IS 1),sum(w IS NULL),sum(w IS 1 AND c0),sum(w IS NOT 0 AND c0),"
                               f"{counted} FROM ({relation})", params)[0]
        included, unknown, unresolved_rows, named = (value or 0 for value in totals[:4])
        execution.session.charge_visits(sum(totals[4:]))
        execution.count += included
        execution.excluded_unresolved += unknown
        execution.unresolved_rows += unresolved_rows
        if named:
            self._pairs()

    def _pairs(self) -> None:
        """Count each unresolved (reference, value) pair over the rows the filter does not exclude."""
        execution = self.execution
        flags = [unresolved for _, _, unresolved, _ in self.heads]
        values = [f"CASE WHEN {unresolved} THEN {value} END" for _, _, unresolved, value in self.heads]
        relation, params = self._rows([*flags, *values], once=True)
        width = len(self.heads)
        grouped = ",".join(f"c{position}" for position in range(2 * width))
        statement = f"SELECT {grouped},count(*) FROM ({relation}) WHERE w IS NOT 0 GROUP BY {grouped}"
        project = execution.session._project_values
        for row in self._execute(statement, params):
            for (name, source, _, _), flag, value in zip(self.heads, row[:width], row[width:2 * width], strict=True):
                if flag:
                    # The scan names a value as the caller's projection shows it, as every row shows it.
                    shown = value if project is None else project({source: value}).get(source, value)
                    execution.pairs[(name, shown)] += row[-1]

    def _boundary(self, item_key: str) -> tuple:
        """The order values of the continuation's last row, which the filter must still combine."""
        relation, params = self._rows([column for column, _ in self.order])
        listed = ",".join(f"c{position}" for position in range(len(self.order)))
        found = self._execute(f"SELECT {listed} FROM ({relation}) WHERE w IS 1 AND item_key=?", (*params, item_key))
        if not found:
            raise QueryError("QUERY_CURSOR_STALE")
        return tuple(found[0])

    def _decoded(self, row_ids: list[int]) -> list:
        """The page's rows, decoded and resolved as the scan resolves each one, in ``row_ids`` order."""
        from .reference_rows import _Row

        execution = self.execution
        session, admitted = execution.session, execution.admitted
        sql, decode = reductions._scan_sql(session, execution.collection_id, admitted.layout,
                                           "i.row_id IN (SELECT value FROM json_each(?))", execution.dependencies(),
                                           with_row_id=True)
        project = session._project_values
        found = {}
        for raw in self._execute(sql, (execution.collection_id, json.dumps(row_ids))):
            try:
                row_id, values = decode(raw)
            except (typed_storage.TypedStorageError, ValueError, TypeError) as error:
                raise QueryError("QUERY_UNAVAILABLE") from error
            found[row_id] = (row_id, typed_rows.decode_item_key(admitted.layout, raw[1]),
                             values if project is None else project(values))
        buffer = [found[row_id] for row_id in row_ids if row_id in found]
        execution._resolve_chunk(buffer)
        return [_Row(row_id, item_key, values, *execution._row_state(values)) for row_id, item_key, values in buffer]

    def digest(self) -> str:
        """What a continuation binds of the references: which row each value names and what that row shows.

        The base rows' values are bound by the base's own visible basis. A uniformly released target binds the
        store's maintained basis of its members, its natural key and the bound fields. Any other binds, for each
        distinct value, the row it names and that row's stored bound cells, or its version when the caller
        reads every field; a change the caller cannot see leaves either unchanged.
        """
        found, columns = [], []
        for n, node in enumerate(self.nodes):
            basis = self._basis(node)
            if basis is not None:
                found.append([node.name, basis])
                continue
            columns += [f"CASE WHEN {self.has[n]} THEN {self.value[n]} END", f"t{n}.item_key"]
            if not node.cells:
                columns.append(f"t{n}.row_version")
                continue
            for name in node.binds:
                cell, absent = node.ready.layout.cell_sql(name, f"p{n}")
                columns += [absent, f"typeof({cell})", f"hex({cell})"]
        if columns:
            listed = ",".join(columns)
            ordered = ",".join(str(position) for position in range(1, len(columns) + 1))
            seen = self._execute(f"SELECT DISTINCT {listed} FROM {self.from_sql} ORDER BY {ordered}",
                                 self.from_params)
            found.append([list(row) for row in seen])
        return cursors._hash([ACCESS, found])

    def _basis(self, node: _Node):
        """The maintained basis of a uniformly released target, or None where the join binds its cells."""
        target = node.bound._target
        fields = set(node.binds) | set(node.bound.manifest.schema.natural_key)
        if not target.uniform or not fields <= target.plan.whole_fields:
            return None
        basis = query_freshness.uniform_basis(self.execution.session.connection, node.bound.collection_id, fields)
        return None if basis is None else cursors._hash(basis)
