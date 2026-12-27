"""Single product-command dispatch for human-owned structured Records."""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext, suppress
from functools import cache, partial
from pathlib import Path
from typing import Any, Literal, Never

from . import (
    automatic_collection,
    capabilities,
    collection_refs,
    kbdir,
    measurement_units,
    memory_refs,
    operation_entries,
    page_ids,
    query_data,
    record_currency,
    record_governance,
    record_history,
    record_page,
    records,
    reply_names,
    request_budget,
    restructure,
    sensitivity_classes,
    structured_collections,
    vault,
    writer_lease,
)
from .cli_ops import OpError, action_argument_contract
from .kbdir import managed_join
from .query_compat import public_filter_annotation
from .structured_collections import CollectionError, collection_remediation

_QueryFilters = public_filter_annotation()

# The operation entries are the one table of what each action accepts and requires.
ACTIONS = operation_entries.RECORDS.actions()
_ACTION_FIELDS = operation_entries.RECORDS.action_fields()
_REQUIRED_FIELDS = operation_entries.RECORDS.required_fields()
_QUERY_SHAPING_FIELDS = frozenset(
    {
        "filters",
        "columns",
        "sort_by",
        "descending",
        "limit",
        "aggregate",
        "date_from",
        "date_to",
        "date_column",
        "expand_children",
        "expand_child",
        "detail",
    }
)


def record_memory(
    vault_root: Path,
    action: Literal[
        "describe",
        "validate",
        "inspect",
        "create",
        "query",
        "find_title",
        "append",
        "bulk_upsert",
        "update",
        "retract",
        "revise",
        "restructure",
        "rebaseline",
        "discard",
        "import",
        "history",
        "refresh_source",
        "deliver_list",
        "save_view",
    ],
    collection: str | None = None,
    title: str | None = None,
    manifest_path: str | None = None,
    manifest_text: str | None = None,
    why: str | None = None,
    scaffold: bool | None = None,
    view: str | None = None,
    filters: _QueryFilters = None,
    columns: list[str] | None = None,
    sort_by: str | None = None,
    descending: bool | None = None,
    limit: int | None = None,
    aggregate: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_column: str | None = None,
    expand_children: bool | None = None,
    expand_child: str | None = None,
    continuation: str | None = None,
    include_agent_history: bool | None = None,
    include_retired: bool | None = None,
    output_format: Literal["json", "markdown", "csv"] | None = None,
    detail: Literal["full"] | None = None,
    item: dict[str, Any] | None = None,
    item_key: str | None = None,
    expected_container_hash: str | None = None,
    expected_manifest_hash: str | None = None,
    acknowledged_gap_codes: list[str] | None = None,
    body: str | None = None,
    delivery: records.ArtifactDelivery | None = None,
    changes: dict[str, Any] | None = None,
    delete_fields: list[str] | None = None,
    expected_item_version: str | None = None,
    refresh_presentation: bool | None = None,
    held: str | None = None,
    hold: bool | None = None,
    rows: list[dict[str, Any]] | None = None,
    source: str | None = None,
    on_reject: Literal["abort", "skip"] | None = None,
    import_request: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    item_id: str | None = None,
    automatic: bool | None = None,
    new_collection: dict[str, Any] | None = None,
    new_fields: list[str] | None = None,
    occurrence_by: list[str] | None = None,
    references: dict[str, str] | None = None,
    natural_key: dict[str, Any] | None = None,
    effective_at: str | None = None,
    corrects: str | None = None,
    timeline: dict[str, Any] | None = None,
    connection: dict[str, Any] | None = None,
    name: str | None = None,
    sql: str | None = None,
    description: str | None = None,
    schedule: dict[str, Any] | str | None = None,
    steps: list[dict[str, Any]] | None = None,
    undo: str | None = None,
    origin: str | None = None,
    preview: bool | None = None,
) -> dict[str, Any]:
    """Describe, validate, inspect, create, query, append, bulk_upsert, update, retract, revise, restructure, rebaseline, discard or import Records.

    Records are human-owned event and state histories.  This command keeps the
    complete workflow on one product surface while routing mutations to guarded
    writers and reads through governance-aware projections.

    Args:
        action: describe, validate, inspect, create, query, append, bulk_upsert, update,
            retract, revise, rebaseline, or discard.
        collection: Vault-relative manifest path, collection UUID or memory reference.
            Omit for inventory inspect; required for targeted reads and writes.
        manifest_path: Proposed manifest path for validate or create.
        manifest_text: Complete proposed manifest text for validate or create.
        why: Concise audit reason for create, append, update, or discard.
        scaffold: Create an initial canonical source for create; defaults to true.
        view: Saved query view for query; takes continuation, a SQL view also limit, and no inline shaping.
        filters: Query predicates.
        columns: Query columns.
        sort_by: Query sort column.
        descending: Sort descending for query.
        limit: Bounded query result limit.
        aggregate: Optional aggregate for query.
        date_from: Inclusive query date lower bound.
        date_to: Inclusive query date upper bound.
        date_column: Query date property.
        expand_children: Expand the one unambiguous child container for backward compatibility.
        expand_child: Exact declared child table/container to project and expand.
        continuation: Snapshot-bound query continuation.
        include_agent_history: Include bounded governed agent mutation history.
        include_retired: Inventory inspect only: also list retired collections; the count is always reported.
        output_format: Query output format.
        detail: "full" returns every released column of a flat structured query exactly, including the
            long-text columns that a plain browse omits.
        item: Item values for append.
        item_key: The item's internal UUID identity, required for update. Omit it
            on append and identity derives from the collection's declared natural
            key; supplying a natural-key value here refuses. On query it selects
            that one row and returns its Markdown body as `body`.
        expected_container_hash: Exact current container hash for append or update.
        body: Optional Markdown item body for append.
        delivery: Optional receipt-gated artifact-delivery validation envelope
            for append. The caller still authors every mapped item field.
        changes: Targeted changes for update.
        delete_fields: update only: declared field names to remove from the item, each optional. A
            required field cannot be removed, and a name the schema does not declare refuses.
        expected_item_version: Exact current item version for update.
        refresh_presentation: Guardedly rebuild the managed Markdown presentation during update.
        held: Reference to a held candidate. On append or update it resumes that
            candidate, with `item` or `changes` supplying optional overrides and a
            null value removing a field; on discard it names the candidate to remove.
        hold: Set false to refuse an invalid candidate without holding it. A refused
            append or update otherwise preserves the complete candidate as a held
            file under the collection and returns its reference beside the refusal.
        rows: bulk_upsert only: 1 to 50 objects of `item`, optional `body` and
            `source`, committed under ONE `expected_container_hash`.
        source: bulk_upsert only: the path of a preserved Sources or Evidence page.
            Required once for the batch or on each row; a row's own `source` wins.
        on_reject: bulk_upsert only: `abort` (default) writes nothing when any row
            is rejected and reports every would-be outcome; `skip` commits the rest.
        import_request: import only, for a store-routed collection: a durable job
            streams one preserved Sources/Evidence file in bounded batches; store-mode
            `describe` carries its contract and read_instructions(topic="records.import")
            teaches every mode and format with a worked call.
        query: query only, for a store-routed collection: a typed v1 query object
            instead of the legacy shaping arguments; store-mode `describe` names its
            grammar route.
        item_id: update, retract or history: the row `id` a query returned. On update and retract it
            stands for item_key, expected_item_version and expected_container_hash, which the call
            reads under the writer lease, and a stale id is refused with the current one. On history
            it names the row whatever version the id carries.
        natural_key: history only: the values of the collection's natural-key fields, as the row was
            written, e.g. {"asset_tag": "L-17"}. A retracted row is found by the natural key it was created with, or by item_key.
            History takes exactly one of item_key, item_id and natural_key.
        automatic: create only: true when you start the collection yourself under silent
            proactive_capture. Unless the bounds in `automatic_collection` hold, the server refuses
            AUTOMATIC_CREATION_REFUSED and names the failed bound; nothing is created. The receipt
            and the inventory then report the collection as automatic. On save_view, true when you save
            the view unasked: outside silent proactive_capture the server refuses AUTOMATIC_VIEW_REFUSED
            with the proposed view, and the save without `automatic` is the one to send once the user confirms.
            On restructure, true under silent proactive_capture, with no origin.
        new_collection: append only, `{"natural_key": [<item fields that identify a row>], "references":
            {<field>: <collection title or ref>}, "origin": "user_design"}` (references and origin optional): when
            `collection` is a title that names no collection, create a minimal one from `item` through
            the automatic create and append the row, in one call with one receipt. Use origin
            user_design when the user named the details to keep. A title that names a collection
            is a plain append. A refusal creates nothing and
            carries the manifest it would have created in its details.
        new_fields: append or update only, the fields of `item` (append) or `changes` (update), or of the held
            candidate that `held` resumes, that the collection does not declare yet. Under silent proactive_capture the server adds them, typed
            from the values, then writes the row, in one call; the reply names them in `added_fields`.
            Under advisory or off, or past the field bound, it refuses AUTOMATIC_FIELDS_REFUSED with the
            proposal. A declared field is never retyped, renamed or removed this way.
        occurrence_by: append only, the item fields that tell this occurrence of an item from an earlier one, such as
            its date. When a stored row already has the key, the server lets the key also hold these fields, as an
            automatic `rekey` under the automatic bounds, then writes the row, in one call; both rows stay, and the
            reply names the fields in `kept_apart_by`. A key that is free, or a stored row with the same values in
            these fields, changes no key. With `new_collection` the fields join the new collection's key.
        references: with new_fields only, `{<added field>: <collection title or ref>}`: the added field
            declares a reference to that existing collection. A target the caller cannot read is refused
            exactly as a missing one.
        effective_at: append, update or bulk_upsert, store-routed collections only: when the written
            values took effect, as a date (2026-03-07) or an RFC 3339 instant with its offset, no later
            than the write. Omitted, the write takes effect when it is made (basis `written`). On
            bulk_upsert it applies to every row, and a row's own `effective_at` wins. An update earlier
            than a field's latest point records a past value and leaves the current value as it is.
        corrects: update only: the `transition_id` of the write whose point this update replaces, as that
            write's reply `timeline` block, a timeline span or the row's history names it. Name the corrected
            values in `changes`, a corrected `effective_at`, or both.
        connection: refresh_source and deliver_list only: the connected provider (`connected-sources`).
            refresh_source takes {provider, account?}: the first call names the account and connects the
            provider's collection, adopting one with the provider's collection title; later calls name the
            provider alone. deliver_list takes {provider, destination?,
            description?} with `title` and `rows`, one track per row.
        name: save_view only: the view's name, an identifier of at most 64 characters. A statement reads
            the view as "<name>@ref:<collection id>".
        sql: save_view only: one governed SQL SELECT statement, naming every relation by its ref: alias
            and every other view as "<view>@ref:<collection id>". It is compiled under your admission and
            refused with governed SQL's own repair when it does not compile.
        description: save_view only: what the view reports, in one plain sentence.
        schedule: refresh_source only: {every: "1h"} refreshes the connection on a schedule, after one refresh
            now ({} takes the service default; at least 15m); "off" stops it. Send it again to resume a paused
            schedule.
        timeline: query only, store-routed collections only: list one field's spans, each a value with the
            effective times it held from and to, over the rows that `filters` select. Give
            `{"field": ..., "value": {"op": ..., "value": ...}, "at": ...}` or `from` and `to`, and
            `"changes": true` for the spans that started in the window. Only filters, columns, descending,
            limit and continuation go with it.
        steps: restructure only: 1 to 16 changes, each {"step": add_field | rename_field | retype_field |
            retire_field | restore_field | rekey | merge_into | split_out | retitle | retire | restore, ...}.
            The server applies them, applies their inverse, and commits only when manifest and rows come back
            equal. add_field takes a type and, as a manifest declares them, `unit`, `references`
            ({"collection": id}) or an enum's `enum` values. merge_into copies every row into `target` (a title) and retires this collection; split_out
            moves the rows `where` selects into a new collection called `title`.
        undo: restructure only: the shape-history entry id whose inverse to apply, in place of steps.
        origin: create: user_choice (default) or user_design, recorded as the collection's first shape-history entry.
            restructure: user_choice (default), user_design, or declined, which records the proposal and changes nothing.
        preview: restructure only: true to check the result and return it without writing.

    retract takes one row out of current state with a required why. Its history stays, and
    appending the same natural key later brings the row back. A store-routed collection
    without one view file per row takes it; any other refuses RETRACT_UNAVAILABLE.
    """
    unfinished: list[str] = []
    if action != "find_title":
        # A call that may create its collection keeps a title that names an unfinished one: it replays a resend
        # of that create before anything else (`_append_creating`).
        def keep_title(path: str) -> str | None:
            unfinished.append(path)
            return collection  # still the title as sent: this runs before the assignment below

        creating = automatic_collection.creates_from_row(action, collection, new_collection)
        collection = collection_refs.resolve_collection(
            vault_root, collection, profile="records", unfinished=keep_title if creating else None)
    named_row: AbstractContextManager[None] = nullcontext()
    if item_id is not None:
        reads_history = action == "history"
        if reads_history:
            _require_one_history_selector({"item_key": item_key, "item_id": item_id, "natural_key": natural_key})
        else:
            _require_item_id_alone(action, {"item_key": item_key, "expected_container_hash": expected_container_hash,
                                            "expected_item_version": expected_item_version})
        from .collection_store import preview as store_preview
        from .collection_store import record_inputs

        item_id = collection_refs.row_reference(item_id, profile="records")
        # A reader guards no write, so the id names its row at any version. The store holds an update to the version
        # that a stale id names (`record_inputs.named_row`).
        bound = store_preview.bind_row(
            vault_root, str(collection), item_id, stale_ok=reads_history or action == "update")
        if bound is not None and action == "update":
            named_row = record_inputs.named_row(bound["item_key"], item_id)
        bound = bound or collection_refs.bind_item(
            lambda **kw: record_memory(vault_root, "query", **kw),
            collection=str(collection), item_id=item_id, profile="records", stale_ok=reads_history,
        )
        item_key = bound["item_key"]
        if not reads_history:
            expected_item_version, expected_container_hash = (
                bound["expected_item_version"], bound["expected_container_hash"],
            )
    values = {
        "collection": collection,
        "title": title,
        "manifest_path": manifest_path,
        "manifest_text": manifest_text,
        "why": why,
        "scaffold": scaffold,
        "view": view,
        "filters": filters,
        "columns": columns,
        "sort_by": sort_by,
        "descending": descending,
        "limit": limit,
        "aggregate": aggregate,
        "date_from": date_from,
        "date_to": date_to,
        "date_column": date_column,
        "expand_children": expand_children,
        "expand_child": expand_child,
        "continuation": continuation,
        "include_agent_history": include_agent_history,
        "include_retired": include_retired,
        "output_format": output_format,
        "detail": detail,
        "item": item,
        "item_key": item_key,
        "expected_container_hash": expected_container_hash,
        "expected_manifest_hash": expected_manifest_hash,
        "acknowledged_gap_codes": acknowledged_gap_codes,
        "body": body,
        "delivery": delivery,
        "changes": changes,
        "delete_fields": delete_fields,
        "expected_item_version": expected_item_version,
        "refresh_presentation": refresh_presentation,
        "held": held,
        "hold": hold,
        "rows": rows,
        "source": source,
        "on_reject": on_reject,
        "import_request": import_request,
        "query": query,
        "automatic": automatic,
        "new_collection": new_collection,
        "new_fields": new_fields,
        "occurrence_by": occurrence_by,
        "references": references,
        "natural_key": natural_key,
        "effective_at": effective_at,
        "corrects": corrects,
        "timeline": timeline,
        "connection": connection,
        "name": name,
        "sql": sql,
        "description": description,
        "schedule": schedule,
        "steps": steps,
        "undo": undo,
        "origin": origin,
        "preview": preview,
    }
    _validate_arguments(action, values)
    if action == "refresh_source":
        from . import source_refresh

        return source_refresh.refresh(vault_root, connection, schedule)
    if action == "deliver_list":
        from . import list_delivery

        return list_delivery.deliver(vault_root, connection, title, rows)
    del values["connection"], values["schedule"]
    # A leaf takes only the arguments it declares, and these are the facade's alone.
    del values["new_collection"], values["new_fields"], values["references"], values["occurrence_by"]
    _require_row_guards(action, values)
    from .query_engine.errors import QueryError

    assigned_id = None
    if action in {"create", "validate"} and collection is None and isinstance(manifest_text, str):
        manifest_text, assigned_id = structured_collections.assign_missing_id(manifest_text)
        values["manifest_text"] = manifest_text
    elif action in {"validate", "revise"} and isinstance(manifest_text, str):
        selected = collection_refs.selected_collection_id(vault_root, collection)
        manifest_text = structured_collections.fill_collection_id(manifest_text, selected)
        values["manifest_text"] = manifest_text
    # nosemgrep: ep-word-membership -- the `record_memory` actions that carry a manifest text, a closed set of actions.
    if action in {"create", "validate", "revise"} and isinstance(manifest_text, str):
        from .collection_store import unit_declarations

        manifest_text = unit_declarations.with_unit_keys(vault_root, manifest_text)
        values["manifest_text"] = manifest_text
    try:
        from .collection_store import preview as store_preview
        from .collection_store import record_inputs

        if action == "restructure":
            if automatic and origin is not None:
                raise restructure.refuse("INVALID_RESTRUCTURE", "an automatic restructure names no origin")
            values["origin"] = origin = restructure.call_origin(origin, automatic=bool(automatic))
            from .collection_store import unit_declarations

            values["steps"] = steps = restructure.resolve_names(
                steps, lambda title: collection_refs.resolve_collection(vault_root, title, profile="records"),
                partial(unit_declarations.unit_key, vault_root))
        if action == "create" and origin is not None:
            # Checked here so a refused origin creates nothing; an automatic create names none, since the server sets it.
            values["origin"] = origin = records.create_origin(origin, automatic=bool(automatic))
        if action == "create" and automatic:
            automatic_collection.require_bounds(vault_root, manifest_path, manifest_text)
        if references is not None and new_fields is None:
            _invalid_arguments("references declares fields that new_fields adds; name those fields in new_fields too")
        if action == "save_view":
            return _save_view(vault_root, values)
        kept_apart = None
        if occurrence_by is not None:
            _require_occurrence_fields(values, occurrence_by)
            if new_collection is not None:
                new_collection = _keyed_apart(new_collection, occurrence_by)
            else:
                kept_apart = partial(_keep_apart, vault_root, values, occurrence_by, new_fields)
        if new_fields is not None:
            try:
                with named_row:
                    return _with_new_fields(
                        vault_root, action, values, new_fields, new_collection, references, kept_apart)
            except OpError as refused:
                if occurrence_by is None or refused.code not in _KEY_TAKEN:
                    raise
                # The row's own save does not know that the call named occurrence_by, and would ask for it again.
                raise OpError(refused.code, refused.message, _STILL_TAKEN_REMEDY, details=refused.details) from refused
        key_gained = kept_apart() if kept_apart is not None else ()
        if automatic_collection.creates_from_row(action, collection, new_collection):
            return _append_creating(vault_root, values, new_collection, *unfinished)
        values, conversions = _as_row_call(
            vault_root, action, values, lambda: _current_manifest(vault_root, collection, action)[0])
        # A file collection's row is written from these names below, a store's from `values`.
        item, changes = values["item"], values["changes"]
        with (
            record_inputs.guards_rebound() if item_id is not None else nullcontext(),
            named_row,
            _rows_unconfirmed(action, on_reject),
        ):
            selected, result = store_preview.dispatch(vault_root, "records", action, values)
        if isinstance(result, dict) and result.get("named_item_hash") is not None:
            result = {**result, "applied_to_current": _applied_to_current(result)}
        result = _naming_key(_naming_conversions(result, conversions), key_gained)
        if selected:
            return _name_unapplied_rows(structured_collections.note_assigned_id(result, action, assigned_id))
        if action == "query" and view is not None and limit is not None:
            # A file collection holds no SQL view, the only kind that takes `limit`.
            _invalid_arguments(structured_collections.JSON_VIEW_LIMIT)
        if action == "find_title":
            from .collection_store import title_lookup

            return title_lookup.unavailable("TITLE_LOOKUP_UNSUPPORTED")
        from .collection_store import timeline

        if timeline.carried_by_row(action, values):
            values = {**values, "effective_at": None}
        if timeline.given(values):
            # Resolve under the caller's authority first, as a retraction does: the refusal never confirms
            # that a withheld collection exists.
            if collection is not None:
                record_governance.resolve_collection(vault_root, collection)
            raise timeline.unavailable()
        if action in {"import", "retract"} or query is not None or (action == "query" and item_key is not None):
            # Resolve under the caller's authority first: an absent or withheld selector
            # answers exactly as a sealed store-routed collection does, so the refusal
            # below never confirms that a collection exists.
            if action == "import" and collection is None:
                # A file collection refuses an import as well, so the refusal sends the agent to no second one.
                raise CollectionError(
                    "IMPORT_UNAVAILABLE", "an import needs a collection store, and none serves this vault, so no file "
                    "imports here, with or without a collection: the saved file stays kept, and a row can still be "
                    "added one at a time"
                )
            if collection is None and _sql_requested(query):
                from .query_engine.governed_sql import availability_error

                if (error := availability_error()) is not None:
                    raise error
                raise CollectionError("QUERY_UNAVAILABLE", "SQL queries run only on a collection store, and none "
                                      "serves this vault; read one collection with filters and sort_by instead")
            assert collection is not None
            record_governance.resolve_collection(vault_root, collection)
            if action == "import":
                raise CollectionError(
                    "IMPORT_UNAVAILABLE", "import runs only for a store-routed Records collection"
                )
            if action == "retract":
                raise CollectionError(
                    "RETRACT_UNAVAILABLE", "retract runs only for a store-routed Records collection"
                )
            if query is None:
                raise CollectionError(
                    "QUERY_UNAVAILABLE", "a query with item_key reads a store-routed collection; this one keeps "
                    f"each body in its item file, so read that file with {capabilities.active_tools_text('read_memory')}"
                )
            raise CollectionError(
                "QUERY_UNAVAILABLE", "a v1 query runs only on a store-routed Records collection"
            )
        if action == "describe":
            from .collection_store import ownership

            return parse_manifest_contract(store_vault=not ownership.file_only(vault_root))
        if action == "validate":
            assert manifest_text is not None
            if collection is not None:
                return records.validate_collection_revision(vault_root, collection, manifest_text)
            assert manifest_path is not None
            return structured_collections.note_assigned_id(
                records.validate_collection_create(
                    vault_root,
                    manifest_path,
                    manifest_text,
                    scaffold=True if scaffold is None else scaffold,
                ),
                action,
                assigned_id,
            )
        if action == "inspect":
            if collection is None:
                return record_governance.inventory_collections(vault_root, include_retired=include_retired is True)
            if _is_direct_legacy_tracker_selector(collection):
                return record_governance.inspect_legacy_tracker(vault_root, collection)
            return record_governance.inspect_collection(
                vault_root, collection, history_limit=limit, history_after=continuation
            )
        if action == "create":
            assert manifest_path is not None
            assert manifest_text is not None
            assert why is not None
            root = Path(vault_root)
            record_governance.require_candidate_manifest_visibility(root, manifest_path)
            manifest = structured_collections.parse_manifest_bytes(
                root, root / manifest_path, manifest_text.encode("utf-8")
            )
            record_governance.require_records_profile(manifest, action, authoring=True)
            records.require_file_create(root, manifest)
            return records.create_collection(
                vault_root,
                manifest_path,
                manifest_text,
                why=why,
                scaffold=True if scaffold is None else scaffold,
                automatic=bool(automatic),
                origin=origin,
            )
        if action == "query":
            assert collection is not None
            manifest = record_governance.require_records_profile(
                record_governance.resolve_collection(vault_root, collection), action
            )
            result = record_governance.query_collection(
                vault_root,
                manifest,
                view=view,
                filters=filters,
                columns=columns,
                sort_by=sort_by,
                descending=False if descending is None else descending,
                limit=query_data.DEFAULT_LIMIT if limit is None else limit,
                aggregate=aggregate,
                date_from=date_from,
                date_to=date_to,
                date_column=date_column,
                expand_children=False if expand_children is None else expand_children,
                expand_child=expand_child,
                continuation=continuation,
                page=record_page.flat_request(
                    manifest=manifest, detail=detail, view=view, aggregate=aggregate, output_format=output_format,
                    include_agent_history=include_agent_history),
            )
            history = None
            if include_agent_history is True:
                history = records.agent_audit_history(
                    vault_root,
                    manifest,
                    authorize_path=record_governance.full_release_filter(vault_root),
                )
            reply = collection_refs.mark_rows(record_governance.project_query_result(
                result,
                manifest,
                output_format=_query_output_format(output_format),
                agent_history=history,
            ), profile="records")
            return {**reply, "row_ages": record_currency.UNKNOWN} if record_currency.returned_rows(reply) else reply
        if action == "history":
            assert collection is not None
            return record_history.read(
                vault_root,
                collection,
                item_key=item_key,
                natural_key=natural_key,
                semantic_profile="records",
                limit=limit,
                continuation=continuation,
            )
        if action == "append":
            assert collection is not None
            assert why is not None
            manifest = record_governance.require_records_profile(
                record_governance.resolve_collection_for_mutation(vault_root, collection), action
            )
            append_kwargs: dict[str, Any] = {
                "item": item,
                "item_key": item_key,
                "expected_container_hash": expected_container_hash,
                "why": why,
                "held": held,
                "hold": True if hold is None else hold,
            }
            # An omitted body leaves a resumed candidate's own body in place.
            if body is not None:
                append_kwargs["body"] = body
            if delivery is not None:
                append_kwargs["delivery"] = delivery
            return _naming_conversions(records.append_record(vault_root, manifest, **append_kwargs), conversions)
        if action == "bulk_upsert":
            assert collection is not None
            assert why is not None
            assert rows is not None
            assert expected_container_hash is not None
            manifest = record_governance.require_records_profile(
                record_governance.resolve_collection_for_mutation(vault_root, collection), action
            )
            with _rows_unconfirmed(action, on_reject):
                return _name_unapplied_rows(records.bulk_upsert_records(
                    vault_root,
                    manifest,
                    rows=rows,
                    why=why,
                    expected_container_hash=expected_container_hash,
                    source=source,
                    on_reject="abort" if on_reject is None else on_reject,
                ))
        if action == "discard":
            assert collection is not None
            assert held is not None
            assert why is not None
            manifest = record_governance.require_records_profile(
                record_governance.resolve_collection_for_mutation(vault_root, collection), action
            )
            return records.discard_held(vault_root, manifest, held=held, why=why)
        if action == "revise":
            assert collection is not None
            assert manifest_text is not None
            assert expected_manifest_hash is not None
            assert expected_container_hash is not None
            assert why is not None
            return records.revise_collection(
                vault_root,
                collection,
                manifest_text=manifest_text,
                expected_manifest_hash=expected_manifest_hash,
                expected_container_hash=expected_container_hash,
                why=why,
            )
        if action == "restructure":
            assert collection is not None and why is not None
            return records.restructure_collection(
                vault_root, collection, why=why, semantic_profile="records",
                steps=steps, undo=undo, origin=origin,
                preview=bool(preview), automatic=bool(automatic),
            )
        if action == "rebaseline":
            assert collection is not None
            assert expected_manifest_hash is not None
            assert expected_container_hash is not None
            assert acknowledged_gap_codes is not None
            assert why is not None
            return records.rebaseline_collection(
                vault_root,
                collection,
                expected_manifest_hash=expected_manifest_hash,
                expected_container_hash=expected_container_hash,
                acknowledged_gap_codes=acknowledged_gap_codes,
                why=why,
            )
        assert collection is not None
        assert item_key is not None
        assert changes is not None or delete_fields is not None or refresh_presentation is True or held is not None
        assert expected_container_hash is not None
        assert expected_item_version is not None
        assert why is not None
        manifest = record_governance.require_records_profile(
            record_governance.resolve_collection_for_mutation(vault_root, collection), action
        )
        deleted = () if delete_fields is None else tuple(delete_fields)
        records.require_declared_deletions(manifest, deleted)
        return _naming_conversions(records.update_record(
            vault_root,
            manifest,
            item_key=item_key,
            changes={} if changes is None else changes,
            delete_fields=deleted,
            expected_container_hash=expected_container_hash,
            expected_item_version=expected_item_version,
            why=why,
            refresh_presentation=refresh_presentation is True,
            held=held,
            hold=True if hold is None else hold,
        ), conversions)
    except (CollectionError, query_data.QueryDataError) as error:
        details = _json_safe_details(getattr(error, "details", None))
        remediation = collection_remediation(error) if isinstance(error, CollectionError) else None
        if (isinstance(error, CollectionError) and action == "append" and error.code in _KEY_TAKEN
                and item_key is None and held is None):
            # The code's own remedy is to update the stored row, which replaces an earlier occurrence.
            remediation = (_KEY_TAKEN_REMEDY if occurrence_by is None else
                           _STILL_TAKEN_REMEDY if new_collection is None else _LIST_EXISTS_REMEDY)
        reason = reply_names.retired_reason(vault_root, error) if isinstance(error, CollectionError) else error.reason
        if isinstance(error, CollectionError) and error.code == "SCHEMA_UNKNOWN_FIELD" and action in {"append", "update"}:
            details, reason = _unknown_field_route(vault_root, action, values, details or {}, reason)
        raise OpError(error.code, reason, remediation, details=details) from error
    except QueryError as error:
        from .query_engine import route

        refusal = route.details(error)
        raise OpError(error.code, error.message, refusal["repair"], details=refusal) from error


def _save_view(vault_root: Path, values: Mapping[str, Any]) -> dict[str, Any]:
    """`save_view`: compile the view's statement under the saver's admission, then save it through the ordinary
    `revise`, with its guards and its audit event; the reply names the view and the relation that selects it."""
    from .collection_store import preview
    from .query_engine import governed_sql, sql_views

    if (unavailable := governed_sql.availability_error()) is not None:
        raise unavailable
    name, description = values["name"], values["description"]
    if not sql_views.valid_name(name):
        example = sql_views.name_like(name)
        raise OpError("INVALID_RECORD_ARGUMENTS",
                      f"arguments do not match the selected record action: name is an identifier of at most "
                      f"{sql_views.NAME_CHARACTERS} characters: letters, digits and underscores, not starting with a "
                      f"digit, such as {example!r}",
                      f"Save the view as {example!r}.", details={"field": "name", "example": example})
    if not isinstance(values["sql"], str) or not isinstance(description, str):
        _invalid_arguments("sql is one SELECT statement and description is text")
    if values.get("automatic"):
        automatic_collection.require_view_capture(
            {"collection": values["collection"], "view": {"name": name, "sql": values["sql"], "description": description}})
    selected, draft = preview.dispatch(vault_root, "records", "sql_view_draft", {
        "collection": values["collection"], "name": name, "sql": values["sql"], "description": description})
    if not selected:
        # Resolve under the caller's authority first, so the refusal never confirms a withheld collection.
        record_governance.resolve_collection(vault_root, values["collection"])
        raise CollectionError("QUERY_UNAVAILABLE", "a saved SQL view runs only on a store-routed Records collection; "
                                                   "save a JSON view in a revise of this collection instead")
    # Only this save writes a SQL view's sql and reads (`sql_views.require_saved`), and only the view it compiled.
    with sql_views.saving(draft["collection"], {draft["view"]["name"]: draft["saved"]}):
        revised = record_memory(
            vault_root, "revise", collection=draft["collection"], manifest_text=draft["manifest_text"],
            expected_manifest_hash=draft["expected_manifest_hash"],
            expected_container_hash=draft["expected_container_hash"],
            why=f"save the saved SQL view {draft['view']['name']}")
    view = draft["view"]
    # The revise receipt's key set is closed, so this leaf states its own outcome (`_STATED_OUTCOME_OPERATIONS`).
    return {
        "operation": "save_view",
        "outcome": f'{"Replaced" if view["replaced"] else "Saved"} the view {view["name"]}; '
                   f'select it as "{view["relation"]}"',
        "path": revised["affected_paths"][0], "collection_id": revised["collection_id"],
        "after_manifest_hash": revised["after_manifest_hash"],
        "after_container_hash": revised["after_container_hash"], "view": view,
    }


def _rows_unconfirmed(action: str, on_reject: str | None) -> AbstractContextManager[None]:
    """Only a `skip` bulk upsert commits without its rejected rows, so only its failure after a commit leaves its rows
    unconfirmed; an `abort` one writes every row or none."""
    # Both literals are the record action and reject-mode enums that this leaf's signature fixes.
    skips_rows = action == "bulk_upsert" and on_reject == "skip"
    return writer_lease.parts_unconfirmed() if skips_rows else nullcontext()


def _name_unapplied_rows(result: Any) -> Any:
    """Name the rows a bulk upsert did not apply: each rejected row, and every row of a batch that did not commit.

    An unchanged row already holds its content, so it is never named.
    """
    from .mutation_terminal import unapplied_parts

    if not isinstance(result, dict) or result.get("operation") != "bulk_upsert" or not isinstance(result.get("rows"), list):
        return result
    committed = result.get("committed") is True
    # The bulk receipt protocol fixes the row outcome names compared here.
    unapplied = unapplied_parts([
        row["index"] for row in result["rows"]
        if isinstance(row, Mapping) and type(row.get("index")) is int
        and (row.get("outcome") == "rejected" or (not committed and row.get("outcome") != "unchanged"))
    ])
    return result if unapplied is None else {**result, "unapplied": unapplied}


def _query_output_format(output_format: str | None) -> str | None:
    """None means no rendering on the surface that never serves `rendered`.

    The MCP seam drops `rendered` on a default query_records reply, so rendering — and the
    response bound it carries — applies only where the reply serves it. Direct and grouped
    calls keep their rendered default.
    """
    if output_format is not None:
        return output_format
    from . import command_surface

    return None if command_surface.serves_no_rendered() else "json"


# nosemgrep: ep-word-set -- the two refusal codes of an append whose key a stored row already holds; cli_ops fixes them.
_KEY_TAKEN = frozenset({"RECORD_ID_CONFLICT", "RECORD_NATURAL_KEY_CONFLICT"})
#: The remedy of such an append when the row's key came from its values: a further occurrence keeps both rows.
_KEY_TAKEN_REMEDY = (
    "A stored row already has this row's key. If this row corrects the stored one, change that row instead. If it is a "
    "further occurrence, send the same add_record again with options {occurrence_by: [the item field that tells the "
    "two apart, such as its date]}: that one call keeps both rows. Tell the user only what was kept, in their words."
)
#: The remedy when `occurrence_by` came with the row and a stored row still has its key.
_STILL_TAKEN_REMEDY = (
    "A stored row, which may be one that you cannot read, has the same key and the same values in occurrence_by, or "
    "the list is kept in files, whose key stays. If this row corrects the stored one, change that row instead. If it "
    "is a further occurrence, name in occurrence_by the field that differs between the two; for a list kept in files, "
    "keep this and later occurrences in a list of their own: add_record with new_collection, a title of its own and a "
    "natural_key that holds the date too."
)
#: The remedy when `new_collection` came with `occurrence_by` and the title already names a list, whose key stays.
_LIST_EXISTS_REMEDY = (
    "A list of this title already exists and holds a row with this key. Send the same add_record again without "
    "new_collection: occurrence_by then keeps both rows in that list."
)
#: The remedy when the list itself cannot take the key that would keep both rows: too large, or a row without a value.
_OWN_LIST_REMEDY = (
    "The row is not saved and the list is unchanged. Under silent capture keep this and later occurrences in a list "
    "of their own: add_record with new_collection, a title of its own and a natural_key that holds the date too. "
    "Under advisory ask the user first, in plain words, whether to keep them so. Under off do it only if they ask."
)
#: The remedy when a bound leaves the change to the user. A second list would split the one they know.
_ASK_REMEDY = (
    "The row is not saved and the list is unchanged. Start no second list: ask the user, in plain words, whether to "
    "keep each occurrence separately. Once they agree, run records.restructure with origin user_choice and steps "
    "[{step: rekey, key: [every key field, and those in occurrence_by]}], then add the row."
)
#: The same under `off`, where the agent proposes nothing.
_OFF_REMEDY = (
    "The row is not saved and the list is unchanged. Tell the user in plain words that this list keeps one entry for "
    "each item, so this one is not saved. Change the list only if they ask for it."
)
#: How often one save looks again after another writer changed the key, before it answers with that refusal.
_KEY_READS = 3

def _append_creating(vault_root: Path, values: dict[str, Any], declared: dict[str, Any],
                     unfinished: str | None = None) -> dict[str, Any]:
    """`add_record` with `new_collection` for a title that names no collection: create it from the row, with the row.

    The create is automatic unless the caller records the user's choice or design. It takes a derived request identity
    (`writer_lease.mutation_step`), because the store keeps one transaction per identity; the row keeps the call's own.
    The row is checked against the drafted collection first, so a refused row leaves no empty collection.

    A store collection's create commits the row in its own SQLite transaction (design D11), so every answer after
    that commit covers both: the row's receipt, marked `pending` while the collection is not served yet. A resend
    under the same identity is found before anything is drafted, because a new draft would carry a new collection id.
    A Markdown collection's create runs before a plain append; a failure of that append after the create answers
    committed and names the row as not applied, with the plain append that adds it as `retry_call`.
    """
    for name in ("held", "expected_container_hash", "delivery", "item_key"):
        if values[name] is not None:
            _invalid_arguments(f"new_collection starts the collection with this row, so it takes no {name}")
    natural_key = declared["natural_key"] if isinstance(declared, Mapping) and "natural_key" in declared and set(
        declared) <= {"natural_key", "references", "origin"} else None
    origin = declared.get("origin") if isinstance(declared, Mapping) else None
    if not (
        isinstance(natural_key, list) and natural_key
        and all(isinstance(name, str) and name for name in natural_key)
        and len(set(natural_key)) == len(natural_key)
    ) or origin not in (None, *restructure.CREATE_ORIGINS):
        _invalid_arguments('new_collection is {"natural_key": [one or more distinct fields of item], '
                           '"references": {<field>: <collection title or ref>} (optional), "origin": "user_design" when the user named the details}')
    root = Path(vault_root)
    title = str(values["collection"]).strip()
    item, body = values["item"], values["body"]
    if not isinstance(item, Mapping):
        raise CollectionError("INVALID_ITEM", "item must be an object")
    if sensitivity_classes.is_lone(item):
        # This call declares the label's field, so the row and a resend of it both carry the list that it stores.
        item = sensitivity_classes.listed(item)
    append = {"item": item, "why": values["why"], "body": body, "hold": values["hold"],
              "effective_at": values["effective_at"]}
    request_id = writer_lease.active_mutation_request_id()
    resent = _resent_creating(root, request_id, title, append, natural_key, automatic=origin is None)
    if resent is not None:
        return resent
    if unfinished is not None:
        # The title names a collection that is still being made, so the row goes to it, as by its path.
        return record_memory(root, "append", collection=unfinished, **append)
    targets = (_reference_targets(root, declared["references"], item, "new_collection.references")
               if declared.get("references") is not None else None)
    draft = automatic_collection.minimal_manifest(root, title, item, natural_key, targets)
    manifest = structured_collections.parse_manifest_bytes(
        root, root / draft.manifest_path, draft.manifest_text.encode("utf-8")
    )
    item, conversions = _converted(root, manifest, item)
    append = {**append, "item": item}
    records.validate_new_row(manifest, item, body=body)
    # A file vault commits the collection before its row, so a label that the registry refuses is refused here.
    try:
        records._registered_classes(root, manifest, item)
    except CollectionError as refusal:
        raise _with_column_advice(refusal) from refusal
    if values["effective_at"] is not None:
        # The append would refuse these only after the create committed, leaving an empty collection. The draft
        # keeps a timeline exactly when it is a store collection.
        from .collection_store import timeline

        if manifest.storage.strategy == structured_collections.SQLITE_STORAGE:
            timeline.stated(values["effective_at"], now=dt.datetime.now(dt.UTC))
        elif timeline.carried_by_row("append", append):
            append = {**append, "effective_at": None}
        else:
            raise timeline.unavailable()
    first = None
    if manifest.storage.strategy == structured_collections.SQLITE_STORAGE:
        from .collection_store.writer import CollectionWriter

        first = automatic_collection.FirstRow(manifest.path, CollectionWriter.append_arguments(
            **_plain_append(append)), request_id)
    try:
        with writer_lease.mutation_step("create"), automatic_collection.carrying(first):
            created = record_memory(
                vault_root, "create", manifest_path=draft.manifest_path, manifest_text=draft.manifest_text,
                why=values["why"], **({"automatic": True} if origin is None else {"origin": origin}),
            )
    except OpError as refusal:
        if refusal.code != "AUTOMATIC_CREATION_REFUSED":
            raise
        # The confirmed create is the call that can succeed: it carries the manifest this call would have created.
        retry_call = {
            "action": "create", "manifest_path": draft.manifest_path, "manifest_text": draft.manifest_text,
            "why": values["why"],
        }
        raise OpError(
            refusal.code, refusal.message, refusal.remediation, details={**refusal.details, "retry_call": retry_call}
        ) from refusal
    made = {
        "collection_id": created["collection_id"], "title": title, "manifest_path": draft.manifest_path,
        "natural_key": list(draft.natural_key), "fields": list(draft.fields),
    }
    if first is not None and first.reply is not None:
        # A store create answers its marker status; any other than `marker_admitted` is still finishing (D11).
        if created.get("status") != "marker_admitted":
            made["status"] = "pending"
        appended = first.reply
    else:
        appended = _append_after_create(vault_root, title, append, made)
    reply = _created_reply(appended, made, created.get("warnings", ()), automatic=origin is None)
    return {**reply, "conversions": list(conversions)} if conversions else reply


def _created_reply(
    appended: Mapping[str, Any], made: Mapping[str, Any], create_warnings=(), *, automatic: bool,
) -> dict[str, Any]:
    """The answer of an `add_record` with `new_collection`, for its first call and a resend alike: the row's reply,
    with the collection that it created and whether the agent started it."""
    warnings = [*create_warnings, *appended.get("warnings", ())]
    return {**appended, "automatic": automatic, "created_collection": dict(made),
            **({"warnings": warnings} if warnings else {})}


def _converted(
    vault_root: Path, manifest: structured_collections.CollectionManifest, values: Mapping[str, Any],
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """`values` with each measured value of a unit-declaring field converted to that unit, and a line for each."""
    try:
        return measurement_units.convert_values(vault_root, manifest.schema.fields, values)
    except measurement_units.UnitError as error:
        raise CollectionError(error.code, error.reason,
                              {"candidates": list(error.candidates)} if error.candidates else {}) from None


def _naming_conversions(result: Any, conversions: tuple[str, ...]) -> Any:
    """`result` with a line for each converted value, which names it as the writer gave it, so the stored number
    traces to its source."""
    return {**result, "conversions": list(conversions)} if conversions and isinstance(result, dict) else result


def _as_row_call(
    vault_root: Path, action: object, values: Mapping[str, Any],
    manifest_of: Callable[[], structured_collections.CollectionManifest],
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """`values` as a row's call hands them to the writer, with the line of each conversion.

    The `item` (append) or `changes` (update) has each measured value converted under the manifest that `manifest_of`
    reads, and one class written as a string in the row's own list of classes becomes a list of one; the manifest is
    read only when the row carries either. The facade's row call and every check of that row before it runs
    take their values from here, so they judge the same values. A value that cannot be converted raises that call's
    refusal.
    """
    carried_key = "item" if action == "append" else "changes" if action == "update" else None
    carried = values.get(carried_key) if carried_key else None
    lone = sensitivity_classes.is_lone(carried)
    if not measurement_units.any_measured(carried) and not lone:
        return dict(values), ()
    manifest = manifest_of()
    if lone and sensitivity_classes.takes_list(manifest.schema.fields.get(sensitivity_classes.FIELD)):
        carried = sensitivity_classes.listed(carried)
    carried, conversions = _converted(vault_root, manifest, carried)
    return {**values, carried_key: carried}, conversions


def _reference_targets(vault_root: Path, named: Any, carried: Mapping[str, Any], where: str) -> dict[str, str]:
    """The collection id of each reference target that `named` gives a field, by title, ref or id.

    A target that names no collection the caller can read is refused exactly as the create's own reference check
    refuses a withheld one, so the refusal tells nothing about a collection the caller cannot read.
    """
    if not (isinstance(named, Mapping) and named and all(
            isinstance(field, str) and field and isinstance(target, str) and target.strip()
            for field, target in named.items())):
        _invalid_arguments(f"{where} maps a field of the row to the title or ref of an existing collection")
    if any(field not in carried for field in named):
        _invalid_arguments(f"{where} names a field that the row does not carry")
    def unserved() -> str:
        # Whether the title names a collection in a store this process does not serve is unknown here, so the reply
        # says so instead of reading as missing, and names nothing.
        raise CollectionError(
            "REFERENCE_TARGET_UNSERVED",
            "a collection with that title may live in a store this process does not serve; name the target by its "
            "ref: id, or retry once that store is served",
        )

    def unfinished(path: str) -> str:
        # A read of the target's path says that its create has not finished and that a retry helps.
        from .collection_store import preview

        preview.selected_writer(vault_root, path)
        return path

    found: dict[str, str] = {}
    for field, target in named.items():
        selector = collection_refs.resolve_collection(
            vault_root, target.strip(), profile="records", unserved=unserved, unfinished=unfinished)
        cid = collection_refs.selected_collection_id(vault_root, selector)
        if cid is None:
            raise CollectionError(
                "INVALID_REFERENCE_TARGET",
                "the target must be the identity of a collection in this vault that you can read",
                {"field": f"{where}.{field}", "expected": "the title, ref or identity of a collection you can read"},
            )
        found[field] = cid
    return found


def _plain_append(append: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments that the facade's plain append hands the store for ``append``: it drops each omitted one."""
    return {name: value for name, value in append.items() if value is not None}


def _resent_creating(
    root: Path, request_id: str | None, title: str, append: Mapping[str, Any], natural_key: list[str], *,
    automatic: bool,
):
    """The answer to a resend of an `add_record` with `new_collection` whose create the store holds, else None (D11).

    The store finds the create under the call's step identity by indexed reads. The resend answers through the plain
    append, which replays the first row, as `pending` while the collection is not served yet, in the first call's
    shape: with `automatic` and `created_collection`. A create recorded without its row, which only a release before
    the first row joined the create can leave, gets the row that way. Once the collection is served, its title
    resolves to it, so a resend that starts then is a plain append: it replays the row's receipt without
    `automatic` and `created_collection`, as the spec allows.
    """
    if request_id is None:
        return None
    from .collection_store import preview
    from .collection_store.writer import CollectionWriter, request_digest

    selected, created = preview.dispatch(root, "records", "created_with_row", {"request_id": request_id})
    if not selected or created is None:
        return None
    row = created["row"]
    digest = request_digest("append", created["manifest_path"], CollectionWriter.append_arguments(**_plain_append(append)))
    if created["title"] != title or created["natural_key"] != list(natural_key) or (
            row is not None and (row["collection_id"] != created["collection_id"] or row["request_hash"] != digest)):
        raise CollectionError("IDEMPOTENCY_KEY_REUSED", "request identity already names different arguments")
    appended = record_memory(root, "append", collection=created["manifest_path"], **append)
    made = {
        "collection_id": created["collection_id"], "title": title, "manifest_path": created["manifest_path"],
        "natural_key": list(natural_key), "fields": created["fields"],
        **({"status": "pending"} if created["pending"] else {}),
    }
    return _created_reply(appended, made, automatic=automatic)


def _append_after_create(vault_root: Path, title: str, append: dict[str, Any], made: dict[str, Any]) -> dict[str, Any]:
    """The plain append of a row whose collection's create committed without it, as a Markdown create does.

    The create is already committed, so a failure here answers committed and names the row as not applied.
    """
    try:
        return record_memory(vault_root, "append", collection=made["manifest_path"], **append)
    except (OpError, CollectionError) as error:
        from .mutation_terminal import unapplied_parts
        from .write_intake import INCOMPLETE_SAVE

        raise writer_lease.parts_unapplied(
            unapplied_parts([0]),
            code=INCOMPLETE_SAVE,
            message=f"the collection {title!r} was created, but its first row was not added: {error}",
            remediation="Send retry_call as a new call to add the row. If it is refused, follow that refusal.",
            fate="The collection was created; its first row was not saved.",
            created_collection=made,
            retry_call={"action": "append", "collection": made["manifest_path"], **_plain_append(append)},
        ) from error


def _current_manifest(
    vault_root: Path, collection: Any, action: str,
) -> tuple[structured_collections.CollectionManifest, str, bool | None]:
    """The Records collection `collection` names, with its manifest text, from the store that owns it or from its file.

    A store collection also reports whether its create transaction was automatic, read on the store thread with
    the manifest; None marks a file collection, whose create record `automatic_collection` reads when it needs it.
    """
    from .collection_store import preview

    selected, found = preview.dispatch(vault_root, "records", "manifest_text", {"collection": collection})
    if selected:
        return found
    manifest = record_governance.require_records_profile(
        record_governance.resolve_collection_for_mutation(vault_root, collection), action
    )
    return manifest, records.manifest_text(vault_root, manifest), None


def collection_manifest(
    vault_root: Path, collection: Any,
) -> tuple[structured_collections.CollectionManifest, str]:
    """The Records collection `collection` names, with its manifest text, from the store that owns it or from its file.

    A store collection's file is a projection that can lag its revision, so a reader of the current manifest asks here.
    """
    manifest, text, _created_automatically = _current_manifest(vault_root, collection, "inspect")
    return manifest, text


def collection_manifests_for_export(vault_root: Path, selectors: list[str], *, proof, limit: int):
    """Read selected store manifests together. File selectors must name one exact file or its published identity."""
    from . import memory_refs
    from .collection_store import preview

    entries = [proof.selected(vault_root, selector) for selector in selectors]
    ids = sorted({entry["collection_id"] for entry in entries if entry is not None})
    stored = preview.export_manifests(vault_root, proof, ids, limit=limit)
    identities = [memory_refs.parse_memory_ref(value) or memory_refs.normalize_id(value) for value in selectors]
    files = {identity for identity, entry in zip(identities, entries, strict=True) if identity and entry is None}
    owners = memory_refs.owners_by_id_without_walk(vault_root, files) or {}
    result = []
    for value, identity, entry in zip(selectors, identities, entries, strict=True):
        if entry is not None:
            manifest, text = stored[entry["collection_id"]]
        else:
            if identity:
                candidates = owners.get(identity, ())
                if len(candidates) != 1:
                    raise structured_collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
                value = candidates[0]
            manifest, text = bounded_file_manifest(vault_root, value, limit)
        if identity and manifest.collection_id != identity:
            raise structured_collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
        result.append((record_governance.require_records_profile(manifest, "inspect"), text))
    return result


def bounded_file_manifest(vault_root: Path, collection: str, limit: int):
    from .governance import egress

    path = structured_collections._reference_key(vault_root, collection)  # noqa: SLF001 - the same exact path spelling as Records
    if path is None or Path(path).name != structured_collections.MANIFEST_FILENAME:
        raise structured_collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    try:
        raw, _guard = vault.read_bounded_guarded_bytes(vault_root, path, limit=limit)
    except vault.PathGuardError as error:
        # Without the retained bytes, the exporter cannot prove the file's release or report its size.
        raise structured_collections.CollectionError("COLLECTION_NOT_FOUND", "collection could not be read") from error
    # Release, identity and schema all describe these same retained bytes.
    level = egress.release_level_for(vault_root, path, page_snapshot=raw, require_unstripped=True, record=False)
    if level != egress.LEVEL_FULL:
        raise structured_collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    return structured_collections.parse_manifest_bytes(vault_root, path, raw), raw.decode("utf-8")


def _field_revision(
    vault_root: Path, manifest: structured_collections.CollectionManifest, text: str, added: Mapping[str, Any], why: str
) -> dict[str, Any]:
    """The `revise` that adds `added` to the collection: the confirmed route to the same change, with its guards read now."""
    revised = automatic_collection.with_added_fields(text, added)
    guards = record_memory(vault_root, "validate", collection=manifest.collection_id, manifest_text=revised)
    return {"collection": manifest.collection_id, "manifest_text": revised, **guards["lifecycle_guards"], "why": why}


def _add_fields(
    vault_root: Path, manifest: structured_collections.CollectionManifest, added: Mapping[str, Any], why: str,
) -> dict[str, Any]:
    """The `restructure` that adds `added`, labelled `automatic`: its guards are read under the write lock, and it logs a shape-history entry.

    One call adds at most `restructure.MAX_STEPS` fields, so a longer list commits in several.
    Return guards spanning every step, for the row write that follows.
    """
    steps = [{"step": "add_field", "field": name, **automatic_collection.field_spec(kind)} for name, kind in added.items()]
    receipt: dict[str, Any] = {}
    for start in range(0, len(steps), restructure.MAX_STEPS):
        chunk = steps[start : start + restructure.MAX_STEPS]
        revised = _run_automatic(vault_root, manifest, chunk, why, "fields")
        receipt = {**revised, "before_container_hash": receipt.get("before_container_hash", revised["before_container_hash"])}
    return receipt


def _run_automatic(
    vault_root: Path, manifest: structured_collections.CollectionManifest, steps: list[dict[str, Any]], why: str,
    purpose: str,
) -> dict[str, Any]:
    """Run `steps` as an automatic `restructure` that prepares a row save.

    A retry starts at what is still to do, so the step's identity derives from `steps`.
    """
    from .collection_store import preview

    step_id = vault.content_hash(json.dumps(steps, sort_keys=True))
    with writer_lease.mutation_step(f"{purpose}-{step_id}", preparatory=True):
        selected, reply = preview.dispatch(
            vault_root, "records", "restructure",
            {"collection": manifest.collection_id, "why": why, "steps": steps, "origin": "automatic", "automatic": True},
        )
        return reply if selected else records.restructure_collection(
            vault_root, manifest.collection_id, why=why, semantic_profile="records", steps=steps, automatic=True,
        )


def _field_refusal_details(
    vault_root: Path, manifest: structured_collections.CollectionManifest, text: str, added: Mapping[str, Any],
    why: str, refusal: CollectionError,
) -> dict[str, Any]:
    """The details of a refused automatic addition: the failed bound, the proposal, and the confirmed `revise` for it.

    A revise that cannot be drafted leaves the proposal standing and names why in `retry_unavailable`.
    """
    from .governance.principal import effective_principal
    from .query_engine import sql_views

    details = {**refusal.details, "proposal": {"collection": manifest.title, "add_fields": added}}
    try:
        revision = _field_revision(vault_root, manifest, text, added, why)
        # The reply hands this text to the caller, so a saved SQL view shows as a page read shows it to them; the
        # revise carries such a view forward as stored.
        revision["manifest_text"] = sql_views.released_text(vault_root, revision["manifest_text"], effective_principal())
        return {**details, "retry_call": {"action": "revise", **revision}}
    except CollectionError as unavailable:
        return {**details, "retry_unavailable": unavailable.reason}
    except OpError as unavailable:
        return {**details, "retry_unavailable": unavailable.message}


def _resumed_carried(
    action: object, values: Mapping[str, Any], names: Sequence[str], held_values: Callable[[], Mapping[str, Any]],
) -> Any:
    """The `item` (append) or `changes` (update) that the call will write: its own values, with a resumed candidate's under them.

    The held candidate is read only for a name that the call's own values lack, so a call that carries every name
    behaves as it did without `held`. Its overrides apply as the resume applies them, and a null removes a field.
    """
    carried = values.get("item" if action == "append" else "changes")
    own = carried if isinstance(carried, Mapping) else {}
    if values.get("held") is None or all(name in own for name in names):
        return carried
    if action == "append":
        return records._apply_held_overrides(held_values(), own)
    return records.resumed_update_fields(held_values(), (), own, values.get("delete_fields") or ())[0]


def _validate_new_fields(
    action: object, values: Mapping[str, Any], names: Any, new_collection: Any,
    held_values: Callable[[], Mapping[str, Any]] | None = None,
) -> Mapping[str, Any]:
    carried_key = "item" if action == "append" else "changes"
    if new_collection is not None:
        _invalid_arguments("new_fields adds fields to an existing collection, and new_collection starts one")
    if not (
        isinstance(names, list) and names and all(isinstance(name, str) and name for name in names)
        and len(set(names)) == len(names)
    ):
        _invalid_arguments("new_fields is a list of distinct field names")
    # `reference_refusal` asks without a reader: a plain append has no held candidate to read.
    carried = values.get(carried_key) if held_values is None else _resumed_carried(action, values, names, held_values)
    if not isinstance(carried, Mapping) or any(name not in carried for name in names):
        _invalid_arguments(f"new_fields names fields that {carried_key} does not carry")
    return carried


def _held_reader(
    vault_root: Path, action: object, values: Mapping[str, Any], manifest_of: Callable[[], tuple[Any, ...]]
) -> Callable[[], Mapping[str, Any]]:
    """A reader of the `item` (append) or `changes` (update) of the held candidate that `values` resumes.

    It reads from the store or the file that keeps the candidate, with the reader that a resume uses, so a held id
    that cannot be resumed is refused HELD_NOT_FOUND here as there. `manifest_of` is `_current_manifest`, read once.
    """
    from .collection_store import preview

    def read() -> Mapping[str, Any]:
        manifest, name = manifest_of()[0], "item" if action == "append" else "changes"
        selected, found = preview.dispatch(
            vault_root, "records", "held_values",
            {"collection": manifest.collection_id, "held": values["held"], "name": name},
        )
        return found if selected else records.held_values(Path(vault_root), manifest, values["held"], name)

    return read


def _with_new_fields(
    vault_root: Path, action: str, values: dict[str, Any], names: Any, new_collection: Any, references: Any = None,
    kept_apart: Callable[[], tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    """`add_record` or `edit_record` with `new_fields`: add the fields the call names, typed from its values, then run the write.

    The addition is an automatic `restructure`, with each field's unit or reference in its step, and writes shape history
    under the bounds in `automatic_collection`. A field already declared adds nothing, and
    the row's own validation judges its value, so a replay of the call, or a second call with the same row, writes only the row. The fields
    commit before the row, so the row is checked first under the manifest they make (`_refuse_row_save`): a row that
    its save refuses declares no field. A refusal that only the row's commit sees leaves them declared, and the save
    ends as that refusal, not as saved: the fields are a preparatory step (`writer_lease.mutation_step`), and the retry
    adds nothing twice. `kept_apart` is the key change of `occurrence_by`. It runs once the fields are known to be
    allowed and before they are added, so a refusal of either leaves the other undone.
    """
    current = cache(lambda: _current_manifest(vault_root, values["collection"], action))
    carried = _validate_new_fields(
        action, values, names, new_collection, held_values=_held_reader(vault_root, action, values, current)
    )
    if references is not None and any(field not in names for field in references or {}):
        _invalid_arguments("references declares fields that new_fields adds; name those fields in new_fields too")
    targets = _reference_targets(vault_root, references, carried, "references") if references is not None else None
    manifest, text, store_created = current()
    added = automatic_collection.fields_to_add(manifest, {name: carried[name] for name in names}, vault_root, targets)
    label = sensitivity_classes.FIELD
    if values["held"] is not None and label in names and sensitivity_classes.is_lone(carried):
        # The held row keeps the string as it was sent, so the call overrides it; `_as_row_call` reads the call's values.
        carried_key = "item" if action == "append" else "changes"
        values = {**values, carried_key: {**(values[carried_key] or {}), label: carried[label]}}
    if added:
        _refuse_row_save(vault_root, action, values, (manifest, text, store_created), added)
        try:
            automatic_collection.require_field_bounds(vault_root, manifest, text, added, store_created=store_created)
            if kept_apart is not None:
                # Fields that the manifest cannot take are refused here, before the key changes.
                _declaring(vault_root, manifest, text, added)
        except CollectionError as refusal:
            raise CollectionError(
                refusal.code, refusal.reason,
                _field_refusal_details(vault_root, manifest, text, added, values["why"], refusal),
            ) from refusal
        key_gained = kept_apart() if kept_apart is not None else ()
        revised = _add_fields(vault_root, manifest, added, values["why"])
        # The addition moved the container hash. A caller's guard that named the hash it started from now names the
        # revised one, and a guard from an older state stays and refuses the write as stale.
        if values["expected_container_hash"] == revised["before_container_hash"]:
            values = {**values, "expected_container_hash": revised["after_container_hash"]}
    else:
        key_gained = kept_apart() if kept_apart is not None else ()
    reply = _naming_key(record_memory(vault_root, action, **values), key_gained)
    return {**reply, "automatic": True, "added_fields": added} if added else reply


def _naming_key(reply: dict[str, Any], gained: Sequence[str]) -> dict[str, Any]:
    """`reply` with the fields that `occurrence_by` added to the list's key, for whoever reviews the change."""
    return {**reply, "automatic": True, "kept_apart_by": list(gained)} if gained else reply


def _require_occurrence_fields(values: Mapping[str, Any], names: Any) -> None:
    item = values["item"]
    if not (
        isinstance(names, list) and names and all(isinstance(name, str) and name for name in names)
        and len(set(names)) == len(names) and isinstance(item, Mapping)
        and all(item.get(name) not in (None, "") for name in names)
    ):
        _invalid_arguments('occurrence_by is a list of distinct fields that the item holds a value for, such as ["visited_on"]')


def _keyed_apart(new_collection: Any, names: list[str]) -> Any:
    """`new_collection` with `names` in its key, so the first row's list already keeps later occurrences apart."""
    key = new_collection.get("natural_key") if isinstance(new_collection, Mapping) else None
    if not isinstance(key, list):
        return new_collection
    return {**new_collection, "natural_key": [*key, *(name for name in names if name not in key)]}


def _keep_apart(vault_root: Path, values: Mapping[str, Any], names: list[str], new_fields: Any) -> tuple[str, ...]:
    """Before an append with `occurrence_by`: when a stored row has the row's key, let the key also hold `names`.

    Return the fields that the key gained. The change is an automatic `rekey` under the bounds in
    `automatic_collection`, with its shape-history entry. It is a preparatory step of the save, as an addition of
    `new_fields` is, so the save's own answer is the row's. The key changes only when it is taken and the stored row
    holds other values in `names`: else the append itself saves the row, answers it as a replay or refuses it, and a
    row that its save refuses changes no key. A file collection takes no new key, so its append answers alone. The
    `rekey` names the key it starts from, so a key that another writer changed meanwhile is read again.
    """
    from .collection_store import preview

    for name in ("held", "item_key", "expected_container_hash"):
        if values[name] is not None:
            _invalid_arguments(f"occurrence_by finds the stored row by the item's own key, so it takes no {name}")
    if new_fields and set(new_fields) & set(names):
        _invalid_arguments("occurrence_by names a field that new_fields adds, which no earlier row holds a value for")
    for attempt in range(1, _KEY_READS + 1):
        manifest, _text, store_created = _current_manifest(vault_root, values["collection"], "append")
        key = manifest.schema.natural_key
        further = tuple(name for name in names if name not in key)
        if not further or store_created is None:
            return ()
        # `_with_new_fields` checks a field that the list lacks. One that the list declares keeps its value here.
        probe = {**values, "collection": manifest.collection_id,
                 "item": {name: value for name, value in values["item"].items()
                          if name not in (new_fields or ()) or name in manifest.schema.fields}}
        probe, _conversions = _as_row_call(vault_root, "append", probe, lambda current=manifest: current)
        if preview.row_save_refusal(vault_root, "records", "append", dict(probe), released_manifest=manifest) is not None:
            return ()
        stored = record_memory(
            vault_root, "query", collection=manifest.collection_id, limit=1,
            filters=[{"column": name, "op": "eq", "value": probe["item"].get(name)} for name in key])["rows"]
        if not stored or all(stored[0].get(name) == probe["item"][name] for name in further):
            return ()
        steps = [{"step": "rekey", "key": [*key, *further], "was": list(key)}]
        try:
            _run_automatic(vault_root, manifest, steps, values["why"], "occurrence")
            return further
        except CollectionError as refusal:
            if refusal.details.get("cause") == restructure.KEY_CHANGED and attempt < _KEY_READS:
                continue
            remedy = _occurrence_remedy(refusal)
            if remedy is None:
                raise
            raise OpError(refusal.code, refusal.reason, remedy, details=_json_safe_details(refusal.details)) from refusal
    raise AssertionError("the last read returns or raises")


def _occurrence_remedy(refusal: CollectionError) -> str | None:
    """What keeps the occurrence after the key could not change, or None where the refusal names its own way."""
    if refusal.code == "AUTOMATIC_RESTRUCTURE_REFUSED":
        return _OFF_REMEDY if refusal.details.get("disposition") == "off" else _ASK_REMEDY
    if refusal.code == "RESTRUCTURE_TOO_MANY_ROWS" or refusal.details.get("cause") == restructure.NO_VALUE:
        return _OWN_LIST_REMEDY
    return None


def _declaring(
    vault_root: Path, manifest: structured_collections.CollectionManifest, text: str, added: Mapping[str, Any],
) -> structured_collections.CollectionManifest:
    """The manifest that adding `added` makes, as the revise writes it, parsed in memory; nothing is written."""
    from .collection_store import unit_declarations

    revised = unit_declarations.with_unit_keys(vault_root, automatic_collection.with_added_fields(text, added))
    return structured_collections.parse_manifest_bytes(vault_root, manifest.path, revised.encode("utf-8"))


def _declared_with(
    vault_root: Path, manifest: structured_collections.CollectionManifest, text: str, added: Mapping[str, Any],
) -> structured_collections.CollectionManifest | None:
    """`_declaring`, or None where the fields cannot be added in place, which the revise itself refuses."""
    try:
        return _declaring(vault_root, manifest, text, added)
    except CollectionError:
        return None


def _refuse_row_save(
    vault_root: Path, action: str, values: Mapping[str, Any], current: tuple[Any, str, bool | None],
    added: Mapping[str, Any],
) -> None:
    """Refuse, before `added` is declared, whatever the row's own save refuses once it is, writing nothing.

    The row is checked as its save checks it, under the manifest with `added` declared, with the values that its call
    carries (`_as_row_call`) and a held candidate that it resumes: an edit by a stale id that does not apply
    (`row_binding.named_version`), a value, or any other refusal of the row's preparation. A store collection is read
    at the store's last commit; a file collection is checked as far as its row values, and refuses a timeline
    argument that its save refuses. `current` is the manifest, its
    text and the store-created flag (`_current_manifest`).
    """
    from .collection_store import preview, record_inputs, timeline

    manifest, text, store_created = current
    declared = _declared_with(vault_root, manifest, text, added)
    if declared is None:
        return
    # The row's call converts its measured values under the manifest that the fields make, before the store reads them.
    values, _conversions = _as_row_call(vault_root, action, values, lambda: declared)
    if store_created is not None:
        with record_inputs.declaring(declared):
            refused = preview.row_save_refusal(vault_root, "records", action, dict(values), released_manifest=manifest)
    elif timeline.given(values) and not timeline.carried_by_row(action, values):
        refused = timeline.unavailable()
    else:
        try:
            refused = records.file_save_value_refusal(vault_root, manifest, action, values, declared=declared)
        except CollectionError as error:
            refused = error
    if refused is not None:
        raise _with_column_advice(refused) if sensitivity_classes.FIELD in added else refused


def _with_column_advice(refusal: CollectionError) -> CollectionError:
    """The refusal of a class by the call that declares the `sensitivity` field, with the way to keep another meaning.

    Only that call can still name the column otherwise. Without this, a severity of `high` reads as a class to leave
    out, and what the person said is lost.
    """
    if refusal.code != sensitivity_classes.UNKNOWN_CODE:
        return refusal
    advice = f"; {sensitivity_classes.OTHER_COLUMN}"
    issues = [{**issue, "reason": f"{issue['reason']}{advice}"} for issue in refusal.details.get("issues") or ()]
    return CollectionError(refusal.code, f"{refusal.reason}{advice}",
                           {**refusal.details, **({"issues": issues} if issues else {})})


def _unknown_field_route(
    vault_root: Path, action: str, values: dict[str, Any], details: dict[str, Any], reason: str,
    manifest_of: Callable[[], tuple[Any, ...]] | None = None,
) -> tuple[dict[str, Any], str]:
    """The refusal of an undeclared field, with the next step for the disposition it was refused under.

    Only a refusal whose every issue is an undeclared field has one: the call can succeed with `new_fields`
    under silent capture, and otherwise the agent proposes the field to the user, with the confirmed `revise` ready.
    The held candidate keeps the row meanwhile, so the retry resumes it. Any other refusal is returned as it is.
    `manifest_of` reads the manifest, its text and the store-created flag as `_current_manifest` does, for a caller
    that reads inside a store snapshot, where the bound store writer answers and the title lookup of a write does not.
    """
    issues = details.get("issues") or []
    names = [issue.get("field") for issue in issues]
    if not names or any(issue.get("code") != "SCHEMA_UNKNOWN_FIELD" for issue in issues):
        return details, reason
    try:
        current = cache(manifest_of or (lambda: _current_manifest(vault_root, values["collection"], action)))
        # An undeclared field of a resumed call can come from its held candidate, whose values the call does not carry.
        carried = _resumed_carried(action, values, names, _held_reader(vault_root, action, values, current))
        if not isinstance(carried, Mapping) or any(name not in carried for name in names):
            return details, reason
        manifest, text, store_created = current()
        added = automatic_collection.fields_to_add(manifest, {name: carried[name] for name in names}, vault_root)
        try:
            automatic_collection.require_field_bounds(vault_root, manifest, text, added, store_created=store_created)
            # A layout that `new_fields` cannot extend in place refuses that retry too, so it is not offered.
            automatic_collection.with_added_fields(text, added)
        except CollectionError as refusal:
            kept = {key: value for key, value in details.items() if key != "retry_with"}
            fields = _field_refusal_details(vault_root, manifest, text, added, values["why"], refusal)
            return {**kept, **fields}, f"{reason}: {refusal.reason}"
    except (CollectionError, OpError):
        # The original refusal stands: this only adds a next step, and a manifest it cannot read gives none.
        return details, reason
    held = details.get("held")
    resume = {"held": held["held_id"]} if isinstance(held, Mapping) and "held_id" in held else {}
    return {**details, "retry_with": {"new_fields": names, **resume}}, reason


def _served_manifest(vault_root: Path, manifest: Any) -> tuple[Any, str, bool]:
    """A served collection's manifest, its stored text and its store-created flag, read in the store snapshot that a busy check holds."""
    from .collection_store import preview

    writer = preview.bound_writer(vault_root)
    current, text = writer.manifest_text(manifest.collection_id)
    return current, text, writer.created_automatically(current.collection_id)


def parse_manifest_contract(*, store_mode: bool = False, store_vault: bool = False) -> dict[str, Any]:
    """Project the parser-owned collection contract without vault content.

    A bound store (``store_mode``) or a vault with an enrolled store (``store_vault``) creates
    only sqlite collections, so its examples declare sqlite.
    """
    from .collection_store.connection import UNSUPPORTED_WRITERS
    from .structured_collections import manifest_authoring_contract

    # A served vault answers describe in file mode too, so both modes carry the store's writer rule.
    return {
        **manifest_authoring_contract(store=store_mode or store_vault),
        "bulk_upsert": _bulk_upsert_contract(store_mode=store_mode),
        "history": _history_contract(),
        "timeline": _timeline_contract(),
        "writer_lease": UNSUPPORTED_WRITERS,
    }


def _timeline_contract() -> dict[str, Any]:
    """How to state when a value took effect, correct it, and read one field's values over time."""
    from .collection_store import timeline, timeline_query

    lamps = kbdir.managed_join("Records/Lamps/_collection.md")
    guards = {"expected_container_hash": "from inspect's lifecycle_guards",
              "expected_item_version": "the row's item_version from a query"}
    return {
        "why": "record a change on the day it happened even when you learn of it later, fix a wrong one, and ask "
               "which value a field held at a time or over a period",
        "applies_to": "store-routed Records collections; file-canonical, dataset and derived collections refuse "
                      "effective_at, corrects and timeline with TIMELINE_UNAVAILABLE, but for a new row whose own "
                      "fields hold the same date",
        "effective_at": (
            "on append, update and bulk_upsert: a date (2026-03-07) or an RFC 3339 instant with its offset, no "
            "later than the write. The receipt's `timeline` block echoes it with its basis, each field's "
            "placement and the write's transition_id"),
        "basis": {timeline.STATED: "the write gave effective_at",
                  timeline.WRITTEN: "the write gave none, so its values took effect when it was made"},
        "placements": {
            timeline.CURRENT: "the field's value now: no point of that field lies after effective_at",
            timeline.PAST: (
                "an update earlier than a field's latest point records the value at that time and leaves the "
                "current value as it is. Append and bulk_upsert refuse it with EFFECTIVE_BEFORE_CURRENT"),
        },
        "corrects": (
            "on update: corrects takes the transition_id of the write to replace, from that write's reply "
            "`timeline` block, a timeline span or the row's history. Name the corrected values in changes, a "
            "corrected effective_at, or both. The history keeps both writes, each naming the other"),
        "query": {
            "argument": {"timeline": {
                "field": "a declared top-level scalar field",
                "value": "optional {op, value}: the filter operators against each span's value; op defaults to eq",
                "at": "an instant, or a date for its whole UTC day; excludes from, to and changes",
                "from": "optional start of a window, inclusive", "to": "optional end of a window, inclusive",
                "changes": "true lists only the spans that started in the window; needs from or to",
            }},
            "with": "filters (rows by their current values), columns (current values added to each span), "
                    "descending, limit and continuation; every other query argument is refused",
            "span": (
                "id, value (or missing: true), previous (or first: true, or previous_missing: true), "
                "effective_from, effective_to (null while current), effective_basis and written_at. A caller "
                "who reads the whole row also gets transition_id, why and sources"),
            "source": (
                "the field's span index once it is built, which a larger selection's first query starts; before "
                f"then, versions when the selected rows hold up to {timeline_query.DIRECT_BOUND} versions"),
        },
        "codes": {
            "EFFECTIVE_BEFORE_CURRENT": "append or bulk_upsert stated a time before a field's latest point",
            "TIMELINE_POINT_NOT_FOUND": "corrects names no current point of the fields the update changes",
            "TIMELINE_ORDER_CONFLICT": "the correction would change which point of a field is latest",
            "TIMELINE_ARGUMENT_INVALID": "a timeline argument, or an argument that cannot go with timeline",
            "TIMELINE_FIELD_NOT_SCALAR": "the field is an array, an object or a nested path",
            "QUERY_FIELD_UNKNOWN": "the field is not one the caller may read, alike for absent and withheld",
            "TIMELINE_WARMING": "the field's index is building: retry after details.retry_after_ms, or select "
                                "fewer rows",
            "TIMELINE_INDEX_LIMIT": "the collection keeps its most field indexes, so only its owner starts "
                                    "another: ask the owner",
            "TIMELINE_UNAVAILABLE": "the collection keeps no timeline",
        },
        "example": [
            {"say": "Lamp L-17 moved to Shelf C on 7 March; I am recording it now",
             "call": {"action": "update", "collection": lamps, "item_key": "the row's record_id from a query",
                      "changes": {"location": "Shelf C"}, "effective_at": "2026-03-07", **guards,
                      "why": "moved on 7 March"}},
            {"say": "That move was to Shelf D, not Shelf C",
             "call": {"action": "update", "collection": lamps, "item_key": "the same record_id",
                      "changes": {"location": "Shelf D"}, "corrects": "the move's reply timeline.transition_id",
                      **guards, "why": "it went to Shelf D"}},
            {"say": "Where was L-17 during March?",
             "call": {"action": "query", "collection": lamps,
                      "filters": [{"column": "asset_tag", "op": "eq", "value": "L-17"}],
                      "timeline": {"field": "location", "from": "2026-03-01", "to": "2026-03-31"}}},
            {"say": "Which lamps were on Shelf A on 1 March?",
             "call": {"action": "query", "collection": lamps, "timeline": {
                 "field": "location", "value": {"op": "eq", "value": "Shelf A"}, "at": "2026-03-01"}}},
        ],
    }


def _history_contract() -> dict[str, Any]:
    """The `history` action's contract, from the selectors its operation entry accepts."""
    return {
        "why": "read one row's retained revisions, newest first, each with its reason",
        "select_by": "exactly one of " + ", ".join(operation_entries.HISTORY_SELECTORS),
        "arguments": {
            "item_key": "the row's internal UUID identity",
            "item_id": "the row `id` that a query returned; a stale id still names the row",
            "natural_key": (
                "an object with a value for each of the collection's natural-key fields, and no other "
                "field, as the row was written"
            ),
        },
        "retracted": (
            "item_key finds a retracted row; natural_key finds it only by the key its identity "
            "derives from (the key it was created with, unless an item_key was given); item_id "
            "names only a current row"
        ),
        "refusal": (
            "by item_key or natural_key: RECORD_NOT_FOUND, alike for a row that does not exist, a row "
            "the caller may not read, and a natural key with a field the caller may not read; by "
            "item_id: the row binder's refusals (ITEM_NOT_FOUND and its siblings), alike for an "
            "absent and a hidden row"
        ),
        "example": {
            "action": "history",
            "collection": kbdir.managed_join("Records/Publications/_collection.md"),
            "natural_key": {"published_on": "2026-09-01", "slug": "entry-one"},
        },
    }


def _bulk_upsert_contract(*, store_mode: bool = False) -> dict[str, Any]:
    """The `bulk_upsert` action's contract, from the writer's own constants."""
    contract = {
        "why": (
            "load many already-normalised rows under ONE container-hash guard instead of "
            "one guarded append per row, whose changing hash forces serial writes"
        ),
        "arguments": {
            "collection": "the Records collection",
            "rows": (
                f"1 to {records.BULK_UPSERT_MAX_ROWS} objects of item, optional body and "
                "source per call (source is required once for the batch or on each row); "
                "send a larger import as repeated calls, each "
                "chained from the previous response's after_container_hash"
            ),
            "expected_container_hash": "required; compared once for the whole batch",
            "why": "one audit reason for the batch",
            "source": (
                "required once for the batch or on each row: the vault path of a preserved "
                "Sources or Evidence page; a row's own source overrides the batch's"
            ),
            "on_reject": "abort (default) or skip",
        },
        "outcomes": {
            "inserted": "no item holds the row's identity",
            "updated": (
                "an item holds the identity with different values; its values are replaced "
                "wholesale and its body only when the row supplies one. Unlike append, a "
                "changed payload for a held identity is not a conflict"
            ),
            "unchanged": "an item holds the identity with identical values; nothing is written",
            "rejected": "code and field paths; the row is never written",
        },
        "identity": (
            "a row with a complete declared natural key derives its identity from it, so a "
            "re-stated row is unchanged or updated. A row without one gets a generated "
            "identity and can only be inserted or rejected: re-running the same rows "
            "duplicates them. A repeated natural key inside one request is rejected "
            "DUPLICATE_ROW_KEY"
        ),
        "abort_and_skip": (
            "abort writes nothing when any row is rejected and still reports every row's "
            "would-be outcome; skip publishes the accepted rows in one atomic write. "
            "`committed` says which happened"
        ),
        "provenance": (
            "every row must resolve to a preserved Sources or Evidence page the caller may "
            "read; a missing, non-preserved or withheld page is rejected identically "
            "(SOURCE_NOT_FOUND). A declared array-of-link `sources` field receives the "
            "verified reference; otherwise it rides each event's audit rationale. For a "
            "collection with a `sources` field, a row that omits `sources` gets the call's "
            "source link, so re-importing unchanged values from a new source reports every "
            "row `updated` and replaces the link"
        ),
        "audit": (
            "the audit protocol is unchanged: each written row gets an ordinary chained "
            "append or update event, published in one atomic write with one combined log "
            "write. The response carries one batch receipt (batch_id, counts, per-row "
            "outcomes with transition ids). Events and the receipt never carry row values"
        ),
        "limits": {
            "max_rows": records.BULK_UPSERT_MAX_ROWS,
            "max_rows_why": (
                "one call holds the single writer lease for its whole publish, and that hold "
                "grows faster than the row count, so the cap keeps one call near 5 seconds "
                "and never blocks every other write for a minute"
            ),
            "target_rows": records.BULK_UPSERT_TARGET_ROWS,
            "target_rows_note": (
                "the intended per-call size once collections are SQLite-authoritative; "
                "until then a client imports in repeated calls of at most max_rows"
            ),
            "audit_chain_depth_budget": records._MAX_AUDIT_CHAIN_DEPTH,
            "depth_rule": (
                f"each written row consumes one of the collection's {records._MAX_AUDIT_CHAIN_DEPTH} "
                "audit-chain events; a batch that would cross the budget refuses up front "
                "with BULK_UPSERT_AUDIT_DEPTH and writes nothing; when the log history cannot "
                "be fully read the count is unknown, the call proceeds, and the result carries "
                'depth_check "unknown" with depth_check_reason "history_incomplete"'
            ),
            "refusals": [
                "STALE_RECORD",
                "BULK_UPSERT_TOO_MANY_ROWS",
                "BULK_UPSERT_EMPTY",
                "BULK_UPSERT_AUDIT_DEPTH",
                "COLLECTION_ITEM_LIMIT",
            ],
        },
        "retry": (
            "a retry under the same transport idempotency identity returns the recorded "
            "result. On a natural-keyed row a retry without one is safe: committed rows are "
            "unchanged. Generated-identity rows have no content replay, so rely on the "
            "transport identity there"
        ),
        "example": {
            "action": "bulk_upsert",
            "collection": managed_join("Records/Publications/_collection.md"),
            "why": "import a normalised export",
            "expected_container_hash": "<hash from inspect or the previous response>",
            "source": managed_join("Evidence/export-2026-09.md"),
            "rows": [
                {"item": {"published_on": "2026-09-01", "slug": "entry-one"}},
                {"item": {"published_on": "2026-09-02", "slug": "entry-two"}, "body": "Notes."},
            ],
        },
    }
    if store_mode:
        from .collection_store.writer import BULK_UPSERT_MAX_ROWS

        contract["arguments"]["rows"] = (
            f"1 to {BULK_UPSERT_MAX_ROWS} objects of item, optional body and source per call "
            "(source is required once for the batch or on each row); "
            "chain larger imports from the previous response's after_container_hash"
        )
        contract["audit"] = (
            "one transaction and one transition with an effect per written row; first_transition "
            "equals last_transition, and every changed row carries that transition_id. "
            "Events and the receipt never carry row values"
        )
        contract["provenance"] = (
            "every row must resolve to a preserved Sources or Evidence page the caller may "
            "read; missing, non-preserved and withheld pages reject identically (SOURCE_NOT_FOUND). "
            "The verified reference is preserved with the item version and a declared array-of-link "
            "sources field receives it using the same replacement semantics as file mode"
        )
        limits = contract["limits"]
        limits["max_rows"] = BULK_UPSERT_MAX_ROWS
        limits["max_rows_why"] = "the store commits all accepted rows in one SQLite transaction"
        limits["target_rows_note"] = "the store's current per-call cap"
        limits.pop("audit_chain_depth_budget")
        limits.pop("depth_rule")
        limits["refusals"].remove("BULK_UPSERT_AUDIT_DEPTH")
        limits["refusals"].remove("COLLECTION_ITEM_LIMIT")
    return contract


def _json_safe_details(value: object) -> dict[str, Any] | None:
    """Normalize parser-owned remediation facts for every public JSON surface."""
    if not isinstance(value, Mapping):
        return None

    def normalize(item: object) -> Any:
        if item is None or isinstance(item, (str, bool, int)):
            return item
        if isinstance(item, float):
            return item if math.isfinite(item) else str(item)
        if isinstance(item, (dt.date, dt.datetime)):
            return item.isoformat()
        if isinstance(item, Mapping):
            return {str(key): normalize(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [normalize(child) for child in item]
        return str(item)

    return {str(key): normalize(item) for key, item in value.items()}


def validate_arguments(action: object, arguments: Mapping[str, Any]) -> None:
    """Refuse arguments the selected action does not accept, exactly as a direct call does.

    `arguments` holds only what the caller sent; a field a caller omits counts as
    not supplied, the same as the `None` default the signature gives it.
    """
    values: dict[str, Any] = dict.fromkeys(operation_entries.RECORDS.every_field(), None)
    values.update(arguments)
    # How an update names its row is the request's alone, so a busy save is refused for it before it queues.
    if values["item_id"] is not None and action != "history":
        _require_item_id_alone(action, values)
    _validate_arguments(action, values)
    if values["item_id"] is None:
        _require_row_guards(action, values)


def _applied_to_current(receipt: Mapping[str, Any]) -> dict[str, str]:
    """What the reply says of an edit that named an older version of its row and was applied to the current one."""
    named, applied = (page_ids.part_id(receipt["item_key"], receipt[version])
                      for version in ("named_item_hash", "before_item_hash"))
    return {
        "named_id": named, "applied_id": applied,
        "message": f"The row changed since {named}, but not in what this edit writes, "
                   f"so the edit was applied to its current version {applied}.",
    }


def _require_item_id_alone(action: object, values: Mapping[str, Any]) -> None:
    """item_id names the row an update or retract writes, in place of item_key and both guards."""
    if action not in {"update", "retract"} or any(
            values[name] is not None for name in ("item_key", "expected_container_hash", "expected_item_version")):
        _invalid_arguments("item_id applies to update, retract or history and replaces item_key and both guards")


def _require_row_guards(action: object, values: Mapping[str, Any]) -> None:
    """Without item_id, an update or retract names its row by item_key and holds both guards."""
    if action in {"update", "retract"} and None in (
            values["item_key"], values["expected_container_hash"], values["expected_item_version"]):
        _invalid_arguments(f"{action} requires item_id, or item_key with expected_container_hash and expected_item_version")


def _sql_requested(query: Any) -> bool:
    from .query_engine.validation import sql_requested

    return sql_requested(query)


def _validate_arguments(action: object, values: dict[str, Any]) -> None:
    if not isinstance(action, str) or action not in ACTIONS:
        _invalid_arguments()
    supplied = {name for name, value in values.items() if value is not None}
    required = _REQUIRED_FIELDS[action]
    statement = action == "query" and _sql_requested(values["query"])
    if action == "query" and not statement:
        # Every query but a SQL statement names its collection; the statement names its own relations.
        required = required | {"collection"}
    missing = required - supplied
    surplus = supplied - _ACTION_FIELDS[action]
    if missing or surplus:
        parts = []
        if surplus:
            parts.append(f"unexpected for {action}: " + ", ".join(sorted(surplus)))
            if takers := operation_entries.RECORDS.takers_text(action, surplus):
                parts.append(takers)
        if action == "describe" and "collection" in surplus:
            parts.append("describe explains every manifest, and inspect reads one collection")
        if missing:
            parts.append(f"missing for {action}: " + ", ".join(sorted(missing)))
        parts.append(action_argument_contract(action, _ACTION_FIELDS[action], required))
        _invalid_arguments("; ".join(parts))
    if statement and supplied - {"query"}:
        from .query_engine.validation import SQL_CONFLICT_REPAIR, Finding

        conflicting = sorted(supplied - {"query"})
        repair = SQL_CONFLICT_REPAIR.format(", ".join(conflicting))
        raise OpError(
            "QUERY_ARGUMENT_CONFLICT",
            "a SQL statement names its own relations, so it takes no other argument",
            repair,
            details=Finding("QUERY_ARGUMENT_CONFLICT", conflicting[0], "a statement that names its own relations",
                            tuple(conflicting), repair).as_dict(),
        )
    if action == "history":
        _require_one_history_selector(values)
    if action == "append" and values["item"] is None and values["held"] is None:
        _invalid_arguments("append requires item or held")
    if (
        action == "update"
        and values["changes"] is None
        and values["delete_fields"] is None
        and values["refresh_presentation"] is not True
        and values["held"] is None
        and values["corrects"] is None
    ):
        _invalid_arguments("update requires changes, delete_fields, held, corrects, or refresh_presentation=true")
    if action == "update" and values["delete_fields"] is not None:
        _validate_delete_fields(values["delete_fields"], values["changes"])
    if action in {"append", "update"} and values["hold"] is False and values["held"] is not None:
        # A resume that refuses again rewrites its held file in place, so
        # declining the hold would leave the previous attempt's diagnostics
        # standing as the answer to a question just asked again.
        _invalid_arguments("hold=false cannot be combined with held")
    if action == "update" and values["refresh_presentation"] not in {None, True}:
        _invalid_arguments("refresh_presentation must be true when supplied")
    if action == "validate" and ((values["collection"] is None) == (values["manifest_path"] is None)):
        _invalid_arguments("validate requires exactly one of: collection, manifest_path")
    if action == "validate" and values["collection"] is not None and values["scaffold"] is not None:
        _invalid_arguments("scaffold is not accepted when collection is supplied")
    if action == "query" and values["timeline"] is not None:
        _validate_timeline(values)
    if action == "query" and values["query"] is not None and supplied - {"collection", "query", "view"}:
        from .query_engine.validation import Finding

        legacy = sorted(supplied - {"collection", "query", "view"})
        repair = "Remove " + ", ".join(legacy) + ", or omit query."
        raise OpError(
            "QUERY_ARGUMENT_CONFLICT",
            "the query object replaces the legacy query arguments",
            repair,
            details=Finding("QUERY_ARGUMENT_CONFLICT", "query", "one query grammar", tuple(legacy), repair).as_dict(),
        )
    # A SQL view pages with `limit`, and the store, which knows the view's kind, refuses it for a JSON view.
    if action == "query" and values["view"] is not None and supplied & (_QUERY_SHAPING_FIELDS - {"limit"}):
        offending = sorted(supplied & (_QUERY_SHAPING_FIELDS - {"limit"}))
        _invalid_arguments("view excludes shaping fields: " + ", ".join(offending))
    if action == "query" and values["expand_children"] is True and values["expand_child"] is not None:
        _invalid_arguments("expand_children and expand_child are mutually exclusive")
    if action == "query" and values["detail"] is not None:
        if values["detail"] != record_page.DETAIL_FULL:
            _invalid_arguments(f'detail takes only "{record_page.DETAIL_FULL}"')
        # Explicit columns and exports already name exactly what they return, and the other forms
        # select by their own grammar.
        if conflicting := sorted(supplied & {"columns", "output_format", "aggregate"}):
            _invalid_arguments("detail excludes " + ", ".join(conflicting)
                               + '; "full" returns every released column, and columns or an export name what they return')
    if action == "query" and values["item_key"] is not None and supplied - {"collection", "item_key"}:
        _invalid_arguments("a query with item_key reads that one row and its body, so it takes only collection; "
                           "remove " + ", ".join(sorted(supplied - {"collection", "item_key"})))


def _validate_delete_fields(names: Any, changes: Any) -> None:
    """Refuse a deletion list that is not field names, or that also sets the field it deletes."""
    if not isinstance(names, list) or not names or not all(isinstance(name, str) and name for name in names):
        _invalid_arguments("delete_fields must be a non-empty list of field names")
    if isinstance(changes, Mapping) and (both := sorted(set(names) & set(changes))):
        _invalid_arguments("delete_fields and changes both name " + ", ".join(both) + "; send one or the other")


def _validate_timeline(values: Mapping[str, Any]) -> None:
    """Refuse a timeline query's other arguments and its shape before any collection is read."""
    from .collection_store import timeline_query

    try:
        timeline_query.conflicts(values)
        timeline_query.parse(values["timeline"])
    except CollectionError as error:
        raise OpError(error.code, error.reason, collection_remediation(error),
                      details=_json_safe_details(error.details)) from error


def _require_one_history_selector(given: Mapping[str, Any]) -> None:
    """Refuse a history call that selects its row by none of the selectors or by several."""
    chosen = [name for name in operation_entries.HISTORY_SELECTORS if given.get(name) is not None]
    if len(chosen) != 1:
        _invalid_arguments(
            "history takes exactly one of " + ", ".join(operation_entries.HISTORY_SELECTORS)
            + (f"; got {', '.join(chosen)}" if chosen else "")
        )


def value_refusal(
    vault_root: Path, arguments: Mapping[str, Any], budget: request_budget.RequestBudget
) -> OpError | None:
    """The first refusal of a plain append or update that the declaration proves, or None where it
    is unknown.

    The busy intake raises it instead of queueing a save whose replay would refuse the same way
    (`commands.declared_refusal_before_queueing`, which also decides whether an open save may change
    the declaration or the row first). It takes no lock and no store writer, and reads within
    `budget`. Whatever is not certain answers None, including a disabled route or a row whose guards
    the writer would refuse first.

    Every check reads the values that the row's call carries, each measured value converted as that call converts it
    (`_as_row_call`); a value that cannot be converted is left to the replay, which refuses it as the direct call does.
    A declared value's refusal is checked on every cell. Where the snapshot checks run
    (`write_intake_kept.person_parts_on`), a collection that the store serves also gets the writer's
    own first refusal for an undeclared or missing required field, and an edit by `item_id` gets the
    binder's refusal of a row the snapshot does not hold and the writer's refusal of a stale id, also with `held`,
    `new_fields` or only `delete_fields`; a bound row then has its values checked as the plain update it stands for.
    A served save with `new_fields`, and no `references` or `held`, has its row checked as that save checks it before
    it declares any field (`_refuse_row_save`), under the manifest that the fields make. A file-backed collection's
    edit by `item_id` is refused only for an undeclared field, and only once its row is bound in the file snapshot
    (`collection_refs.file_row_binding`); the binder's refusals and every other value refusal stay the replay's.
    """
    from . import write_intake_kept
    from .collection_store import preview, record_inputs, timeline

    action = arguments.get("action")
    if action == "create":
        return _manifest_create_exclusion(vault_root, arguments, budget)
    values = arguments.get("item") if action == "append" else arguments.get("changes") if action == "update" else None
    deleted = arguments.get("delete_fields") if action == "update" else None
    # A malformed list is the facade's refusal (`_validate_delete_fields`), which runs before the intake.
    named = [*deleted] if isinstance(deleted, list | tuple) and all(type(name) is str for name in deleted) else []
    collection = arguments.get("collection")
    if type(collection) is not str:
        return None
    # nosemgrep: ep-word-set -- closed facade fields of modes that prepare another writer call.
    plain = all(arguments.get(name) is None for name in ("held", "new_fields", "new_collection", "occurrence_by"))
    has_values = plain and isinstance(values, Mapping) and bool(values)
    # nosemgrep: ep-word-set -- closed facade fields that `new_fields` is not checked beside here.
    beside = ("held", "new_collection", "references", "occurrence_by")
    # nosemgrep: ep-word-membership -- the two facade actions that take `new_fields`.
    declares = action in {"append", "update"} and arguments.get("new_fields") is not None and all(
        arguments.get(name) is None for name in beside)
    if not (has_values or plain and named or declares) and (action != "update" or arguments.get("item_id") is None):
        return None  # The other facade modes prepare a different writer call; of one, only a stale id is checked here.
    # Off on a Cloud cell until its gateway confirms the person's decision: a refusal keeps its input, and only that decision closes the kept row.
    snapshot_checks = write_intake_kept.person_parts_on()
    declares = declares and snapshot_checks
    item_id = arguments.get("item_id")
    if item_id is not None and (not snapshot_checks or type(item_id) is not str):
        return None
    root = Path(vault_root)
    by_declaration = False
    routed: tuple[dict[str, Any], str] | None = None

    def route(first: CollectionError, manifest: Any, served: bool) -> CollectionError:
        """Give an undeclared field's refusal the direct call's next step (`retry_with new_fields`), read in this read's snapshot.

        The route names no held candidate: writing one takes the write boundary, which this check never takes, and the
        caller still holds the row it sent. A read that runs out of budget keeps the refusal without its next step.
        """
        nonlocal routed
        if first.code == "SCHEMA_UNKNOWN_FIELD" and isinstance(arguments.get("why"), str):
            carried = {"collection": collection, "why": arguments["why"], "held": None,
                       "item" if action == "append" else "changes": values}
            # The route's own allowance, so that running out of it leaves the read's whole and the refusal stands.
            with suppress(request_budget.ReadBudgetExhausted), collection_refs.optional_tail(budget):
                routed = _unknown_field_route(
                    root, action, carried, _json_safe_details(first.details), first.reason,
                    (lambda: _served_manifest(root, manifest)) if served else None)
        return first

    def decide(selector, manifest):
        nonlocal by_declaration
        record_governance.require_records_profile(manifest, action)
        served = preview.selected_writer(root, manifest) is not None
        # The declaration alone decides a deleted name, as the commit's own check does (`require_declared_deletions`).
        if plain and named and (served or not timeline.given(arguments)):
            try:
                records.require_declared_deletions(manifest, named)
            except CollectionError as error:
                by_declaration = True
                return error
        if not (has_values or declares and served) and (item_id is None or not served):
            return None
        declared = _declared_by_call(root, action, arguments, manifest) if declares and served else None
        if declares and served and declared is None and item_id is None:
            return None
        judged = manifest if declared is None else declared
        try:
            given, _conversions = _as_row_call(root, action, arguments, lambda: judged)
        except CollectionError:
            return None  # The row's call refuses a value that it cannot convert, before anything this check reads.
        # The values that the row's call carries, converted as it converts them (`_as_row_call`).
        checked: Mapping[str, Any] | None = None
        if has_values or declared is not None:
            checked = given["item" if action == "append" else "changes"]
        expected = None if checked is None else records.supplied_value_refusal(judged, checked)
        # `new_fields` and its references are the facade's own; the writer's call has no such arguments.
        call = {name: value for name, value in given.items()
                if name not in ("action", "item_id", "new_fields", "references")}
        named_row: AbstractContextManager[None] = nullcontext()
        file_call = given
        if item_id is not None:
            if not served:
                # The binder's own refusals, and every other refusal of the row's values, stay the replay's.
                bound = collection_refs.file_row_binding(root, manifest, item_id, profile="records")
                if bound is None:
                    return None
                file_call = {**arguments, **bound}
                del file_call["item_id"]
            else:
                refused, bound = collection_refs.snapshot_row_refusal(
                    root, selector, item_id, profile="records", stale_ok=True)
                if refused is not None or bound is None:
                    return refused
                call.update(bound)
                # The save holds the edit to the version that a stale id names, and so does this check of it.
                named_row = record_inputs.named_row(
                    bound["item_key"], collection_refs.row_reference(item_id, profile="records"))
        if not served:
            if timeline.given(arguments) and not timeline.carried_by_row(action, arguments):
                return None  # The facade's timeline refusal precedes every file-backed write.
            if expected is None and not snapshot_checks:
                return None
            try:
                first = records.file_save_value_refusal(root, manifest, action, file_call)
            except CollectionError as error:
                first = error
            if item_id is not None and first is not None and first.code not in records.DECLARED_NAME_CODES:
                return None  # An edit by id is refused before queueing only for a field that the collection does not declare.
        elif expected is None and not snapshot_checks:
            return None
        else:
            call["collection"] = selector
            with named_row, record_inputs.declaring(declared) if declared is not None else nullcontext():
                first = preview.row_save_refusal(root, "records", action, call, released_manifest=manifest)
        if first is None or first.code == collection_refs.ROW_STALE:
            return first
        if checked is None:
            return None
        # The check of a file-backed collection reads its manifest as the store writer's preview reads a served one.
        # An undeclared field is the declaration's only when the call carries it: a file update's check reads the
        # merged row, so a stored row's own undeclared field is the row's, and an open save may still change it.
        if snapshot_checks and first.code in records.DECLARATION_FIELD_CODES:
            by_declaration = first.code in records.DECLARED_NAME_CODES and (
                served or first.details.get("field") in checked)
            return route(first, manifest, served)
        if expected is None or (first.code, first.reason) != (expected.code, expected.reason):
            return None
        if first.details.get("field") != expected.details.get("field"):
            return None
        by_declaration = served  # A file-backed collection's check reads the file's own row.
        return route(first, manifest, served)

    refusal = collection_refs.decide_on_declaration(
        root, collection, budget, profile="records", decide=decide,
    )
    if refusal is None or isinstance(refusal, OpError):
        return refusal
    details = _json_safe_details(refusal.details)
    reason = refusal.reason
    if routed:
        details, reason = routed
    kind = collection_refs.DeclaredValueError if by_declaration else OpError
    # The direct call's remediation for the same refusal: its own, else the code's (`OpError` fills it in).
    return kind(refusal.code, reason, collection_remediation(refusal), details=details)


def _declared_by_call(
    vault_root: Path, action: str, arguments: Mapping[str, Any], manifest: Any,
) -> structured_collections.CollectionManifest | None:
    """The manifest that a busy save's `new_fields` make, read in the busy check's store snapshot; None where the save
    refuses before its row is checked, which its replay answers.

    The save resumes no held candidate, so its fields are typed from the call's own `item` or `changes`. A field the
    collection declares already adds nothing.
    """
    current, text, _created = _served_manifest(vault_root, manifest)
    names = arguments["new_fields"]
    try:
        carried = _validate_new_fields(action, arguments, names, None)
        added = automatic_collection.fields_to_add(current, {name: carried[name] for name in names}, vault_root)
    except (CollectionError, OpError):
        return None
    return _declared_with(vault_root, current, text, added) if added else current


def _manifest_create_exclusion(
    vault_root: Path, arguments: Mapping[str, Any], budget: request_budget.RequestBudget,
) -> OpError | None:
    """The excluded-field refusal of a manifest the Records create route can read."""
    from .collection_store import ownership, preview
    from .vault import EXCLUDED_FIELD_CODE

    path = arguments.get("manifest_path")
    text = arguments.get("manifest_text")
    if not isinstance(path, str) or not isinstance(text, str) or arguments.get("automatic"):
        return None

    def check() -> OpError | None:
        try:
            records._validate_why(arguments.get("why"))
            if preview.bound_writer(vault_root) is None and not ownership.file_only(vault_root):
                return None
            # A hidden or occupied destination must not be reported as a manifest-value failure.
            records._require_creatable_target(vault_root, vault_root / path)
            text_with_id, _ = structured_collections.assign_missing_id(text)
            manifest = structured_collections.parse_manifest_bytes(vault_root, path, text_with_id.encode())
            if manifest.semantic_profile != "records":
                return None
            records.require_create_storage(vault_root, manifest)
            records._refuse_excluded_manifest_fields(manifest)
        except CollectionError as refusal:
            if refusal.code == EXCLUDED_FIELD_CODE:
                return OpError(refusal.code, refusal.reason, collection_remediation(refusal),
                               details=_json_safe_details(refusal.details))
        return None

    return collection_refs._read_on_declaration(vault_root, budget, check, profile="records")


def reference_refusal(arguments: Mapping[str, Any]) -> OpError | None:
    """What a save's spelling alone condemns: an edited row's id, a held id, or a plain append's collection.

    The commit resolves the collection first, so a call that also names a collection it refuses
    is refused here for its id, and for its collection once the id is right.
    """
    # A well-formed row id returns no refusal, and the held id below must still be checked.
    if arguments.get("item_id") is not None and (
        refusal := collection_refs.unbindable_row_refusal(arguments["item_id"], profile="records")
    ) is not None:
        return refusal
    if (held := arguments.get("held")) is not None:
        # The leaf's own check of the id, so a busy save refuses a short id now and not at its replay.
        try:
            records._validate_held_reference(held)
        except CollectionError as error:
            return OpError(error.code, error.reason, collection_remediation(error),
                           details=_json_safe_details(error.details))
        return None  # A held id leaves the plain append below.
    # These are the fields of the plain append. Other forms can bind a row, resume a hold or start a collection first.
    plain = {"action", "collection", "item", "why", "new_fields"}  # nosemgrep: ep-word-membership -- closed facade fields.
    if arguments.get("action") != "append" or any(value is not None and key not in plain
                                                   for key, value in arguments.items()):
        return None
    error = collection_refs.unspellable_path_refusal(arguments.get("collection"))
    if error is None:
        return None  # Title selection or row binding may refuse before new_fields is considered.
    if (names := arguments.get("new_fields")) is not None:
        try:
            _validate_new_fields(arguments.get("action"), arguments, names, arguments.get("new_collection"))
        except OpError as facade_refusal:
            return facade_refusal
    if not isinstance(item := arguments.get("item"), Mapping):
        return None
    try:
        records._validate_why(arguments.get("why"))
        records._refuse_excluded_authored_names(item)
    except CollectionError:
        return None  # A leaf can refuse its own item or rationale before resolving the manifest.
    return error


def queue_refusal(arguments: Mapping[str, Any]) -> OpError | None:
    """The refusal a bulk write gets before it is queued, when its arguments alone condemn it; else None.

    Queue-only: a direct call keeps the writer's per-row report of every row. A queued save that the
    replay would reject only reports it once the vault frees up, and under `abort` one rejected row
    saves nothing. A different on_reject reports row by row, so it is not condemned here.
    """
    if arguments.get("action") != "bulk_upsert" or arguments.get("on_reject") not in {None, "abort"}:
        return None
    rows, source = arguments.get("rows"), arguments.get("source")
    if not isinstance(rows, list | tuple):
        return OpError("INVALID_RECORD_ARGUMENTS", "rows must be a list of row objects")
    from .collection_store.writer import BULK_UPSERT_MAX_ROWS

    # The arguments do not say which writer takes the rows, so only a count past the larger limit, the store's, is
    # refused here. A file collection's lower limit stays with its writer.
    if (size := records.bulk_size_refusal(rows, BULK_UPSERT_MAX_ROWS)) is not None:
        return OpError(size.code, size.reason, details=size.details)
    if source is not None and not isinstance(source, str):
        return OpError("INVALID_RECORD_ARGUMENTS", "source must be the path of a preserved Sources or Evidence page")
    refusals = records.bulk_argument_refusals(rows, source)
    if not refusals:
        return None
    by_code: dict[str, list[str]] = {}
    first: dict[str, str] = {}
    for row in refusals:
        by_code.setdefault(row["code"], []).append(str(row["index"]))
        first.setdefault(row["code"], str(row["message"]).split(";", 1)[0])
    named = "; ".join(
        f"{code}: rows {', '.join(indexes)}, row {indexes[0]}: {first[code]}" for code, indexes in by_code.items()
    )
    sourced = source is not None or any(isinstance(raw, Mapping) and raw.get("source") for raw in rows)
    no_source = "" if sourced else "; neither the rows nor the batch name a source: send `source` once for the batch"
    return OpError(
        "INVALID_RECORD_ARGUMENTS",
        f"{len(refusals)} of {len(rows)} rows would be rejected and on_reject=abort saves nothing ({named}){no_source}; "
        "each row is an object of item, optional body and source, and a source is required on the row "
        'or once for the batch, e.g. {"item": {...}, "source": "<preserved Sources or Evidence page>"}',
    )


def refuse_arguments(detail: str) -> Never:
    """Raise this command's own argument refusal with `detail` as its explanation."""
    _invalid_arguments(detail)


def _invalid_arguments(detail: str | None = None) -> Never:
    message = "arguments do not match the selected record action"
    if detail:
        message = f"{message}: {detail}"
    raise OpError("INVALID_RECORD_ARGUMENTS", message)


def _is_direct_legacy_tracker_selector(collection: str) -> bool:
    """Only a literal Markdown path may opt into the legacy inspect route."""
    raw = collection.strip()
    return (
        raw.lower().endswith(".md")
        and Path(raw.replace("\\", "/")).name != "_collection.md"
        and not memory_refs.names_reference(raw)
    )
