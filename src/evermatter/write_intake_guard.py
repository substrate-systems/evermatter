"""The version a kept edit was refused on, and the redeem that holds it to that version.

OpenSpec keep-every-write-attempt, design decision 11. A kept `update` records the guard values
that its call sent or bound, and, for a call that named its row by a key alone, the version that
one read of its row finds (`recorded`). Its redeem resolves the merged call's row (`hold`):

- On the same row it writes the recorded guard into the leaf call, so the leaf's own guard runs
  inside the commit, and it refuses overrides that state another version of that row.
- Where the keep could not read the row, the redeem reads its target key then, and holds the
  edit to the version that the call states: the one the kept call stated, else the row id that
  the agent filled in. The leaf's guard checks it inside the commit.
- Where the keep could not read another kind of target, such as a page, the redeem reads it then and
  holds the edit only to a version that the kept call stated (`bound_recorded`). A version found now
  proves nothing, because the target can have changed after the keep.
- On another row it is a new edit of that row, and the kept row stays.
- A row that changed since it was kept, or whose version neither the keep nor the merged call
  states, gets its current values instead of a write (`changed`).

Every guard path, its reading and what it replaces come from the operation entry's `guard`
(`operation_entries.GuardPath`), so no command has a branch of its own here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from . import collection_refs, operation_entries, page_ids, structured_collections
from .cli_ops import OpError

log = logging.getLogger(__name__)
CHANGED_CODE = "KEPT_SAVE_TARGET_CHANGED"


def supports(custody: operation_entries.Custody | None) -> bool:
    """Whether this operation has an implemented guard binder."""
    return custody is not None and (
        custody.binding is not None or custody.profile is not None and any(
            guard.reading == "item_ref" for guard in custody.guard
        )
    )


def same_edit(original: operation_entries.Custody | None, merged: operation_entries.Custody | None) -> bool:
    """Whether a redeem's merged call edits what its kept call edited, under the same guard.

    The argument that carries the new values may differ: a status move and a field change of one
    plan item are both edits of that row, held to the same version. The argument that removes fields
    may not: a record retraction has none, and it takes back the row that a kept update changes.
    """
    if original is None or merged is None:
        return original is merged
    return replace(original, values=None) == replace(merged, values=None)


def _name(guard: operation_entries.GuardPath) -> str:
    return ".".join(guard.path)


def _versioned(value: str, profile: str | None) -> str:
    """A stated version as the versioned row id: JSON text of a key and version reads as that id."""
    return collection_refs.row_reference(value, profile=profile) if profile else value


def recorded(vault_root: Any, custody: operation_entries.Custody,
             leaf: Mapping[str, Any]) -> dict[str, Any] | None:
    """The guard values that a kept `update` is held to; None where it stated and found none.

    A value the call sent is recorded as sent; a versioned id or its JSON text as the versioned id.
    A call that named its row by a key alone stated no version, so the version one read of its row
    finds is recorded, only to check the redeem's overrides. Raises where that read fails.
    """
    if custody.profile is None or not supports(custody):
        return None
    values = _stated(custody, leaf)
    if values or not custody.names_row_by_key_alone(leaf):
        return values
    current = _current(vault_root, custody, leaf, ())
    item_ref = next(guard for guard in custody.guard if guard.reading == "item_ref")
    return {_name(item_ref): current.id} if current is not None else None


def _stated(custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> dict[str, Any] | None:
    """The guard values that a call to a collection row states itself, with no read; None where it states none."""
    values: dict[str, Any] = {}
    for guard in custody.guard:
        value = operation_entries._value_at(leaf, guard.path)  # noqa: SLF001
        if value is None:
            continue
        if guard.reading == "item_ref":
            if operation_entries._states_version(value):  # noqa: SLF001 - a key states none
                return {_name(guard): _versioned(value, custody.profile)}
            continue
        values[_name(guard)] = value
    return values or None


@dataclass(frozen=True, slots=True)
class Current:
    """A row as its caller may read it now: its versioned id and the fields a kept save sets."""

    id: str
    values: dict[str, Any]
    #: The fields that the read decision withheld from this caller, named with no value.
    withheld: list[str]


def _current(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
             fields: tuple[str, ...]) -> Current | None:
    """One read of the row that `leaf` names, by the profile's own query; None where it is absent.

    If the field projection is refused, ask for the readable projection and keep only the fields
    requested. The query handles field and row permissions before returning any values.
    """
    from . import write_intake_target

    if custody.profile is None:
        return None
    try:
        row = write_intake_target.find_row(vault_root, custody, leaf,
                                           [collection_refs.ITEM_VERSION_COLUMN, *fields])
    except structured_collections.CollectionError as error:
        if not fields or error.code != "INVALID_RECORD_QUERY_FIELD":
            raise
        row = write_intake_target.find_row(vault_root, custody, leaf, None)
    if row is None:
        return None
    item_id = collection_refs.row_id(custody.profile, row)
    if item_id is None:
        raise OpError("ITEM_SCAN_INCOMPLETE", "Evermatter could not read the target row's version.")
    values = {field: row[field] for field in fields if field in row}
    return Current(item_id, values, [field for field in fields if field not in row])


def _fields(custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> tuple[str, ...]:
    """The fields that the save sets, which its changed reply shows."""
    sent = leaf.get(custody.values) if custody.values else None
    return tuple(str(field) for field in sent) if isinstance(sent, Mapping) else ()


class TargetChanged(OpError):
    """A redeem's row changed after it was kept: it shows the current values and writes nothing."""


def changed(vault_root: Any, kept: Kept, current: Current | None, *, unverified: bool = False) -> TargetChanged:
    """The redeem's reply when its row changed after it was kept.

    It replaces the leaf's own stale refusal, so it carries no retry with the current id: a redeem
    with that id states another version, which is refused the same way. The current values ride
    with the kept reference, where every surface's reply carries them.
    """
    from . import write_intake_carried, write_intake_kept, write_intake_settle
    from .governance.egress import postfilter_error

    values = current.values if current is not None else {}
    withheld = current.withheld if current is not None else []
    availability = "Its current values are below." if current else "Current values are unavailable."
    reason = (
        "Evermatter could not verify the version or target of this kept save."
        if unverified else f"{kept.title or 'The row'} changed after this save was kept. {availability}"
    )
    error = TargetChanged(
        "KEPT_SAVE_TARGET_UNVERIFIED" if unverified else CHANGED_CODE,
        f"{reason} Send a new edit with the values you still want.",
        "Send a new edit with the values you still want.",
        details={"committed": False, "current_values": values},
    )
    # The standard error filter scans details. Release only exact values in the kept attachment.
    postfilter_error("triage_memory", error, vault_root)
    released = error.details.pop("current_values")
    visible = {field: value for field, value in values.items()
               if isinstance(released, Mapping) and field in released and released[field] == value}
    error.kept = {  # type: ignore[attr-defined]
        "ref": kept.ref,
        "current_values": visible,
        "withheld_fields": [*withheld, *(field for field in values if field not in visible)],
    }
    # A later save supersedes an open row by the target that its keep recorded, once: a row kept with no
    # target, or one already superseded, is replaced by no new edit. A row leaves only with its whole change
    # (`write_intake_carried`), and a new edit in another place is another change.
    # A row that a new edit can leave open says how it closes instead; a superseded one is not listed.
    replaceable = kept.target is not None and None not in kept.target and not kept.superseded
    placed = replaceable and write_intake_carried.finds_its_place(kept.original)
    # A Cloud cell takes no dismissal until its gateway can confirm one.
    dismissible = write_intake_kept.person_parts_on()
    fate = ["This save stays kept; its reference is in `kept`."]
    if replaceable:
        fate.append("A new edit that makes the same change for the same reason replaces it.")
    elif not kept.superseded:
        fate.append(write_intake_settle.left_open(kept.ref, dismissible=dismissible))
    if placed:
        fate.append(f"A new edit in another place leaves this one listed{': dismiss it then' if dismissible else ''}.")
    error.kept_fate = " ".join(fate)  # type: ignore[attr-defined]
    error.kept_diagnostics = {  # type: ignore[attr-defined]
        "kept_state": "kept", "attempts": kept.attempts,
    }
    return error


@dataclass(frozen=True, slots=True)
class Kept:
    """The kept row's identity, target and recorded guard."""

    ref: str
    title: str | None
    attempts: int
    #: The row's target key as it was kept (`write_intake_target.Key`), or None.
    target: tuple[str | None, str | None] | None
    #: The recorded guard values (`recorded`), or None where none was recorded.
    guard: Mapping[str, Any] | None
    #: The refused call's leaf fields, before the redeem's overrides.
    original: Mapping[str, Any]
    #: A later save replaced the row.
    superseded: bool
    #: A later save wrote the row's target after it was kept, whether or not it replaced the row.
    written_since: bool


@dataclass(frozen=True, slots=True)
class Held:
    """The leaf call a redeem dispatches, and whether it edits the kept row's own row."""

    leaf: dict[str, Any]
    same_row: bool
    #: The versioned id that the recorded guard holds the redeem to, read again after a refusal.
    holds: str | None = None


def hold(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
         kept: Kept) -> Held:
    """Hold a redeem's merged leaf call to the version its row was kept on.

    Raises the changed reply where the merged call states another version of the same row, or
    where neither the keep nor the merged call states a version. Reads the row only for those
    replies.
    """
    from . import write_intake_target

    if custody.binding == "relation_review":
        return _hold_relation(vault_root, custody, leaf, kept)
    if custody.binding is not None:
        return _hold_bound(vault_root, custody, leaf, kept)
    unread = kept.target is None or None in kept.target
    # A key is stable, so the kept call's key read now is the key it was kept on: only a version
    # read after the reply could hold the redeem to a version that the save never meant.
    kept_target = write_intake_target.key(vault_root, custody, kept.original) if unread else kept.target
    target = write_intake_target.key(vault_root, custody, leaf)
    # A kept target that is unreadable now too cannot tell the same row from another one.
    if kept_target is None or target is None or target[1] is None:
        raise changed(vault_root, kept, None, unverified=unread)
    # The leaf reads the same collection even if a title or a path is rebound before dispatch.
    leaf = {**leaf, "collection": target[0]}
    # A keep that named no row still recorded its collection: a row of another collection is another row.
    if target[0] != kept_target[0] or (None not in kept_target and target != kept_target):
        # Another row: a new edit of it, under the version or guards that the merged call states.
        return Held(leaf, False)
    # A version that the kept call stated needs no read, so a keep that could not read its row
    # still holds the redeem to it.
    guards = kept.guard or _stated(custody, kept.original) or {}
    if not guards:
        # The keep recorded no version, so the merged call's own row id or guards hold the edit,
        # as they hold a direct one: the leaf refuses a changed row inside the commit. A row that a
        # later save wrote has changed since, and no version shows which values came after the keep.
        stated = None if kept.written_since else _stated(custody, leaf)
        if stated is None:
            raise changed(vault_root, kept, _current(vault_root, custody, leaf, _fields(custody, kept.original)),
                          unverified=True)
        holds = next((stated.get(_name(g)) for g in custody.guard if g.reading == "item_ref"), None)
        return Held(_named_by_id(custody, leaf), True, holds)
    if _states_another_version(custody, leaf, guards):
        fields = _fields(custody, kept.original)
        raise changed(vault_root, kept, _current(vault_root, custody, leaf, fields))
    holds = next((guards.get(_name(g)) for g in custody.guard if g.reading == "item_ref"), None)
    if custody.names_row_by_key_alone(kept.original):
        # A key states no version, so none is written: a merged call with no row id meets the
        # key refusal again. A row id that it states replaces the key beside it.
        return Held(_named_by_id(custody, leaf), True, holds)
    return Held(_written(custody, leaf, guards), True, holds)


def bound_recorded(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
                   *, stated_only: bool) -> tuple[tuple[str, str] | None, dict[str, Any] | None]:
    """The target of a call and its guard values: the ones that the call states, else the snapshot that the binder used.

    `stated_only` leaves the snapshot out, for a read made after the target can have changed.
    """
    from . import write_intake_bound_target

    target = write_intake_bound_target.resolve(vault_root, custody, leaf)
    if target is None:
        return None, None
    observed = write_intake_bound_target.seen_hash(vault_root, target.key[0])
    known_hash = observed or (None if stated_only else target.content_hash)
    guards = {}
    for spec in custody.guard:
        value = operation_entries._value_at(leaf, spec.path)  # noqa: SLF001
        if spec.reading == "checked":
            value = known_hash
        elif spec.reading == "content_hash":
            if value is None:
                value = known_hash
            elif page_ids.is_page_id(value):
                # The id states a version itself, so any later read of the page can prove it.
                read = known_hash or target.content_hash
                value = read if read and page_ids.guard_matches(value, read) else None
        elif value is None and _name(spec) == "expected_fingerprint" and target.unit is not None and (
            # A page with the stated hash still holds the unit that the call meant.
            not stated_only or target.content_hash is not None and guards.get("expected_hash") == target.content_hash
        ):
            value = target.unit.fingerprint
        if value is not None:
            guards[_name(spec)] = value
    return target.key, guards or None


def page_recorded(vault_root: Any, leaf: Mapping[str, Any], page: Any, *, dead_claim: bool) -> dict[str, Any] | None:
    """The guard of an edit whose statement its `page` does not hold: the version of that page alone.

    Its redeem names another statement (`_hold_bound`), which may be written only on the page that the save was kept on.
    """
    from . import write_intake_bound_target

    stated = leaf.get("expected_hash")
    seen = write_intake_bound_target.seen_hash(vault_root, page.key[0]) or (None if dead_claim else page.content_hash)
    if stated is not None and not (seen and page_ids.guard_matches(stated, seen)):
        return None
    return {"expected_hash": seen} if seen else None


def _hold_bound(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any], kept: Kept) -> Held:
    """Compare a resolved target and hold the original values through the writer's guards."""
    from . import cli_ops, observe_memory, write_intake_bound_target

    try:
        target = write_intake_bound_target.resolve(vault_root, custody, leaf)
    except Exception as error:  # noqa: BLE001 - a failed read gives no authority or version for dispatch
        log.debug("a kept save's target could not be verified", exc_info=True)
        if cli_ops.leaf_contract_code(error) in ("STALE_UNIT_REFERENCE", "SOURCE_CORRECTION_STALE"):
            raise changed(vault_root, kept, None) from None
        if isinstance(error, observe_memory.ObserveMemoryError) and _page_stands(vault_root, leaf, kept):
            # The page still holds no such statement, so the refusal offers the same redeem with another one.
            raise error.leaf_error() from error
        raise changed(vault_root, kept, None, unverified=True) from None
    kept_target, guards = _bound_as_kept(vault_root, custody, kept)
    if target is None or kept_target is None or not guards:
        raise changed(vault_root, kept, _bound_current(target, kept.original), unverified=True)
    if any((spec.required or spec.reading in ("checked", "content_hash")) and _name(spec) not in guards
           for spec in custody.guard):
        raise changed(vault_root, kept, _bound_current(target, kept.original), unverified=True)
    # A save whose statement was not on its page (`page_recorded`) is corrected by the redeem that names one there.
    corrected = custody.binding == "observation" and kept.target == (target.key[0], "") and target.unit is not None
    if target.key != kept_target and not corrected:
        if custody.target_values(leaf) == custody.target_values(kept.original):
            raise changed(vault_root, kept, None)
        return Held(target.leaf, False)
    stated = {name: value for name, value in leaf.items() if name != "expected_fingerprint"} if corrected else leaf
    if _states_another_version(custody, stated, guards, bound=True) or any(
        spec.reading in ("checked", "content_hash") and target.content_hash != guards[_name(spec)]
        for spec in custody.guard
    ) or target.unit is not None and not corrected and guards.get("expected_fingerprint") != target.unit.fingerprint:
        raise changed(vault_root, kept, _bound_current(target, kept.original))
    return Held(_written(custody, target.leaf, guards), True)


def _page_stands(vault_root: Any, leaf: Mapping[str, Any], kept: Kept) -> bool:
    """Whether the page of a save whose statement was not found (`page_recorded`) has the version that it was kept on."""
    from . import write_intake_bound_target

    page = write_intake_bound_target.named_page(vault_root, leaf.get("path"))
    return page is not None and page.key == kept.target and page.content_hash == (kept.guard or {}).get("expected_hash")


def _bound_as_kept(vault_root: Any, custody: operation_entries.Custody,
                   kept: Kept) -> tuple[tuple[str | None, str | None] | None, Mapping[str, Any]]:
    """The kept call's target and guards: as the keep recorded them, else the version that the call states, read now."""
    recorded_target = None if kept.target is None or None in kept.target else kept.target
    if recorded_target is not None and kept.guard:
        return recorded_target, kept.guard
    try:
        found, stated = bound_recorded(vault_root, custody, kept.original, stated_only=True)
    except Exception:  # noqa: BLE001 - a target that is unreadable now too proves no version
        log.debug("a kept save's own target could not be read again", exc_info=True)
        return recorded_target, {}
    return recorded_target or found, stated or {}


def _bound_current(target: Any, leaf: Mapping[str, Any]) -> Current | None:
    """The observation fields a caller set, from the exact unit read that proved their target."""
    from . import observe_memory

    if target is None or target.unit is None:
        return None
    unit = target.unit
    fields = observe_memory._REQUEST_ARGUMENTS  # noqa: SLF001 - the editable observation fields
    projection = unit.to_dict()
    values = {name: projection[name] for name in fields if leaf.get(name) is not None and name in projection}
    return Current(str(unit.unit_ref), values, [])


def _hold_relation(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any], kept: Kept) -> Held:
    """Hold same-item acceptance to the review fingerprint and page bytes recorded with it."""
    from . import cli_ops, write_intake_relation, write_intake_target

    proof = write_intake_relation.binding(kept.guard or {})
    if proof is None or write_intake_target.key(vault_root, custody, leaf, proof) != kept.target:
        raise changed(vault_root, kept, None, unverified=True)
    try:
        target = write_intake_relation.resolve(vault_root, leaf, proof)
    except (ValueError, OpError) as error:
        code = cli_ops.leaf_contract_code(error)
        if code in ("STALE_ITEM", "ITEM_NOT_FOUND", "REVIEW_REFRESH_REQUIRED",
                    "REVIEW_QUEUES_WARMING"):
            raise changed(vault_root, kept, None, unverified=True) from None
        raise
    if target is None:
        raise changed(vault_root, kept, None, unverified=True)
    if write_intake_target.key(vault_root, custody, leaf, target) == kept.target:
        if not write_intake_relation.matches(leaf, target, proof):
            raise changed(vault_root, kept, None)
        explicit = {**leaf, "ref": proof["ref"], "path": proof["path"]}
        return Held(_written(custody, explicit, proof), True, proof["expected_hash"])
    # A different item uses the guard it supplied. Keep the original row open.
    if leaf.get("item_id") is not None and any(
        leaf.get(name) is not None for name in ("ref", "expected_hash", "expected_fingerprint")
    ):
        raise OpError("INVALID_MODE", "A review item ID replaces the explicit ref and version guards.")
    bound = write_intake_relation.binding(target)
    if bound is None:
        raise changed(vault_root, kept, None, unverified=True)
    explicit = {**leaf, "ref": bound["ref"], "path": bound["path"]}
    return Held(_written(custody, explicit, bound), False)


def _named_by_id(custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> dict[str, Any]:
    """`leaf` without the arguments that a stated row id replaces, as a direct call is sent."""
    named = _copy(leaf)
    for guard in custody.guard:
        value = operation_entries._value_at(leaf, guard.path)  # noqa: SLF001
        if guard.reading == "item_ref" and operation_entries._states_version(value):  # noqa: SLF001
            for replaced in guard.replaces:
                _remove(named, (*guard.path[:-1], replaced))
    return named


def _states_another_version(custody: operation_entries.Custody, leaf: Mapping[str, Any],
                            guards: Mapping[str, Any], *, bound: bool = False) -> bool:
    """Whether the merged call states a version of its row other than the recorded one.

    On the `bound` path, an `item_ref` guard that the recorded guards lack is skipped: a row that an earlier release
    kept, or one whose call named its unit by reference, recorded no unit id, and the recorded page hash already
    refuses every change that a unit id would refuse. The collection path keeps the strict comparison, where a
    missing `item_ref` guard means that the call stated its version by `as_sent` guards.
    """
    for guard in custody.guard:
        if guard.reading == "checked":
            continue  # The field is a locator. Its version is compared separately.
        name = _name(guard)
        value = operation_entries._value_at(leaf, guard.path)  # noqa: SLF001
        if value is None:
            continue
        if guard.reading == "item_ref":
            if not operation_entries._states_version(value):  # noqa: SLF001 - a key states none
                continue
            if bound and name not in guards:
                continue
            value = _versioned(value, custody.profile)
        if guard.reading == "content_hash" and page_ids.is_page_id(value) and isinstance(guards.get(name), str):
            try:
                if page_ids.guard_matches(value, guards[name]):
                    continue
            except ValueError:
                return True
        if name not in guards or value != guards[name]:
            return True
    return False


def _written(custody: operation_entries.Custody, leaf: Mapping[str, Any],
             guards: Mapping[str, Any]) -> dict[str, Any]:
    """`leaf` with the recorded guard written into its declared paths.

    The recorded explicit guards win over a row id: a leaf refuses an id beside them, and they
    hold the same version. Each written path removes the arguments that it replaces.
    """
    written = _copy(leaf)
    explicit = [g for g in custody.guard if g.reading not in ("item_ref", "checked") and _name(g) in guards]
    item_refs = [g for g in custody.guard if g.reading == "item_ref" and _name(g) in guards]
    chosen = explicit or item_refs
    if explicit:
        for guard in custody.guard:
            if guard.reading == "item_ref":
                _remove(written, guard.path)
    for guard in chosen:
        for replaced in guard.replaces:
            _remove(written, (*guard.path[:-1], replaced))
        _put(written, guard.path, guards[_name(guard)])
    return written


def _copy(value: Mapping[str, Any]) -> dict[str, Any]:
    return {key: _copy(item) if isinstance(item, Mapping) else item for key, item in value.items()}


def _parent(arguments: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any] | None:
    for part in path[:-1]:
        child = arguments.get(part)
        if not isinstance(child, dict):
            return None
        arguments = child
    return arguments


def _remove(arguments: dict[str, Any], path: tuple[str, ...]) -> None:
    parent = _parent(arguments, path)
    if parent is not None:
        parent.pop(path[-1], None)


def _put(arguments: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    parent = _parent(arguments, path)
    if parent is not None:
        parent[path[-1]] = value


def has_changed(vault_root: Any, custody: operation_entries.Custody, held: Held, kept: Kept,
                error: Exception) -> TargetChanged | None:
    """After a refused same-row redeem, the changed reply when its row has another version now."""
    if custody.binding == "relation_review":
        from .cli_ops import leaf_contract_code

        if leaf_contract_code(error) in ("STALE_EDIT", "REVIEW_ITEM_CHANGED"):
            return changed(vault_root, kept, None)
        return None
    if custody.binding is not None:
        from .cli_ops import leaf_contract_code

        if leaf_contract_code(error) in (
            "STALE_EDIT", "STALE_PARENT_HASH", "STALE_PAGE_REVISION", "STALE_UNIT_REFERENCE", "STALE_SUPERSEDE",
            "STALE_RECORD", "STALE_RECORD_SNAPSHOT", "SOURCE_CORRECTION_STALE",
        ):
            return changed(vault_root, kept, None)
        return None
    code = getattr(error, "code", None)
    # These are the row binder and record writer's stale codes. Busy and authority refusals stand.
    if held.holds is None or code not in (collection_refs.ROW_STALE, "STALE_RECORD"):
        return None
    try:
        current = _current(vault_root, custody, held.leaf, _fields(custody, kept.original))
    except Exception:  # noqa: BLE001 - a failed read cannot reveal any current values
        log.debug("a stale redeem could not read the target", exc_info=True)
        current = None
    if code == collection_refs.ROW_STALE or (current is not None and current.id != held.holds):
        return changed(vault_root, kept, current)
    return None
