"""Canonical collection adapter for an explicitly bound dark store."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
from typing import Any

from .. import call_spans, query_data, record_formats, record_page
from .. import structured_collections as collections
from . import connection, governance, typed_storage


def row_source(manifest: collections.CollectionManifest, item: Mapping[str, Any]) -> str:
    """A row's source: its view file, the log, or a summary row's collection manifest."""
    if manifest.storage.strategy == "markdown-log":
        return manifest.storage.source
    return manifest.path if manifest.view_mode == "summary" else item["view_path"]


class StoreAdapter:
    mutable = True

    def __init__(
        self,
        writer: Any,
        manifest: collections.CollectionManifest,
        project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    ) -> None:
        self.writer = writer
        self.manifest = manifest
        self.project_values = project_values
        self.deadline = None  # the Records query's (`begin_query`), shared by every read it makes

    def begin_query(self) -> None:
        """Bound this adapter's reads by one Records query deadline."""
        from ..query_engine import runtime

        self.deadline = runtime.current_deadline() or runtime.Deadline(runtime.PROFILES["records"]["timeout_ms"])
        if self.detached_records_snapshot:
            self.writer.handle.query_deadline = self.deadline

    @property
    def detached_records_snapshot(self) -> bool:
        return getattr(self.writer.handle, "query_snapshot", None) is not None

    def _deadline_scope(self):
        if self.deadline is None:
            return nullcontext()
        from ..query_engine import runtime

        return runtime.deadline_scope(self.deadline)

    def read(self) -> record_formats.AdapterSnapshot:
        from ..query_engine import runtime

        try:
            with self._deadline_scope(), self.writer.read_collection(self.manifest) as manifest:
                return self._read(manifest)
        except runtime.RecordVisitLimit as error:
            # A whole-collection read, as Planning makes before its query, never began a query of its own: the
            # request's Records deadline is the one that it spent.
            deadline = self.deadline or runtime.records_deadline()
            if deadline is None:
                raise
            raise runtime.records_refusal(error, deadline, rows_fit=self.rows_fit_records_query()) from error

    def rows_fit_records_query(self) -> bool | None:
        """Whether this collection's stored rows fit one Records query's row visits, or None when unknown.

        Counted as the idle route's admission counts them, so True means that route can answer.
        """
        from ..query_engine import runtime

        if self.manifest.derived:
            return None  # Its rows live in the derived file, whose basis can still be settling.
        limit = runtime.PROFILES["records"]["max_row_visits"]
        try:
            (rows,) = self.writer.connection.execute(
                "SELECT count(*) FROM (SELECT 1 FROM items WHERE collection_id=? LIMIT ?)",
                (self.manifest.collection_id, limit + 1),
            ).fetchone()
        except sqlite3.Error:
            return None
        return rows <= limit

    def _uniform_snapshot(self, manifest: collections.CollectionManifest) -> str:
        snapshot = self.writer._operation.uniform_summary_snapshot(manifest.collection_id)
        if snapshot is None:
            raise connection.RecordsSnapshotIneligible("uniform_release_unproved", beside=True)
        return snapshot

    def _read(self, manifest: collections.CollectionManifest) -> record_formats.AdapterSnapshot:
        if self.detached_records_snapshot:
            raise connection.RecordsSnapshotIneligible("whole_collection_read", beside=True)
        with call_spans.span("store.authorized_rows"):
            items, snapshot, _ = self.writer._operation.authorized_rows(manifest.collection_id)
        items.sort(key=governance.input_order(manifest))
        with call_spans.span("store.materialize", {"items": len(items)}):
            return self._snapshot(manifest, items, snapshot)

    def _snapshot(self, manifest, items, snapshot):
        """Records of ``items``, in the order given."""
        versions = [manifest.manifest_version]
        if manifest.storage.strategy == "markdown-log":
            versions.append(collections.SourceVersion(manifest.storage.source, snapshot))
        fields = list(manifest.schema.fields)
        grammar = record_formats.log_grammar_tokens(manifest)
        if grammar is not None and grammar.note_field is not None and grammar.note_field not in fields:
            fields.append(grammar.note_field)
        records = []
        every = [{name: values[name] for name in fields if name in values}
                 for values in (json.loads(item["values_json"]) for item in items)]
        if self.project_values is not None:
            with call_spans.span("store.project_values"):
                every = query_data.project_rows(self.project_values, every)
        for item, values in zip(items, every, strict=True):
            source = collections.SourceVersion(row_source(manifest, item), item.get("public_version") or self.writer._version(item))
            identity = collections.ItemIdentity(manifest.collection_id, item["item_key"])
            records.append(record_formats.Record(
                identity,
                values,
                source, record_formats.SourceSpan(0, 0), body=item["body"],
            ))
            if manifest.storage.strategy == "markdown-items" and manifest.view_mode == "items":
                versions.append(source)
        return record_formats.AdapterSnapshot(
            records=tuple(records), snapshot=snapshot, data_snapshot=snapshot,
            source_versions=tuple(versions),
        )

    @contextmanager
    def selecting(self):
        """One read that answers a legacy query by selecting rows (`_Selecting`), or None.

        None where only the whole read answers as the caller sees it: a derived collection holds no
        rows here, a caller limited to some fields sees public versions and a digest snapshot, and
        typed v1 rows have no parity proof on the selecting scan.
        """
        from ..query_engine import runtime
        from ..query_engine.errors import RecordVisitLimit

        with self._deadline_scope(), self.writer.read_collection(self.manifest) as manifest:
            operation = self.writer._operation
            if manifest.derived or not operation.field_plan(manifest).owner:
                yield None
                return
            handle = self.writer.handle
            query_snapshot = getattr(handle, "query_snapshot", None)
            queued = query_snapshot is None and runtime.current_queued_checkpoint() is not None
            if queued:
                # A whole read handles partial and non-summary snapshots under the same allowance. It runs on the
                # store thread, which pins nothing, so nothing here can land between a pin and the session.
                snapshot = operation.uniform_summary_snapshot(manifest.collection_id)
                if snapshot is None:
                    yield None
                    return
            try:
                # The second reader opens first, so the commit it reads is the one this read pinned unless a commit
                # of this collection lands in the little that runs between the pin and here (design D6). The release
                # work below runs on the pinned reader and no longer widens that window.
                with connection.session_at_pin(
                    handle, self.writer.root, limits=runtime.QueryLimits(profile="records"),
                    deadline=runtime.current_deadline(), snapshot=query_snapshot,
                    collections=(manifest.collection_id,),
                ) as session:
                    if query_snapshot is not None:
                        snapshot = self._uniform_snapshot(manifest)
                    elif not queued:
                        snapshot = None
                        if (runtime.records_deadline() is not None
                                and isinstance(handle, connection.SnapshotHandle) and handle.own_reader):
                            # A complete summary has the same token without counting all rows before admission.
                            snapshot = operation.uniform_summary_snapshot(manifest.collection_id)
                        if snapshot is None:
                            snapshot = operation.row_release(manifest.collection_id)[1]
                    admitted = session.admit(manifest.collection_id)
                    if admitted.layout is None or admitted.layout.encoding == typed_storage.TYPED_V2:
                        yield _Selecting(self, manifest, snapshot, admitted)
                        return
                # The whole read answers rows kept in an older layout and uses none of this session, so the session
                # ends, and its commit is compared, before that read runs: it never opens a second one beside it.
                yield None
            except RecordVisitLimit as error:
                if query_snapshot is not None:
                    raise runtime.records_refusal(error, self.deadline, rows_fit=self.rows_fit_records_query()) \
                        from error
                raise

    def refuse_mutation(self, action: str) -> None:
        raise collections.CollectionError("UNSUPPORTED_RECORD_MUTATION", f"{action} is unsupported")


#: The ``items`` columns a record is rebuilt from: its values, version and input-order keys.
_RECORD_COLUMNS = ("row_id", "collection_id", "item_key", "row_version", "payload_hash", "values_json",
                   "body", "view_path", "created_txn", "encoding")


class _Selecting:
    """An owner's read of one collection on a query session, at the snapshot the whole read reports."""

    def __init__(self, adapter: StoreAdapter, manifest, snapshot: str, admitted) -> None:
        self.adapter, self.manifest, self.snapshot, self.admitted = adapter, manifest, snapshot, admitted
        self.fields = admitted.fields  # every top-level name a record's values can hold

    def select(self, query, *, lead: int = 0):
        """The `query_engine.sqlite.LegacySelection` answering ``query`` over the released rows."""
        from ..query_engine import sqlite

        return sqlite.execute_legacy(self.admitted, query, path=self.manifest.storage.source,
                                     format=self.manifest.storage.strategy, lead=lead)

    def leading_for_inference(self, limit: int) -> tuple[int, ...]:
        """Use the item-key index for the released summary's first input rows."""
        from ..query_engine import legacy

        admitted = self.admitted
        admitted.check()
        if self.manifest.view_mode == governance.SUMMARY and admitted.membership_sql == "1":
            # Summary order is item key. Its two-page prefix has a fixed allowance,
            # independent of the rows evaluated by the query.
            session = admitted.session
            prefix_limit = 2 * limit
            if session.queued_records:
                prefix_limit = min(prefix_limit, session._visits_remaining() + 1)
            rows = session.connection.execute(
                "SELECT row_id, retracted_txn FROM item_rows WHERE collection_id = ? ORDER BY item_key LIMIT ?",
                (admitted.collection_id, prefix_limit),
            ).fetchall()
            if session.queued_records:
                session.charge_visits(len(rows))
            leading = tuple(row_id for row_id, retracted in rows if retracted is None)[:limit]
            if len(leading) == limit or len(rows) < 2 * limit:
                return leading
        return self.select(legacy.normalize(columns_available=(), limit=1), lead=limit).leading_row_ids

    def newest_row_ids(self, limit: int) -> tuple[int, ...]:
        """The released rows created last, newest first: at most ``limit``, whatever the collection's size.

        A row id is assigned at insert and an item row is never deleted (schema 19), so a higher row id is a
        later created row. An update or a revive keeps the row's id, so a rewritten row keeps its place.
        The current-row index serves the descending walk, which stops at ``limit``.
        """
        admitted = self.admitted
        admitted.check()
        session = admitted.session
        charge = admitted.visible_count is None or session.queued_records  # as the scan charges its rows
        rows = session.connection.execute(
            f"SELECT i.row_id FROM {admitted.items} i WHERE i.collection_id=? AND {admitted.membership_sql} "  # noqa: S608 - admitted relation and predicate, bound values
            "ORDER BY i.row_id DESC LIMIT ?",
            (admitted.collection_id, min(limit, session._visits_remaining() + 1) if charge else limit),
        ).fetchall()
        if charge:
            session.charge_visits(len(rows))
        return tuple(row_id for (row_id,) in rows)

    def records(self, row_ids: Sequence[int]) -> record_formats.AdapterSnapshot:
        """The records of ``row_ids`` in that order, built as the whole read builds each one.

        Its source versions list the manifest's, then the records' in input order, as the whole read does.
        """
        from ..query_engine import packed

        session = self.admitted.session
        conn = session.connection

        def read(part):
            session.check()
            if session.queued_records:
                session.charge_visits(len(part))
            sql = (f"SELECT {','.join(_RECORD_COLUMNS)} FROM items "  # noqa: S608 - fixed names, bound ids
                   f"WHERE row_id IN ({','.join('?' * len(part))})")
            return packed.rows(conn, sql, part, len(_RECORD_COLUMNS),
                               before_replay=session.charge_visits if session.queued_records else None)

        def fetch(sql, parameters, width):
            session.check()
            return packed.rows(conn, sql, parameters, width,
                               before_replay=session.charge_visits if session.queued_records else None)

        def hydrate(part):
            if session.queued_records:
                session.charge_visits(sum(item["encoding"] != typed_storage.JSON_V1 for item in part))
            return typed_storage.hydrate(conn, list(part), fetch=fetch)

        with call_spans.span("store.materialize", {"items": len(row_ids)}):
            items = [dict(zip(_RECORD_COLUMNS, row, strict=True))
                     for row in packed.in_chunks(read, list(row_ids), 128)]
            packed.in_chunks(hydrate, items, 128)
            items.sort(key=governance.input_order(self.manifest))
            parsed = self.adapter._snapshot(self.manifest, items, self.snapshot)
        by_key = {record.identity.key: record for record in parsed.records}
        keys = {item["row_id"]: item["item_key"] for item in items}
        return replace(parsed, records=tuple(by_key[keys[row_id]] for row_id in row_ids))

    def link_values(self, row_ids: Sequence[int], fields: set[str]) -> list[dict[str, Any]]:
        """Read only the link fields of the selected window, so their targets can be decided together."""
        from ..query_engine import runtime
        from . import native_rows
        from .field_admission import WHOLE_SUBTREE

        if not row_ids or not fields:
            return []
        admitted = self.admitted
        admitted.check()
        session, layout = admitted.session, admitted.layout
        conn = session.connection
        limit = record_page.max_row_bytes()
        selection = {name: WHOLE_SUBTREE for name in sorted(fields)}

        def link_columns(column):
            # A JSON document can contain large unrelated fields. Project in SQLite before crossing into Python.
            return (f"(SELECT json_group_object(j.key,j.value) FROM json_each({column}) j "  # noqa: S608
                    "WHERE j.key IN (SELECT value FROM json_each(?)))")

        def decode_json(text):
            if len(text.encode()) > limit:
                raise runtime.QueryError("QUERY_COST_LIMIT")
            return json.loads(text)

        if layout is None:
            columns, source = (link_columns("i.values_json"),), f"{admitted.items} i"
            parameters = (json.dumps(list(selection)),)

            def decode(row):
                return decode_json(row[0])
        else:
            placed = {name: tree for name, tree in selection.items() if name in layout.fields}
            residual = {name: tree for name, tree in selection.items() if name not in placed}
            prepared = native_rows.prepare_dense_selection(
                conn, layout, placed, max_bytes=limit, check=session.check,
                bound_selected=True, include_whole_json=True)
            if prepared is None:
                raise runtime.QueryError("QUERY_UNAVAILABLE")
            columns, decode_native, _ = prepared
            width = len(columns)
            parameters = ()
            if residual:
                columns = (*columns, link_columns("t.r"))
                parameters = (json.dumps(list(residual)),)
            source = f"{admitted.items} i LEFT JOIN {layout.current_relation} t ON t.row_id=i.row_id"

            def decode(row):
                values = decode_native(row[:width])
                if values is None:
                    raise runtime.QueryError("QUERY_COST_LIMIT")
                if residual:
                    values.update(decode_json(row[-1]))
                return values

        sql = (f"SELECT {','.join(columns)} FROM {source} WHERE i.collection_id=? "  # noqa: S608 - schema columns
               "AND i.row_id IN (SELECT value FROM json_each(?))")

        if session.queued_records:
            session.charge_visits(len(row_ids) * (1 if layout is None else 2))
        with closing(conn.execute(sql, (*parameters, admitted.collection_id, json.dumps(row_ids)))) as cursor:
            found = []
            for row in cursor:
                session.check()
                found.append(decode(row))
            return found

    @contextmanager
    def stream_records(self, row_ids: Sequence[int]):
        """Use one ordered cursor and decode a record only when the page asks for it."""
        from ..query_engine import runtime

        if not row_ids:
            yield iter(())
            return
        admitted = self.admitted
        admitted.check()
        session, layout = admitted.session, admitted.layout
        conn = session.connection
        cost = 1 if layout is None else 2  # row header and, for typed storage, its current payload
        # A small ordinal table drives indexed row lookups in answer order. Sorting payloads would read the entire
        # requested window before the first row, even when the page stops after one.
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS query_record_page(ordinal INTEGER PRIMARY KEY, row_id INTEGER)")
        conn.execute("DELETE FROM temp.query_record_page")
        conn.execute("INSERT INTO temp.query_record_page SELECT key*2+1,value FROM json_each(?)", (json.dumps(row_ids),))
        if session.queued_records:
            # sqlite3 steps ahead before returning a row. A null slot between payloads lets a queued reader
            # charge each lookup before the step that reads it without spending the projection's allowance.
            conn.execute("INSERT INTO temp.query_record_page SELECT ordinal-1,NULL FROM temp.query_record_page")
        fields = ",".join(f"i.{name}" for name in _RECORD_COLUMNS)
        join, metadata = "", None
        if layout is not None:
            fields += ",t.row_version," + ",".join(f"t.{name}" for name in (*layout.value_columns, "r"))
            join = f" LEFT JOIN {layout.current_relation} t ON t.row_id=i.row_id"
            metadata = typed_storage.shared_metadata(conn, layout)
        sql = (f"SELECT {fields} FROM temp.query_record_page p "  # noqa: S608 - relations and columns are schema names
               f"LEFT JOIN {admitted.items} i ON i.row_id=p.row_id AND i.collection_id=?{join} ORDER BY p.ordinal")
        cursor = conn.execute(sql, (admitted.collection_id,))
        width = len(_RECORD_COLUMNS)

        def records(measured):
            for _ in row_ids:
                session.check()
                if session.queued_records:
                    session.charge_visits(cost)
                    next(cursor)  # consume the null slot and read the charged payload
                row = next(cursor)
                item = dict(zip(_RECORD_COLUMNS, row[:width], strict=True))
                if item["row_id"] is None:
                    raise runtime.QueryError("QUERY_UNAVAILABLE")
                if layout is not None:
                    values = typed_storage.decode_current_row(
                        conn, layout, item["row_version"], row[width], row[width + 1:], metadata=metadata)
                    item["values_json"] = typed_storage.canonical_json(values)
                measured["items"] += 1
                yield self.adapter._snapshot(self.manifest, (item,), self.snapshot)

        try:
            with call_spans.span("store.materialize", {"items": 0}) as measured:
                yield records(measured)
        finally:
            cursor.close()
