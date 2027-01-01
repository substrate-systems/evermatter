"""Single product-command dispatch for human-owned Planning collections."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal, Never

from . import (
    automatic_collection,
    capabilities,
    collection_refs,
    operation_entries,
    planning,
    planning_days,
    record_formats,
    record_governance,
    records,
    request_budget,
    structured_collections,
    writer_lease,
)
from .cli_ops import OpError, action_argument_contract
from .query_compat import public_filter_annotation
from .structured_collections import CollectionError, collection_remediation

_QueryFilters = public_filter_annotation()

# A busy save may spend this much SQL proving its first refusal. Full collection authorisation
# can grow with held candidates. If it needs more work, leave the refusal to the normal writer.

# The operation entries are the one table of what each action accepts and requires.
ACTIONS = operation_entries.PLANS.actions()
_ACTION_FIELDS = operation_entries.PLANS.action_fields()
_REQUIRED_FIELDS = operation_entries.PLANS.required_fields()
_VIEW_SHAPING_FIELDS = frozenset(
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
        "lifecycle",
    }
)


def plan_memory(
    vault_root: Path,
    action: Literal[
        "inspect",
        "validate",
        "create",
        "query",
        "add",
        "update",
        "triage",
        "revise",
        "rebaseline",
        "history",
    ],
    collection: str | None = None,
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
    lifecycle: Literal["active", "archived", "all"] | None = None,
    hierarchy_mode: Literal["none", "ancestors", "descendants"] | None = None,
    hierarchy_depth: int | None = None,
    hierarchy_limit: int | None = None,
    continuation: str | None = None,
    include_agent_history: bool | None = None,
    output_format: Literal["json", "markdown", "csv"] | None = None,
    item: dict[str, Any] | None = None,
    plan_id: str | None = None,
    expected_manifest_hash: str | None = None,
    expected_container_hash: str | None = None,
    acknowledged_gap_codes: list[str] | None = None,
    body: str | None = None,
    changes: dict[str, Any] | None = None,
    transition: dict[str, Any] | None = None,
    expected_item_version: str | None = None,
    item_id: str | None = None,
) -> dict[str, Any]:
    """Manage intent; record_memory holds outcomes.

    Inspect/query/validate/history read; others write. Writes select one queried item.
    Reread if stale; time never proves completion.
    Help: bootstrap(section="records_planning").

    Args:
        collection: Vault-relative manifest path, collection UUID or memory reference. Omit to list.
        plan_id: row plan_id; on query, that item and its body.
        expected_container_hash: Returned snapshot.
        expected_item_version: row item_version.
        changes: Update.
        transition: Triage.
        item_id: update and triage: the item `id` a query returned. It stands for plan_id,
            expected_item_version and expected_container_hash, which the call reads under
            the writer lease. A stale id is refused with the current one.
    """
    collection = collection_refs.resolve_collection(vault_root, collection, profile="planning")
    guards = _bound_item(
        vault_root, action, collection, item_id, (plan_id, expected_container_hash, expected_item_version)
    )
    values = locals().copy()
    for name in ("vault_root", "action", "item_id", "guards"):
        values.pop(name)
    values.update(guards)
    plan_id = values["plan_id"]
    _validate_arguments(action, values)
    _require_plan_guards(action, values)
    assigned_id = None
    if action in {"create", "validate"} and collection is None and isinstance(manifest_text, str):
        manifest_text, assigned_id = structured_collections.assign_missing_id(manifest_text)
        values["manifest_text"] = manifest_text
    elif action in {"validate", "revise"} and isinstance(manifest_text, str):
        selected = collection_refs.selected_collection_id(vault_root, collection)
        manifest_text = structured_collections.fill_collection_id(manifest_text, selected)
        values["manifest_text"] = manifest_text
    try:
        # nosemgrep: ep-word-membership -- plan_memory's closed write actions (see ACTIONS).
        if action in {"add", "update", "triage"}:
            from .collection_store import record_inputs

            values, left_out = _with_fitting_state(vault_root, action, values)
            values, told = _with_own_fields(vault_root, action, values)
            with record_inputs.guards_rebound() if guards else nullcontext():
                written = _write(vault_root, action, values)
            return {**written, **told, **({"planning_left_out": left_out} if left_out else {})}
        if action == "inspect" and collection is None:
            from .record_governance import inventory_collections

            return inventory_collections(vault_root, semantic_profile="planning")
        from .collection_store import preview

        selected, result = preview.dispatch(vault_root, "planning", action, values)
        if selected:
            return structured_collections.note_assigned_id(result, action, assigned_id)
        if action == "inspect":
            assert collection is not None
            return planning.inspect(vault_root, collection)
        if action == "validate":
            assert manifest_text is not None
            return structured_collections.note_assigned_id(
                planning.validate(
                    vault_root,
                    mode="revision" if collection is not None else "create",
                    manifest_text=manifest_text,
                    manifest_path=manifest_path,
                    collection=collection,
                ),
                action,
                assigned_id,
            )
        if action == "create":
            assert manifest_path is not None and manifest_text is not None and why is not None
            return planning.create_collection(
                vault_root,
                manifest_path,
                manifest_text,
                why=why,
                scaffold=True if scaffold is None else scaffold,
            )
        if action == "history":
            assert collection is not None and plan_id is not None
            from . import record_history

            return record_history.read(
                vault_root,
                collection,
                item_key=plan_id,
                semantic_profile="planning",
                limit=limit,
                continuation=continuation,
            )
        if action == "query" and plan_id is not None:
            from . import record_governance

            # Resolved under the caller's authority first, so the refusal never confirms a withheld collection.
            assert collection is not None
            planning.require_planning_profile(
                record_governance.resolve_collection(vault_root, collection), action
            )
            raise CollectionError(
                "QUERY_UNAVAILABLE", "a query with plan_id reads a store-routed collection; this one keeps "
                f"each body in its item file, so read that file with {capabilities.active_tools_text('read_memory')}"
            )
        if action == "query":
            assert collection is not None
            return planning.query(
                vault_root,
                collection,
                view=view,
                filters=filters,
                columns=columns,
                sort_by=sort_by,
                descending=False if descending is None else descending,
                limit=100 if limit is None else limit,
                aggregate=aggregate,
                date_from=date_from,
                date_to=date_to,
                date_column=date_column,
                continuation=continuation,
                output_format="json" if output_format is None else output_format,
                hierarchy_mode="none" if hierarchy_mode is None else hierarchy_mode,
                hierarchy_depth=3 if hierarchy_depth is None else hierarchy_depth,
                hierarchy_limit=100 if hierarchy_limit is None else hierarchy_limit,
                lifecycle="active" if lifecycle is None else lifecycle,
                include_agent_history=(
                    False if include_agent_history is None else include_agent_history
                ),
            )
        if action == "revise":
            assert collection is not None and manifest_text is not None
            assert expected_manifest_hash is not None and expected_container_hash is not None
            assert why is not None
            return planning.revise(
                vault_root,
                collection,
                manifest_text=manifest_text,
                expected_manifest_hash=expected_manifest_hash,
                expected_container_hash=expected_container_hash,
                why=why,
            )
        if action == "rebaseline":
            assert collection is not None and acknowledged_gap_codes is not None
            assert expected_manifest_hash is not None and expected_container_hash is not None
            assert why is not None
            return planning.rebaseline(
                vault_root,
                collection,
                expected_manifest_hash=expected_manifest_hash,
                expected_container_hash=expected_container_hash,
                acknowledged_gap_codes=acknowledged_gap_codes,
                why=why,
            )
        raise CollectionError("INVALID_PLAN_ARGUMENTS", "Planning action is not available")
    except CollectionError as error:
        code = _public_error_code(error)
        # The parser knows which manifest the caller should have named; this
        # surface drops the rest of `details` but must not drop that, nor the wait
        # after which a retry can succeed.
        wait = error.details.get("retry_after_ms")
        raise OpError(
            code,
            _public_error_message(error, code),
            collection_remediation(error),
            details={"retry_after_ms": wait} if wait else None,
        ) from error


def _bound_item(
    vault_root: Path, action: str, collection: str | None, item_id: str | None,
    given: tuple[str | None, ...],
) -> dict[str, str]:
    """The plan id and guards that `item_id` stands for, read through this command's own query."""
    if item_id is None:
        return {}
    _require_item_id_alone(action, given)
    bound = collection_refs.bind_item(
        lambda **kw: plan_memory(vault_root, "query", lifecycle="all", **kw),
        collection=str(collection), profile="planning",
        item_id=collection_refs.row_reference(item_id, profile="planning"),
    )
    return {
        "plan_id": bound["item_key"], "expected_item_version": bound["expected_item_version"],
        "expected_container_hash": bound["expected_container_hash"],
    }


def validate_arguments(action: object, arguments: Mapping[str, Any]) -> None:
    """Refuse arguments the selected action does not accept, exactly as a direct call does.

    `arguments` holds only what the caller sent; a field a caller omits counts as
    not supplied, the same as the `None` default the signature gives it.
    """
    values: dict[str, Any] = dict.fromkeys(operation_entries.PLANS.every_field(), None)
    values.update(arguments)
    # How an update names its item is the request's alone, so a busy save is refused for it before it queues.
    if values["item_id"] is not None:
        _require_item_id_alone(action, (values["plan_id"], values["expected_container_hash"],
                                        values["expected_item_version"]))
    _validate_arguments(action, values)
    if values["item_id"] is None:
        _require_plan_guards(action, values)


def _require_item_id_alone(action: object, given: tuple[str | None, ...]) -> None:
    """item_id names the item an update or triage writes, in place of plan_id and both guards."""
    if action not in {"update", "triage"} or any(value is not None for value in given):
        _invalid_arguments("item_id applies to update and triage and replaces plan_id and both guards")


def _require_plan_guards(action: object, values: Mapping[str, Any]) -> None:
    """Without item_id, an update or triage names its item by plan_id and holds both guards."""
    absent = [name for name in ("plan_id", "expected_container_hash", "expected_item_version") if values[name] is None]
    if action in {"update", "triage"} and absent:
        _invalid_arguments("update and triage need item_id, or plan_id with both guards; missing: " + ", ".join(absent))


def _current_manifest(
    vault_root: Path, collection: Any, action: str
) -> tuple[structured_collections.CollectionManifest, str]:
    """The Planning collection `collection` names, with its manifest text, from the store that owns it or from its file."""
    from .collection_store import preview

    selected, found = preview.dispatch(vault_root, "planning", "manifest_text", {"collection": collection})
    if selected:
        return found[0], found[1]
    manifest = record_governance.resolve_collection_for_mutation(vault_root, collection)
    planning.require_planning_profile(manifest, action)
    return manifest, records.manifest_text(vault_root, manifest)


def _with_fitting_state(
    vault_root: Path, action: str, values: dict[str, Any]
) -> tuple[dict[str, Any], str | None]:
    """An add with a day, without the status, commitment or horizon that alone would refuse it, and what the reply says.

    The busy intake judges the same item (`value_refusal`), so a save that lands here is never refused there. A
    curation step writes through `_write` and never comes here: its preview and its apply refuse the item as sent.
    """
    if action != "add" or not planning.leaves_state_out(values.get("item")):
        return values, None
    try:
        manifest, text = _current_manifest(vault_root, values.get("collection"), action)
    except CollectionError:
        return values, None  # The write itself refuses what cannot be read, in its own words.
    item, left_out = _fitting_item(vault_root, manifest, values["item"], values.get("body"), lambda: text)
    return ({**values, "item": item}, left_out) if left_out else (values, None)


def _fitting_item(
    vault_root: Path, manifest: structured_collections.CollectionManifest, item: Mapping[str, Any], body: Any,
    manifest_text: Callable[[], str],
) -> tuple[Mapping[str, Any], str | None]:
    """`planning.without_unfit_state` for the item whose two days stand where the plan reads them (`planning_days.place`),
    under the manifest that the add gives its plan (`_with_own_fields`).

    The item comes back with its days as they were sent: `_with_own_fields` places them and tells the person.
    """
    try:
        placed, _ = planning_days.place(manifest, item, None, _owners_day(vault_root))
    except CollectionError:
        return item, None  # `_with_own_fields` refuses it, naming both days.
    if added := planning.fields_to_add(manifest, placed):
        if _undeclared(manifest, placed, added):
            return item, None
        try:
            _, manifest = _declared(vault_root, manifest, manifest_text(), added)
        except (_LayoutRefused, CollectionError):
            return item, None  # `_with_own_fields` refuses it, naming the fields.
    kept, left_out = planning.without_unfit_state(vault_root, manifest, placed, body=body)
    gone = placed.keys() - kept.keys()
    return {name: value for name, value in item.items() if name not in gone}, left_out


def _with_own_fields(
    vault_root: Path, action: str, values: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """An add or update that sets a date on a plan which lacks Planning's own field for it: add what is missing, then write.

    That is the window pair for a window date, the last day with its `dated` for a thing that ends, and the deferral
    with its `follow_up` for a put-off (`planning.fields_to_add`). Before that, each of an item's two days goes into the
    field that the plan reads it from (`planning_days.place`).

    The addition is the ordinary guarded `revise`, so its audit event is `plan_revise` and a store collection
    takes it through its own writer. It carries no check of its own, at every capture setting: it runs only for a
    write whose item the plan would take once the fields are declared. The item is judged first, under the revised
    manifest parsed in memory (`planning.require_valid_item`), so a bad date, another undeclared field or any other
    value the write refuses adds nothing. The fields commit before the row, as `new_fields`
    does for a Records file, so a row refused later (a stale guard, or another item it names) leaves
    the optional fields declared, and the write ends as that refusal: the fields are a preparatory
    step (`writer_lease.mutation_step`). A manifest that cannot be
    edited in place refuses the write, naming the fields.

    The second value is what the reply adds to the receipt: the fields that the plan gained, whether its `follow_up`
    now names one for the day of a put-off and its `dated` one for the last day, the field for a put-off that this write
    missed (`planning.unread_put_off`), and sentences on the item's two days and on a put-off past one (`planning_days`).
    """
    name = {"add": "item", "update": "changes"}.get(action, "")
    supplied = values.get(name)
    if not isinstance(supplied, Mapping) or not planning.sets_a_day(supplied):
        return values, {}
    manifest, text = _current_manifest(vault_root, values.get("collection"), action)
    if refused := planning.deferral_refusal(manifest, supplied):
        raise refused
    unread = planning.unread_put_off(manifest, supplied)
    told: dict[str, Any] = {"put_off_field": unread} if unread else {}
    day = _owners_day(vault_root)
    stored = _stored_item(vault_root, manifest, values) if action == "update" else None
    said: list[str] = []
    if action == "add" or stored is not None:  # The write itself refuses an item that is not there.
        supplied, said = planning_days.place(manifest, supplied, stored, day)
        values = {**values, name: supplied}

    def telling(under: structured_collections.CollectionManifest) -> dict[str, Any]:
        past = None if unread else planning_days.put_off_past(under, supplied, stored, day)
        sentences = [*said, *filter(None, (planning_days.both_days(under, supplied, stored, day), past))]
        return {**told, "days_said": sentences} if sentences else told

    added = planning.fields_to_add(manifest, supplied)
    if not added or _undeclared(manifest, supplied, added):
        # Another undeclared field refuses the write anyway; adding these first would leave them behind.
        return values, telling(manifest)
    planning.require_valid_window(supplied)
    try:
        revised_text, revised_manifest = _declared(vault_root, manifest, text, added)
    except _LayoutRefused as unable:
        raise CollectionError(
            "INVALID_PLAN",
            f"this plan declares no {added.missing()}, and its fields are not written one per line, so Planning "
            f"cannot add them; revise the manifest to {added.remedy()}",
        ) from unable.__cause__
    planning.require_valid_item(
        vault_root, revised_manifest, action, supplied,
        stored=stored, body=values.get("body"),
    )
    guards = plan_memory(vault_root, "validate", collection=values["collection"], manifest_text=revised_text)[
        "lifecycle_guards"
    ]
    with writer_lease.mutation_step("fields", preparatory=True):
        revised = plan_memory(
            vault_root, "revise", collection=values["collection"], manifest_text=revised_text,
            why=values["why"], **guards,
        )
    # The revise moved the container hash: a guard that named the hash it revised from now names the revised one.
    if values.get("expected_container_hash") == guards["expected_container_hash"]:
        values = {**values, "expected_container_hash": revised["after_container_hash"]}
    if added.fields:
        told["added_fields"] = list(added.fields)
    if planning.DEFERRED_UNTIL in added.follow_up:
        told["put_off_declared"] = True
    if added.dated:
        told["last_day_declared"] = True
    return values, telling(revised_manifest)


def _owners_day(vault_root: Path) -> Any:
    """Today in the owner's zone, as the agenda reads it."""
    from . import agenda

    return agenda.local_day(vault_root, agenda._now())  # noqa: SLF001


class _LayoutRefused(Exception):
    """The manifest's fields are not written one per line, so Planning's own fields cannot be added in place."""


def _undeclared(
    manifest: structured_collections.CollectionManifest, supplied: Mapping[str, Any], added: planning.Addition
) -> bool:
    """Whether a write sets a field that the plan would lack even with ``added``."""
    return any(name not in manifest.schema.fields and name not in added.fields for name in supplied)


def _declared(
    vault_root: Path, manifest: structured_collections.CollectionManifest, text: str, added: planning.Addition
) -> tuple[str, structured_collections.CollectionManifest]:
    """The plan's manifest text and manifest once ``added`` is declared, parsed in memory; nothing is written."""
    try:
        revised = automatic_collection.with_added_fields(text, added.fields) if added.fields else text
        for key, roles in ((structured_collections.FOLLOW_UP_KEY, added.follow_up),
                           (structured_collections.DATED_KEY, added.dated)):
            if roles:
                revised = automatic_collection.with_roles(revised, key, roles)
    except CollectionError as unable:
        raise _LayoutRefused() from unable
    return revised, structured_collections.parse_manifest_bytes(vault_root, manifest.path, revised.encode("utf-8"))


def _stored_item(
    vault_root: Path, manifest: structured_collections.CollectionManifest, values: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """The item an update names: as its store holds it at the update's guards, or as its file holds it; else None."""
    from .collection_store import preview

    named = {name: values.get(name) for name in ("collection", "plan_id", "expected_item_version",
                                                 "expected_container_hash")}
    if not all(type(value) is str for value in named.values()):
        return None
    selected, found = preview.dispatch(vault_root, "planning", "edited_values", named)
    if selected:
        return found
    snapshot = record_formats.load_adapter(
        vault_root, manifest, authorize_path=record_governance.full_release_filter(vault_root)).read()
    matches = [record for record in snapshot.records if record.identity.key == named["plan_id"]]
    return dict(matches[0].values) if len(matches) == 1 and not matches[0].ambiguous else None


def _write(vault_root: Path, action: str, values: Mapping[str, Any], *, _prepare=None, request_id=None, history_binding=None, _validate_inputs=None) -> dict[str, Any]:
    """The shared native Planning write facade; private preparation stays off the public schema."""
    from .collection_store import preview

    args = {key: value for key, value in values.items() if value is not None}
    _validate_arguments(action, {**dict.fromkeys(set().union(*_ACTION_FIELDS.values())), **args})
    internal = {"_prepare": _prepare, "hold": False} if _prepare is not None else {}
    if _validate_inputs is not None:
        internal["_validate_inputs"] = _validate_inputs
    if request_id is not None:
        internal["request_id"] = request_id
    selected, result = preview.dispatch(vault_root, "planning", action, {**args, **internal})
    if selected:
        return result
    args.pop("request_id", None)
    if action == "add":
        return planning.add(vault_root, **args, _prepare=_prepare, _validate_inputs=_validate_inputs)
    if action == "update":
        args.setdefault("changes", {})
        return planning.update(vault_root, **args, _prepare=_prepare, _history_binding=history_binding, _validate_inputs=_validate_inputs)
    if action == "triage":
        return planning.triage(vault_root, **args, _prepare=_prepare, _history_binding=history_binding, _validate_inputs=_validate_inputs)
    raise ValueError("native Planning write action is invalid")


def _validate_arguments(action: object, values: dict[str, Any]) -> None:
    if not isinstance(action, str) or action not in ACTIONS:
        _invalid_arguments()
    supplied = {name for name, value in values.items() if value is not None}
    missing = _REQUIRED_FIELDS[action] - supplied
    surplus = supplied - _ACTION_FIELDS[action]
    if missing or surplus:
        parts = []
        if surplus:
            parts.append(f"unexpected for {action}: " + ", ".join(sorted(surplus)))
            if takers := operation_entries.PLANS.takers_text(action, surplus):
                parts.append(takers)
        if missing:
            parts.append(f"missing for {action}: " + ", ".join(sorted(missing)))
        _invalid_arguments(
            "; ".join(parts),
            accepted=action_argument_contract(
                action, _ACTION_FIELDS[action], _REQUIRED_FIELDS[action]
            ),
        )
    if action == "query" and values["view"] is not None and supplied & _VIEW_SHAPING_FIELDS:
        offending = sorted(supplied & _VIEW_SHAPING_FIELDS)
        _invalid_arguments("view excludes shaping fields: " + ", ".join(offending))
    if action == "validate" and (
        (values["collection"] is None) == (values["manifest_path"] is None)
    ):
        _invalid_arguments("validate requires exactly one of: collection, manifest_path")
    if action == "update" and values["changes"] is None and values["body"] is None:
        _invalid_arguments("update requires at least one of: changes, body")
    if action == "query" and values["plan_id"] is not None and supplied - {"collection", "plan_id"}:
        _invalid_arguments("a query with plan_id reads that one item and its body, so it takes only collection; "
                           "remove " + ", ".join(sorted(supplied - {"collection", "plan_id"})))


def reference_refusal(arguments: Mapping[str, Any]) -> OpError | None:
    """What a save's spelling alone condemns: an edited item's id, or a plain add's collection.

    The commit resolves the collection first, so a call that also names a collection it refuses
    is refused here for its id, and for its collection once the id is right.
    """
    if arguments.get("item_id") is not None:
        return collection_refs.unbindable_row_refusal(arguments["item_id"], profile="planning")
    if arguments.get("action") != "add" or not isinstance(item := arguments.get("item"), Mapping):
        return None
    try:
        records._validate_why(arguments.get("why"))
        records._refuse_excluded_authored_names(item)
    except CollectionError:
        return None
    return collection_refs.unspellable_path_refusal(arguments.get("collection"))


def value_refusal(
    vault_root: Path, arguments: Mapping[str, Any], budget: request_budget.RequestBudget
) -> OpError | None:
    """The refusal that an add's `item`, an update's `changes` or a triage's `transition` gets from what the vault
    declares: its Planning values and the collection's declared fields. None where that is not certain.

    The busy intake raises it instead of queueing a save whose replay would refuse the same value
    (`commands.declared_refusal_before_queueing`, which also decides whether a queued save may change the
    declaration first). It takes no lock, never waits on the store thread, and reads within `budget`: the
    manifest and the Planning values. An update or a triage is refused only once its values are refused
    without the item it names and again with that item as the store holds it, read by its key at the caller's
    version (`row_binding.edited_row_values`): the commit finds that item before it judges a value, and a
    store's commit checks its version first too. A file-backed add checks Planning values and its
    parent rule. A file-backed update by `plan_id` is refused for a changed field that the plan does not declare or a
    required one it deletes (`planning.file_update_value_refusal`), and a file-backed add for a field that the plan
    does not declare (`planning.file_add_unknown_field_refusal`), where the snapshot checks run. Other file-backed
    saves queue for the manifest's own field rules and edit guards.
    A value's refusal is given only where the store route is open and it is the commit's first refusal. An add of a
    committed active item that names no parent and no area gets its kind's parent rule too
    (`planning.new_item_parent_refusal`).

    Where the snapshot checks run (`write_intake_kept.person_parts_on`), the save also gets the
    writer's own first refusal for an undeclared or missing required field, and an edit by `item_id`
    gets the binder's refusal of an item the snapshot does not hold or a version it shows changed; a
    bound item then has its values checked as the edit by plan id and guards it stands for.
    """
    from . import write_intake_kept
    from .collection_store import preview

    action = arguments.get("action")
    values = (
        arguments.get("item") if action == "add"
        else arguments.get("changes") if action == "update"
        else arguments.get("transition") if action == "triage"
        else None
    )
    collection = arguments.get("collection")
    if not isinstance(values, Mapping) or not values or type(collection) is not str:
        return None
    # Off on a Cloud cell until its gateway confirms the person's decision: a refusal keeps its input, and only that decision closes the kept row.
    snapshot_checks = write_intake_kept.person_parts_on()
    item_id = arguments.get("item_id")
    if item_id is not None and (not snapshot_checks or type(item_id) is not str):
        return None
    root = Path(vault_root)
    sent = values
    by_declaration = False

    def without_unfit(
        manifest: structured_collections.CollectionManifest, manifest_text: Callable[[], str],
    ) -> Mapping[str, Any]:
        """An add's item as the commit takes it (`_with_fitting_state`), so nothing that it leaves out refuses here."""
        return _fitting_item(root, manifest, values, arguments.get("body"), manifest_text)[0]

    def decide(
        selector: str, manifest: structured_collections.CollectionManifest,
    ) -> CollectionError | OpError | None:
        nonlocal by_declaration, values, arguments
        writer = preview.selected_writer(root, manifest)
        if snapshot_checks and action != "triage" and (refused := planning.deferral_refusal(manifest, values)):
            planning.require_planning_profile(manifest, action)
            by_declaration = True  # The plan's own fields decide it, before any check of the item (`_with_own_fields`).
            return refused
        if action != "triage" and any(values.get(day) is not None for day in (planning.WINDOW_END, planning.LAST_DAY)):
            # As the write does (`_with_own_fields`): each day goes where the plan reads it, and the rest judges that.
            planning.require_planning_profile(manifest, action)
            by_item = action == "update" and planning_days.item_decides(manifest, values)
            stored = _bound_edit(root, selector, writer, manifest, arguments) if by_item else None
            if by_item and stored is None:
                return None
            try:
                values, _ = planning_days.place(manifest, values, stored, _owners_day(root))
            except CollectionError as refused:
                by_declaration = not by_item
                return refused
            arguments = {**arguments, "item" if action == "add" else "changes": values}
        if writer is None:
            if (action not in {"add", "update"} or item_id is not None
                    or manifest.storage.strategy == structured_collections.SQLITE_STORAGE
                    or planning.fields_to_add(manifest, values)):
                return None
            if action == "update":
                # Undeclared and required fields are checked only where the snapshot checks run (see `snapshot_checks`).
                plan_id = arguments.get("plan_id")
                if not snapshot_checks or type(plan_id) is not str:
                    return None
                refused = planning.file_update_value_refusal(
                    root, manifest, plan_id=plan_id, changes=values, why=arguments.get("why"),
                    body=arguments.get("body"))
                by_declaration = refused is not None  # The changes and the manifest decide it, whatever else is open.
                return refused
            if planning.leaves_state_out(sent):
                values = without_unfit(manifest, lambda: records.manifest_text(root, manifest))
            refused = planning.file_add_value_refusal(
                root, manifest, values, why=arguments.get("why"), body=arguments.get("body"),
                plan_id=arguments.get("plan_id"),
            )
            if refused is not None or not snapshot_checks:
                return refused
            # Where the snapshot checks run, as for an update by plan id: the manifest and the names decide it.
            refused = planning.file_add_unknown_field_refusal(
                root, manifest, values, why=arguments.get("why"), body=arguments.get("body"),
                plan_id=arguments.get("plan_id"),
            )
            by_declaration = refused is not None
            return refused
        planning.require_planning_profile(manifest, action)
        if action == "add" and planning.leaves_state_out(sent):
            values = without_unfit(manifest, lambda: writer.manifest_text(manifest.collection_id)[1])
            arguments = {**arguments, "item": values}
        if added := planning.fields_to_add(manifest, values):
            # The write declares these fields before its row, so its values are judged under that manifest;
            # the writer's own check below would read them as undeclared.
            return _extended_refusal(root, writer, manifest, action, values, arguments, added)
        call = dict(arguments)
        del call["action"]
        call.pop("item_id", None)
        if item_id is not None:
            refused, bound = collection_refs.snapshot_row_refusal(
                root, selector, item_id, profile="planning")
            if refused is not None or bound is None:
                return refused
            call["plan_id"] = bound["item_key"]
            call["expected_item_version"] = bound["expected_item_version"]
            call["expected_container_hash"] = bound["expected_container_hash"]
        refusal = planning.supplied_value_refusal(root, manifest, values, adding=action == "add")
        if refusal is not None and action != "add":
            stored = _edited_item(writer, manifest, call)
            refusal = None if stored is None else planning.supplied_value_refusal(
                root, manifest, values, stored=stored)
        parent_rule = planning.new_item_parent_refusal(root, manifest, values) if refusal is None and action == "add" else None
        if refusal is None and parent_rule is None and not snapshot_checks:
            return None
        call["collection"] = selector
        first = preview.row_save_refusal(root, "planning", action, call, released_manifest=manifest)
        if parent_rule is not None and (
            first is None or (first.code, first.details) == (parent_rule.code, parent_rule.details)
        ):
            # The hierarchy rule comes after every refusal of the writer's own, so it stands only where none
            # came first; the snapshot's own refusal of the same rule is the same refusal.
            by_declaration = True
            return parent_rule
        if first is not None and snapshot_checks and first.code in records.DECLARATION_FIELD_CODES:
            by_declaration = first.code in records.DECLARED_NAME_CODES
            return first
        same = refusal is not None and first is not None and (
            (first.code, first.reason) == (refusal.code, refusal.reason))
        # A Planning value is judged by the declaration, except that an update may keep the value the item already
        # holds; a queued save cannot give the item a value that it would itself be refused for.
        by_declaration = same
        return refusal if same else None

    refusal = collection_refs.decide_on_declaration(
        root, collection, budget, profile="planning", decide=decide)
    if refusal is None or isinstance(refusal, OpError):
        return refusal
    code = _public_error_code(refusal)
    kind = collection_refs.DeclaredValueError if by_declaration else OpError
    # The direct call's remediation for the same refusal: its own, else the code's (`OpError` fills it in).
    answer = kind(code, _public_error_message(refusal, code), collection_remediation(refusal))
    answer.__cause__ = refusal  # as the direct call raises it, so the kept row reads the refused fields
    return answer


def _extended_refusal(
    root: Path, writer, manifest: structured_collections.CollectionManifest, action: str,
    values: Mapping[str, Any], arguments: Mapping[str, Any], added: planning.Addition,
) -> CollectionError | None:
    """The refusal that a save which adds Planning's own fields gets from its own values, or None where it is not certain.

    The replay runs `_with_own_fields`, which judges the item under the manifest with the fields declared and
    then declares them, so the same judgement here keeps a save from queueing only to be refused. An item named by
    `item_id`, an undeclared field the write cannot add or a manifest that cannot take the fields in place is the
    replay's to decide.
    """
    if arguments.get("item_id") is not None or _undeclared(manifest, values, added):
        return None
    try:
        planning.require_valid_window(values)
        _, text = writer.manifest_text(manifest.collection_id)
        _, revised = _declared(root, manifest, text, added)
        stored = _edited_item(writer, manifest, arguments) if action == "update" else None
        planning.require_valid_item(root, revised, action, values, stored=stored)
    except _LayoutRefused:
        return None
    except CollectionError as refused:
        return refused
    return None


def _bound_edit(
    root: Path, selector: str, writer, manifest: structured_collections.CollectionManifest, arguments: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """`_edited_item` of an update by `item_id` too; None for a file, or where the item cannot be read at its version."""
    if writer is None:
        return None
    if (item_id := arguments.get("item_id")) is not None:
        _, bound = collection_refs.snapshot_row_refusal(root, selector, item_id, profile="planning")
        if bound is None:
            return None
        arguments = {"plan_id": bound["item_key"], **{name: bound[name] for name in (
            "expected_item_version", "expected_container_hash")}}
    return _edited_item(writer, manifest, arguments)


def _edited_item(
    writer, manifest: structured_collections.CollectionManifest, arguments: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """The values of the item that an update or a triage names by its plan id and both guards, where the store that
    owns the collection reads it by its key at that version; None otherwise.

    An edit by `item_id` reaches here as the plan id and guards that the served snapshot's binder
    gave it (`value_refusal`)."""
    from .collection_store import row_binding

    plan_id, version, container = (
        arguments.get(name) for name in ("plan_id", "expected_item_version", "expected_container_hash"))
    if not all(type(value) is str for value in (plan_id, version, container)):
        return None
    return row_binding.edited_row_values(
        writer, manifest, item_key=plan_id, expected_item_version=version, expected_container_hash=container)


def refuse_arguments(detail: str) -> Never:
    """Raise this command's own argument refusal with `detail` as its explanation."""
    _invalid_arguments(detail)


def _invalid_arguments(detail: str | None = None, *, accepted: str | None = None) -> Never:
    message = "arguments do not match the selected Planning action"
    if detail:
        message = f"{message}: {detail}"
    # The accepted-argument list is help, not the refusal itself: drop it
    # rather than exceed the Planning message cap.
    if accepted and len(f"{message}; {accepted}".encode()) <= structured_collections.REFUSAL_MESSAGE_MAX_BYTES:
        message = f"{message}; {accepted}"
    raise OpError("INVALID_PLAN_ARGUMENTS", message)


def _public_error_code(error: CollectionError) -> str:
    if error.code == "RECORD_NOT_FOUND":
        return "PLAN_NOT_FOUND"
    if error.code == "AMBIGUOUS_RECORD":
        return "AMBIGUOUS_PLAN"
    if error.code == "RECORD_ID_CONFLICT":
        return "PLAN_ID_CONFLICT"
    if error.code == "STALE_RECORD":
        return "STALE_PLAN_ITEM" if "item" in error.reason else "STALE_PLAN_CONTAINER"
    if error.code == "INVALID_RECORD_CONTINUATION":
        return "INVALID_PLAN_CONTINUATION"
    if error.code == "STALE_RECORD_SNAPSHOT":
        return "STALE_PLAN_SNAPSHOT"
    if error.code == "RECORD_RESPONSE_TOO_LARGE":
        return "PLAN_RESPONSE_TOO_LARGE"
    return error.code


def _public_error_message(error: CollectionError, code: str) -> str:
    if code == "INVALID_PLAN_RELATION":
        return planning.relation_refusal_message(error)[:512]
    return error.reason[:512] or "Planning request could not be completed"
