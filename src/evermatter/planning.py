"""Planning semantics over the shared structured-collection substrate."""

from __future__ import annotations

import datetime as dt
import itertools
import json
import re
import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Never

import yaml

from . import (
    bounded_yaml,
    collection_refs,
    context_refs,
    memory_refs,
    query_compat,
    query_data,
    record_formats,
    record_governance,
    records,
    request_budget,
    state_paths,
    vault,
)
from . import structured_collections as collections
from .collection_store import ownership
from .collection_store.preview import QUERY_RECEIPT_BOUNDARY
from .governance import egress
from .kbdir import managed_join
from .planning_values import PlanningValues, Unavailable
from .structured_collections import CollectionError, parse_plan_ref

_LIFECYCLES = frozenset({"active", "archived"})
#: The eight core fields every Planning item schema declares, as their manifest specs: `title` is
#: required and each is `type: string`. The vault's Planning values registry governs the values of
#: all but `title` and `lifecycle`, whose `_LIFECYCLES` set is fixed. The scaffold, its summary list
#: and the profile check read this one definition.
# nosemgrep: ep-word-set -- The Planning core-field contract, shared by the scaffold and the check.
PLANNING_CORE_FIELDS: Mapping[str, Mapping[str, Any]] = {
    "title": {"type": "string", "required": True},
    "kind": {"type": "string"},
    "status": {"type": "string"},
    "lifecycle": {"type": "string"},
    "priority": {"type": "string"},
    "commitment": {"type": "string"},
    "horizon": {"type": "string"},
    "health": {"type": "string"},
}
#: The roles a progress-evidence descriptor may carry; `plan_progress.ROLES` is this tuple.
EVIDENCE_ROLES = ("progress", "completion")
_RELATION_REFUSAL = "Planning relationship is not available"
_EXECUTION_KIND = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")
_AREA_FORBIDDEN = frozenset({"status", "priority", "commitment", "horizon", "area", "parent"})
#: The fields the narrow `triage` transition may change; plan_memory's triage action fixes them.
# nosemgrep: ep-word-set -- The plan_memory triage action accepts exactly these fields.
TRIAGE_FIELDS = frozenset({"kind", "status", "priority", "commitment", "horizon", "area", "parent"})
#: Planning's own window fields: when an item is meant to happen. The agenda dates a plan by them unless its
#: manifest declares `dated` (`default_dated`), and a write that sets either adds both (`plan_memory`).
WINDOW_START = "window_start"
WINDOW_END = "window_end"
WINDOW_FIELDS = (WINDOW_START, WINDOW_END)
#: Planning's own field for the last day of a thing that ends, beside `window_end` as the day to act by. A write that
#: sets it on a plan whose `dated` names no due day adds it and names it there (`planning_days` places both days).
LAST_DAY = "last_day"
#: Planning's own deferral fields: the day until which the person put an item off, and their words for it. A write that
#: puts an item off adds them to a plan whose `follow_up` names no such day (`plan_memory`), with the owner field that
#: every `follow_up` needs. That field holds no value, so it says of no item whose it is.
DEFERRED_UNTIL = "deferred_until"
DEFERRAL_NOTE = "deferral_note"
OWNER = "owner"
#: Each is a role of `follow_up` of the same name, with the type that the field gets.
_DEFERRAL_FIELDS = {OWNER: "string", DEFERRED_UNTIL: "date", DEFERRAL_NOTE: "string"}
#: The fields that every plan item carries and the agenda reads: its status, its title and its commitment.
STATUS_FIELD = "status"
TITLE_FIELD = "title"
COMMITMENT_FIELD = "commitment"
_OPTIONAL = frozenset(
    {
        "health",
        WINDOW_START,
        WINDOW_END,
        "area",
        "parent",
        "progress_evidence",
        "execution",
        "tags",
        "motivation",
        "results",
    }
)
#: Planning bounds `results` at 16 as it bounds `motivation`, so one item cannot carry an unbounded link list.
_MAX_RESULTS = 16
#: The refusal of a value that only vault Planning values this caller cannot read could define.
_VALUES_UNAVAILABLE = "PLANNING_VALUES_UNAVAILABLE"


def default_dated(schema: collections.ItemSchema) -> collections.DatedDeclaration | None:
    """The dates a plan declares by default: its window start, and its window end when its schema has one."""
    if WINDOW_START not in schema.fields:
        return None
    return collections.DatedDeclaration(
        starts=WINDOW_START, ends=WINDOW_END if WINDOW_END in schema.fields else None
    )


#: What an add with a day may leave out (`without_unfit_state`), the value that says least about the promise first: of
#: two equally small sets, the one that comes first in this order goes.
_STATE_FIELDS = ("horizon", STATUS_FIELD, COMMITMENT_FIELD)
_STARTS_AS_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

#: The type of both window fields and of the last day, in a plan that gains them. `_date` reads the window as dates.
WINDOW_FIELD_TYPE = "date"


@dataclass(frozen=True, slots=True)
class Addition:
    """What a write adds to a plan that lacks it: Planning's own fields with their types, and the roles of
    `follow_up` and of `dated` that name such fields."""

    fields: Mapping[str, str]
    follow_up: Mapping[str, str]
    dated: Mapping[str, str]

    def __bool__(self) -> bool:
        return bool(self.fields or self.follow_up or self.dated)

    def missing(self) -> str:
        """What the plan lacks, for a refusal that cannot add it."""
        return " and no ".join(self.fields or [what for what, roles in (
            ("deferral field in follow_up", self.follow_up), ("due day in dated", self.dated)) if roles])

    def remedy(self) -> str:
        """The revision that gives the plan what it lacks."""
        parts = [f"{name} as a {kind} field" for name, kind in self.fields.items()]
        parts += [f"{key}: {{{', '.join(f'{role}: {name}' for role, name in roles.items())}}}"
                  for key, roles in ((collections.FOLLOW_UP_KEY, self.follow_up), (collections.DATED_KEY, self.dated))
                  if roles]
        return "add " + " and ".join(parts)


def fields_to_add(manifest: collections.CollectionManifest, supplied: Mapping[str, Any]) -> Addition:
    """What a write adds to its plan: both window fields when it sets either, the field for the last day when it sets
    that and the plan names no due day, and the deferral when it puts an item off.

    These fields are fixed and optional in Planning, so adding them is purely additive; any other undeclared field stays
    refused. A value that is None clears a field, so it sets nothing.
    """
    declared = manifest.schema.fields
    fields: dict[str, str] = {}
    if any(supplied.get(name) is not None for name in WINDOW_FIELDS):
        fields.update(dict.fromkeys((name for name in WINDOW_FIELDS if name not in declared), WINDOW_FIELD_TYPE))
    dated = {}
    if supplied.get(LAST_DAY) is not None and manifest.dated_refusal is None and (
            manifest.dated is None or manifest.dated.due is None):
        if LAST_DAY not in declared:
            fields[LAST_DAY] = WINDOW_FIELD_TYPE
        if LAST_DAY not in declared or declared[LAST_DAY].type in collections.FOLLOW_UP_ROLE_TYPES[DEFERRED_UNTIL]:
            dated = {"due": LAST_DAY}
    roles = _deferral_to_declare(manifest) if supplied.get(DEFERRED_UNTIL) is not None else {}
    fields.update((name, _DEFERRAL_FIELDS[name]) for name in roles if name not in declared)
    return Addition(fields, roles, dated)


def sets_an_own_field(supplied: Mapping[str, Any]) -> bool:
    """Whether a write sets a field that `fields_to_add` may add, so that no other write reads the manifest for it."""
    return any(supplied.get(name) is not None for name in (*WINDOW_FIELDS, LAST_DAY, DEFERRED_UNTIL))


def sets_a_day(supplied: Mapping[str, Any]) -> bool:
    """Whether a write sets a day that its reply may have to name: Planning's own, or one in a field of the plan's."""
    return sets_an_own_field(supplied) or any(_calendar_day(value) is not None for value in supplied.values())


def _deferral_to_declare(manifest: collections.CollectionManifest) -> dict[str, str]:
    """The roles that a plan's `follow_up` lacks for a put-off, each with the field of the same name.

    A plan that names its own field for the day keeps it. Nothing is declared over an invalid `follow_up`, or where a
    field of one of these names has another type: only the person can say what that one means.
    """
    follow_up, fields = manifest.follow_up, manifest.schema.fields
    if manifest.follow_up_refusal is not None or (follow_up is not None and follow_up.deferred_until):
        return {}
    roles = [name for name in _DEFERRAL_FIELDS if name != OWNER or follow_up is None]
    fits = [name for name in roles
            if name not in fields or fields[name].type in collections.FOLLOW_UP_ROLE_TYPES[name]]
    return {name: name for name in fits} if {*roles} - {*fits} <= {DEFERRAL_NOTE} else {}


def deferral_refusal(manifest: collections.CollectionManifest, supplied: Mapping[str, Any]) -> CollectionError | None:
    """The refusal of a put-off in a field that the plan does not declare and `fields_to_add` does not add, or None.

    The plain refusal of an undeclared field would not say that the plan has its own field for the day, or what stands
    in the way of a new one. A write with another undeclared field gets that plain one.
    """
    undeclared = supplied.keys() - manifest.schema.fields.keys()
    if (supplied.get(DEFERRED_UNTIL) is None or DEFERRED_UNTIL not in undeclared
            or undeclared - {DEFERRED_UNTIL, DEFERRAL_NOTE} or _deferral_to_declare(manifest)):
        return None
    follow_up = manifest.follow_up
    if follow_up is not None and follow_up.deferred_until:
        note = follow_up.deferral_note
        return CollectionError(
            "INVALID_PLAN", f"this plan keeps the day of a put-off in {follow_up.deferred_until}"
            + (f" and the person's words in {note}" if note else " and declares no field for the person's words")
            + "; write them there")
    return CollectionError(
        "INVALID_PLAN", f"this plan names no field for the day of a put-off, and Planning cannot add {DEFERRED_UNTIL} "
        "beside what the plan declares; revise the plan to add a date field, and name it in follow_up as "
        "deferred_until, beside the string field that says who acts as owner")


def unread_put_off(manifest: collections.CollectionManifest, supplied: Mapping[str, Any]) -> str | None:
    """The field that a plan reads for the day of a put-off, when this write set the day in its other field alone.

    The plan declares `deferred_until` too, and may use it for something else, so the write stands and the reply says
    which field holds the item back. Clearing the value puts nothing off.
    """
    follow_up = manifest.follow_up
    named = follow_up.deferred_until if follow_up is not None else None
    if not named or named == DEFERRED_UNTIL or DEFERRED_UNTIL not in manifest.schema.fields:
        return None
    return named if supplied.get(DEFERRED_UNTIL) is not None and supplied.get(named) is None else None


def _calendar_day(value: Any) -> dt.date | None:
    """The day that a stored or supplied date or time names, or None."""
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def require_valid_window(supplied: Mapping[str, Any]) -> None:
    """Refuse a bad window value before a write adds the fields that would carry it."""
    _validate_optional(
        {name: supplied[name] for name in WINDOW_FIELDS if supplied.get(name) is not None},
        validate_motivation=False,
    )


def require_valid_item(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    action: str,
    supplied: Mapping[str, Any],
    *,
    stored: Mapping[str, Any] | None = None,
    body: str | None = None,
) -> None:
    """Raise the refusal that an add or an update gives its item's own values under ``manifest``.

    It runs those writes' checks in their order, short of the guards and the plan's other items: an add's whole
    item, or an update's item as ``stored`` holds it with the changes applied. Without ``stored``, an update's
    changes are judged field by field (`supplied_value_refusal`). `plan_memory` runs it under the manifest that the
    added fields will give the plan, before it declares them, so a write that would be refused changes nothing.
    """
    if body is not None:
        _validate_public_text(body, "body")
    if action == "add":
        values, _ = _checked_new_item(vault_root, manifest, supplied)
        records.validate_new_row(manifest, values, body=body)
        return
    if stored is None:
        supplied, _ = coerce_supplied(manifest, supplied)
        _normalize_changes(manifest, supplied)
        refusal = supplied_value_refusal(vault_root, manifest, supplied)
    else:
        final, changed, _, _ = _merged_item(manifest, stored, supplied)
        _check_final_item(vault_root, manifest, stored, final)
        refusal = records.supplied_value_refusal(manifest, changed)
    if refusal is not None:
        raise refusal


def without_unfit_state(
    vault_root: Path, manifest: collections.CollectionManifest, item: Mapping[str, Any], *, body: str | None = None,
) -> tuple[Mapping[str, Any], str | None]:
    """An add's item without the planning values that alone refuse it, and the sentence that says so, or None.

    It applies to an item with a day (`_names_a_day`) whose every other value is right under ``manifest``, which holds
    the fields that the add declares. The day is then kept as a plain item with a day, and no promise is lost for a
    horizon that nobody named. What to leave out comes from the commit's own checks (`_new_item_refusal`): the smallest
    set of `_STATE_FIELDS` without which they pass, and of two equal sets the one that comes first in that order.

    The item comes back as it was sent, for the commit to refuse, where no such set exists, where the vault's own
    values cannot be read, and for an area, which carries no such values. So does one with a status that the registry
    does not class as open: without it, something finished would be stored as still to do.
    """
    if not leaves_state_out(item) or _is_area(item) or not _names_a_day(manifest, item):
        return item, None
    if _new_item_refusal(vault_root, manifest, item, body) is None:
        return item, None
    planning_values = PlanningValues(vault_root)
    supplied = [name for name in _STATE_FIELDS if name in item]
    refused: dict[str, str] = {}
    for name in supplied:
        if (refusal := _governed_refusal(planning_values, item, None, name)) is not None:
            if refusal.code != "INVALID_PLAN":
                return item, None
            refused[name] = refusal.reason
    if STATUS_FIELD in item and planning_values.planning_class(item[STATUS_FIELD]) != "open":
        supplied.remove(STATUS_FIELD)
    for size in range(1, len(supplied) + 1):
        for left_out in itertools.combinations(supplied, size):
            kept = {name: value for name, value in item.items() if name not in left_out}
            if _new_item_refusal(vault_root, manifest, kept, body) is None:
                return kept, _left_out_text(planning_values, item, left_out, refused)
    return item, None


def leaves_state_out(item: object) -> bool:
    """Whether an add's item may be one that `without_unfit_state` changes, so that no other add reads the plan for it.

    It names a planning value and holds some date. Which of its fields hold the day, only the plan can say.
    """
    return isinstance(item, Mapping) and any(name in item for name in _STATE_FIELDS) and any(
        isinstance(value, dt.date) or (type(value) is str and _STARTS_AS_DATE.match(value)) for value in item.values())


def _names_a_day(manifest: collections.CollectionManifest, item: Mapping[str, Any]) -> bool:
    """Whether an item sets a window date or a date that its plan declares in `dated`, such as a due day."""
    dated = manifest.dated
    names = WINDOW_FIELDS if dated is None else (*WINDOW_FIELDS, dated.starts, dated.ends, dated.due)
    return any(name is not None and item.get(name) is not None for name in names)


def _new_item_refusal(
    vault_root: Path, manifest: collections.CollectionManifest, item: Mapping[str, Any], body: str | None,
) -> CollectionError | None:
    """What refuses an add for its own values, the parent that it lacks included; no other item of the plan is read."""
    try:
        if body is not None:
            _validate_public_text(body, "body")
        values, _ = _checked_new_item(vault_root, manifest, item)
        records.validate_new_row(manifest, values, body=body)
    except CollectionError as refusal:
        return refusal
    return _lacking_parent_refusal(PlanningValues(vault_root), values)


def _left_out_text(
    planning_values: PlanningValues, item: Mapping[str, Any], left_out: Sequence[str], refused: Mapping[str, str],
) -> str:
    """What the reply of an add says of the values it left out: which, and what the commit's rules ask for them."""
    values = {name: value for name, value in _with_defaults(item).items() if name not in refused}
    needs = _status_needs(planning_values, values, {}, None)
    reason = "; ".join(needs or refused.values())
    outside = (name for name in planning_values.values("horizon") if not _in_inbox({"horizon": name}))
    if any(
        not _status_needs(planning_values, placed, {}, None)
        and _lacking_parent_refusal(planning_values, placed) is not None
        for placed in ({**values, "horizon": name} for name in outside)
    ):
        reason = f"{reason}, and a parent item" if needs else (
            f"{reason}; outside the inbox the item also needs a parent item" if reason
            else f"{'it needs' if len(left_out) == 1 else 'they need'} a parent item")
    *others, last = [_shown(name, item[name]) for name in item if name in left_out]
    named = f"{', '.join(others)} and {last}" if others else last
    return f"Saved with its day. {named} {'was' if len(left_out) == 1 else 'were'} left out: {reason}"


def _shown(name: str, value: Any) -> str:
    """A left-out value in the person's sentence, or its field's name where the value is no short word."""
    return f"'{value}'" if type(value) is str and value.isprintable() and 0 < len(value) <= 64 else f"the {name}"


def _checked_new_item(
    vault_root: Path, manifest: collections.CollectionManifest, item: Mapping[str, Any]
) -> tuple[dict[str, Any], Any]:
    """An add's item as stored, after the checks that `add` and `require_valid_item` share."""
    item, coerced = coerce_supplied(manifest, item)
    values = normalize_item(item, vault_root=vault_root, validate_motivation=motivation_is_governed(manifest))
    _validate_declared_text(manifest, values)
    return values, coerced


def _merged_item(
    manifest: collections.CollectionManifest, stored: Mapping[str, Any], changes: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], tuple[str, ...], Any]:
    """An update's final item, its normalized changes, its deleted fields and what was coerced."""
    changes, coerced = coerce_supplied(manifest, changes)
    changed, deleted = _normalize_changes(manifest, changes)
    final = {name: value for name, value in stored.items() if name not in deleted}
    final.update(changed)
    return final, changed, deleted, coerced


def _check_final_item(
    vault_root: Path, manifest: collections.CollectionManifest, stored: Mapping[str, Any], final: dict[str, Any]
) -> None:
    """The checks that every write and `require_valid_item` run on an item's final values, in their order."""
    _require_same_area_side(stored, final)
    normalize_item(final, vault_root=vault_root, stored=stored, apply_defaults=False,
                   validate_motivation=motivation_is_governed(manifest))
    _validate_declared_text(manifest, final)


@dataclass(frozen=True, slots=True)
class _PlanningEnvelope:
    payload: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return dict(self.payload)


def motivation_is_governed(manifest: collections.CollectionManifest) -> bool:
    """True when this collection declares `motivation` as the governed ref list.

    A vault authored before this contract may legally have declared `motivation`
    as its own free-text field. Imposing ref semantics on that value would refuse
    it on every path that normalizes stored records — including the snapshot read
    inside `query` — which would make one legacy item render the whole collection
    unqueryable and unrepairable. So the governed shape is enforced only where the
    manifest actually declares the array form.
    """
    field = manifest.schema.fields.get("motivation")
    return field is not None and field.type == "array"


def coerce_supplied(
    manifest: collections.CollectionManifest, values: Mapping[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """`records.coerce_supplied` for a Planning write, with a governed `motivation` left as sent.

    Planning refuses a non-list motivation before the generic schema check reads it, so the
    shared scalar-to-array repair must not turn one reference into a list of one.
    """
    if not isinstance(values, Mapping) or not motivation_is_governed(manifest):
        return records.coerce_supplied(manifest, values)
    rest = dict(values)
    rest.pop("motivation", None)
    converted, coerced = records.coerce_supplied(manifest, rest)
    return {**values, **converted}, coerced


def _is_area(item: Mapping[str, Any]) -> bool:
    """Whether a Planning item is an area, which may carry no delivery state or hierarchy."""
    return item.get("kind") == "area"  # nosemgrep: ep-word-literal -- mirrors the commit's area rule; the Planning pack declares no area attribute to branch on (old debt, C4)


def triage_eligible(stored: Mapping[str, Any]) -> bool:
    """Whether a stored Planning item may be triaged: an active deliverable plan, never an area."""
    return stored.get("lifecycle") == "active" and not _is_area(stored)  # nosemgrep: ep-word-literal -- lifecycle is Planning's fixed set (`_LIFECYCLES`), not a vocabulary


def normalize_item(
    item: Mapping[str, Any],
    *,
    vault_root: Path | None,
    stored: Mapping[str, Any] | None = None,
    apply_defaults: bool = True,
    validate_motivation: bool = True,
) -> dict[str, Any]:
    """Validate one authored Planning item without inferring from prose.

    `stored` is the item as the vault holds it, or None for a new item. A
    Planning value that equals its stored value stays readable after its
    definition is deprecated or removed; a new or changed value must be an
    active registered value. A None `vault_root` admits shipped values only.
    """
    if not isinstance(item, Mapping):
        _invalid("item must be an object")
    planning_values = PlanningValues(vault_root)
    values = _with_defaults(item) if apply_defaults else dict(item)
    _bounded_string(values.get("title"), "title", 512)
    _governed(planning_values, values, stored, "kind")
    _enum(values.get("lifecycle"), _LIFECYCLES, "lifecycle")
    area = _is_area(values)
    if area and _AREA_FORBIDDEN & values.keys():
        _invalid(
            "areas cannot carry delivery state or hierarchy: "
            + ", ".join(sorted(_AREA_FORBIDDEN & values.keys()))
        )
    # The registry names the governed fields. A deliverable must declare each
    # governed field an area may not carry; any other governed field is optional.
    refused: dict[str, str] = {}
    for name in planning_values.fields():
        if name != "kind" and (name in values or (not area and name in _AREA_FORBIDDEN)):
            if (refusal := _governed_refusal(planning_values, values, stored, name)) is not None:
                if refusal.code != "INVALID_PLAN":
                    # A value refused already stays the answer; unreadable values only stop the collection.
                    if refused:
                        break
                    raise refusal
                refused[name] = refusal.reason
    if (refusal := _item_refusal(planning_values, values, refused, stored=stored)) is not None:
        raise refusal
    _validate_optional(values, validate_motivation=validate_motivation)
    return values


def _with_defaults(item: Mapping[str, Any]) -> dict[str, Any]:
    """An add's item with the values that its author left out."""
    values = dict(item)
    values.setdefault("kind", _DEFAULT_KIND)
    if not _is_area(values):
        values.setdefault("status", "candidate")
        values.setdefault("lifecycle", "active")
        values.setdefault("priority", "none")
        values.setdefault("commitment", "uncommitted")
        values.setdefault("horizon", "inbox")
        values.setdefault("health", "unknown")
    else:
        values.setdefault("lifecycle", "active")
    return values


#: The kind that `normalize_item` gives an item that names none.
_DEFAULT_KIND = "work-item"  # nosemgrep: ep-word-literal -- the shipped default kind, which `normalize_item` already fixed


def _item_refusal(
    planning_values: PlanningValues, values: Mapping[str, Any], refused: Mapping[str, str],
    *, stored: Mapping[str, Any] | None,
) -> CollectionError | None:
    """One refusal of an item's values that names all it takes, or None when neither a value nor a status rule refuses it.

    `refused` holds the reason of each refused value. Beside those it names the fields that the item's status needs
    and the parent rule that the item meets once it is committed, so one corrected call can land. A reason that
    would take the text past the length of a Planning refusal is left out whole: the corrected call meets it. The way
    to finish an item without a parent completes the parent rule, so it stands only after that. `normalize_item`
    and `supplied_value_refusal` both build it here: a busy store refuses at call time only when this text equals
    the commit's, so a second copy that drifted would queue a save that later fails.
    """
    needs = [] if _is_area(values) else _status_needs(planning_values, values, refused, stored)
    if not refused and not needs:
        return None
    parent_rule: tuple[str, ...] = ()
    if not _is_area(values) and (stored is None or needs or _committed(values) or "commitment" in refused):
        parent_rule = _next_parent_rule(planning_values, values)
    text = ""
    for group in (*((reason,) for reason in (*refused.values(), *needs)), parent_rule):
        for reason in group:
            longer = f"{text}; {reason}" if text else reason
            if len(longer.encode("utf-8")) > collections.REFUSAL_MESSAGE_MAX_BYTES:
                break
            text = longer
    return _about(text, refused)


def _next_parent_rule(planning_values: PlanningValues, values: Mapping[str, Any]) -> tuple[str, ...]:
    """The parent rule that an active item without a parent meets once its values pass (`_missing_parent_rule`), if any.

    A value refusal stops before the hierarchy check, so without this the agent would learn
    the parent rule only from a second refusal.
    """
    if values.get("parent") is not None or values.get("lifecycle") != "active":  # nosemgrep: ep-word-literal -- lifecycle is Planning's fixed set (`_LIFECYCLES`), not a vocabulary
        return ()
    try:
        definition = planning_values.find("kind", values.get("kind"))
    except Unavailable:
        return ()
    parents = () if definition is None else tuple(definition.attributes.get("parents") or ())
    if not parents:
        return ()
    rule, *way = _missing_parent_rule(planning_values, values, parents)
    return (f"once committed, {rule}", *way)


def _missing_parent_rule(
    planning_values: PlanningValues, values: Mapping[str, Any], parents: Sequence[str],
) -> tuple[str, ...]:
    """The parent rule of an active item that names no parent, then the way to finish it without one, if there is one.

    An archived item needs no parent, and only a status that the registry does not class as open may be archived. The
    way is named for such a status, and for one that is not a status, which the caller has still to choose.
    """
    rule = _parent_rule(values["kind"], parents, True, planning_values)
    try:
        status = planning_values.find("status", values.get("status"))
    except Unavailable:
        return (rule,)
    if status is not None and status.attributes["class"] == "open":
        return (rule,)
    finished = collections.listed_within(
        name for name in planning_values.values("status") if planning_values.planning_class(name) != "open")
    return rule, f"with lifecycle archived and a finished status ({finished}) it needs none"


def _parent_refusal_rule(
    planning_values: PlanningValues, values: Mapping[str, Any], parents: Sequence[str],
    stored: Mapping[str, Any] | None,
) -> str:
    """What the refusal of a committed item without a parent says beside its base, in whole reasons.

    The inbox comes first, because there the item stays the promise that the person made.
    """
    rule, *way = _missing_parent_rule(planning_values, values, parents)
    room = collections.REFUSAL_MESSAGE_MAX_BYTES - len(f"{_RELATION_REFUSAL}; ".encode())
    for reason in (
        *_inbox_reason(planning_values, values, stored), *_commitment_cause(planning_values, values, stored), *way,
    ):
        if len(f"{rule}; {reason}".encode()) <= room:
            rule = f"{rule}; {reason}"
    return rule


def inbox_way(
    planning_values: PlanningValues, values: Mapping[str, Any], stored: Mapping[str, Any] | None = None,
) -> tuple[str, tuple[str, ...]] | None:
    """The horizon and up to two open statuses with which an item of these values stands without a parent, or None."""
    horizon = next((name for name in planning_values.values("horizon") if _in_inbox({"horizon": name})), None)
    if horizon is None:
        return None
    statuses = tuple(
        name for name in planning_values.values("status") if planning_values.planning_class(name) == "open"
        and not _status_needs(planning_values, {**values, "horizon": horizon, "status": name}, {}, stored)
    )
    return (horizon, statuses[:2]) if statuses else None


def _inbox_reason(
    planning_values: PlanningValues, values: Mapping[str, Any], stored: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """The way into the inbox for an open item. One that is finished does not open again for want of a parent."""
    try:
        if planning_values.planning_class(values.get("status")) != "open":
            return ()
        way = inbox_way(planning_values, values, stored)
    except (Unavailable, CollectionError):
        return ()
    return (f"with horizon {way[0]} and status {' or '.join(way[1])} it needs none",) if way else ()


def _commitment_cause(
    planning_values: PlanningValues, values: Mapping[str, Any], stored: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """That an edit made the item committed, when its other fields stand with the commitment that is stored.

    An add gets no such reason: another commitment would store a promise as something that nobody agreed.
    """
    if stored is None:
        return ()
    before = {**values, COMMITMENT_FIELD: stored.get(COMMITMENT_FIELD)}
    try:
        lands = not _committed(before) and not _status_needs(planning_values, before, {}, stored)
    except (Unavailable, CollectionError):
        return ()
    cause = f"{COMMITMENT_FIELD} {values.get(COMMITMENT_FIELD)} needs a parent here"
    return (f"{cause}; without that field the change saves",) if lands else ()


def _governed(
    planning_values: PlanningValues,
    values: Mapping[str, Any],
    stored: Mapping[str, Any] | None,
    name: str,
) -> None:
    """Refuse a new or changed Planning value that is not active in the registry."""
    value = values.get(name)
    if type(value) is str and value and stored is not None and stored.get(name) == value:
        return
    entry = _registered(planning_values, name, value)
    if entry is None:
        _invalid(
            f"{name} must be one of: "
            + collections.listed_within(planning_values.values(name)),
            name,
        )
    if entry.status != "active":
        replacement = (entry.replaced_by or "").partition(".")[2]
        _invalid(f"{name} is deprecated" + (f"; use {replacement}" if replacement else ""), name)


def supplied_value_refusal(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
    *,
    adding: bool = False,
    stored: Mapping[str, Any] | None = None,
) -> CollectionError | None:
    """The refusal that a write of `values` gets from the Planning values and the manifest's per-field rules alone.

    It runs the commit's own rules over the values that `values` names: `_governed` for each field that the
    Planning values govern, in `normalize_item`'s order, then the spelling of the `area` and `parent` references
    (`_validate_references`), then `records.supplied_value_refusal`. Nothing else decides it: not whether a
    referenced item exists, nor a rule that joins fields, such as the lifecycle rules or what an area may carry,
    which another field or an earlier write can still change. So where the item is or was an area and the write supplies
    a field that an area may not carry, nothing is refused here: the commit's area rule decides that write. The
    Planning values that this caller cannot read leave their field unrefused.

    An add's null is a value that the item is written with, and `_governed` refuses it as the commit does; an
    update's or a triage's null deletes its field, which the commit judges. `stored` is the item that an update
    or a triage names, as the vault holds it: `_governed` keeps a value equal to its stored one even once that
    value is no longer active. Without it, such a value is refused.
    """
    supplied = {name: value for name, value in values.items() if value is not None}
    governed = values if adding else supplied
    # An update's or a triage's null supplies nothing: it deletes a field, which an area may do.
    if (_is_area(values) or (stored is not None and _is_area(stored))) and _AREA_FORBIDDEN & governed.keys():
        return None
    planning_values = PlanningValues(vault_root)
    # The commit refuses a bad kind alone and every other bad value together, so this does too.
    names = [name for name in ("kind", *planning_values.fields()) if name in governed]
    refused: dict[str, str] = {}
    for name in dict.fromkeys(names):
        refusal = _governed_refusal(planning_values, governed, stored, name)
        if refusal is None or refusal.code == _VALUES_UNAVAILABLE:
            continue
        if name == "kind" or refusal.code != "INVALID_PLAN":
            return refusal
        refused[name] = refusal.reason
    if refused:
        # The text names what the whole item lacks, so it is built on the item that the commit would judge.
        item = _with_defaults(values) if adding else {
            name: value for name, value in {**(stored or {}), **values}.items() if value is not None}
        return _item_refusal(planning_values, item, refused, stored=stored)
    try:
        _validate_references(supplied)
    except CollectionError as refusal:
        return refusal
    return records.supplied_value_refusal(manifest, supplied)


def file_add_value_refusal(
    vault_root: Path, manifest: collections.CollectionManifest, values: Mapping[str, Any],
    *, why: object, body: object, plan_id: str | None,
) -> CollectionError | None:
    """Check a file add's own Planning rules, leaving manifest-only fields to replay."""
    require_planning_profile(manifest, "add")
    record_governance.require_mutation_visibility(vault_root, manifest)
    _validate_public_text(why, "why")
    _validate_public_text(body, "body")
    supplied = supplied_value_refusal(vault_root, manifest, values, adding=True)
    if supplied is not None and supplied.code != "INVALID_PLAN":
        return None
    try:
        normalized, _ = _checked_new_item(vault_root, manifest, values)
    except CollectionError as refusal:
        if supplied is not None and refusal.code == "INVALID_PLAN" and refusal.reason == supplied.reason:
            return refusal
        return None
    if supplied is not None:
        return None
    parent = new_item_parent_refusal(vault_root, manifest, values)
    if parent is None:
        return None
    # The file writer checks the visible hierarchy before refusing this item. Share that check
    # within the request's bounded read so a broken or unreadable snapshot cannot change the first refusal.
    snapshot = record_formats.load_adapter(
        vault_root, manifest, authorize_path=record_governance.full_release_filter(vault_root),
    ).read()
    try:
        _validate_relationships(vault_root, manifest, snapshot.records, plan_id or "__new__", normalized)
    except CollectionError as refusal:
        if (refusal.code, refusal.details) == (parent.code, parent.details):
            return refusal
    return None


def file_add_unknown_field_refusal(
    vault_root: Path, manifest: collections.CollectionManifest, values: Mapping[str, Any],
    *, why: object, body: object, plan_id: str | None,
) -> CollectionError | None:
    """The `SCHEMA_UNKNOWN_FIELD` that a file-backed add of a field the plan does not declare gets from the writer, or None.

    `add` judges the item's Planning values and the visible hierarchy before the writer reaches the manifest's
    fields, so this answers only where those leave the add alone and the item names no parent and no area: another
    item that an open save changes cannot then give the add an earlier refusal. The manifest and the item's own
    names decide it, so the caller treats it as the declaration's (`plan_memory.value_refusal`).
    """
    require_planning_profile(manifest, "add")
    record_governance.require_mutation_visibility(vault_root, manifest)
    _validate_public_text(why, "why")
    _validate_public_text(body, "body")
    try:
        normalized, _ = _checked_new_item(vault_root, manifest, values)
    except CollectionError:
        return None
    if normalized.get("parent") is not None or normalized.get("area") is not None:
        return None
    if new_item_parent_refusal(vault_root, manifest, values) is not None:
        return None
    snapshot = record_formats.load_adapter(
        vault_root, manifest, authorize_path=record_governance.full_release_filter(vault_root),
    ).read()
    try:
        _validate_relationships(vault_root, manifest, snapshot.records, plan_id or "__new__", normalized)
        records.file_save_value_refusal(
            vault_root, manifest, "append",
            {"item": normalized, "item_key": plan_id, "why": why, "body": body if isinstance(body, str) else ""})
    except CollectionError as refusal:
        if refusal.code in records.DECLARED_NAME_CODES and refusal.details.get("field") in normalized:
            return refusal
    return None


def new_item_parent_refusal(
    vault_root: Path, manifest: collections.CollectionManifest, supplied: Mapping[str, Any]
) -> CollectionError | None:
    """The `INVALID_PLAN_RELATION` that an add of a committed active item outside the inbox gets for naming no parent.

    It is the one case of the hierarchy rule that the add's own values and the kind's registry `parents` decide
    (`validate_hierarchy`): no parent and no area, so no other item is read. The commit judges the item's own values
    before its hierarchy, so an item that they refuse is left to the commit. An add that names a parent or an area
    is left to its commit too, as an earlier queued save may still create the item it names. An edit is never judged
    here, as its stored item decides the rule.
    """
    try:
        values, _ = _checked_new_item(vault_root, manifest, supplied)
    except CollectionError:
        return None
    if values.get("area") is not None:
        return None
    return _lacking_parent_refusal(PlanningValues(vault_root), values)


def _lacking_parent_refusal(planning_values: PlanningValues, values: Mapping[str, Any]) -> CollectionError | None:
    """The refusal of a new committed active item outside the inbox that names no parent and whose kind takes one."""
    if (
        _is_area(values) or not _committed(values) or _in_inbox(values) or values["lifecycle"] != "active"
        or values.get("parent") is not None
    ):
        return None
    try:
        definition = planning_values.find("kind", values["kind"])
    except Unavailable:
        return None
    parents = () if definition is None else tuple(definition.attributes.get("parents") or ())
    return _rule_refusal(True, _parent_refusal_rule(planning_values, values, parents, None)) if parents else None


def _governed_refusal(
    planning_values: PlanningValues, values: Mapping[str, Any], stored: Mapping[str, Any] | None, name: str
) -> CollectionError | None:
    try:
        _governed(planning_values, values, stored, name)
    except CollectionError as refusal:
        return refusal
    return None


def _registered(planning_values: PlanningValues, name: str, value: Any) -> Any:
    try:
        return planning_values.find(name, value)
    except Unavailable:
        raise CollectionError(
            _VALUES_UNAVAILABLE,
            f"{name} needs vault Planning values that are withheld or invalid",
        ) from None


def _require_planning_semantics(
    manifest: collections.CollectionManifest, action: str | None, *, authoring: bool = False
) -> None:
    """The profile and storage a Planning `action` needs; the core fields follow."""
    if manifest.semantic_profile != "planning":
        raise CollectionError(
            "PLANNING_PROFILE_REQUIRED",
            collections.profile_route_reason(manifest, "planning", action, authoring=authoring),
        )
    if not manifest.storage.item_rows:
        raise CollectionError("INVALID_PLAN", "Planning requires sqlite or markdown-items storage")


def require_planning_profile(
    manifest: collections.CollectionManifest, action: str | None = None, *, authoring: bool = False
) -> collections.CollectionManifest:
    """Keep Planning operations from mutating observed-state collections.

    `action` is the Planning action attempted. A check that no Planning action prompts, such as one inside the
    store writer on a collection already known to be Planning, leaves it None.
    """
    _require_planning_semantics(manifest, action, authoring=authoring)
    problems: list[dict[str, str]] = []
    for name, spec in PLANNING_CORE_FIELDS.items():
        field = manifest.schema.fields.get(name)
        if field is None:
            declaration = yaml.safe_dump(dict(spec), default_flow_style=True, sort_keys=False)
            problems.append(
                {"field": name, "problem": "missing", "fix": f"add `{name}: {declaration.strip()}`"}
            )
        elif field.type != spec["type"]:
            problems.append(
                {
                    "field": name,
                    "problem": "type",
                    "received": field.type,
                    "fix": f"`{name}` is {field.type}; declare `type: {spec['type']}`",
                }
            )
        elif spec.get("required") and not field.required:
            problems.append(
                {
                    "field": name,
                    "problem": "required",
                    "fix": f"`{name}` is not required; declare `required: true`",
                }
            )
    if problems:
        governed = PlanningValues(None).fields()
        retyped = [p["field"] for p in problems if p["problem"] == "type" and p["field"] in governed]
        raise CollectionError(
            "INVALID_PLAN",
            "Planning manifest has incompatible core fields: "
            + collections.listed_within(problem["fix"] for problem in problems)
            + (
                f" (the vault's Planning values registry governs the values of {', '.join(retyped)})"
                if retyped
                else ""
            ),
            {"fields": problems},
        )
    return manifest


def create_collection(
    vault_root: Path, manifest_path: str, manifest_text: str, *, why: str, scaffold: bool = True
) -> dict[str, Any]:
    """Create one Planning collection through the shared guarded writer."""
    _validate_public_text(why, "why")
    root = Path(vault_root)
    record_governance.require_candidate_manifest_visibility(root, manifest_path)
    # The core fields come first: a view or presentation that names an omitted one then parses.
    manifest_text, supplied = _with_core_fields(manifest_text) if scaffold else (manifest_text, ())
    manifest = collections.parse_manifest_bytes(root, manifest_path, manifest_text.encode("utf-8"))
    _require_planning_semantics(manifest, "create", authoring=True)
    if scaffold:
        manifest_text = _with_default_scaffold(manifest_text, manifest, vault_root=root)
        manifest = collections.parse_manifest_bytes(
            root, manifest_path, manifest_text.encode("utf-8")
        )
    manifest = require_planning_profile(manifest, "create")
    records.require_file_create(root, manifest)
    record_governance.require_proposed_manifest_visibility(root, manifest)
    receipt = records.create_collection(
        vault_root, manifest_path, manifest_text, why=why, scaffold=scaffold
    )
    return records._with_warnings(
        receipt,
        [*receipt.get("warnings", ()), *(f"{w['code']}: {w['message']}" for w in core_fields_warnings(supplied))],
    )


def write_first_collection(vault_root: Path) -> Path | None:
    """Write the plan list that a new vault starts with, so that the first plan is an ordinary add.

    Only for a vault that is being created: it is a plain file write, as for the scaffold's pages. The create call
    takes the writer's lease, and then the new vault's own migration to the store would refuse. None where the folder
    is there already: a second setup at the same time may have put a list with a plan in it.
    """
    root = Path(vault_root)
    relative = managed_join(f"{record_governance.FIRST_PLANNING_FOLDER}/_collection.md")
    example = collections.manifest_authoring_contract()["examples"]["planning_work"]["manifest_text"]
    # A plan that names nobody, or the person as `me`, is their own here. A list made later from the example asks.
    example = example.replace("title: Intended work", "title: Inbox", 1).replace(
        "\nfollow_up: {", "\nfollow_up: {vault_owner: [me], vault_owner_default: true, ", 1,
    )
    text, _ = collections.assign_missing_id(example)
    manifest = collections.parse_manifest_bytes(root, relative, text.encode("utf-8"))
    path = root / relative
    folder = path.parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.mkdir()
    except FileExistsError:
        return None
    # The list appears last and whole: a list without its items folder refuses every plan, and a repeated init does not
    # mend half a list. Where a write fails, nothing stays that would refuse the list that a person then creates here.
    try:
        partial = path.with_name(f"{path.name}.partial")
        partial.write_text(_with_default_scaffold(text, manifest, vault_root=root), encoding="utf-8", newline="\n")
        (root / manifest.storage.source).mkdir(parents=True)
        partial.replace(path)
    except OSError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return path


def validate(
    vault_root: Path,
    *,
    mode: str,
    manifest_text: str,
    manifest_path: str | None = None,
    collection: str | collections.CollectionManifest | None = None,
    scaffold: bool = True,
) -> dict[str, Any]:
    """Validate a complete Planning manifest in create or revision mode."""
    root = Path(vault_root)
    if mode == "create" and manifest_path is not None and collection is None:
        # The caller's text gets the create preflight alone. The commit names its log archive from
        # the scaffolded manifest, so only that manifest's validation plans and authorizes the log
        # writes; planning them for the caller's text too would authorize another archive.
        manifest_text, supplied = (
            _with_core_fields(manifest_text) if scaffold else (manifest_text, ())
        )
        records._preflight_collection_create(
            root, root / manifest_path, manifest_text, scaffold=scaffold, commit=False
        )
        manifest = collections.parse_manifest_bytes(
            root, root / manifest_path, manifest_text.encode("utf-8")
        )
        _require_planning_semantics(manifest, "validate", authoring=True)
        effective_text = (
            _with_default_scaffold(manifest_text, manifest, vault_root=root)
            if scaffold
            else manifest_text
        )
        result = records._validate_collection_create_for_profile(
            root,
            manifest_path,
            effective_text,
            semantic_profile="planning",
            scaffold=scaffold,
            require=partial(records.require_create_manifest, root),
        )
        require_planning_profile(
            collections.parse_manifest_bytes(
                root, root / manifest_path, effective_text.encode("utf-8")
            ),
            "validate",
        )
        return records._with_warnings(
            result, [*result["warnings"], *core_fields_warnings(supplied)]
        )
    if mode == "revision" and collection is not None and manifest_path is None:
        result = records._validate_collection_revision_for_profile(
            root,
            collection,
            manifest_text,
            semantic_profile="planning",
        )
        current = record_governance.resolve_collection(root, collection)
        require_planning_profile(
            collections.parse_manifest_bytes(
                root, root / current.path, manifest_text.encode("utf-8")
            ),
            "validate",
        )
        return result
    raise CollectionError(
        "INVALID_PLAN_ARGUMENTS", "Planning validation mode and selector are invalid"
    )


def revise(
    vault_root: Path,
    collection: str | collections.CollectionManifest,
    *,
    manifest_text: str,
    expected_manifest_hash: str,
    expected_container_hash: str,
    why: str,
) -> dict[str, Any]:
    """Publish one guarded complete Planning manifest revision."""
    return records._lifecycle_mutation(
        vault_root,
        collection,
        action="revise",
        manifest_text=manifest_text,
        expected_manifest_hash=expected_manifest_hash,
        expected_container_hash=expected_container_hash,
        acknowledged_gap_codes=(),
        why=why,
        semantic_profile="planning",
    )


def rebaseline(
    vault_root: Path,
    collection: str | collections.CollectionManifest,
    *,
    expected_manifest_hash: str,
    expected_container_hash: str,
    acknowledged_gap_codes: tuple[str, ...] | list[str],
    why: str,
) -> dict[str, Any]:
    """Acknowledge the exact currently inspected Planning audit gaps."""
    if not isinstance(acknowledged_gap_codes, (tuple, list)) or not all(
        isinstance(code, str) for code in acknowledged_gap_codes
    ):
        raise CollectionError("INVALID_PLAN_GAPS", "gap acknowledgement is invalid")
    return records._lifecycle_mutation(
        vault_root,
        collection,
        action="rebaseline",
        manifest_text=None,
        expected_manifest_hash=expected_manifest_hash,
        expected_container_hash=expected_container_hash,
        acknowledged_gap_codes=tuple(acknowledged_gap_codes),
        why=why,
        semantic_profile="planning",
    )


def _with_core_fields(manifest_text: str) -> tuple[str, tuple[str, ...]]:
    """`manifest_text` with the `PLANNING_CORE_FIELDS` its Planning `item_schema.fields` omits, and their names.

    It runs before the manifest is parsed, so a view or an item presentation that names an omitted field
    parses. PyYAML cannot round-trip comments or flow style, so the frontmatter is rebuilt from the parsed
    mapping, as `automatic_collection.minimal_manifest` writes one, and the body is kept byte for byte. It
    happens only when a core field is missing: a manifest that declares all eight keeps its bytes. A field the
    draft declared, whatever its type, stays as written for the profile check. A text that is not a Planning
    manifest with a mapping for `item_schema` stays as it is, for the manifest parser to name its defect.
    """
    try:
        frontmatter, _body, front_text = vault.parse_frontmatter(manifest_text, strict=True)
    except vault.FrontmatterError:
        return manifest_text, ()
    schema = frontmatter.get("item_schema")
    if frontmatter.get("semantic_profile") != "planning" or not isinstance(schema, dict):
        return manifest_text, ()
    declared = schema.setdefault("fields", {})
    if not isinstance(declared, dict):
        return manifest_text, ()
    missing = {name: dict(spec) for name, spec in PLANNING_CORE_FIELDS.items() if name not in declared}
    if not missing:
        return manifest_text, ()
    declared.update(missing)
    newline = "\r\n" if "\r\n" in front_text else "\n"
    rebuilt = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).rstrip("\n")
    return manifest_text.replace(front_text, rebuilt.replace("\n", newline), 1), tuple(missing)


def core_fields_warnings(supplied: tuple[str, ...]) -> list[dict[str, str]]:
    """The one warning that tells a caller which core fields the scaffold added, none when it added none."""
    if not supplied:
        return []
    return [
        {
            "code": "PLANNING_CORE_FIELDS_ADDED",
            "message": (
                f"the scaffold added the Planning core fields {', '.join(f'`{name}`' for name in supplied)} "
                "to `item_schema.fields`; comments in the manifest's frontmatter were not kept"
            ),
        }
    ]


def _with_default_scaffold(
    manifest_text: str,
    manifest: collections.CollectionManifest,
    *,
    vault_root: Path | None,
) -> str:
    """`manifest_text` with the item filename, item presentation and horizon views a draft omits.

    The core fields are in already (`_with_core_fields`). Each addition is appended as text and only when
    the draft's own frontmatter lacks its key, so a key the draft declared, even one that parsed to nothing, is
    never declared twice.
    """
    declared = vault.parse_frontmatter(manifest_text, strict=True)[0]
    newline = "\r\n" if "\r\n" in manifest_text else "\n"
    closing = list(re.finditer(r"(?m)^---\r?$", manifest_text))
    if len(closing) < 2:
        raise CollectionError("INVALID_COLLECTION_MANIFEST", "manifest requires frontmatter")
    additions: list[str] = []
    # A summary collection renders no item view, so it gets no per-item recipe.
    per_item = manifest.view_mode != "summary"
    if per_item and manifest.item_filename is None and manifest.schema.natural_key == ("title",):
        additions.extend(("item_filename:", "  version: 1", "  fields: [title]"))
    if per_item and manifest.item_presentation is None:
        # `title` is the presentation's own title; the other core fields the manifest declares are its summary.
        summary = [name for name in PLANNING_CORE_FIELDS if name != "title" and name in manifest.schema.fields]
        long_text = [
            name
            for name in ("context", "description", "success_criteria", "notes")
            if (name in manifest.schema.fields and manifest.schema.fields[name].type == "string")
        ]
        relationships = [
            name for name, field in manifest.schema.fields.items() if field.type == "link"
        ][:4]
        additions.extend(
            (
                "item_presentation:",
                "  version: 1",
                "  title: title",
                f"  summary: [{', '.join(summary)}]",
            )
        )
        if long_text:
            additions.append(f"  long_text: [{', '.join(long_text)}]")
        if relationships:
            additions.append(f"  relationships: [{', '.join(relationships)}]")
    if "views" not in declared:
        # Kept explicit so the ordinary YAML remains obvious to a human editor.
        from .collection_store import types

        shipped = {view["name"]: view["filters"] for view in types.builtin_types()["planning"].views}
        additions.append("views:")
        for horizon in PlanningValues(vault_root).values("horizon"):
            # The vault's own horizon selects its active items, as most shipped views do.
            filters = shipped.get(horizon) or [
                {"column": column, "op": "eq", "value": value}
                for column, value in (("lifecycle", "active"), ("horizon", horizon))
            ]
            additions.extend((f"  {_yaml_scalar(horizon)}:", "    query:", "      filters:"))
            for each in filters:
                value = each["value"]
                written = _yaml_scalar(value) if isinstance(value, str) else f"[{', '.join(map(_yaml_scalar, value))}]"
                additions.extend(
                    (f"        - column: {each['column']}", f"          op: {each['op']}", f"          value: {written}"))
    if not additions:
        return manifest_text
    insertion = newline.join(additions) + newline
    index = closing[1].start()
    return manifest_text[:index] + insertion + manifest_text[index:]


def _yaml_scalar(value: str) -> str:
    """A YAML scalar that reads back as `value`: plain when it does, else quoted.

    A registered value such as `off` or `null` is a boolean or null to YAML.
    A JSON string is a valid double-quoted YAML scalar.
    """
    return value if bounded_yaml.safe_load(value) == value else json.dumps(value)


def add(
    vault_root: Path,
    collection: str | collections.CollectionManifest,
    *,
    item: Mapping[str, Any],
    plan_id: str | None = None,
    expected_container_hash: str | None = None,
    body: str = "",
    why: str,
    _prepare: Callable[[dict[str, Any]], None] | None = None,
    _validate_inputs: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Capture one Planning item through the shared Markdown-item writer."""
    manifest = record_governance.resolve_collection_for_mutation(vault_root, collection)
    require_planning_profile(manifest, "add")
    record_governance.require_mutation_visibility(vault_root, manifest)
    _validate_public_text(why, "why")
    _validate_public_text(body, "body")
    values, coerced = _checked_new_item(vault_root, manifest, item)
    snapshot = record_formats.load_adapter(
        vault_root,
        manifest,
        authorize_path=record_governance.full_release_filter(vault_root),
    ).read()
    _validate_relationships(vault_root, manifest, snapshot.records, plan_id or "__new__", values)
    return records.with_coerced(records.append_record(
        vault_root,
        manifest,
        item=values,
        item_key=plan_id,
        expected_container_hash=expected_container_hash,
        body=body,
        why=why,
        validate_snapshot=partial(_validate_final_relationships, vault_root),
        hold=_prepare is None,
        _prepare=_prepare,
        _validate_inputs=_validate_inputs,
    ), coerced)


def _require_days_in_place(
    vault_root: Path, manifest: collections.CollectionManifest, supplied: Mapping[str, Any],
    update: Mapping[str, Any] | None,
) -> None:
    """Refuse a curation step with a day in a field that the plan does not read: a sealed step is written as it stands."""
    from . import agenda, plan_memory, planning_days

    stored = None if update is None else plan_memory._stored_item(vault_root, manifest, update)  # noqa: SLF001
    if update is not None and stored is None:
        return
    placed, said = planning_days.place(manifest, supplied, stored, agenda.local_day(vault_root, agenda._now()))  # noqa: SLF001
    if placed.keys() != supplied.keys():
        raise CollectionError("INVALID_PLAN", ". ".join(said) + "; name the plan's own fields in this step")


def prepare(vault_root: Path, action: str, args: Mapping[str, Any], *, _validate_inputs=None) -> dict[str, Any]:
    """Run the same Planning facade through its final native rollback-only boundary."""
    from . import plan_memory, vocabulary_gate
    from .vault import _NativePrepared

    def stop(value):
        raise _NativePrepared(value)

    supplied = args.get("item") if action == "add" else args.get("changes") if action == "update" else None
    if isinstance(supplied, Mapping) and sets_an_own_field(supplied):
        # A sealed step binds the plan's container hash and manifest, so declaring the fields here or at apply
        # would break its own seal: the step names the remedy instead of refusing the dates as undeclared.
        manifest, _ = plan_memory._current_manifest(vault_root, args.get("collection"), action)  # noqa: SLF001
        if refused := deferral_refusal(manifest, supplied):
            raise refused
        _require_days_in_place(vault_root, manifest, supplied, args if action == "update" else None)
        if added := fields_to_add(manifest, supplied):
            raise CollectionError(
                "INVALID_PLAN",
                f"this plan declares no {added.missing()}, and a curation step cannot add fields to a plan; save this "
                "item with add_plan_item or edit_plan_item, which add them, or revise the plan first to "
                + added.remedy(),
            )
    with vocabulary_gate.preparation_context(vault_root):
        try:
            plan_memory._write(vault_root, action, args, _prepare=stop, _validate_inputs=_validate_inputs)  # noqa: SLF001
        except _NativePrepared as stopped:
            result = dict(stopped.value)
        else:
            raise CollectionError("RECORD_PREPARE_INCOMPLETE", "Planning did not reach final preparation")
    manifest = result.pop("manifest", None)
    if manifest is not None:
        result.update(collection_id=manifest.collection_id, manifest_path=manifest.path,
                      semantic_profile=manifest.semantic_profile, strategy=manifest.storage.strategy)
        result["store"] = {"collection_id": manifest.collection_id, "expected_container_hash": result.pop("container_hash")}
        if "item_version" in result:
            result["store"]["expected_item_version"] = result.pop("item_version")
        own_ref = collections.plan_ref(manifest.collection_id, result["item_key"])
        # A sealed curation plan and its witness keep this ref, so it takes the stored spelling.
        result["path"] = context_refs.stored(own_ref)
    if result["semantic_profile"] != "planning":
        raise CollectionError("PLANNING_PROFILE_REQUIRED", "Planning collection is required")
    values = result.pop("values")
    normalized = {"collection": result["collection_id"], "plan_id": result["item_key"], "why": args["why"],
                  "expected_container_hash": args["expected_container_hash"]}
    if action == "add":
        normalized.update(item=values, body=result["body"])
    else:
        before = result.pop("prior_values")
        changed = {name: value for name, value in values.items() if name not in before or value != before[name]}
        changed.update({name: None for name in before if name not in values})
        normalized["transition" if action == "triage" else "changes"] = changed
        normalized["expected_item_version"] = args["expected_item_version"]
        if action == "update" and result["body"] is not None:
            normalized["body"] = result["body"]
    result["normalized_native_args"] = normalized
    return result


def add_receipt(vault_root: Path, collection, *, item_key: str, payload_hash: str) -> dict | None:
    """Authenticate exactly one native Planning add through its audit owner."""
    try:
        manifest = require_planning_profile(
            record_governance.resolve_collection_for_mutation(vault_root, collection), "add"
        )
    except CollectionError:
        return None
    return records.append_receipt(vault_root, manifest, item_key=item_key, payload_hash=payload_hash)


def update_receipt(vault_root: Path, collection, *, operation: str, **args) -> dict | None:
    # These two operation tokens are fixed by the Planning receipt protocol.
    if operation not in {"update", "triage"}:
        return None
    return records._update_receipt(vault_root, collection, _profile="planning", _operation="plan_" + operation, **args)  # noqa: SLF001


def store_receipt(writer, request_id: str, *, prepared: Mapping, after: Mapping, action: str) -> bool:
    """Authenticate the native Planning transaction and current canonical row, never its file view."""
    try:
        with writer.read_snapshot():
            found = writer.request_receipt(request_id)
            if found is None:
                return False
            receipt = found["receipt"]
            cid, key = prepared["collection_id"], prepared["item_key"]
            writer._collection(cid, facade_profile="planning")  # noqa: SLF001
            item = writer._item(cid, key)  # noqa: SLF001
            own_ref = context_refs.stored(collections.plan_ref(cid, key))
            return bool(
                item is not None and receipt.get("_plan_receipt") == "exomem.planning-mutation"
                and receipt.get("operation") == action and receipt.get("collection_id") == cid
                and receipt.get("plan_id") == key and receipt.get("outcome") == "committed"
                and receipt.get("before_container_hash") == prepared["store"]["expected_container_hash"]
                and (action == "add" or receipt.get("before_item_hash") == prepared["store"]["expected_item_version"])
                and item["payload_hash"] == prepared["payload_hash"]
                and set(after) == {"path", "content_hash"}
                and context_refs.stored(after["path"]) == own_ref
                and after["content_hash"] == receipt.get("after_item_hash")
                and writer.current_guards(cid, key)[1] == receipt["after_item_hash"]
            )
    except (CollectionError, KeyError, TypeError):
        return False


def query(
    vault_root: Path,
    collection: str | collections.CollectionManifest,
    *,
    filters: list[dict[str, Any]] | None = None,
    columns: list[str] | None = None,
    sort_by: str | None = None,
    descending: bool = False,
    limit: int = 100,
    aggregate: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_column: str | None = None,
    continuation: str | None = None,
    output_format: str = "json",
    view: str | None = None,
    hierarchy_mode: str = "none",
    hierarchy_depth: int = 3,
    hierarchy_limit: int = 100,
    lifecycle: str = "active",
    include_agent_history: bool = False,
    authorize_path: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Run the shared bounded query evaluator over current Planning files."""
    from .collection_store.preview import selected_writer

    writer = selected_writer(vault_root, collection)
    if writer is not None and writer._operation is None:
        with writer.read_collection(collection, facade_profile="planning", action="query") as manifest:
            return query(
                vault_root, manifest, filters=filters, columns=columns,
                sort_by=sort_by, descending=descending, limit=limit,
                aggregate=aggregate, date_from=date_from, date_to=date_to,
                date_column=date_column, continuation=continuation,
                output_format=output_format, view=view, hierarchy_mode=hierarchy_mode,
                hierarchy_depth=hierarchy_depth, hierarchy_limit=hierarchy_limit,
                lifecycle=lifecycle, include_agent_history=include_agent_history,
                authorize_path=authorize_path,
            )
    # Share ownership through validation, evaluation and projection before the receipt.
    with egress.disclosure_boundary(vault_root, QUERY_RECEIPT_BOUNDARY, join_existing=True) as collector:
        with state_paths.resolution_scope(), ownership.read_scope(vault_root, finalize=True):
            if writer is not None:
                manifest = writer._collection(collection, facade_profile="planning")[1]
                adapter_authorize_path = writer._operation.allows_file
            elif authorize_path is None:
                manifest = record_governance.resolve_collection(vault_root, collection)
                adapter_authorize_path = record_governance.full_release_filter(vault_root)
            else:
                selector = (
                    collection.path
                    if isinstance(collection, collections.CollectionManifest)
                    else collection
                )
                manifest = collections.resolve_collection(
                    vault_root, selector, authorize_path=authorize_path
                )
                adapter_authorize_path = authorize_path
            require_planning_profile(manifest, "query")
            # nosemgrep: ep-word-membership -- The public lifecycle selector has these fixed protocol values.
            if lifecycle not in {"active", "archived", "all"}:
                raise CollectionError("INVALID_PLAN_ARGUMENTS", "lifecycle selector is invalid")
            if view is not None and (filters or lifecycle != "active"):
                raise CollectionError(
                    "INVALID_PLAN_ARGUMENTS", "saved views cannot be combined with filters or lifecycle"
                )
            if hierarchy_mode != "none" and (aggregate is not None or output_format == "csv"):
                raise CollectionError(
                    "INVALID_PLAN_ARGUMENTS", "hierarchy cannot be combined with aggregate or CSV"
                )
            # The hierarchy and its sources reuse these rows, so a hierarchy reads no row again.
            authorized = _validate_authorized_snapshot(
                vault_root,
                manifest,
                adapter_authorize_path,
                validate_relationships=authorize_path is None and writer is None,
            )
            effective_filters = None if view is not None else list(filters or [])
            if view is None and lifecycle != "all":
                assert effective_filters is not None
                effective_filters.append({"column": "lifecycle", "op": "eq", "value": lifecycle})
            # The projector that decided the rows' links also decides the hierarchy's, so a node reads as a row does.
            links = None
            if authorize_path is None:
                result, links = record_governance.query_collection_and_links(
                    vault_root,
                    manifest,
                    semantic_profile="planning",
                    filters=effective_filters,
                    columns=columns,
                    sort_by=sort_by,
                    descending=descending,
                    limit=limit,
                    aggregate=aggregate,
                    date_from=date_from,
                    date_to=date_to,
                    date_column=date_column,
                    continuation=continuation,
                    output_format=output_format,
                    view=view,
                )
            else:
                result = record_formats.query_collection(
                    vault_root,
                    manifest,
                    filters=effective_filters,
                    columns=columns,
                    sort_by=sort_by,
                    descending=descending,
                    limit=limit,
                    aggregate=aggregate,
                    date_from=date_from,
                    date_to=date_to,
                    date_column=date_column,
                    continuation=continuation,
                    output_format=output_format,
                    view=view,
                    authorize_path=authorize_path,
                )
            hierarchy = _hierarchy(
                authorized,
                result.rows,
                mode=hierarchy_mode,
                depth=hierarchy_depth,
                limit=hierarchy_limit,
                project=links,
            )
            as_text = result.links_without_page
            if hierarchy is not None and links is not None and links.link_text is not None:
                as_text = links.link_text.shown_in((result.rows, result.aggregate, hierarchy))
            source_versions = list(result.source_versions)
            hierarchy_contributors = ()
            if isinstance(hierarchy, Mapping) and isinstance(hierarchy.get("nodes"), list):
                hierarchy_ids = {
                    node["plan_id"]
                    for node in hierarchy["nodes"]
                    if isinstance(node, Mapping) and isinstance(node.get("plan_id"), str)
                }
                hierarchy_contributors = tuple((record.identity.key, record.source.hash)
                                               for record in authorized
                                               if record.identity.key in hierarchy_ids)
                known_paths = {version.path for version in source_versions}
                source_versions.extend(
                    record.source
                    for record in authorized
                    if record.identity.key in hierarchy_ids and record.source.path not in known_paths
                )
            projected = _project_query(
                {
                **({"column_note": result.column_note} if result.column_note is not None else {}),
                "collection_id": result.collection_id,
                "snapshot": result.snapshot,
                "rows": result.rows,
                "returned": result.returned,
                "total_matched": result.total_matched,
                "truncated": result.truncated,
                "continuation": result.continuation,
                "derived": result.derived,
                "generated_at": dt.datetime.now(tz=dt.UTC).isoformat().replace("+00:00", "Z"),
                "rendered": result.rendered,
                "output_format": output_format,
                "aggregate": result.aggregate,
                "query": {
                    **result.query,
                    "lifecycle": lifecycle,
                    "hierarchy_mode": hierarchy_mode,
                    "hierarchy_depth": hierarchy_depth,
                    "hierarchy_limit": hierarchy_limit,
                },
                "source_versions": [
                    {"path": version.path, "hash": version.hash} for version in source_versions
                ],
                "view": result.view,
                "unresolved_links": list(result.unresolved_links) or None,
                "links_without_page": record_governance.links_without_page(as_text) if as_text else None,
                "hierarchy": hierarchy,
                "agent_history": (
                    records.agent_audit_history(vault_root, manifest, authorize_path=adapter_authorize_path)
                    if include_agent_history
                    else None
                ),
                },
                manifest,
            )
            # The ids go on before the projection is sealed: a sealed payload that changes is refused.
            readable = manifest if writer is None else writer._operation.field_plan(manifest).manifest
            projected = collection_refs.mark_rows(projected, profile="planning", declared=readable.schema.fields)
            if writer is not None:
                projected = writer._operation.query_metadata_evidence(
                    projected, writer, manifest, result, contributors=hierarchy_contributors)
        egress.emit_boundary_receipt(collector)
        return projected


def _project_query(
    payload: Mapping[str, Any], manifest: collections.CollectionManifest
) -> dict[str, Any]:
    if not _valid_query_payload(payload, manifest):
        raise CollectionError(
            "PLAN_RESPONSE_TOO_LARGE", "Planning response is not safely representable"
    )
    projected = egress.project(_PlanningEnvelope(payload), egress.LEVEL_FULL, kind="planning_query")
    if projected is None or projected.get("withheld"):
        raise CollectionError(
            "PLAN_RESPONSE_TOO_LARGE", "Planning response is not safely representable"
        )
    return projected


_QUERY_EGRESS_KEYS = frozenset(
    {
        "collection_id",
        "snapshot",
        "rows",
        "returned",
        "total_matched",
        "truncated",
        "continuation",
        "derived",
        "generated_at",
        "rendered",
        "output_format",
        "aggregate",
        "query",
        "source_versions",
        "view",
        "hierarchy",
        "agent_history",
        # The link fields whose values a query left out unchecked (`RecordQueryResult.unresolved_links`), else null.
        "unresolved_links",
        # The saved link values the reply shows as text because they name no page, with a note, else null.
        "links_without_page",
    }
)
#: The part that stands in a reply only when a name of the query was read as another or has no column.
_QUERY_NOTE_KEY = "column_note"
_QUERY_DESCRIPTOR_KEYS = frozenset(
    {
        "filters",
        "columns",
        "sort_by",
        "descending",
        "aggregate",
        "date_from",
        "date_to",
        "date_column",
        "expand_children",
        "lifecycle",
        "hierarchy_mode",
        "hierarchy_depth",
        "hierarchy_limit",
    }
)
_PLANNING_SYSTEM_FIELDS = frozenset(
    {"collection_id", "plan_id", "item_version", "inferred", "ambiguous", "body"}
)


def _valid_query_payload(
    payload: Mapping[str, Any], manifest: collections.CollectionManifest
) -> bool:
    if set(payload) - {_QUERY_NOTE_KEY} != _QUERY_EGRESS_KEYS or type(payload.get(_QUERY_NOTE_KEY, "")) is not str:
        return False
    unresolved = payload["unresolved_links"]
    if unresolved is not None and (
        not isinstance(unresolved, list)
        or not set(unresolved) <= set(record_governance._link_fields(manifest, payload["query"]))
    ):
        return False
    as_text = payload["links_without_page"]
    if as_text is not None and (
        not isinstance(as_text, Mapping)
        or not isinstance(as_text.get("values"), list)
        or not all(type(text) is str for text in as_text["values"])
        or type(as_text.get("count")) is not int
        or as_text["count"] < len(as_text["values"])
    ):
        return False
    if (
        payload["collection_id"] != manifest.collection_id
        or not _hash(payload["snapshot"])
        or not isinstance(payload["rows"], list)
        or len(payload["rows"]) > 1_000
        or type(payload["returned"]) is not int
        or payload["returned"] != len(payload["rows"])
        or payload["returned"] < 0
        or type(payload["total_matched"]) is not int
        or payload["total_matched"] < payload["returned"]
        or type(payload["truncated"]) is not bool
        or payload["derived"] is not True
        or payload["output_format"] not in {"json", "markdown", "csv"}
        or type(payload["generated_at"]) is not str
        or not payload["generated_at"].endswith("Z")
        or type(payload["rendered"]) is not str
        or (
            payload["continuation"] is not None
            and (type(payload["continuation"]) is not str or len(payload["continuation"]) > 8_192)
        )
        or not _valid_query_descriptor(payload["query"], manifest)
        or not all(_valid_plan_row(row, manifest) for row in payload["rows"])
        or not _valid_source_versions(payload["source_versions"])
        or not _valid_view(payload["view"])
        or not _valid_hierarchy(payload["hierarchy"], manifest)
        or not record_governance._valid_agent_history(payload["agent_history"], semantic_profile="planning")
        or not _json_value(payload)
    ):
        return False
    try:
        return (
            len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            <= 64 * 1024
        )
    except (TypeError, ValueError, UnicodeEncodeError):
        return False


def _valid_query_descriptor(value: Any, manifest: collections.CollectionManifest) -> bool:
    if not isinstance(value, Mapping) or set(value) != _QUERY_DESCRIPTOR_KEYS:
        return False
    fields = set(manifest.schema.fields) | _PLANNING_SYSTEM_FIELDS
    filters = value["filters"]
    columns = value["columns"]
    if not isinstance(filters, list) or len(filters) > 128:
        return False
    for filter_value in filters:
        if (
            not isinstance(filter_value, Mapping)
            or set(filter_value) - {"column", "op", "value"}
            or filter_value.get("column") not in fields
            or filter_value.get("op", query_compat.DEFAULT_OP) not in query_compat.OPS
            or not _json_value(filter_value.get("value"))
        ):
            return False
    if columns is not None and (
        not isinstance(columns, list)
        or len(columns) > len(fields)
        or any(type(column) is not str or column not in fields for column in columns)
    ):
        return False
    if any(
        value[name] is not None and value[name] not in fields for name in ("sort_by", "date_column")
    ):
        return False
    return (
        type(value["descending"]) is bool
        and type(value["expand_children"]) is bool
        and value["lifecycle"] in {"active", "archived", "all"}
        and value["hierarchy_mode"] in {"none", "ancestors", "descendants"}
        and type(value["hierarchy_depth"]) is int
        and 0 <= value["hierarchy_depth"] <= 8
        and type(value["hierarchy_limit"]) is int
        and 1 <= value["hierarchy_limit"] <= 500
        and all(
            value[name] is None or type(value[name]) is str
            for name in ("aggregate", "date_from", "date_to")
        )
    )


def _valid_plan_row(value: Any, manifest: collections.CollectionManifest) -> bool:
    if (
        not isinstance(value, Mapping)
        or set(value) - set(manifest.schema.fields) - _PLANNING_SYSTEM_FIELDS
    ):
        return False
    if not {"collection_id", "plan_id", "item_version", "inferred", "ambiguous"} <= set(value):
        return False
    if (
        value["collection_id"] != manifest.collection_id
        or memory_refs.normalize_id(value["plan_id"]) != value["plan_id"]
        or not _hash(value["item_version"])
        or type(value["inferred"]) is not bool
        or type(value["ambiguous"]) is not bool
        or ("body" in value and type(value["body"]) is not str)
    ):
        return False
    try:
        for name, field_value in value.items():
            if name in manifest.schema.fields:
                collections._validate_field_value(name, field_value, manifest.schema.fields[name])
    except (CollectionError, TypeError, ValueError):
        return False
    return _json_value(value)


def _valid_source_versions(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= 1_001
        and all(
            isinstance(version, Mapping)
            and set(version) == {"path", "hash"}
            and _safe_path(version.get("path"))
            and _hash(version.get("hash"))
            for version in value
        )
    )


def _valid_view(value: Any) -> bool:
    return value is None or (
        isinstance(value, Mapping)
        and set(value) == {"name", "definition", "identity"}
        and type(value["name"]) is str
        and type(value["identity"]) is str
        and _json_value(value["definition"])
    )


def _valid_hierarchy(value: Any, manifest: collections.CollectionManifest) -> bool:
    if value is None:
        return True
    if not isinstance(value, Mapping) or set(value) != {
        "mode",
        "roots",
        "nodes",
        "edges",
        "max_depth",
        "max_nodes",
        "truncated",
    }:
        return False
    return (
        value["mode"] in {"ancestors", "descendants"}
        and isinstance(value["roots"], list)
        and all(memory_refs.normalize_id(item) == item for item in value["roots"])
        and isinstance(value["nodes"], list)
        and len(value["nodes"]) <= 500
        and all(_valid_hierarchy_node(row, manifest) for row in value["nodes"])
        and isinstance(value["edges"], list)
        and len(value["edges"]) <= 500
        and all(
            isinstance(edge, Mapping)
            and set(edge) == {"parent", "child"}
            and memory_refs.normalize_id(edge["parent"]) == edge["parent"]
            and memory_refs.normalize_id(edge["child"]) == edge["child"]
            for edge in value["edges"]
        )
        and type(value["max_depth"]) is int
        and 0 <= value["max_depth"] <= 8
        and type(value["max_nodes"]) is int
        and 1 <= value["max_nodes"] <= 500
        and type(value["truncated"]) is bool
    )


def _valid_hierarchy_node(value: Any, manifest: collections.CollectionManifest) -> bool:
    if not isinstance(value, Mapping) or set(value) - set(manifest.schema.fields) - {"plan_id"}:
        return False
    if memory_refs.normalize_id(value.get("plan_id")) != value.get("plan_id"):
        return False
    try:
        # A served node carries stored values, so only their shape is checked here.
        normalize_item(
            value,
            vault_root=None,
            stored=value,
            apply_defaults=False,
            validate_motivation=motivation_is_governed(manifest),
        )
        for name, field_value in value.items():
            if name in manifest.schema.fields:
                collections._validate_field_value(name, field_value, manifest.schema.fields[name])
    except (CollectionError, TypeError, ValueError):
        return False
    return _json_value(value)


def _safe_path(value: Any) -> bool:
    return (
        type(value) is str
        and bool(value)
        and len(value.encode("utf-8")) <= 2_048
        and not value.startswith(("/", "\\"))
        and "\\" not in value
        and "\0" not in value
        and all(part not in {"", ".", ".."} for part in value.split("/"))
    )


def _hash(value: Any) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _json_value(value: Any, *, depth: int = 0, nodes: list[int] | None = None) -> bool:
    nodes = [0] if nodes is None else nodes
    nodes[0] += 1
    if nodes[0] > 4_096 or depth > 8:
        return False
    if value is None or type(value) in {bool, int}:
        return True
    if type(value) is float:
        return value == value and value not in {float("inf"), float("-inf")}
    if type(value) is str:
        return len(value.encode("utf-8")) <= 32 * 1024
    if isinstance(value, list):
        return all(_json_value(item, depth=depth + 1, nodes=nodes) for item in value)
    if isinstance(value, Mapping):
        return all(
            type(key) is str
            and len(key.encode("utf-8")) <= 512
            and _json_value(item, depth=depth + 1, nodes=nodes)
            for key, item in value.items()
        )
    return False


def _hierarchy(
    authorized: tuple[record_formats.Record, ...],
    roots: list[dict[str, Any]],
    *,
    mode: str,
    depth: int,
    limit: int,
    project: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """The hierarchy around `roots` among the `authorized` rows that the query itself read.

    `authorized` holds stored values, so each node passes `project`, the query's link projector, as each row
    did; without it a node would carry the text of a link to a page the reader may not open.
    """
    if mode == "none":
        return None
    if mode not in {"ancestors", "descendants"} or not 0 <= depth <= 8 or not 1 <= limit <= 500:
        raise CollectionError("INVALID_PLAN_ARGUMENTS", "hierarchy controls are invalid")
    rows = {
        record.identity.key: {**record.values, "plan_id": record.identity.key}
        for record in authorized
    }
    root_ids = [row["plan_id"] for row in roots]
    truncated = len(root_ids) > limit
    root_ids = root_ids[:limit]
    parent_of: dict[str, str] = {}
    for key, row in rows.items():
        parent = row.get("parent")
        parsed = parse_plan_ref(parent) if isinstance(parent, str) else None
        if parsed is not None:
            parent_of[key] = parsed[1]
    children: dict[str, list[str]] = {}
    for child, parent in parent_of.items():
        children.setdefault(parent, []).append(child)
    for values in children.values():
        values.sort()
    seen: set[str] = set(root_ids)
    edges: list[dict[str, str]] = []
    frontier = list(root_ids)
    current_depth = 0
    while frontier and current_depth < depth:
        next_frontier: list[str] = []
        for node in frontier:
            if mode == "ancestors":
                related = [parent_of[node]] if node in parent_of else []
            else:
                related = children.get(node, [])
            for other in related:
                if other not in rows:
                    continue
                if other not in seen and len(seen) >= limit:
                    truncated = True
                    break
                edge = (
                    {"parent": other, "child": node}
                    if mode == "ancestors"
                    else {"parent": node, "child": other}
                )
                if edge not in edges:
                    edges.append(edge)
                if other in seen:
                    continue
                seen.add(other)
                next_frontier.append(other)
            if truncated:
                break
        frontier = next_frontier
        current_depth += 1
        if truncated:
            break
    nodes = [rows[key] for key in sorted(seen)]
    return {
        "mode": mode,
        "roots": root_ids,
        "nodes": nodes if project is None else query_data.project_rows(project, nodes),
        "edges": edges,
        "max_depth": depth,
        "max_nodes": limit,
        "truncated": truncated,
    }


def _validate_authorized_snapshot(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    authorize_path: Callable[[str], bool] | None,
    *,
    validate_relationships: bool = True,
) -> tuple[record_formats.Record, ...]:
    snapshot = record_formats.load_adapter(
        vault_root, manifest, authorize_path=authorize_path
    ).read()
    governed = motivation_is_governed(manifest)
    for record in snapshot.records:
        normalize_item(
            record.values,
            vault_root=vault_root,
            stored=record.values,
            apply_defaults=False,
            validate_motivation=governed,
        )
    if validate_relationships:
        _validate_relationships(vault_root, manifest, snapshot.records, None, None)
    return snapshot.records


def _value_debt(
    vault_root: Path, records_in_snapshot: tuple[record_formats.Record, ...]
) -> list[dict[str, str]]:
    """Report stored values that are deprecated or no longer registered."""
    planning_values = PlanningValues(vault_root)
    debt = unavailable = 0
    for record in records_in_snapshot:
        for name in planning_values.fields():
            if name not in record.values:
                continue
            try:
                entry = planning_values.find(name, record.values[name])
            except Unavailable:
                unavailable += 1
                continue
            if entry is None or entry.status != "active":
                debt += 1
    diagnostics = []
    if debt:
        diagnostics.append(
            {
                "code": "UNREGISTERED_PLAN_VALUE",
                "reason": f"{debt} stored Planning values are deprecated or not registered",
            }
        )
    if unavailable:
        diagnostics.append(
            {
                "code": "PLANNING_VALUES_UNAVAILABLE",
                "reason": f"{unavailable} stored Planning values need vault definitions "
                "that are withheld or invalid; they were not checked",
            }
        )
    return diagnostics


def inspect(vault_root: Path, collection: str | collections.CollectionManifest) -> dict[str, Any]:
    """Report the current Planning contract without repairing canonical files."""
    manifest = record_governance.resolve_collection(vault_root, collection)
    if manifest.semantic_profile != "planning":
        raise CollectionError(
            "PLANNING_PROFILE_REQUIRED", collections.profile_route_reason(manifest, "planning", "inspect")
        )
    authorize_path = record_governance.full_release_filter(vault_root)
    result = record_governance.inspect_collection(vault_root, manifest)
    diagnostics = result["diagnostics"]
    assert isinstance(diagnostics, list)
    try:
        require_planning_profile(manifest, "inspect")
    except CollectionError as error:
        diagnostics.append({"code": error.code, "reason": error.reason})
        return _project_inspection(
            {
                "kind": result.get("kind"),
                "report_only": result.get("report_only"),
                "contract": {
                    key: result["contract"].get(key)
                    for key in (
                        "collection_id",
                        "path",
                        "title",
                        "semantic_profile",
                        "schema_version",
                        "storage",
                    )
                },
                "snapshot": result.get("snapshot"),
                "source_versions": result.get("source_versions"),
                "diagnostics": diagnostics[:64],
                "audit": result.get("audit"),
                "saved_views": result.get("saved_views"),
            },
            manifest,
        )
    if len(diagnostics) < 64:
        try:
            stored = _validate_authorized_snapshot(vault_root, manifest, authorize_path)
        except CollectionError as error:
            diagnostics.append({"code": error.code, "reason": error.reason})
        else:
            diagnostics.extend(_value_debt(vault_root, stored)[: 64 - len(diagnostics)])
    contract = result.get("contract")
    if not isinstance(contract, Mapping):
        raise CollectionError(
            "PLAN_RESPONSE_TOO_LARGE", "Planning inspection is not safely representable"
        )
    payload = {
        "kind": result.get("kind"),
        "report_only": result.get("report_only"),
        "contract": {
            key: contract.get(key)
            for key in (
                "collection_id",
                "path",
                "title",
                "semantic_profile",
                "schema_version",
                "storage",
            )
        },
        "snapshot": result.get("snapshot"),
        "source_versions": result.get("source_versions"),
        "diagnostics": diagnostics,
        "audit": result.get("audit"),
        "saved_views": result.get("saved_views"),
        **(
            {"lifecycle_guards": result["lifecycle_guards"]} if "lifecycle_guards" in result else {}
        ),
        **({"presentation": result["presentation"]} if "presentation" in result else {}),
        **({"references": result["references"]} if "references" in result else {}),
        **({"inbound": result["inbound"]} if "inbound" in result else {}),
    }
    return _project_inspection(payload, manifest)


def _project_inspection(
    payload: Mapping[str, Any], manifest: collections.CollectionManifest
) -> dict[str, Any]:
    if not _valid_inspection(payload, manifest):
        raise CollectionError(
            "PLAN_RESPONSE_TOO_LARGE", "Planning inspection is not safely representable"
        )
    projected = egress.project(
        _PlanningEnvelope(payload), egress.LEVEL_FULL, kind="planning_inspection"
    )
    if projected is None or projected.get("withheld"):
        raise CollectionError(
            "PLAN_RESPONSE_TOO_LARGE", "Planning inspection is not safely representable"
        )
    return projected


def _valid_inspection(payload: Mapping[str, Any], manifest: collections.CollectionManifest) -> bool:
    required = {
        "kind",
        "report_only",
        "contract",
        "snapshot",
        "source_versions",
        "diagnostics",
        "audit",
        "saved_views",
    }
    optional = {name for name in _OPTIONAL_INSPECTION_KEYS if name in payload}
    if not required <= set(payload) or set(payload) - required != optional:
        return False
    contract = payload["contract"]
    # A summary collection's inspection names its view mode and its page bounds.
    summary = manifest.view_mode == "summary"
    if not isinstance(contract, Mapping) or set(contract) != {
        "collection_id",
        "path",
        "title",
        "semantic_profile",
        "schema_version",
        "storage",
        *(("view_mode",) if summary else ()),
    } or ("capacity" in payload) != summary or (summary and contract["view_mode"] != "summary"):
        return False
    storage = contract["storage"]
    if (
        payload["kind"] != "collection"
        or payload["report_only"] is not True
        or contract["collection_id"] != manifest.collection_id
        or contract["path"] != manifest.path
        or contract["title"] != manifest.title
        or contract["semantic_profile"] != "planning"
        or type(contract["schema_version"]) is not int
        or not isinstance(storage, Mapping)
        or set(storage) != {"strategy", "source", "format_version"}
        or storage.get("strategy") != manifest.storage.strategy
        or storage.get("source") != manifest.storage.source
        or storage.get("format_version") != manifest.storage.format_version
        or (payload["snapshot"] is not None and not _hash(payload["snapshot"]))
        or not _valid_source_versions(payload["source_versions"])
        or not isinstance(payload["diagnostics"], list)
        or len(payload["diagnostics"]) > 64
        or not all(
            isinstance(item, Mapping)
            and set(item) == {"code", "reason"}
            and isinstance(item["code"], str)
            and isinstance(item["reason"], str)
            and len(item["code"].encode("utf-8")) <= 128
            and len(item["reason"].encode("utf-8")) <= 512
            for item in payload["diagnostics"]
        )
        or not _valid_inspection_audit(payload["audit"])
        or not isinstance(payload["saved_views"], list)
        or len(payload["saved_views"]) > 64
        or not all(_valid_view(view) for view in payload["saved_views"])
        or (
            "presentation" in payload
            and not _valid_presentation_inspection(payload["presentation"])
        )
        or (
            "lifecycle_guards" in payload
            and (
                not isinstance(payload["lifecycle_guards"], Mapping)
                or set(payload["lifecycle_guards"])
                != {"expected_manifest_hash", "expected_container_hash"}
                or not all(_hash(value) for value in payload["lifecycle_guards"].values())
            )
        )
        or not _json_value(payload)
    ):
        return False
    try:
        return (
            len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            <= 64 * 1024
        )
    except (TypeError, ValueError, UnicodeEncodeError):
        return False


def _valid_presentation_inspection(value: Any) -> bool:
    if (
        not isinstance(value, Mapping)
        or set(value) != {"items", "counts", "truncated"}
        or not isinstance(value["items"], list)
        or len(value["items"]) > 128
        or not isinstance(value["counts"], Mapping)
        or len(value["counts"]) > 16
        or type(value["truncated"]) is not bool
    ):
        return False
    if any(
        type(state) is not str
        or len(state.encode("utf-8")) > 64
        or type(count) is not int
        or count < 0
        for state, count in value["counts"].items()
    ):
        return False
    for item in value["items"]:
        if (
            not isinstance(item, Mapping)
            or not {"item_key", "path", "version", "state", "remedy"} <= set(item)
            or set(item) - {"item_key", "path", "version", "state", "remedy", "location"}
            or any(
                type(item[name]) is not str or len(item[name].encode("utf-8")) > 1024
                for name in ("item_key", "path", "version", "state", "remedy")
            )
            or item["state"] not in value["counts"]
        ):
            return False
    return True


def _valid_inspection_audit(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    status = value.get("status")
    expected = {"status", "gaps"}
    if status == "acknowledged_gap":
        expected |= {"discontinuity", "discontinuities"}
    if (
        set(value) != expected
        or status not in {"baseline", "ok", "gap", "acknowledged_gap", "history_incomplete"}
        or not isinstance(value.get("gaps"), list)
        or len(value["gaps"]) > 32
        or not all(
            type(gap) is str and len(gap.encode("utf-8")) <= 256 for gap in value["gaps"]
        )
    ):
        return False
    if status != "acknowledged_gap":
        return True
    discontinuity = value["discontinuity"]
    discontinuities = value["discontinuities"]
    return (
        _valid_audit_discontinuity(discontinuity)
        and isinstance(discontinuities, list)
        and 1 <= len(discontinuities) <= 16
        and all(_valid_audit_discontinuity(item) for item in discontinuities)
        and discontinuities[0] == discontinuity
    )


def _valid_audit_discontinuity(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and set(value)
        == {
            "provenance_continuity",
            "prior_head",
            "acknowledged_gap_codes",
            "rationale",
            "checkpoint_transition",
            "gap_fingerprint",
            "checkpoint_snapshot_hash",
        }
        and value["provenance_continuity"] is False
        and isinstance(value["prior_head"], str)
        and (
            value["prior_head"] == "baseline"
            or re.fullmatch(r"[0-9a-f]{24}", value["prior_head"]) is not None
        )
        and isinstance(value["acknowledged_gap_codes"], list)
        and value["acknowledged_gap_codes"]
        == sorted(set(value["acknowledged_gap_codes"]))
        and all(
            type(code) is str and 0 < len(code.encode("utf-8")) <= 256
            for code in value["acknowledged_gap_codes"]
        )
        and isinstance(value["rationale"], str)
        and 0 < len(value["rationale"].encode("utf-8")) <= 512
        and isinstance(value["checkpoint_transition"], str)
        and re.fullmatch(r"[0-9a-f]{24}", value["checkpoint_transition"]) is not None
        and _hash(value["gap_fingerprint"])
        and _hash(value["checkpoint_snapshot_hash"])
    )


def _validate_query_egress(value: Mapping[str, Any]) -> dict[str, Any] | None:
    if set(value) - {_QUERY_NOTE_KEY} != _QUERY_EGRESS_KEYS or not _json_value(value):
        return None
    hierarchy = value.get("hierarchy")
    if hierarchy is not None and (
        not isinstance(hierarchy, Mapping)
        or set(hierarchy)
        != {"mode", "roots", "nodes", "edges", "max_depth", "max_nodes", "truncated"}
    ):
        return None
    if not _valid_source_versions(value.get("source_versions")) or not _valid_view(
        value.get("view")
    ):
        return None
    return dict(value)


#: The inspection keys a collection's shape adds: recipes in items mode, page bounds in summary mode.
_OPTIONAL_INSPECTION_KEYS = ("presentation", "lifecycle_guards", "capacity", "references", "links", "inbound")


def _validate_inspection_egress(value: Mapping[str, Any]) -> dict[str, Any] | None:
    expected = {
        "kind",
        "report_only",
        "contract",
        "snapshot",
        "source_versions",
        "diagnostics",
        "audit",
        "saved_views",
    }
    optional = {name for name in _OPTIONAL_INSPECTION_KEYS if name in value}
    if (
        not expected <= set(value)
        or set(value) - expected != optional
        or not _json_value(value)
        or not _valid_source_versions(value.get("source_versions"))
        or ("presentation" in value and not _valid_presentation_inspection(value["presentation"]))
        or (
            "lifecycle_guards" in value
            and (
                not isinstance(value["lifecycle_guards"], Mapping)
                or set(value["lifecycle_guards"])
                != {"expected_manifest_hash", "expected_container_hash"}
                or not all(_hash(item) for item in value["lifecycle_guards"].values())
            )
        )
    ):
        return None
    result = dict(value)
    if "references" in value:
        # The same bounded report the Records inspection admits, so one shape reaches egress.
        result["references"] = record_governance.inspection_references(value["references"])
        if result["references"] is None:
            return None
    if "links" in value:
        # A link report entry is scalars only, the shape that bounded reference report admits.
        result["links"] = record_governance.inspection_references(value["links"])
        if result["links"] is None:
            return None
    if "inbound" in value:
        result["inbound"] = record_governance.inspection_inbound(value["inbound"])
        if result["inbound"] is None:
            return None
    return result


def update(
    vault_root: Path,
    collection: str | collections.CollectionManifest,
    *,
    plan_id: str,
    changes: Mapping[str, Any],
    body: str | None = None,
    expected_container_hash: str,
    expected_item_version: str,
    why: str,
    _prepare: Callable[[dict[str, Any]], None] | None = None,
    _validate_inputs: Callable[[], None] | None = None,
    _history_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply a guarded authored-property update through the shared writer."""
    manifest = record_governance.resolve_collection_for_mutation(vault_root, collection)
    require_planning_profile(manifest, "update")
    record_governance.require_mutation_visibility(vault_root, manifest)
    _validate_public_text(why, "why")
    if body is not None:
        _validate_public_text(body, "body")
    snapshot = record_formats.load_adapter(
        vault_root,
        manifest,
        authorize_path=record_governance.full_release_filter(vault_root),
    ).read()
    matches = [record for record in snapshot.records if record.identity.key == plan_id]
    if len(matches) != 1 or matches[0].ambiguous:
        if matches:
            raise CollectionError("AMBIGUOUS_RECORD", "plan identity is ambiguous")
        raise CollectionError("PLAN_NOT_FOUND", "plan was not found")
    final, changed, deleted, coerced = _merged_item(manifest, matches[0].values, changes)
    # A ref that an earlier release stored in the other scheme is no change either.
    unchanged = context_refs.stored_values(final) == context_refs.stored_values(dict(matches[0].values))
    if unchanged and (body is None or body == matches[0].body):
        raise CollectionError("INVALID_PLAN", "Planning update does not change authored state")
    _check_final_item(vault_root, manifest, matches[0].values, final)
    _validate_relationships(vault_root, manifest, snapshot.records, plan_id, final)
    result = records.update_record(
        vault_root,
        manifest,
        item_key=plan_id,
        changes=changed,
        expected_container_hash=expected_container_hash,
        expected_item_version=expected_item_version,
        why=why,
        delete_fields=deleted,
        body=body,
        validate_snapshot=partial(_validate_final_relationships, vault_root),
        hold=_prepare is None,
        _prepare=_prepare,
        _validate_inputs=_validate_inputs,
        _history_binding=_history_binding,
    )
    result = records.with_coerced(result, coerced)
    return _with_completion_advisory(result, vault_root, manifest, matches[0].values, final)


def triage(
    vault_root: Path,
    collection: str | collections.CollectionManifest,
    *,
    plan_id: str,
    transition: Mapping[str, Any],
    expected_container_hash: str,
    expected_item_version: str,
    why: str,
    _prepare: Callable[[dict[str, Any]], None] | None = None,
    _validate_inputs: Callable[[], None] | None = None,
    _history_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply the deliberately narrow Planning transition workflow."""
    if not transition or set(transition) - TRIAGE_FIELDS:
        raise CollectionError("INVALID_PLAN_ARGUMENTS", "triage transition is invalid")
    manifest = record_governance.resolve_collection_for_mutation(vault_root, collection)
    require_planning_profile(manifest, "triage")
    record_governance.require_mutation_visibility(vault_root, manifest)
    _validate_public_text(why, "why")
    snapshot = record_formats.load_adapter(
        vault_root,
        manifest,
        authorize_path=record_governance.full_release_filter(vault_root),
    ).read()
    matches = [record for record in snapshot.records if record.identity.key == plan_id]
    if len(matches) != 1 or matches[0].ambiguous:
        if matches:
            raise CollectionError("AMBIGUOUS_RECORD", "plan identity is ambiguous")
        raise CollectionError("PLAN_NOT_FOUND", "plan was not found")
    if not triage_eligible(matches[0].values):
        raise CollectionError("INVALID_PLAN", "triage requires an active deliverable plan")
    if any(value is None and name not in {"area", "parent"} for name, value in transition.items()):
        raise CollectionError("INVALID_PLAN_ARGUMENTS", "triage transition is invalid")
    transition, coerced = coerce_supplied(manifest, transition)
    final = dict(matches[0].values)
    for name, value in transition.items():
        if value is None:
            final.pop(name, None)
        else:
            final[name] = value
    if context_refs.stored_values(final) == context_refs.stored_values(dict(matches[0].values)):
        raise CollectionError("INVALID_PLAN", "Planning triage does not change authored state")
    _check_final_item(vault_root, manifest, matches[0].values, final)
    _validate_relationships(vault_root, manifest, snapshot.records, plan_id, final)
    result = records.update_record(
        vault_root,
        manifest,
        item_key=plan_id,
        changes={name: value for name, value in transition.items() if value is not None},
        expected_container_hash=expected_container_hash,
        expected_item_version=expected_item_version,
        why=why,
        operation="triage",
        delete_fields=tuple(name for name, value in transition.items() if value is None),
        validate_snapshot=partial(_validate_final_relationships, vault_root),
        hold=_prepare is None,
        _prepare=_prepare,
        _validate_inputs=_validate_inputs,
        _history_binding=_history_binding,
    )
    result = records.with_coerced(result, coerced)
    return _with_completion_advisory(result, vault_root, manifest, matches[0].values, final)


def _status_needs(
    planning_values: PlanningValues,
    values: Mapping[str, Any],
    refused: Mapping[str, str],
    stored: Mapping[str, Any] | None,
) -> list[str]:
    """What the fields beside an item's status lack for it, one sentence for each rule.

    A refused value meets no rule. A refused status names no rule, so this names those that a planned and a
    committed status set, which the caller would meet next.
    """
    # The candidate, planned, active and blocked rules name shipped statuses,
    # which are fixed; a vault status takes only its class rule below.
    status = values.get("status")
    lifecycle = values.get("lifecycle")
    commitment = None if "commitment" in refused else values.get("commitment")
    horizon = None if "horizon" in refused else values.get("horizon")

    def lacking(*commitments: str, live: bool) -> list[str]:
        found = ["lifecycle active"] if live and lifecycle != "active" else []
        if commitment not in commitments:
            found.append("commitment " + " or ".join(commitments))
        if horizon in (None, "inbox"):
            found.append(outside_inbox())
        return found

    def outside_inbox() -> str:
        # A refused horizon already lists the values.
        return "horizon outside inbox" if "horizon" in refused else "horizon " + collections.listed_within(
            name for name in planning_values.values("horizon") if name != "inbox")

    if "status" in refused:
        rules = [] if commitment in ("considering", "committed") else ["planned needs commitment considering or committed"]
        rules += [] if commitment == "committed" else ["active and blocked need committed"]
        return rules + ([f"planned, active and blocked need {outside_inbox()}"] if horizon in (None, "inbox") else [])
    needs: list[str] = []
    if status == "candidate":
        needs = ["lifecycle active"] if lifecycle != "active" else []
        needs += [] if commitment in ("uncommitted", "committed") else ["commitment uncommitted or committed"]
        needs += ["horizon inbox"] if horizon != "inbox" else []
    elif status == "planned":
        needs = lacking("considering", "committed", live=True)
    # A finished item takes any commitment and horizon, as a cancelled one does: what was done needs no plan first.
    # nosemgrep: ep-word-membership -- shipped statuses, whose rules are fixed; a vault status takes its class rule below (old debt, C4)
    elif status in {"active", "blocked"}:
        needs = lacking("committed", live=True)
    reasons = [f"status {status} needs " + " and ".join(needs)] if needs else []
    if lifecycle == "archived":
        unchanged = stored is not None and all(
            stored.get(name) == values.get(name) for name in ("status", "lifecycle")
        )
        # A stored archived item stays readable after its status definition is removed.
        entry = (
            PlanningValues(None).find("status", status)
            if unchanged
            else _registered(planning_values, "status", status)
        )
        if (entry is None and not unchanged) or (
            entry is not None and entry.attributes["class"] == "open"
        ):
            reasons.append("only plans with a done or dropped status may be archived")
    return reasons


def _require_same_area_side(before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    if _is_area(before) != _is_area(after):
        raise CollectionError("INVALID_PLAN", "plans cannot cross the area boundary")


_SYSTEM_FIELDS = frozenset({"type", "collection_id", "plan_id", "schema_version", "item_version", "plan_audit"})


def declared_changes_refusal(
    manifest: collections.CollectionManifest, changes: Mapping[str, Any]
) -> CollectionError | None:
    """The refusal of an update's own changes by the declaration alone: a field it does not declare, or a required one deleted.

    `_normalize_changes` raises it, and a busy file-backed update gets it before it queues
    (`file_update_value_refusal`), so the two cannot disagree.
    """
    if set(changes) - set(manifest.schema.fields):
        return CollectionError("INVALID_PLAN", "changes include an undeclared field")
    for name, value in changes.items():
        spec = manifest.schema.fields.get(name)
        if value is None and name not in _OPTIONAL and (spec is None or spec.required):
            return CollectionError("INVALID_PLAN", "required fields cannot be deleted")
    return None


def file_update_value_refusal(
    vault_root: Path, manifest: collections.CollectionManifest, *, plan_id: str, changes: Mapping[str, Any],
    why: object, body: object,
) -> CollectionError | None:
    """The refusal that a file-backed update's own changes get from the manifest, in `update`'s order, or None.

    `update` reads the item before it judges its changes, so an item that the file does not hold leaves the
    refusal to the commit, as does any refusal of the changes that comes first (a system field, a value the
    schema cannot coerce). Guards come after the changes, so they never hide this one.
    """
    require_planning_profile(manifest, "update")
    record_governance.require_mutation_visibility(vault_root, manifest)
    _validate_public_text(why, "why")
    _validate_public_text(body, "body")
    snapshot = record_formats.load_adapter(
        vault_root, manifest, authorize_path=record_governance.full_release_filter(vault_root),
    ).read()
    matches = [record for record in snapshot.records if record.identity.key == plan_id]
    if len(matches) != 1 or matches[0].ambiguous or not isinstance(changes, Mapping):
        return None
    try:
        supplied, _ = coerce_supplied(manifest, changes)
    except CollectionError:
        return None
    if set(supplied) & _SYSTEM_FIELDS:
        return None
    return declared_changes_refusal(manifest, supplied)


def _normalize_changes(
    manifest: collections.CollectionManifest, changes: Mapping[str, Any]
) -> tuple[dict[str, Any], tuple[str, ...]]:
    if not isinstance(changes, Mapping):
        raise CollectionError("INVALID_PLAN_ARGUMENTS", "changes must be an object")
    if set(changes) & _SYSTEM_FIELDS:
        raise CollectionError("INVALID_PLAN", "system fields cannot be changed")
    if refusal := declared_changes_refusal(manifest, changes):
        raise refusal
    deleted: list[str] = []
    values: dict[str, Any] = {}
    for name, value in changes.items():
        if value is None:
            deleted.append(name)
        else:
            values[name] = value
    return values, tuple(deleted)


def _validate_relationships(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    records_in_snapshot: tuple[record_formats.Record, ...],
    plan_id: str | None,
    candidate: Mapping[str, Any] | None,
) -> None:
    """Validate the complete visible graph before a Planning write is staged."""
    plans: dict[str, dict[str, Any]] = {}
    stored = None
    for record in records_in_snapshot:
        # A busy file add uses this graph under the declaration read budget.
        request_budget.checkpoint()
        if record.ambiguous or record.identity.key in plans:
            _relation_error()
        values = dict(record.values)
        normalize_item(
            values,
            vault_root=vault_root,
            stored=record.values,
            apply_defaults=False,
            validate_motivation=motivation_is_governed(manifest),
        )
        plans[record.identity.key] = values
        if record.identity.key == plan_id:
            stored = record.values
    write = None
    if plan_id is not None and candidate is not None:
        plans[plan_id] = dict(candidate)
        write = HierarchyWrite(vault_root, plan_id, stored)
    validate_hierarchy(manifest, plans, write=write)


#: The fields through which a Planning item names another item of its collection. The hierarchy
#: rules in `validate_hierarchy` follow only these, which the named validator declares.
HIERARCHY_FIELDS = ("parent", "area")


@dataclass(frozen=True, slots=True)
class HierarchyWrite:
    """The one item a write changes, and the vault whose registry judges it."""

    vault_root: Path
    plan_id: str
    stored: Mapping[str, Any] | None


def _committed(values: Mapping[str, Any]) -> bool:
    # Old C4 debt: the required-parent rule names the shipped `committed` value.
    return values.get("commitment") == "committed"


def _in_inbox(values: Mapping[str, Any]) -> bool:
    """Whether an item waits in the inbox, where a promise may stand committed without a parent."""
    # Old C4 debt: the status rules name the shipped `inbox` value.
    return values.get("horizon") == "inbox"


def _tightens(stored: Mapping[str, Any] | None, values: Mapping[str, Any]) -> bool:
    """Whether a write can tighten an item's registry `parents` rule.

    A new item, a new kind or parent, a commitment that becomes committed, a
    committed item that leaves the inbox, or a lifecycle that becomes `active` can. Archiving, decommitting or editing other
    fields cannot, so those keep working after the kind's definition is removed.
    """
    if stored is None:
        return True
    return (
        stored.get("kind") != values.get("kind")
        # A parent ref an earlier release stored in the other scheme names the same parent.
        or context_refs.stored(stored.get("parent")) != context_refs.stored(values.get("parent"))
        or (_committed(values) and not _committed(stored))
        or (_committed(values) and _in_inbox(stored) and not _in_inbox(values))
        or (values.get("lifecycle") == "active" and stored.get("lifecycle") != "active")
    )


def _kind_values(write: HierarchyWrite | None, key: str, values: Mapping[str, Any]) -> PlanningValues:
    """The registry whose kind definitions judge one item's hierarchy.

    Only the item a write changes, and only when the write can tighten its
    rule, reads the vault registry. Every other item keeps the shipped kind
    rules, which no registry save or restore can move, so a stored hierarchy
    stays readable.
    """
    if write is None or write.plan_id != key or not _tightens(write.stored, values):
        return PlanningValues(None)
    return PlanningValues(write.vault_root)


def _kind_definition(write: HierarchyWrite | None, key: str, values: Mapping[str, Any]) -> Any:
    """The kind definition whose `parents` judge one item's hierarchy, from `_kind_values`.

    A withheld vault definition refuses the write.
    """
    kind = values["kind"]
    if write is None or write.plan_id != key or not _tightens(write.stored, values):
        return PlanningValues(None).find("kind", kind)
    definition = _registered(_kind_values(write, key, values), "kind", kind)
    if definition is None:
        _invalid("kind is not registered, so its parent rule is unknown")
    return definition


def _validate_children(
    manifest: collections.CollectionManifest,
    plans: Mapping[str, Mapping[str, Any]],
    write: HierarchyWrite,
) -> None:
    """Refuse a kind change that breaks a direct child's registry `parents`.

    `parents` constrains only the direct parent, so the direct children are
    every item a kind change can affect. A withheld child definition refuses;
    a removed one has no rule. Only a violation this write introduces refuses.
    """
    if write.stored is None or write.stored.get("kind") == plans[write.plan_id]["kind"]:
        return
    before, after = write.stored.get("kind"), plans[write.plan_id]["kind"]
    planning_values = PlanningValues(write.vault_root)
    for key, child in plans.items():
        request_budget.checkpoint()
        if key == write.plan_id or _relation_target(manifest, child.get("parent")) != write.plan_id:
            continue
        definition = _registered(planning_values, "kind", child["kind"])
        if definition is None:
            continue
        allowed = tuple(definition.attributes["parents"])
        if after not in allowed and before in allowed:
            _relation_error()


def validate_hierarchy(
    manifest: collections.CollectionManifest,
    plans: Mapping[str, Mapping[str, Any]],
    *,
    write: HierarchyWrite | None,
) -> None:
    """Planning's typed hierarchy over one complete set of plans, keyed by plan id.

    Areas carry no parent; a kind's `parents` name the kinds its parent may
    have, and a committed active item of a kind that has parents needs one
    outside the inbox;
    active plans point only at active targets; a child's area agrees with its
    parent's; there are no cycles; and nothing archived keeps an active child.
    `write` is the item a write changes, or None for a read. `_kind_definition`
    decides which definition judges each item, and `_validate_children` guards
    the direct children of a kind change; an item with no definition keeps
    every rule but the kind rules. This is the named validator
    ``planning.hierarchy.v1``.
    """
    if write is not None:
        _validate_children(manifest, plans, write)
    parents: dict[str, str] = {}
    for key, values in plans.items():
        request_budget.checkpoint()
        kind = values["kind"]
        active = values["lifecycle"] == "active"
        own = write is not None and key == write.plan_id
        parent = _relation_target_or_unknown(manifest, values.get("parent"))
        area = _relation_target_or_unknown(manifest, values.get("area"))
        if kind == "area":
            if parent is not None or area is not None:
                _relation_error()
            continue
        if area is not None:
            target = plans.get(area)
            if (
                target is None
                or target["kind"] != "area"
                or (active and target["lifecycle"] != "active")
            ):
                _rule_error(own, f"area takes {'an active' if active else 'an'} item of kind area")
        definition = _kind_definition(write, key, values)
        allowed = None if definition is None else tuple(definition.attributes["parents"])
        required_parent = active and _committed(values) and not _in_inbox(values) and bool(allowed)
        if allowed == ():
            if parent is not None:
                _rule_error(own, _item_parent_rule(write, key, values, allowed, own))
        elif parent is None:
            if required_parent:
                _rule_error(own, _parent_refusal_rule(
                    _kind_values(write, key, values), values, allowed, write.stored) if own else "")
        else:
            target = plans.get(parent)
            if (
                target is None
                or (allowed is not None and target["kind"] not in allowed)
                or (active and target["lifecycle"] != "active")
            ):
                if allowed is None:
                    _relation_error()
                _rule_error(own, _item_parent_rule(write, key, values, allowed, own))
            if (
                area is not None
                and target.get("area") is not None
                and area != _relation_target(manifest, target["area"])
            ):
                _relation_error()
            parents[key] = parent
    checked: set[str] = set()
    for start in parents:
        request_budget.checkpoint()
        visiting: set[str] = set()
        current = start
        while current in parents and current not in checked:
            request_budget.checkpoint()
            if current in visiting:
                _relation_error()
            visiting.add(current)
            current = parents[current]
        checked.update(visiting)


def _validate_final_relationships(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    snapshot: record_formats.AdapterSnapshot,
    plan_id: str,
    values: Mapping[str, Any],
    _body: str | None = None,
) -> None:
    stored = next(
        (record.values for record in snapshot.records if record.identity.key == plan_id), None
    )
    _require_same_area_side(values if stored is None else stored, values)
    normalize_item(
        values,
        vault_root=vault_root,
        stored=stored,
        apply_defaults=False,
        validate_motivation=motivation_is_governed(manifest),
    )
    _validate_declared_text(manifest, values)
    _validate_relationships(vault_root, manifest, snapshot.records, plan_id, values)


def _validate_declared_text(
    manifest: collections.CollectionManifest, values: Mapping[str, Any]
) -> None:
    """Refuse what a write cannot store before shared record hashing: unrenderable authored text, and more
    than the bound of `results` links on a collection that declares `results` as a list."""
    for name, value in values.items():
        if name in manifest.schema.fields:
            _validate_authored_text(value, name)
    results = manifest.schema.fields.get("results")
    # A legacy manifest may declare `results` as free text, so only the list form is bounded.
    if results is not None and results.type == "array":
        listed = values.get("results")
        if isinstance(listed, list) and len(listed) > _MAX_RESULTS:
            _invalid(f"results holds at most {_MAX_RESULTS} links", "results")


def completion_advisory(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any],
) -> dict[str, Any]:
    """The reply addition for an update that moves an item to a done-class status while `results` is empty.

    The update still commits. The advice applies only where the manifest declares `results`, because only
    there can the caller act on it. The status class comes from the Planning values registry, never from a
    status key, and a status the registry cannot place in a class gives no advice.
    """
    if before is None or before.get("status") == after.get("status") or after.get("results"):
        return {}
    if "results" not in manifest.schema.fields:
        return {}
    classes = PlanningValues(vault_root)
    # `done` is one of the three classes the registry's class protocol fixes (`planning_values.CLASSES`).
    if classes.planning_class(after.get("status")) != "done" or classes.planning_class(before.get("status")) == "done":
        return {}
    return {
        "no_result_linked": "This item is done and has no linked result. "
        "Set `results` to the record or page that holds its outcome."
    }


def _with_completion_advisory(
    result: dict[str, Any],
    vault_root: Path,
    manifest: collections.CollectionManifest,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> dict[str, Any]:
    if result.get("outcome") != "committed":
        return result
    return {**result, **completion_advisory(vault_root, manifest, before, after)}


def _validate_authored_text(value: Any, name: str) -> None:
    if type(value) is str:
        try:
            valid = len(value.encode("utf-8")) <= 32 * 1024
        except UnicodeEncodeError:
            valid = False
        if not valid:
            _invalid(f"{name} is invalid", name)
    elif isinstance(value, list):
        for item in value:
            _validate_authored_text(item, name)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _validate_authored_text(key, name)
            _validate_authored_text(item, name)


def _relation_target(manifest: collections.CollectionManifest, value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        _relation_error()
    parsed = parse_plan_ref(value)
    if parsed is None or parsed[0] != manifest.collection_id:
        _relation_error()
    return parsed[1]


def _relation_target_or_unknown(manifest: collections.CollectionManifest, value: Any) -> str | None:
    """`_relation_target`, with a foreign or malformed reference read as a target no item has.

    The empty string is no item's id, so such a reference refuses like a missing one.
    """
    try:
        return _relation_target(manifest, value)
    except CollectionError:
        return ""


def _relation_error() -> Never:
    raise _about(_RELATION_REFUSAL, ("area", "parent"), "INVALID_PLAN_RELATION")


def _item_parent_rule(
    write: HierarchyWrite | None, key: str, values: Mapping[str, Any], allowed: Sequence[str], own: bool
) -> str:
    """One item's parent rule; the item a write changes also gets the rules above it."""
    kinds = _kind_values(write, key, values) if own else None
    return _parent_rule(values["kind"], allowed, values["lifecycle"] == "active", kinds)


def _parent_rule(
    kind: str, parents: Sequence[str], active: bool, kinds: PlanningValues | None = None
) -> str:
    """The item's own parent rule, from the registry's `parents` for its kind.

    With `kinds`, the rule goes on up the chain: each parent kind's own rule, until a kind that
    takes no parent. An agent that creates the missing parent then meets no second refusal.
    """
    if not parents:
        return f"kind {kind} takes no parent"
    rules = [f"kind {kind} takes {'an active' if active else 'a'} parent of kind: {', '.join(parents)}"]
    seen = {kind}
    level = dict.fromkeys(name for name in parents if name != kind)
    while kinds is not None and level:
        upper: dict[str, None] = {}
        for name in level:
            request_budget.checkpoint()
            # Two parents can share an ancestor; its rule is named once.
            if name in seen:
                continue
            seen.add(name)
            try:
                definition = kinds.find("kind", name)
            except Unavailable:
                definition = None
            if definition is None:
                continue
            above = tuple(definition.attributes.get("parents") or ())
            if not above:
                rules.append(f"{name} takes no parent")
                continue
            rules.append(f"{name} takes {'an active' if active else 'a'} parent of kind: {', '.join(above)}")
            for item in above:
                request_budget.checkpoint()
                if item not in seen:
                    upper[item] = None
        level = upper
    return "; ".join(rules)


def _rule_error(own: bool, rule: str) -> Never:
    """Refuse a relationship and, for the item being written, state its own rule.

    The rule names nothing about any target, so a missing, withheld, wrong-kind or inactive
    target all refuse with one text. A stored item keeps the plain refusal: its rule is not
    the caller's to fix, and a read must not blame the caller for a stored item.
    """
    raise _rule_refusal(own, rule)


def _rule_refusal(own: bool, rule: str) -> CollectionError:
    refusal = _about(_RELATION_REFUSAL, ("area", "parent"), "INVALID_PLAN_RELATION")
    if own:
        refusal.details["rule"] = rule
    return refusal


def relation_refusal_message(error: CollectionError) -> str:
    """The public text of an `INVALID_PLAN_RELATION`: the bounded base plus a rule it carries.

    Only `_rule_error` sets a rule, so no other reason reaches the caller.
    """
    rule = error.details.get("rule")
    return f"{_RELATION_REFUSAL}; {rule}" if type(rule) is str else _RELATION_REFUSAL


def _validate_references(values: Mapping[str, Any]) -> None:
    """Refuse an `area` or a `parent` that is not spelled as a Planning reference. Whether the item exists is not read."""
    for name in ("area", "parent"):
        if name in values and (
            type(values[name]) is not str or parse_plan_ref(values[name]) is None
        ):
            if name == "area":
                _invalid(
                    "area must be evermatter://plan/<collection-uuid>/<plan-uuid>; "
                    "query this collection for collection_id and plan_id",
                    name,
                )
            _invalid(
                f"{name} must be a Planning reference "
                "(evermatter://plan/<collection-uuid>/<plan-uuid>); "
                "query this collection for collection_id and plan_id",
                name,
            )


def _validate_optional(values: Mapping[str, Any], *, validate_motivation: bool = True) -> None:
    start = _date(values.get(WINDOW_START), WINDOW_START) if WINDOW_START in values else None
    end = _date(values.get(WINDOW_END), WINDOW_END) if WINDOW_END in values else None
    if start is not None and end is not None and start > end:
        _invalid("window_start must not be after window_end", WINDOW_START, WINDOW_END)
    _validate_references(values)
    if "tags" in values:
        tags = values["tags"]
        if (
            not isinstance(tags, list)
            or len(tags) > 32
            or not all(type(tag) is str for tag in tags)
            or len(set(tags)) != len(tags)
        ):
            _invalid("tags must be a distinct bounded list", "tags")
        for tag in tags:
            _bounded_string(tag, "tag", 128, field="tags")
    _validate_evidence(values.get("progress_evidence"))
    _validate_execution(values.get("execution"))
    if validate_motivation:
        _validate_motivation(values.get("motivation"))


def _validate_motivation(value: Any) -> None:
    """Refuse anything but a bounded list of `exomem://memory/` refs.

    Motivation is a reference from a plan to the knowledge that motivates it,
    never the reverse: only `exomem://memory/` refs are accepted, so a
    `exomem://plan/...` reference (or any other malformed value) is refused
    the same way an invalid `progress_evidence` collection ref is refused.
    Planning items stay outside recall and the graph regardless — this field
    never becomes a relation-graph edge, it is validated shape only.
    """
    if value is None:
        return
    if not isinstance(value, list) or len(value) > 16:
        _invalid("motivation must be a bounded list", "motivation")
    for ref in value:
        if memory_refs.parse_memory_ref(ref) is None:
            _invalid("motivation reference is invalid", "motivation")


def _validate_evidence(value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, list) or len(value) > 16:
        _invalid("progress_evidence must be a bounded list", "progress_evidence")
    for descriptor in value:
        if not isinstance(descriptor, Mapping) or set(descriptor) != {"collection", "role", "view"}:
            _invalid(
                "each progress_evidence entry must be an object with exactly collection (a collection ref), "
                f"role ({' or '.join(EVIDENCE_ROLES)}) and view (a view name); progress notes go in why or body",
                "progress_evidence",
            )
        if memory_refs.parse_memory_ref(descriptor["collection"]) is None:
            _invalid("progress evidence collection is invalid", "progress_evidence")
        if descriptor["role"] not in EVIDENCE_ROLES:
            _invalid(f"progress evidence role must be one of: {', '.join(EVIDENCE_ROLES)}", "progress_evidence")
        _bounded_string(descriptor["view"], "progress evidence view", 128, field="progress_evidence")


def _validate_execution(value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, list) or len(value) > 16:
        _invalid("execution must be a bounded list", "execution")
    for descriptor in value:
        if not isinstance(descriptor, Mapping) or set(descriptor) not in (
            {"kind", "ref"},
            {"kind", "ref", "label"},
        ):
            _invalid("each execution entry must be an object with kind and ref, and optionally label", "execution")
        kind = descriptor.get("kind")
        if (
            not isinstance(kind, str)
            or len(kind.encode("ascii", "ignore")) != len(kind)
            or len(kind) > 64
            or not _EXECUTION_KIND.fullmatch(kind)
        ):
            _invalid("execution kind is invalid", "execution")
        _bounded_string(descriptor.get("ref"), "execution ref", 2048, field="execution")
        if "label" in descriptor:
            _bounded_string(descriptor["label"], "execution label", 256, field="execution")


def _date(value: Any, name: str) -> dt.date:
    if type(value) is not str:
        _invalid(f"{name} must be an ISO date", name)
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        _invalid(f"{name} must be an ISO date", name)


def _enum(value: Any, allowed: set[str] | frozenset[str], name: str) -> None:
    if type(value) is not str or value not in allowed:
        _invalid(f"{name} must be one of: {', '.join(sorted(allowed))}", name)


def _bounded_string(value: Any, name: str, maximum: int, *, field: str | None = None) -> None:
    try:
        valid = type(value) is str and bool(value) and len(value.encode("utf-8")) <= maximum
    except UnicodeEncodeError:
        valid = False
    if not valid:
        _invalid(f"{name} is invalid", field or name)


def _validate_public_text(value: Any, name: str) -> None:
    """Keep Planning's public mutation boundary inside its bounded error plane."""
    if type(value) is str:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            _invalid(f"{name} is invalid", name)


def _invalid(reason: str, *fields: str) -> Never:
    raise _about(reason, fields)


def _about(reason: str, fields: Iterable[str], code: str = "INVALID_PLAN") -> CollectionError:
    """A refusal of the values of `fields`. The kept row of the refused save records them (`write_intake_refused`)."""
    return CollectionError(code, reason, {"issues": [{"field": name, "code": code, "reason": reason} for name in fields]})


egress.register_projector("planning_query", _QUERY_EGRESS_KEYS | {_QUERY_NOTE_KEY}, validator=_validate_query_egress)
egress.register_projector(
    "planning_inspection",
    (
        "kind",
        "report_only",
        "contract",
        "snapshot",
        "source_versions",
        "diagnostics",
        "audit",
        "saved_views",
        *_OPTIONAL_INSPECTION_KEYS,
    ),
    validator=_validate_inspection_egress,
)
