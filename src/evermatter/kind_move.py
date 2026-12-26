"""The frontmatter change of a move that changes a page's kind, and the new kind's checks.

`files.move` takes `fields`: the frontmatter values that change with the move, a null value
removing its key. This module plans that change and checks the page it leaves against the new
kind: the folder the kind decides and, for an entity, the entity writer's own checks (`link`).
Each key of `fields` first passes the checks that `edit_note` applies to the same key, and the
change stores the registry's key for the kind, as `create_entity` does. The move applies the
change before its lineage entry, records each prior value in that entry, and judges the moved
page's contract as any move does. A move back that sets the recorded prior values and removes
the added keys restores the page.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from . import note_types, page_lineage, vault
from .kbdir import managed_join, managed_root, managed_split_parts

#: The frontmatter key that names an entity's type: the entity schema fixes it, not a vocabulary.
_ENTITY_TYPE_FIELD = "entity_type"
#: The page keys that make its kind. The page schema fixes both, so they are protocol keys, not vocabulary.
KIND_FIELDS = (vault.TYPE_FIELD, _ENTITY_TYPE_FIELD)
#: What a move call shows for the destination of a page whose new kind is not yet chosen.
NEW_KIND_PATH = "<folder of the new kind>/<name>.md"
#: What a move call shows for an entity type, and its folder, that the caller has not chosen.
_ENTITY_TYPE_PLACEHOLDER = "<entity type>"
_ENTITY_FOLDER_PLACEHOLDER = "<folder of the entity type>"


class KindMoveError(ValueError):
    """A `fields` value, or a page the new kind's checks refuse."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


@dataclasses.dataclass(frozen=True)
class KindChange:
    """One move's frontmatter change: what it sets and removes, and what the page held before."""

    fields: Mapping[str, Any]
    #: Each key the move changes or removes, with the value the page held.
    prior: Mapping[str, Any]
    #: Each key the move adds to a page that did not hold it.
    absent: tuple[str, ...]
    #: The moved page's keys that the new kind does not declare; the move keeps them.
    undeclared: tuple[str, ...] = ()

    def transform(self, text: str) -> str:
        from .record_formats import FrontmatterSpliceError, splice_markdown_frontmatter

        changes = {key: value for key, value in self.fields.items() if value is not None}
        removed = tuple(key for key, value in self.fields.items() if value is None)
        try:
            return splice_markdown_frontmatter(text, changes, delete_fields=removed)
        except FrontmatterSpliceError as error:
            raise KindMoveError(error.code, error.reason) from error

    def lineage(self) -> dict[str, Any]:
        """The keys the move's lineage entry adds beside the old path."""
        entry: dict[str, Any] = {}
        if self.prior:
            entry[page_lineage.PRIOR_FIELDS_KEY] = dict(self.prior)
        if self.absent:
            entry[page_lineage.ABSENT_FIELDS_KEY] = list(self.absent)
        return entry


def normalize(fields: object) -> dict[str, Any] | None:
    """The caller's `fields`, checked for shape; None when the move changes no field."""
    if fields is None:
        return None
    if not isinstance(fields, Mapping) or any(
        not isinstance(key, str) or not key.strip() or key != key.strip() for key in fields
    ):
        raise KindMoveError(
            "INVALID_FIELDS",
            "`fields` is an object of frontmatter keys and their new values; null removes a key",
        )
    from . import set_frontmatter_field

    # The page's identity names it in every link and receipt, and its lineage is written only by
    # the relocation that records it: a forged value claims another page. `edit_note` refuses the
    # same keys, so the preview and the commit refuse with its code.
    for key in fields:
        try:
            set_frontmatter_field.require_writable_field(key)
        except set_frontmatter_field.SetFrontmatterError as error:
            raise KindMoveError(error.code, error.reason) from error
    # `edit_note` resolves topics to registered keys and registers new ones, writes a move does
    # not make, so a move leaves them to that edit rather than store them raw.
    if set_frontmatter_field.TOPICS_FIELD in fields:
        raise KindMoveError(
            "FIELD_PROTECTED",
            f"`fields` cannot set `{set_frontmatter_field.TOPICS_FIELD}`: move the page without "
            "it, then set it with `edit_note`, which registers new topic keys.",
        )
    return dict(fields) or None


def names_kind(fields: Mapping[str, Any]) -> bool:
    """Whether `fields` names a key that makes a page's kind."""
    return any(key in fields for key in KIND_FIELDS)


def move_call(old_path: str, new_path: str, fields: Mapping[str, Any], *, shape: str | None = None) -> str:
    """The move that changes a page's kind, spelled for the surface serving this call.

    A caller that runs before a surface is bound, as a typed tool's translation does, names the `shape`.
    """
    from . import capabilities, operation_entries

    call = {"operation": "move", "old_path": old_path, "new_path": new_path, "fields": dict(fields)}
    if shape is None:
        return capabilities.active_call_text("manage_memory_file", call)
    return operation_entries.format_call(*operation_entries.spell_call("manage_memory_file", call, shape))


def refuse_kind_change(
    vault_root: Path, *, rel_path: str, front: Mapping[str, Any], field: str, value: Any
) -> None:
    """Refuse a one-field edit that changes the page's kind across folders: the move makes that change.

    A page's kind decides its folder. `type` set to an entity for a page outside the entity folders, or
    to a compiled type for a page outside the compiled areas, needs the folder to change with it. So does
    `entity_type` on a page that is no entity, and `entity_type` that names another entity type's
    folder than the page's. One compiled type for another inside the compiled areas, and one entity type
    for another that shares its folder, stay ordinary edits. A kind's folder is its area under the
    vault's layout (`layout.area_folder`). The refusal names the move, filled in for this page.
    """
    if field not in KIND_FIELDS or value is None:
        return
    from . import entity_types, layout

    lay = layout.of(vault_root)
    basis = note_types.Basis(vault_root)
    current = basis.resolve(front.get(vault.TYPE_FIELD)).note_type
    # Only an entity reading needs the page's entity types, so a plain note edit never loads them.
    registry = functools.cache(lambda: page_entity_types(vault_root, rel_path, front))
    named = None
    if field == vault.TYPE_FIELD:
        kind = basis.resolve(value).note_type
        if kind is None:
            named = entity_type_named(vault_root, value, registry=registry())
            kind = entity_kind() if named is not None else None
    else:
        kind = entity_kind()
    if kind is None:
        # A `type` that is no note type and names no entity type would leave an entity page with no kind.
        if field == vault.TYPE_FIELD and current is not None and note_types.entity_role(current):
            raise KindMoveError("KIND_UNKNOWN", _type_names_no_kind(registry(), rel_path, front, value, current))
        return
    entity = note_types.entity_role(kind)
    definitions = registry() if entity else None
    held = value if field == _ENTITY_TYPE_FIELD or named is not None else front.get(_ENTITY_TYPE_FIELD)
    definition = definitions.resolve(held) if definitions is not None and isinstance(held, str) else None
    is_entity = current is not None and note_types.entity_role(current)
    if entity and is_entity:
        # An entity page changes kind only by changing its entity type, which `entity_type` holds and
        # `type` never does. A `type` that is no note type but names an entity type is refused with
        # the edit that sets it, and an `entity_type` that no entity type owns, as `create_entity` does.
        was = front.get(_ENTITY_TYPE_FIELD)
        was = definitions.resolve(was) if definitions is not None and isinstance(was, str) else None
        if definition is None:
            if field == _ENTITY_TYPE_FIELD:
                _refuse_unregistered_entity_type(registry(), value)
            return
        if named is not None and _folder_holds(vault_root, rel_path, kind, definition):
            raise KindMoveError("KIND_UNKNOWN", _type_names_entity_type(rel_path, value, kind, definition, was))
        if named is None and was is not None and was.id == definition.id:
            return
    if _folder_holds(vault_root, rel_path, kind, definition):
        return
    fields: dict[str, Any] = {} if entity and is_entity else {vault.TYPE_FIELD: kind.key}
    if entity:
        fields[_ENTITY_TYPE_FIELD] = definition.id if definition is not None else _ENTITY_TYPE_PLACEHOLDER
        folder = f"{entity_types.ENTITIES_FOLDER}/{definition.folder if definition is not None else _ENTITY_FOLDER_PLACEHOLDER}"
    elif (area := layout.area_folder(kind, lay)) is not None:
        # A page that leaves the entities drops the key that only an entity holds.
        if _ENTITY_TYPE_FIELD in front:
            fields[_ENTITY_TYPE_FIELD] = None
        folder = area
    else:
        return
    stem = PurePosixPath(rel_path).stem
    call = move_call(rel_path, managed_join(f"{folder}/{stem}.md", layout=lay), fields)
    reason = (
        f"`{field}: {value}` changes this page's kind, and a page of type `{kind.key}` belongs under "
        f"`{managed_join(folder, layout=lay)}/`, so `set_fields` cannot make that change. Change the page's folder "
        f"and its fields in one move: {call}."
        + (f" `None` removes `{_ENTITY_TYPE_FIELD}`." if None in fields.values() else "")
        + (_names_entity_type(value, kind, named) if named is not None else "")
    )
    if entity and definition is None and definitions is not None:
        reason += " The entity type decides the folder: " + _entity_folders(definitions, lay) + "."
    raise KindMoveError("KIND_CHANGE_NEEDS_MOVE", reason)


def _refuse_unregistered_entity_type(registry: Any, value: object) -> None:
    """Refuse an `entity_type` no active entity type owns, with the active ids, as `create_entity` does."""
    from . import link

    try:
        link.entity_definition(registry, value)
    except link.LinkError as error:
        raise KindMoveError(error.code, error.reason) from error


def _type_names_entity_type(
    rel_path: str, value: object, kind: note_types.NoteType, definition: Any, was: Any
) -> str:
    """Why `type` cannot name an entity type on an entity page, and the edit that sets its `entity_type`."""
    from . import capabilities

    reason = (
        f"`{vault.TYPE_FIELD}: {value}` is not a registered note type: {value!r} names the entity type "
        f"`{definition.id}`, which an entity page keeps in `{_ENTITY_TYPE_FIELD}` while its "
        f"`{vault.TYPE_FIELD}` stays `{kind.key}`."
    )
    if was is not None and was.id == definition.id:
        return f"{reason} This page already holds `{_ENTITY_TYPE_FIELD}: {definition.id}`, so it needs no change."
    call = capabilities.active_call_text(
        "edit_memory",
        {
            "path": rel_path,
            "why": "<why>",
            "operation": {"kind": "patch_frontmatter", "field": _ENTITY_TYPE_FIELD, "value": definition.id},
        },
    )
    return f"{reason} To set the entity type, call {call}."


def _type_names_no_kind(
    registry: Any, rel_path: str, front: Mapping[str, Any], value: object, kind: note_types.NoteType
) -> str:
    """Why `type` cannot be an unregistered value on an entity page, and the edit that sets its entity type."""
    from . import capabilities

    reason = (
        f"`{vault.TYPE_FIELD}: {value}` is not a registered note type, and {value!r} names no entity type "
        f"either. An entity page keeps `{vault.TYPE_FIELD}: {kind.key}` and its kind in `{_ENTITY_TYPE_FIELD}`."
    )
    held = front.get(_ENTITY_TYPE_FIELD)
    definition = registry.resolve(held) if isinstance(held, str) else None
    if definition is not None:
        return f"{reason} This page's entity type is `{definition.id}`; leave `{vault.TYPE_FIELD}` as it is."
    call = capabilities.active_call_text(
        "edit_memory",
        {
            "path": rel_path,
            "why": "<why>",
            "operation": {"kind": "patch_frontmatter", "field": _ENTITY_TYPE_FIELD, "value": "<entity type>"},
        },
    )
    listed = registry.active_ids
    shown = ", ".join(f"`{item}`" for item in listed[:_MOST_LISTED_ENTITY_TYPES])
    more = len(listed) - _MOST_LISTED_ENTITY_TYPES
    shown += f" and {more} more" if more > 0 else ""
    return f"{reason} The active entity types are {shown}. To set the entity type, call {call}."


def page_entity_types(vault_root: Path, rel_path: str, front: Mapping[str, Any]) -> Any:
    """The entity types the page at `rel_path` reads: those of the registry instance it belongs to."""
    from . import entity_types
    from .vocabulary import instances

    scope = instances.page_scope(vault_root, rel_path, dict(front))
    return entity_types.load_entity_types(vault_root, registry_scope=scope)


def entity_kind() -> note_types.NoteType | None:
    """The shipped note type that holds entity pages."""
    return next(iter(note_types.shipped(note_types.entity_role)), None)


def entity_type_named(vault_root: Path, value: object, *, registry: Any = None) -> Any:
    """The registered entity type that `value` names, as `create_entity` resolves it, aliases included.

    `registry` is the page's own entity types; without it, the public ones.
    """
    from . import entity_types

    if not isinstance(value, str) or not value.strip():
        return None
    return (registry if registry is not None else entity_types.load_entity_types(vault_root)).resolve(value)


def _names_entity_type(value: object, kind: note_types.NoteType, definition: Any) -> str:
    """The sentence for a `type` that names an entity type, which is no note type of its own."""
    return (
        f" {value!r} names the entity type `{definition.id}`: its pages are `type: {kind.key}` with "
        f"`{_ENTITY_TYPE_FIELD}: {definition.id}`."
    )


def _folder_holds(vault_root: Path, rel_path: str, kind: note_types.NoteType, definition: Any) -> bool:
    """Whether `rel_path` sits in the folder that pages of `kind` live in; true for a kind with no folder here.

    An entity's folder is its entity type's. With no entity type chosen, any entity type's folder holds it.
    A compiled page is held where the vault's router selects an area for it.
    """
    if note_types.entity_role(kind):
        from . import entity_types, layout, link

        if definition is not None:
            return _is_inside(vault_root, rel_path, link.entity_folder(vault_root, definition))
        managed = layout.managed_of(vault_root)
        below = managed_split_parts(
            PurePosixPath(rel_path).parts, key=str.casefold, layout=managed.layout, unmanaged=managed.unmanaged
        )
        return below is not None and len(below) >= 3 and below[0].casefold() == entity_types.ENTITIES_FOLDER.casefold()
    if note_types.writable(kind):
        from . import semantic_contract

        return semantic_contract.compiled_route_name(rel_path, note_types.Basis(vault_root)) is not None
    return True


#: The most entity types a refusal lists with their folders; a longer registry shows the rest as a count.
_MOST_LISTED_ENTITY_TYPES = 8


def _entity_folders(registry: Any, lay: Any) -> str:
    """The registry's active entity types, each with the folder its pages live in under layout `lay`."""
    from . import entity_types

    listed = registry.active_definitions
    shown = [
        f"`{definition.id}` under `{managed_join(f'{entity_types.ENTITIES_FOLDER}/{definition.folder}', layout=lay)}/`"
        for definition in listed[:_MOST_LISTED_ENTITY_TYPES]
    ]
    more = len(listed) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def plan(
    vault_root: Path, *, old_rel: str, new_rel: str, source: str, fields: Mapping[str, Any]
) -> KindChange:
    """The change `fields` makes to the page at `old_rel`, checked against its new kind at `new_rel`."""
    from . import life_dates, page_fields

    _refuse_governed(vault_root, fields)
    front, has_block = page_lineage.read_front(source)
    if not has_block:
        raise KindMoveError(
            "FIELDS_NEED_FRONTMATTER",
            f"{old_rel} has no frontmatter block, so it has no kind to change; move it without "
            "`fields`",
        )
    _refuse_claimed_aliases(vault_root, old_rel, fields)
    if not page_fields.SHIPPED_LIFE_DATE_FIELDS.isdisjoint(fields) and note_types.Basis(vault_root).selects(
        fields.get(vault.TYPE_FIELD, front.get(vault.TYPE_FIELD)), note_types.entity_role,
    ):
        # A move renders its field changes before it reaches semantic preflight.
        try:
            life_dates.check_forms(
                {key: value for key, value in fields.items() if value is not None},
                page_fields.life_date_fields(vault_root),
            )
        except life_dates.LifeDateError as error:
            raise KindMoveError(life_dates.INVALID_LIFE_DATE, str(error)) from error
    after, _ = page_lineage.read_front(_change(front, fields).transform(source))
    kind = _check_kind(vault_root, old_rel=old_rel, new_rel=new_rel, front=after)
    stored = _stored_fields(
        vault_root, old_rel=old_rel, front=front, after=after, kind=kind, fields=fields
    )
    change = _change(front, stored)
    return dataclasses.replace(change, undeclared=kind.undeclared)


def _change(front: Mapping[str, Any], fields: Mapping[str, Any]) -> KindChange:
    """What `fields` sets and removes on a page that holds `front`."""
    prior = {key: front[key] for key, value in fields.items() if key in front and front[key] != value}
    absent = tuple(key for key, value in fields.items() if key not in front and value is not None)
    return KindChange(fields=dict(fields), prior=prior, absent=absent)


def _stored_fields(
    vault_root: Path,
    *,
    old_rel: str,
    front: Mapping[str, Any],
    after: Mapping[str, Any],
    kind: _Kind,
    fields: Mapping[str, Any],
) -> dict[str, Any]:
    """`fields` as the page stores them: the registry's key for each kind, a governed value checked.

    `create_entity` stores the registry id of the type, so a caller's spelling of it never reaches
    the page. `edit_note` checks a governed value against the page's registry and stores its
    canonical form; the page's type is the one it leaves with the move.
    """
    from . import set_frontmatter_field

    stored = dict(fields)
    if stored.get(vault.TYPE_FIELD) is not None:
        stored[vault.TYPE_FIELD] = kind.note_type
    if stored.get(_ENTITY_TYPE_FIELD) is not None and kind.entity_type is not None:
        stored[_ENTITY_TYPE_FIELD] = kind.entity_type
    for key, value in fields.items():
        if value is None:
            continue
        try:
            stored[key] = set_frontmatter_field.governed_value(
                key,
                stored[key],
                page_type=after.get(vault.TYPE_FIELD),
                page=(vault_root, old_rel, dict(front)),
            )
        except set_frontmatter_field.SetFrontmatterError as error:
            raise KindMoveError(error.code, error.reason) from error
    return stored


def _refuse_claimed_aliases(vault_root: Path, old_rel: str, fields: Mapping[str, Any]) -> None:
    """Refuse an alias in `fields` that another page already answers to, as `edit_note` does."""
    from . import entity_candidates

    for name_field in entity_candidates.alias_fields():
        if fields.get(name_field) is None:
            continue
        try:
            entity_candidates.refuse_claimed_aliases(
                vault_root, old_rel, name_field, fields[name_field], decidable=False
            )
        except entity_candidates.AliasClaimError as error:
            raise KindMoveError(error.code, error.reason) from error


def _refuse_governed(vault_root: Path, fields: Mapping[str, Any]) -> None:
    """Refuse a page field whose own writer checks what a move cannot.

    A pointer, provenance or identity field changes only through the writer that its role names
    (`page_fields`), so `fields` never sets one past those checks, such as a sensitivity class.
    """
    from . import page_fields, set_frontmatter_field

    governed = sorted(
        key
        for role in page_fields.ROLES - {page_fields.LIFE_DATE_ROLE}
        for key in page_fields.fields_with_role(vault_root, role)
        if key in fields
    )
    if governed:
        key = governed[0]
        route = set_frontmatter_field.owned_field_route(vault_root, key)
        raise KindMoveError(
            "FIELD_PROTECTED",
            f"`fields` cannot set `{key}`: a governed page field changes only through its own "
            f"writer. Remove `{key}` from `fields`." + (f" {route}" if route else ""),
        )


@dataclasses.dataclass(frozen=True)
class _Kind:
    """The kind a moved page takes: the registry's key for it and the keys it does not declare."""

    note_type: str
    #: The registry id of the entity type, for an entity.
    entity_type: str | None = None
    undeclared: tuple[str, ...] = ()


def _unknown_kind(vault_root: Path, old_rel: str, new_rel: str, value: object) -> str:
    """Why `type` names no note type; for an entity type's name, the move that files the page as one."""
    from . import entity_types, layout

    reason = (
        f"`{vault.TYPE_FIELD}` {value!r} is not a registered note type; set `{vault.TYPE_FIELD}` "
        "in `fields` to the page's new kind"
    )
    definition, kind = entity_type_named(vault_root, value), entity_kind()
    if definition is None or kind is None:
        return reason
    folder = managed_join(f"{entity_types.ENTITIES_FOLDER}/{definition.folder}", layout=layout.of(vault_root))
    fields = {vault.TYPE_FIELD: kind.key, _ENTITY_TYPE_FIELD: definition.id}
    call = move_call(old_rel, f"{folder}/{PurePosixPath(new_rel).stem}.md", fields)
    return f"{reason}. A `{definition.id}` page belongs under `{folder}/`: move it with {call}"


def _check_kind(
    vault_root: Path, *, old_rel: str, new_rel: str, front: Mapping[str, Any]
) -> _Kind:
    """Refuse a page its new kind does not take at `new_rel`; the kind it takes."""
    value = front.get(vault.TYPE_FIELD)
    try:
        note_type = note_types.Basis(vault_root).resolve(value).require()
    except note_types.NoteTypeUnavailable as error:
        raise KindMoveError(error.code, error.message) from error
    if note_type is None:
        raise KindMoveError("KIND_UNKNOWN", _unknown_kind(vault_root, old_rel, new_rel, value))
    if note_types.entity_role(note_type):
        return _check_entity(
            vault_root, old_rel=old_rel, new_rel=new_rel, front=front, note_type=note_type.key
        )
    if note_types.writable(note_type) and note_type.folder:
        from . import layout

        lay = layout.of(vault_root)
        area = layout.area_folder(note_type, lay)
        _require_inside(vault_root, new_rel, managed_root(vault_root, layout=lay) / str(area), note_type.key)
        return _Kind(note_type.key)
    raise KindMoveError(
        "KIND_MOVE_UNSUPPORTED",
        f"a move with `fields` makes an entity or a compiled note, and `{vault.TYPE_FIELD}` "
        f"{note_type.key!r} is neither",
    )


def _is_inside(vault_root: Path, rel: str, folder: Path) -> bool:
    """Whether the page at `rel` lies below `folder`, compared without case."""
    folder_parts = tuple(part.casefold() for part in folder.relative_to(vault_root).parts)
    parts = tuple(part.casefold() for part in PurePosixPath(rel).parts)
    return parts[: len(folder_parts)] == folder_parts and len(parts) > len(folder_parts)


def _require_inside(vault_root: Path, new_rel: str, folder: Path, kind: str) -> None:
    if not _is_inside(vault_root, new_rel, folder):
        shown = folder.relative_to(vault_root).as_posix()
        raise KindMoveError(
            "KIND_FOLDER_MISMATCH",
            f"a {kind} page belongs under `{shown}/`; choose a `new_path` there",
        )


def _check_entity(
    vault_root: Path, *, old_rel: str, new_rel: str, front: Mapping[str, Any], note_type: str
) -> _Kind:
    """The entity writer's checks on the moved page; the entity kind it takes."""
    from . import link, page_fields

    title = front.get("title")
    name = title.strip() if isinstance(title, str) and title.strip() else PurePosixPath(new_rel).stem
    try:
        checked = link.check_entity_page(vault_root, front, name=name, exclude_path=old_rel)
    except link.LinkError as error:
        raise KindMoveError(error.code, error.reason) from error
    if isinstance(checked, link.IdentityPreparation):
        raise KindMoveError(
            "ENTITY_NAME_SHARED",
            f"an entity of another type already answers to {name!r}, and a move records no "
            "decision that the two are distinct; set another `title` in `fields`, or create the "
            "entity with its `identity_decision` and retire this page",
        )
    definition = checked.definition
    _require_inside(vault_root, new_rel, link.entity_folder(vault_root, definition), definition.id)
    declared = (
        checked.declared
        | page_lineage.FIELDS
        | frozenset().union(*(page_fields.fields_with_role(vault_root, role) for role in page_fields.ROLES))
    )
    return _Kind(
        note_type,
        entity_type=definition.id,
        undeclared=tuple(key for key in front if key not in declared),
    )


@dataclasses.dataclass(frozen=True)
class InboundDebt:
    """The links to the moved page that its new kind made debt, and the edit that settles them."""

    #: One row per link: the page that holds it, its relation, its refusal code and the ranked options.
    rows: list[dict[str, Any]]
    next_action: str | None = None


def inbound_debt(
    before: Any,
    after: Any,
    *,
    old_rel: str,
    new_rel: str,
    visible: Callable[[str], bool] | None = None,
) -> InboundDebt:
    """Each link another page holds to the moved page that the move turns into debt.

    A link is debt when it would not pass as a new edge between the same pages
    (`relation_barrier.edge_debt`), and the move made it so: it passed, or failed for another
    reason, while the page had its old kind. The move commits; the agent settles each one with an
    edit of the page that holds it. A page that `visible` withholds is never named.
    """
    from . import relation_barrier

    earlier = {_edge(fact): code for _page, fact, code in _debts(before, old_rel)}
    held = [
        (page, fact, code)
        for page, fact, code in _debts(after, new_rel)
        if earlier.get(_edge(fact)) != code and (visible is None or visible(fact.authored_path))
    ]
    if not held:
        return InboundDebt([])
    edges = relation_barrier.debt_edges(after, before, held)
    rows = [
        {
            "path": fact.authored_path,
            "relation": fact.canonical_relation or fact.raw_relation,
            "code": code,
            "options": edge.as_dict()["options"],
        }
        for (_page, fact, code), edge in zip(held, edges, strict=True)
    ]
    titles = [page.title or PurePosixPath(page.path).stem for page, _fact, _code in held]
    return InboundDebt(rows, relation_barrier.debt_next_action(titles, edges))


def _edge(fact: Any) -> tuple[str, str, str]:
    return (fact.authored_path, fact.canonical_relation or fact.raw_relation, fact.origin)


def _debts(corpus: Any, target: str) -> Sequence[tuple[Any, Any, str]]:
    from . import relation_barrier

    found: list[tuple[Any, Any, str]] = []
    for fact in corpus.inbound.get(target, ()):
        page = corpus.pages.get(fact.authored_path)
        if page is None or fact.authored_path == target:
            continue
        code = relation_barrier.edge_debt(page, corpus, fact)
        if code is not None:
            found.append((page, fact, code))
    return found
