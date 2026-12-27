"""Bounds of an agent-initiated ("automatic") Records collection creation and field addition.

`change_records` `create` takes `automatic: true` for a collection the agent starts on its own, under
the owner's `proactive_capture` setting. Without the flag a create behaves as it always has. With it
the server refuses `AUTOMATIC_CREATION_REFUSED`, creating nothing, unless every bound below holds.
The bounds hold on a file-only vault and on a store vault alike: each mode keeps its own create record.

`add_record` with `new_collection` is the one-call route to the same create: `minimal_manifest` drafts the
manifest from the row, and the create that follows carries the flag, so these bounds are the only ones.

`new_fields` on `add_record` and `edit_record` is the additive schema change under the same disposition: the fields
the call names are added to the collection and the row is written. `fields_to_add` types them from the values and
`require_field_bounds` is its one check; its field bound holds only for a collection that was created automatically.
Renaming, retyping or retiring a field goes through `restructure`.

`restructure` takes the same flag for a change of shape the agent starts on its own. `require_restructure_bounds` is the
one check, called by `restructure.resolve` for both storage modes: the disposition, the user's decisions in the shape
history, the field cap, the creation bounds of a split's new collection, and the daily count of automatic restructures.

The flag rests on the agent's word, as every agent-initiated write does. The bounds are not a security
boundary: they keep an eager agent from building sprawl, and a refusal costs one question, because the
way forward is the confirmed create without the flag. The flag never widens what a plain create allows.
"""

from __future__ import annotations

import datetime as dt
import json
import unicodedata
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Never

import yaml

from . import (
    kbdir,
    manifest_edit,
    measurement_units,
    memory_refs,
    restructure,
    sensitivity_classes,
    vault,
)
from . import structured_collections as collections
from .collection_store import import_time

#: Most item fields of an automatic collection that no saved import fills: a minimal schema, since a speculative field
#: costs every later row. A field that a saved import fills holds the file's real values, so it does not count.
#: 12 proved too few for one measured process (inputs, masses, temperatures, timings) and lost a correction.
MAX_FIELDS = 24
#: Most automatic creations per vault in `WINDOW`: stops an agent that loops from scattering collections. One saved
#: export often holds several tables, so the bound leaves room for them; it is a judgement, not a measurement.
MAX_PER_WINDOW = 10
#: Most automatic restructures of one collection in `WINDOW`: stops two sessions flipping a shape back and forth.
MAX_RESTRUCTURES_PER_WINDOW = 3
WINDOW = dt.timedelta(hours=24)

#: SQL for "this create transaction's receipt carries the automatic flag", on a `txns` row aliased `t`.
#: `json_valid` guards it so one unreadable receipt cannot fail the inventory or a create.
RECEIPT_IS_AUTOMATIC = "(CASE WHEN json_valid(t.receipt_json) THEN json_extract(t.receipt_json, '$.automatic') = 1 END)"

#: SQL for the ids of the store collections whose create transaction recorded the automatic flag: one read for all.
AUTOMATIC_COLLECTION_IDS = (
    f"SELECT c.collection_id FROM collections c JOIN txns t ON t.txn_id = c.created_txn WHERE {RECEIPT_IS_AUTOMATIC}"
)

#: A file collection's create writes this line under its audit event in the activity log. It names the
#: collection and the instant, since the log's own heading carries a date only. The audit reader keeps
#: only its own prefix, so an older release skips the line.
CREATE_LINE_PREFIX = "Records automatic-create-v1 "
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
#: Most bytes of rotated log archives that one inventory reads, newest first: its cost stays flat as history
#: grows, and a file collection it cannot place reports unknown rather than "not automatic". The bound is on
#: bytes, not files, because the rotation threshold sets each archive's size.
INVENTORY_ARCHIVE_BYTES = 8 * 1024 * 1024

_CREATE_ACT = "create it without `automatic`"
_FIELD_ACT = "add it with a confirmed `revise` of the collection"
_SAVE_WITHOUT_FIELD = (
    "save the rest of the row now without the new fields, and tell the user each field that was not added and its value"
)
_RESTRUCTURE_ACT = "restructure without `automatic`"
#: The Unicode general categories that can end a line in a title: control characters and the line and paragraph
#: separators. A closed set that the Unicode standard fixes.
_LINE_BREAKING = frozenset({"Cc", "Zl", "Zp"})
#: The one directory under the collection folder where a minimal collection keeps its rows.
_ROWS_SOURCE = "Items"


def _way_forward(disposition: str, noun: str, act: str) -> str:
    """The next step after a refusal. Under `off` the agent starts nothing, so the confirmed call is for what the user asked for."""
    if disposition == "off":
        return f"{act} only if the user asked for it"
    return f"propose the {noun} to the user, and {act} after they confirm"


def _refuse(bound: str, reason: str, **details: Any) -> Never:
    # A bound other than the disposition is checked only after the disposition allowed the call, so it is silent.
    way = _way_forward(details.get("disposition", "silent"), "collection", _CREATE_ACT)
    raise collections.CollectionError("AUTOMATIC_CREATION_REFUSED", f"{reason}; {way}", {"bound": bound, **details})


def allows_automatic(disposition: str) -> bool:
    """Whether a create may carry `automatic` under this `proactive_capture`: only silent capture starts one unasked."""
    return disposition == "silent"


def require_view_capture(proposal: Mapping[str, Any]) -> None:
    """Refuse an unasked `records.save_view` outside silent capture, handing back the view and the save to confirm.

    A saved formula is structure the agent chose, so it follows the setting that an added field follows. The save
    without `automatic` is the confirmed route, because no other write stores a SQL view's statement.
    """
    from . import envelope

    disposition = envelope.active()["proactive_capture"]
    if allows_automatic(disposition):
        return
    way = _way_forward(disposition, "view", "save it without `automatic`")
    retry = {"action": "save_view", "collection": proposal["collection"], **proposal["view"]}
    raise collections.CollectionError(
        "AUTOMATIC_VIEW_REFUSED", f"saving a view unasked needs proactive_capture silent, and it is {disposition}; {way}",
        {"bound": "proactive_capture", "disposition": disposition, "proposal": dict(proposal), "retry_call": retry})


def require_bounds(
    vault_root: Path, manifest_path: str, manifest_text: str, *, refuse: Callable[..., Never] = _refuse
) -> None:
    """Refuse an automatic create whose caller or manifest is outside the bounds that read no create record.

    The daily bound reads them, so `require_daily_room` checks it under the writer's own lock. `refuse` raises the
    refusal: a split's new collection passes the same bounds and refuses in its own call's code.
    """
    from . import envelope

    disposition = envelope.active()["proactive_capture"]
    if not allows_automatic(disposition):
        refuse(
            "proactive_capture",
            f"automatic creation needs proactive_capture silent, and it is {disposition}",
            disposition=disposition,
        )
    root = Path(vault_root)
    manifest = collections.parse_manifest_bytes(root, root / manifest_path, manifest_text.encode("utf-8"))
    if manifest.semantic_profile != "records":
        refuse("profile", "automatic creation is for Records collections", semantic_profile=manifest.semantic_profile)
    if not manifest.schema.natural_key:
        refuse("natural_key", "an automatic collection declares a natural key, so a repeated item updates its row")
    front = vault.parse_frontmatter(manifest_text)[0]
    total = field_count(manifest.schema.fields, imported=imported_fields(front))
    if total > MAX_FIELDS:
        refuse(
            "fields", f"an automatic collection has at most {MAX_FIELDS} item fields that no saved import fills",
            fields=total, maximum=MAX_FIELDS,
        )
    # An allowlist of the keys `minimal_manifest` and a drafted import emit: the manifest grows keys (views, rollups, claims, capture,
    # templates, presentation) that a denylist would miss, and each one is structure that a confirmed create makes.
    declared = [
        *sorted(set(front) - _MANIFEST_KEYS),
        *(f"item_schema.{key}" for key in sorted(set(front["item_schema"]) - _ITEM_SCHEMA_KEYS)),
    ]
    if declared:
        refuse("authored_features", f"an automatic collection declares no {', '.join(declared)}", declared=declared)


def field_count(fields: Mapping[str, collections.FieldSpec], *, imported: frozenset[str] = frozenset()) -> int:
    """Every declared item field that a saved import does not fill (`imported`): each one counts, and so does each
    property of an object field or of an array's items. A top-level field that declares a reference does not count:
    the bound is on content every later row carries, and a child collection needs its link to the parent besides.
    Neither does the row's own `sensitivity` list, so the bound never costs a row its label."""

    def nested(spec: collections.FieldSpec) -> int:
        return field_count(spec.properties) + (nested(spec.items) if spec.items is not None else 0)

    return sum(1 + nested(spec) for name, spec in fields.items()
               if name not in imported and spec.references is None
               and not (name == sensitivity_classes.FIELD and spec.type == "array"))


def imported_fields(front: Mapping[str, Any]) -> frozenset[str]:
    """The item fields that a saved import of this manifest fills: every target that one of its mappings names.

    The manifest answers it, at creation and at each later addition; a create or revise has already proved each
    saved import against the fields (`importer.saved_imports`).
    """
    names: set[str] = set()
    declared = front.get(IMPORTS_KEY)
    for spec in declared.values() if isinstance(declared, Mapping) else ():
        mapping = spec.get("mapping") if isinstance(spec, Mapping) else None
        if not isinstance(mapping, Mapping):
            continue
        fields = mapping.get("fields")
        names.update(name for name in (fields if isinstance(fields, Mapping) else ()) if isinstance(name, str))
        time = mapping.get("time")
        if isinstance(time, Mapping):
            names.update(time[key] for key in import_time.TIME_TARGETS if isinstance(time.get(key), str))
    return frozenset(names)


@dataclass(frozen=True, slots=True)
class MinimalCollection:
    """The collection that `add_record` with `new_collection` creates from one row."""

    manifest_path: str
    manifest_text: str
    natural_key: tuple[str, ...]
    fields: dict[str, str]


def _is_calendar_date(value: str) -> bool:
    """Whether `value` is an ISO calendar date, `YYYY-MM-DD`: a format check on the value, not a reading of it."""
    try:
        return dt.date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _label_type(name: str, value: Any) -> dict[str, Any] | None:
    """The declaration of a row's own `sensitivity` field, or None for any other field or value.

    It is the one list that a row carries by contract, so one row does declare it: a refused label would be left out,
    and the row would be stored as if nobody had judged it. An empty list declares it too, so a later row can use it.
    One class written as a string is a list of one, which the row's write then stores (`record_memory._as_row_call`).
    """
    named = [value] if isinstance(value, str) else value
    if name != sensitivity_classes.FIELD or not isinstance(named, list) or not all(isinstance(key, str) for key in named):
        return None
    return {"type": "array", "items": {"type": "string"}}


def _field_type(value: Any, vault_root: Path | None = None) -> str | dict[str, Any] | None:
    """The field type of one value's JSON shape, or None when a single value gives it no scalar type.

    A measured value, `{value, unit}`, types a number field with that unit even when its value is still null: the
    unit says what the field holds. An unknown or ambiguous unit refuses with the units it could mean.
    """
    if measurement_units.is_measured(value):
        try:
            return {"type": "number", "unit": measurement_units.resolve(vault_root, value["unit"]).key}
        except measurement_units.UnitError as error:
            raise collections.CollectionError(
                error.code, error.reason, {"candidates": list(error.candidates)} if error.candidates else {},
            ) from None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        # One value cannot tell a whole-number field from a decimal one, and a `number` field takes both.
        return "number"
    if isinstance(value, str):
        return "date" if _is_calendar_date(value) else "string"
    return None


#: The manifest key of a collection's saved imports, the one key beyond a minimal manifest's that an automatic create
#: may declare: a drafted import saves its mapping there, so a newer file of the same kind imports by name.
IMPORTS_KEY = "imports"


def field_spec(field_type: str | Mapping[str, Any], required: bool = False) -> dict[str, Any]:
    """One declared field: a type name, or a whole declaration such as an array's with its items."""
    spec = {"type": field_type} if isinstance(field_type, str) else dict(field_type)
    return {**spec, **({"required": True} if required else {})}


def storage_block(strategy: str) -> dict[str, Any]:
    """The `storage` declaration of a new collection that keeps its rows under `strategy`."""
    return {"strategy": strategy, "source": _ROWS_SOURCE, "format_version": collections.STORAGE_FORMAT_VERSION}


def _minimal_front(
    title: str, collection_id: str, storage: str, natural_key: Sequence[str],
    fields: Mapping[str, str | Mapping[str, Any]], imports: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The frontmatter of a minimal collection: the only structure an automatic create may declare."""
    return {
        "type": "collection",
        **dict((memory_refs.identity_entry(collection_id),)),
        "title": title,
        "semantic_profile": "records",
        "collection_version": collections.COLLECTION_VERSION,
        "schema_version": 1,
        "lifecycle": "active",
        "storage": storage_block(storage),
        "item_schema": {
            "natural_key": list(natural_key),
            "fields": {name: field_spec(field_type, name in natural_key) for name, field_type in fields.items()},
        },
        **({IMPORTS_KEY: dict(imports)} if imports is not None else {}),
    }


#: The manifest keys, and the `item_schema` keys, that an automatic create may declare: read from the draft itself,
#: so the allowlist and what `minimal_manifest` writes cannot drift apart.
_DRAFT_SHAPE = _minimal_front("", "", "", (), {}, imports={})
_MANIFEST_KEYS = frozenset(_DRAFT_SHAPE) | set(memory_refs.IDENTITY_KEYS)
_ITEM_SCHEMA_KEYS = frozenset(_DRAFT_SHAPE["item_schema"])


@dataclass
class FirstRow:
    """A new store collection's first row, which the store's create commits in its own transaction (design D11).

    ``selector`` is the drafted manifest path, ``arguments`` the plain append's (`CollectionWriter.append_arguments`)
    and ``request_id`` the call's own identity. The create sets ``reply``, the row's append reply, once it commits.
    """

    selector: str
    arguments: dict[str, Any]
    request_id: str | None
    reply: dict[str, Any] | None = None


# The facade's signature is the tool's schema, so the row reaches the store's create here and not as an argument.
# Only `record_memory._append_creating` sets it, around its one create call.
_FIRST_ROW: ContextVar[FirstRow | None] = ContextVar("evermatter_first_row", default=None)


@contextmanager
def carrying(row: FirstRow | None) -> Iterator[None]:
    """Let the create of ``row.selector`` in this block commit ``row`` with it."""
    token = _FIRST_ROW.set(row)
    try:
        yield
    finally:
        _FIRST_ROW.reset(token)


def carried_row(manifest_path: str) -> FirstRow | None:
    """The first row that the create of ``manifest_path`` commits with it, or None."""
    row = _FIRST_ROW.get()
    return row if row is not None and row.selector == manifest_path else None


def creates_from_row(action: Any, collection: Any, new_collection: Any) -> bool:
    """Whether this call starts the collection that `collection` names from its row: an append that carries
    `new_collection` and names a bare title, not a manifest path. The call's dispatch and the store route decide
    on this alone, so a call that creates is routed to the thread that creates."""
    from . import collection_refs  # imports record_governance, which imports this module

    return (
        action == "append" and new_collection is not None and isinstance(collection, str)
        and not collection_refs.names_a_manifest(collection.strip())
    )


def minimal_manifest(
    vault_root: Path, title: str, item: Mapping[str, Any], natural_key: Sequence[str],
    references: Mapping[str, str] | None = None,
) -> MinimalCollection:
    """The minimal Records collection that holds `item` as its first row.

    One field per key of `item`, typed from its value; the declared natural key is required, so a row
    without a complete key is refused by the ordinary validation and a repeated row updates its own. A key
    that `item` does not carry is declared as a string, so that same validation names it. No views,
    rollups or derived rows; `references` maps a field to the id of the collection it refers to, which the create's
    own reference check then judges. Storage is what this vault creates: sqlite beside a collection
    store, Markdown items without one (`records.require_create_storage` is the authority). The bounds
    stay `require_bounds` and the daily count's: this only drafts.
    """
    if not usable_title(title):
        raise collections.CollectionError(
            "INVALID_COLLECTION_REFERENCE", "`collection` is not a usable collection title: name it in plain words"
        )
    fields: dict[str, str | dict[str, Any]] = {}
    for name, value in item.items():
        field_type = _label_type(name, value) or _field_type(value, vault_root)
        if field_type is None and name not in natural_key and name not in (references or {}):
            raise collections.CollectionError(
                "INVALID_ITEM",
                f"field {name!r} holds null, a list or an object, which new_collection cannot type from one row: "
                "give it a string, number, boolean or {value, unit}, or create the collection with records.create",
            )
        fields[name] = field_type or "string"
    for name in natural_key:
        fields.setdefault(name, "string")
    for name, target in (references or {}).items():
        fields[name] = {"type": "string", "references": {"collection": target}}
    manifest = _minimal_front(title, memory_refs.new_id(), create_storage(vault_root), natural_key, fields)
    return MinimalCollection(
        manifest_path(vault.sanitize_title_filename(title)), manifest_text(manifest), tuple(natural_key), fields
    )


def usable_title(title: str) -> bool:
    """Whether `title` can name a minimal collection: it gives a folder name, and it stays on one line.

    The title is kept verbatim in the manifest: a control character or a line or paragraph separator would start a
    second line. Other spaces and format characters (a no-break space, a right-to-left mark) are ordinary text.
    """
    return bool(vault.sanitize_title_filename(title)) and not any(
        unicodedata.category(character) in _LINE_BREAKING for character in title
    )


def create_storage(vault_root: Path) -> str:
    """The storage that a minimal collection takes here: sqlite beside a collection store, Markdown items without one."""
    from .collection_store import ownership

    return "markdown-items" if ownership.file_only(vault_root) else collections.SQLITE_STORAGE


def manifest_path(folder: str) -> str:
    """Where a minimal collection's manifest lives, from its title made a folder name."""
    return kbdir.managed_join(f"Records/{folder}/_collection.md")


def manifest_text(front: Mapping[str, Any]) -> str:
    """A minimal manifest's text: its frontmatter and no body."""
    return "---\n" + yaml.safe_dump(dict(front), sort_keys=False, allow_unicode=True) + "---\n"
def now_stamp() -> str:
    """The instant a record of a collection's shape carries: UTC, to the second, the form its `committed_at` takes."""
    return dt.datetime.now(dt.UTC).strftime(_STAMP)


def create_line(collection_id: str) -> str:
    """The activity-log line that marks a file collection's create as automatic."""
    return CREATE_LINE_PREFIX + json.dumps({"collection_id": collection_id, "at": now_stamp()}, separators=(",", ":"))


def _file_creates(
    vault_root: Path, *, since: dt.datetime | None = None, max_archive_bytes: int | None = None
) -> tuple[list[dict[str, str]], bool]:
    """The automatic creates that the activity log records, and whether the read covered the whole log.

    `since` skips the archives that predate it, which never loses a create inside the window.
    A line that does not parse raises: a create it recorded would go uncounted.
    """
    lines, complete = vault.operation_log_lines(
        vault_root, CREATE_LINE_PREFIX, rotated_since=None if since is None else since.timestamp(),
        max_archive_bytes=max_archive_bytes,
    )
    creates = []
    for line in lines:
        event = json.loads(line.removeprefix(CREATE_LINE_PREFIX))
        if not (isinstance(event, dict) and isinstance(event.get("collection_id"), str) and isinstance(event.get("at"), str)):
            raise ValueError("an automatic-create line carries no collection and instant")
        creates.append(event)
    return creates, complete


def file_created_ids(vault_root: Path) -> tuple[frozenset[str], bool] | None:
    """The collections whose file create was automatic, and whether the read covered the whole log.

    None is a log that cannot be read. The inventory runs on every discovery, so its archive budget
    bounds both bytes and file opens.
    """
    try:
        creates, complete = _file_creates(vault_root, max_archive_bytes=INVENTORY_ARCHIVE_BYTES)
    except (vault.PathGuardError, OSError, ValueError):
        return None
    return frozenset(event["collection_id"] for event in creates), complete


def require_daily_room(vault_root: Path, connection: Any = None, *, refuse: Callable[..., Never] = _refuse) -> None:
    """Refuse the creation that would be the `MAX_PER_WINDOW`-th plus one in `WINDOW`.

    Each storage mode counts its own create record. A store vault counts the collections' create
    transactions: `collections` holds tens of rows, so that is a small join by primary key, never a scan
    of the transaction log. A file vault counts the activity log's create lines: the live log, plus an
    archive only when it was rotated inside the window. `committed_at` and the line's instant share one
    form, so the text comparison orders by time. A vault whose store came after file collections counts
    both, so `connection` is the store's when it has one. The caller holds the mutation lock.
    """
    since = dt.datetime.now(dt.UTC) - WINDOW
    cutoff = since.strftime(_STAMP)
    created = 0
    if connection is not None:
        (created,) = connection.execute(
            "SELECT COUNT(*) FROM collections c JOIN txns t ON t.txn_id = c.created_txn "
            f"WHERE t.committed_at >= ? AND {RECEIPT_IS_AUTOMATIC}",  # noqa: S608 - a module constant, no input
            (cutoff,),
        ).fetchone()
    try:
        created += sum(1 for event in _file_creates(vault_root, since=since)[0] if event["at"] >= cutoff)
    except (vault.PathGuardError, OSError, ValueError):
        refuse("daily", "the activity log could not be read to count the automatic creations in the last 24 hours")
    if created >= MAX_PER_WINDOW:
        refuse(
            "daily",
            f"this vault created {created} collections automatically in the last 24 hours, the most allowed",
            created=created,
            maximum=MAX_PER_WINDOW,
        )


def _refuse_fields(bound: str, reason: str, **details: Any) -> Never:
    way = _way_forward(details.get("disposition", "silent"), "field", _FIELD_ACT)
    if bound == "fields":
        # Without this, an agent at the bound drops the whole row, and a correction the row carried is lost.
        way = f"{_SAVE_WITHOUT_FIELD}; {way}"
    raise collections.CollectionError("AUTOMATIC_FIELDS_REFUSED", f"{reason}; {way}", {"bound": bound, **details})


def read_new_fields(new_fields: Any, row: Mapping[str, Any]) -> tuple[Any, Mapping[str, Any]]:
    """`new_fields` as a list of names and the row it goes with, from the forms that agents send.

    An agent often gives each new field its type, `{"price": {"type": "number"}}`, and a number whose unit nobody
    stated as `{"value": 5}`. The first is read as the names alone when every type is the one that the row's value gives, and
    the second as its number. Any other form comes back as it was sent, for the write to refuse.
    """
    typed = isinstance(new_fields, Mapping)
    if not typed and not (isinstance(new_fields, list) and all(isinstance(name, str) for name in new_fields)):
        return new_fields, row
    row = {**row, **{name: row[name]["value"] for name in new_fields if _is_number_without_unit(row.get(name))}}
    if typed and new_fields and all(name in row and _gives(spec, row[name]) for name, spec in new_fields.items()):
        return list(new_fields), row
    return new_fields, row


def _is_number_without_unit(value: Any) -> bool:
    return (
        isinstance(value, Mapping) and not set(value) - {"value", "unit"} and value.get("unit") is None
        and isinstance(value.get("value"), int | float) and not isinstance(value["value"], bool)
    )


def _gives(spec: Any, value: Any) -> bool:
    """Whether `spec`, a type name or `{type, unit}`, says no more than the declaration that `value` gives its field."""
    spec = {"type": spec} if isinstance(spec, str) else spec
    if not isinstance(spec, Mapping) or set(spec) - {"type", "unit"}:
        return False
    if measurement_units.is_measured(value):
        given = {"type": "number", "unit": value["unit"]}
    else:
        given = {"type": _field_type(value)}
    return all(spec[key] == given.get(key) for key in spec)


def fields_to_add(
    manifest: collections.CollectionManifest, values: Mapping[str, Any], vault_root: Path | None = None,
    references: Mapping[str, str] | None = None,
) -> dict[str, str | dict[str, Any]]:
    """The fields `values` names that `manifest` does not declare yet, each typed from its value.

    A name the collection already declares adds nothing, so a replayed call is the same call, and the row's own
    validation judges its value against the declared type: `new_fields` never retypes a field. A new field whose
    value gives no scalar type (null, a list, an object other than `{value, unit}`) cannot be typed from one row.
    `references` maps a new field to the id of the collection it refers to.
    """
    added: dict[str, str | dict[str, Any]] = {}
    for name, value in values.items():
        if name in manifest.schema.fields:
            continue
        if name in (references or {}):
            added[name] = {"type": "string", "references": {"collection": references[name]}}
            continue
        field_type = _label_type(name, value) or _field_type(value, vault_root)
        if field_type is None:
            _refuse_fields(
                "field_type", f"field {name!r} holds null, a list or an object, which new_fields cannot type from one row",
                field=name,
            )
        added[name] = field_type
    return added


def created_automatically(vault_root: Path, collection_id: str, *, store_created: bool | None) -> bool:
    """Whether the collection's own create record says that its create was automatic.

    A store collection's record is its create transaction's receipt, which the caller read on the store thread
    (`store_created`); None means a file collection, whose record is the activity log's create line.
    """
    if store_created is not None:
        return store_created
    found = file_created_ids(vault_root)
    # An unreadable log, or a bounded read that ends before the id, answers "not automatic": that wrong call
    # costs one collection that grows past `MAX_FIELDS`, and a refused write would cost the owner more.
    return found is not None and collection_id in found[0]


def require_field_bounds(
    vault_root: Path, manifest: collections.CollectionManifest, manifest_text: str, added: Mapping[str, Any], *,
    store_created: bool | None,
) -> None:
    """Refuse an automatic addition of `added` to `manifest` unless the disposition allows it and the field bound holds.

    The field bound stops an agent's own collections from sprawling, so it applies only to a collection that was
    itself created automatically: it holds at most `MAX_FIELDS` item fields after an addition. A collection the owner
    made, or one a confirmed create made, takes any number of added fields, since its width is the owner's choice.
    The create record is read only when the count is over the bound; `store_created` is the store's answer, if any.
    """
    from . import envelope

    disposition = envelope.active()["proactive_capture"]
    if disposition != "silent":
        _refuse_fields(
            "proactive_capture",
            f"adding a field automatically needs proactive_capture silent, and it is {disposition}",
            disposition=disposition,
        )
    imported = imported_fields(vault.parse_frontmatter(manifest_text)[0])
    total = field_count(manifest.schema.fields, imported=imported) + sum(
        1 for name, spec in added.items()
        if not (isinstance(spec, Mapping) and "references" in spec) and name != sensitivity_classes.FIELD)
    if total > MAX_FIELDS and created_automatically(vault_root, manifest.collection_id, store_created=store_created):
        _refuse_fields(
            "fields",
            f"an automatic collection holds at most {MAX_FIELDS} item fields that no saved import fills, "
            f"and this addition would leave {total}",
            fields=total,
            maximum=MAX_FIELDS,
        )


def with_added_fields(manifest_text: str, added: Mapping[str, str | Mapping[str, Any]]) -> str:
    """`manifest_text` with one declaration per `added` field at the end of `item_schema.fields`, every other byte kept.

    A layout that has no line to extend (a `fields` mapping in flow style) is refused, which leaves the confirmed `revise`.
    """
    edit = manifest_edit.ManifestEdit(manifest_text)
    try:
        for name, field_type in added.items():
            edit.add_entry(("item_schema", "fields"), name, field_spec(field_type))
    except manifest_edit.ManifestLayoutError as layout:
        _refuse_fields("layout", f"a field cannot be added in place to this collection's manifest: {layout.reason}")
    return edit.text


def _refuse_restructure(bound: str, reason: str, **details: Any) -> Never:
    way = _way_forward(details.get("disposition", "silent"), "change in plain words", _RESTRUCTURE_ACT)
    raise collections.CollectionError("AUTOMATIC_RESTRUCTURE_REFUSED", f"{reason}; {way}", {"bound": bound, **details})


def _refuse_split(bound: str, reason: str, **details: Any) -> Never:
    """A split's new collection fails a creation bound: the same bound, refused in this call's code."""
    _refuse_restructure(bound, f"the new collection is outside the creation bounds: {reason}", creation=True, **details)


def _domains(step: Mapping[str, Any]) -> set[tuple[str, ...]]:
    """What a step changes: the fields it names, the collection's key, or the collection (and the fields it renames).

    Read from the parameters that the step schema gives each kind, never from a field or a collection name. A merge or
    its undo renames each field its `mapping` names, so those fields are in its domains beside the collection.
    """
    if step["step"] == restructure.TAKEN:
        return {("field", name) for name in step["decided"]}
    if "field" in step:
        return {("field", name) for name in (step["field"], step.get("to")) if name is not None}
    if "key" in step:
        return {("key",)}
    mapping = step.get("mapping") or {}
    return {("collection",), *(("field", name) for name in (*mapping, *mapping.values()))}


def _standing(history: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The entries of the user's decisions about this collection that no later entry undid, newest first.

    A decision is an entry whose origin names the user (`restructure.CREATE_ORIGINS`). A `declined` entry records a
    proposal and decided nothing. An entry that another list's restructure wrote here decided about that list; what
    it carried over is read by `_domains`.
    """
    undone = {entry["undoes"] for entry in history if entry["undoes"] is not None}
    return [entry for entry in history if entry["id"] not in undone and (
        entry["origin"] in restructure.CREATE_ORIGINS if restructure.taken_from(entry) is None
        else bool(restructure.taken_from(entry)["decided"]))]


def _decision_changed(history: Sequence[Mapping[str, Any]], steps: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The shape-history entry of a user's decision that `steps` would change, or None.

    Its steps protect what they changed. A creation entry holds no steps, so a design the user described protects
    all of it, and an automatic step may only add a field, which changes none of it. Putting a list away hides every
    decision about it. An undo that the call performs is not recorded yet, so an automatic undo of a user's change
    finds that change and refuses.
    """
    touched = set().union(*map(_domains, steps))
    away = any(step["step"] == "retire" for step in steps)
    for entry in _standing(history):
        if not entry["steps"]:
            if entry["origin"] == "user_design" and not restructure.adds_only(steps):
                return entry
        elif away or touched & set().union(*map(_domains, entry["steps"])):
            return entry
    return None


def user_made(history: Sequence[Mapping[str, Any]], *, automatic: Callable[[], bool]) -> bool:
    """Whether the user made or approved this list, or one whose rows it took in.

    Its first entry says who made it. A list older than the shape history has no such entry, so `automatic`, the
    create's own record, answers; a list that neither of them places counts as the user's.
    """
    if any((taken := restructure.taken_from(entry)) is not None and taken["user_made"] for entry in history):
        return True
    created = next((entry for entry in history if not entry["steps"]), None)
    return created["origin"] != "automatic" if created is not None else not automatic()


def _put_out_of_sight(
    history: Sequence[Mapping[str, Any]], steps: Sequence[Mapping[str, Any]], automatic: Callable[[], bool]
) -> str | None:
    """What `steps` would take from the user's sight or call by another name in a list that the user made, or None.

    A rename, a new key, a merge or a split keeps everything the user kept where a read finds it. These three do not.
    A field that the agent added on its own is not the user's, so the agent may set it aside again.
    """
    own = {step["field"] for entry in history if entry["origin"] == "automatic"
           for step in entry["steps"] if step["step"] == "add_field"}
    said = {"retire": "put away a list", "retitle": "change the name of a list", "retire_field": "set aside a detail of a list"}
    found = next((said[step["step"]] for step in steps if step["step"] in said and step.get("field") not in own), None)
    return found if found is not None and user_made(history, automatic=automatic) else None


def carried_decisions(
    history: Sequence[Mapping[str, Any]], fields: Sequence[str], natural_key: Sequence[str]
) -> list[str]:
    """The fields of a list whose shape the user decided: what a list that takes its rows in must protect too."""
    decided: set[str] = set()
    for entry in _standing(history):
        if not entry["steps"] and entry["origin"] == "user_design":
            return list(fields)
        for domain in set().union(*map(_domains, entry["steps"])) if entry["steps"] else ():
            decided.update(natural_key if domain == ("key",) else domain[1:])
    return [name for name in fields if name in decided]


def window_start() -> str:
    """The instant `WINDOW` ago, in the form a shape-history entry's `at` and `committed_at` take."""
    return (dt.datetime.now(dt.UTC) - WINDOW).strftime(_STAMP)


def counts_toward_window(entry: Mapping[str, Any], undos: Collection[str]) -> bool:
    """Whether the daily bound counts a shape-history entry: an automatic restructure that adds no field only.

    A plain undo is not counted: it puts back a change that was counted. An undo of an undo is counted like any
    restructure, since two sessions that each undo the other's last change flip the shape back and forth (design
    decision 4). `undos` holds the id of each entry that is itself an undo.

    `shape_history.counted_since` states the same rule as SQL over the entry's indexed columns. This copy serves
    file-only collections and goes with file mode when move-structured-collections-to-sqlite retires it (phase P6).
    """
    return (
        entry["origin"] == "automatic" and not restructure.adds_only(entry["steps"])
        and (entry["undoes"] is None or entry["undoes"] in undos)
    )


def _field_total(vault_root: Path, path: str, text: str) -> int | None:
    """The item fields a manifest declares, or None for a text that does not parse (the validation that follows names why)."""
    root = Path(vault_root)
    try:
        manifest = collections.parse_manifest_bytes(root, root / path, text.encode("utf-8"))
        return field_count(manifest.schema.fields, imported=imported_fields(vault.parse_frontmatter(text)[0]))
    except collections.CollectionError:
        return None


def require_restructure_bounds(
    text: str,
    planned: restructure.Plan,
    steps: Sequence[Mapping[str, Any]],
    undoes: str | None,
    history: Sequence[Mapping[str, Any]],
    *,
    vault_root: Path,
    collection_id: str,
    path: str,
    counted: Callable[[str, str], int] | None = None,
    histories: Callable[[str], Sequence[Mapping[str, Any]]] | None = None,
    created: Callable[[str], bool] | None = None,
    connection: Any = None,
    begun: Callable[[restructure.Change], bool] | None = None,
) -> None:
    """Refuse an automatic restructure of the collection `collection_id` unless every bound holds.

    `text` is the manifest the call started from, `planned` the proven plan of `steps` (an undo's inverse when `undoes`
    names the entry), and `history` the collection's shape-history entries, newest first. `histories` reads those of
    another collection that a move reaches: the user's decisions and the daily count hold there too. `counted` is the
    store's own count of a collection's entries that `counts_toward_window` since a cutoff, one indexed query; without
    it the count reads `history`, which a file collection's call has already read whole. `created` is the store's answer to whether a
    collection's create was automatic; without it a file collection's create line answers. The field bound, like
    `require_field_bounds`, applies only to a collection created automatically, and asks only when a change would
    leave one over the bound. `connection` is the store's, for the creation count of a split. `begun` says whether a
    split's new collection was already made by the store's admitted create, which passed the creation bounds itself
    and now counts among the day's creations, so this call does not count it again. The caller holds the mutation
    lock, so two calls cannot both pass the count.
    """
    from . import envelope

    disposition = envelope.active()["proactive_capture"]
    if not allows_automatic(disposition):
        _refuse_restructure(
            "proactive_capture",
            f"an automatic restructure needs proactive_capture silent, and it is {disposition}",
            disposition=disposition,
        )
    decision = _decision_changed(history, steps)
    if decision is not None:
        _refuse_restructure(
            "decision",
            "a step changes what the user decided about this list",
            decision=decision["id"], decided_by=decision["origin"], decided_at=decision["at"],
        )
    automatic = created or (lambda cid: created_automatically(vault_root, cid, store_created=None))
    if undoes is None and (hidden := _put_out_of_sight(history, steps, lambda: automatic(collection_id))) is not None:
        _refuse_restructure("decision", f"this would {hidden} that the user made or approved")
    reached = [change for change in planned.others if not change.created]
    for change in reached:
        # What the undone move itself carried over goes back with its rows, so it does not hold the undo.
        theirs = [entry for entry in histories(change.collection_id)
                  if undoes is None or (restructure.taken_from(entry) or {}).get("entry") != undoes]
        # The steps name the called list. On the other one they add rows and fields, take back the fields that an
        # earlier move added, or retire it when a split is undone.
        effect = [{"step": "retire"}] if _retired_by(planned, change) else [
            {"step": "retire_field", "field": name} for step in steps for name in step.get("added", ())]
        designed = undoes is None and any(
            not entry["steps"] and entry["origin"] == "user_design" for entry in _standing(theirs))
        found = next(iter(_standing(theirs)), None) if designed else _decision_changed(theirs, effect) if effect else None
        if found is not None:
            _refuse_restructure(
                "decision", "a step changes what the user decided about the other list",
                decision=found["id"], decided_by=found["origin"], decided_at=found["at"],
            )
    grown = [(collection_id, path, text, planned.text)] + [
        (change.collection_id, change.path, planned.starts[change.collection_id], change.text)
        for change in planned.others if not change.created
    ]
    for grown_id, manifest_path, before, after in grown:
        total, was = _field_total(vault_root, manifest_path, after), _field_total(vault_root, manifest_path, before)
        # A change that does not add a field keeps the collection as wide as it was, however wide that is; a
        # collection the owner made takes any width, as `require_field_bounds` says.
        if total is not None and was is not None and total > MAX_FIELDS and total > was and automatic(grown_id):
            _refuse_restructure(
                "fields", f"an automatic change leaves at most {MAX_FIELDS} item fields, and this would leave {total}",
                fields=total, maximum=MAX_FIELDS,
            )
    for change in planned.others:
        # A split's collection takes the source's shape, so only the creation count applies, not the shape bounds
        # of a collection drafted from one row (`require_bounds`).
        if change.created and (begun is None or not begun(change)):
            require_daily_room(vault_root, connection, refuse=_refuse_split)
    undos = {entry["id"] for entry in history if entry["undoes"] is not None}
    if restructure.adds_only(steps) or (undoes is not None and undoes not in undos):
        return
    cutoff = window_start()
    recent = counted(collection_id, cutoff) if counted is not None else sum(
        1 for entry in history if entry["at"] >= cutoff and counts_toward_window(entry, undos)
    )
    recent = max([recent, *(counted(change.collection_id, cutoff) for change in reached)])
    if recent >= MAX_RESTRUCTURES_PER_WINDOW:
        _refuse_restructure(
            "daily",
            f"a list this changes had {recent} automatic restructures in the last 24 hours, the most allowed",
            restructures=recent, maximum=MAX_RESTRUCTURES_PER_WINDOW,
        )


def _retired_by(planned: restructure.Plan, change: restructure.Change) -> bool:
    """Whether the plan retires the other collection `change`, as the undo of a split does."""
    return collections.lifecycle_of(change.text) == collections.LIFECYCLE_RETIRED != collections.lifecycle_of(
        planned.starts[change.collection_id])


def with_saved_import(manifest_text: str, name: str, spec: Mapping[str, Any]) -> str:
    """`manifest_text` with one more saved import under `imports`, every byte outside that key's value kept."""
    return with_entry(manifest_text, IMPORTS_KEY, name, spec, "a saved import")


def with_index(manifest_text: str, name: str, spec: Mapping[str, Any]) -> str:
    """`manifest_text` with one more declared index under `indexes`, every byte outside that key's value kept."""
    return with_entry(manifest_text, "indexes", name, spec, "an index")


def with_rollup(manifest_text: str, name: str, spec: Mapping[str, Any]) -> str:
    """`manifest_text` with one more declared rollup under `rollups`, every byte outside that key's value kept."""
    return with_entry(manifest_text, "rollups", name, spec, "a rollup")


def with_entry(manifest_text: str, key: str, name: str, spec: Mapping[str, Any], what: str) -> str:
    """`manifest_text` with `<key>.<name>` set to `spec`, every byte outside the value of `key` kept.

    The value is written again as one JSON flow mapping, which YAML reads as it reads the block form, and a manifest
    without `key` gains it at the end of its frontmatter. The edit is checked against the document it edits.
    """
    _front, _body, front_text = vault.parse_frontmatter(manifest_text, strict=True)
    document = yaml.compose(front_text or "")
    current = yaml.safe_load(front_text) or {}
    merged = {**(current.get(key) or {}), name: dict(spec)}
    value = json.dumps(merged, ensure_ascii=False)
    node = next((value_node for key_node, value_node in document.value
                 if getattr(key_node, "value", None) == key), None) if isinstance(document, yaml.MappingNode) else None
    newline = "\r\n" if "\r\n" in front_text else "\n"
    if node is None:
        revised = (front_text if front_text.endswith("\n") else front_text + newline) + f"{key}: {value}{newline}"
    else:
        start, end = node.start_mark.index, node.end_mark.index
        # A block mapping ends where the next key starts, so its own trailing line break stays in place.
        tail = front_text[start:end]
        kept = tail[len(tail.rstrip()):]
        revised = front_text[:start] + value + kept + front_text[end:]
    expected = {**current, key: merged}
    try:
        intact = yaml.safe_load(revised) == expected
    except yaml.YAMLError:
        intact = False
    if not intact:
        _refuse_fields("layout", f"{what} cannot be added in place to this collection's manifest")
    return manifest_text.replace(front_text, revised, 1)
