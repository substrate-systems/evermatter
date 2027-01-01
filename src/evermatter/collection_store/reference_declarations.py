"""The author's check of a manifest's declared row references, run by create and revise.

A declaration names its target by collection id, which an author can type without reading the
target. The check therefore refuses every target the author could not have read with one generic
error that holds only the author's own text. Only a target the author may read gets an error
that names what is wrong with it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from .. import structured_collections as collections

#: The codes that refuse a declared link itself, whatever else its manifest or row holds.
# nosemgrep: ep-word-set -- this module's own closed error codes.
REFUSALS = frozenset({"INVALID_FIELD_REFERENCE", "INVALID_REFERENCE_TARGET", "UNSUPPORTED_REFERENCE_TARGET"})


def require_declarations(operation, proposed: collections.CollectionManifest,
                         current: collections.CollectionManifest | None = None) -> None:
    """Refuse a manifest whose declared references cannot work, naming what to change.

    The source side, the fields that a composite reference maps, is checked on every create and revise:
    a revise that removes a mapped field would otherwise leave a declaration that no read can resolve.
    The target side is checked for a new or changed declaration only, so a target that has since been
    deleted or withheld from the author never blocks a revise that leaves the declaration unchanged.
    A changed type of a mapped field changes the declaration, because the declaration holds those types.
    ``operation`` is the writer's authorization, which decides what the author may read.
    """
    _require_mapped_fields(proposed)
    held = set() if current is None else set(collections.declared_references(current.schema))
    for declaration in collections.declared_references(proposed.schema):
        if declaration not in held:
            _require_target(operation, declaration, proposed.schema)
    # After the target, because a key that misses a target key field is best answered with the target's key fields.
    _require_declaring_field_mapped(proposed)


def require_sources(manifest: collections.CollectionManifest) -> None:
    """Refuse a composite reference that maps a field the manifest lacks, or one that holds several values.

    It reads the manifest alone, so create, revise and pack preview run the same check.
    """
    _require_mapped_fields(manifest)
    _require_declaring_field_mapped(manifest)


def _source_error(declaration: collections.ReferenceDeclaration, problem: str, expected: str):
    example = (f"key: {{{declaration.key[0].key}: {declaration.path[0]}}} maps a key field of the target "
               "to a top-level field of this collection")
    return collections.CollectionError(
        "INVALID_FIELD_REFERENCE", f"the reference {declaration.dotted!r} {problem}",
        {"field": f"{declaration.location}.references.key",
         "received": {item.key: item.source for item in declaration.key}, "expected": expected, "example": example})


def _require_mapped_fields(manifest: collections.CollectionManifest) -> None:
    schema = manifest.schema
    for declaration in collections.declared_references(schema):
        for part in declaration.key:
            spec = schema.fields.get(part.source)
            if spec is None:
                problem = f"maps {part.key!r} to {part.source!r}, which this collection does not declare"
            elif spec.type not in collections.NON_LINK_SCALAR_TYPES:
                problem = (f"maps {part.key!r} to {part.source!r}, which is of type {spec.type} "
                           "and does not hold one value")
            else:
                continue
            raise _source_error(declaration, problem,
                                "every mapped field is a top-level, single-valued field of this collection")


def _require_declaring_field_mapped(manifest: collections.CollectionManifest) -> None:
    for declaration in collections.declared_references(manifest.schema):
        if declaration.key and declaration.path[0] not in {part.source for part in declaration.key}:
            raise _source_error(
                declaration, f"maps no key field to {declaration.path[0]!r}, the field that declares it",
                f"one key field mapped to {declaration.path[0]!r}")


def _readable(operation, cid: str) -> collections.CollectionManifest | None:
    """The target's manifest when the author may read it and all of its natural key, else None."""
    try:
        # A read decision, because a write decision would also withhold a collection that the author
        # reads but cannot write, and the author only reads the target.
        if operation.decision(operation.manifest_subject(cid), mutation=False).level < 6:
            return None
        target = operation.field_manifest(cid)
        plan = operation.field_plan(target)
    except collections.CollectionError:
        return None
    return None if plan.natural_key_withheld else target


def _require_target(operation, declaration: collections.ReferenceDeclaration, source: collections.CollectionSchema) -> None:
    field = f"{declaration.location}.references.collection"
    cid = declaration.collection
    generic = collections.CollectionError(
        "INVALID_REFERENCE_TARGET",
        "the target must be the identity of a collection in this vault that you can read",
        {"field": field, "received": cid, "expected": "the identity of a collection you can read",
         "example": "references: {collection: 15dd81cd-9ae2-488c-bd9e-14771d86343e}"},
    )
    # A missing collection, one the author cannot read and one whose key the author cannot read
    # all raise the same error, so the error shows nothing the author could not read.
    row = operation.conn.execute("SELECT derived FROM collections WHERE collection_id=?", (cid,)).fetchone()
    target = None if row is None else _readable(operation, cid)
    if target is None:
        raise generic
    require_target_shape(target, declaration, derived=bool(row[0]), field=field, source=source)


def require_target_shape(target: collections.CollectionManifest, declaration: collections.ReferenceDeclaration,
                         *, derived: bool, field: str, source: collections.CollectionSchema | None = None) -> None:
    """Refuse a target that a reference cannot resolve through, by its manifest and the declaration alone.

    A reference matches text, so every natural-key field of the target is typed string, date or
    datetime, and the target is not derived. A one-field key takes the short form and refuses ``key``.
    A several-field key needs ``key`` to map every field to a field of the row, the declaring field
    among them, and each field other than the declaring one has the type of the key field it supplies.
    Create calls this for a stored target and pack preview calls it for a pack part's own manifest, so
    preview refuses every target that create would. A target that no reference can match is refused as such before
    its key is discussed. With ``source``, the schema that declares the reference, the refusal of an unmapped key
    proposes one.
    """
    key = target.schema.natural_key
    types = {name: target.schema.fields[name].type for name in key}
    mapped = {part.key: part for part in declaration.key}
    unsupported = {"field": field, "expected": "a collection whose natural key fields are each of type "
                   f"{', '.join(collections.REFERENCE_KEY_TYPES[:-1])} or {collections.REFERENCE_KEY_TYPES[-1]}, "
                   "mapped by key when there are several",
                   "example": "pick a collection that keeps one natural-key field, such as a code or an id, or add "
                              "key: {<target key field>: <field of this collection>, ...} for every key field"}
    unmatched = _unmatched(target)
    if unmatched:
        raise collections.CollectionError(
            "UNSUPPORTED_REFERENCE_TARGET",
            "a reference matches text, so each natural-key field of the target must be a string, date or datetime; "
            f"its key is {', '.join(key)}, and {', '.join(f'{name!r} is {types[name]}' for name in unmatched)}",
            {**unsupported, "received": types[unmatched[0]], "key_fields": list(key), "without_valid_source": unmatched},
        )
    if derived:
        raise collections.CollectionError(
            "UNSUPPORTED_REFERENCE_TARGET",
            "a derived collection keeps its rows outside the store, so a reference cannot resolve through it",
            {**unsupported, "received": "a derived collection"},
        )
    if len(key) == 1 and mapped:
        raise collections.CollectionError(
            "UNSUPPORTED_REFERENCE_TARGET",
            f"the target's natural key is the single field {key[0]!r}, so the reference takes no key",
            {**unsupported, "received": {name: part.source for name, part in mapped.items()},
             "expected": f"no key, because {key[0]!r} is the target's only natural-key field"},
        )
    if len(key) > 1:
        unmapped = [name for name in key if name not in mapped]
        declaring = declaration.path[0]
        mistyped = [name for name in key if name in mapped and mapped[name].source != declaring
                    and mapped[name].type != types[name]]
        unknown = [name for name in mapped if name not in key]
        if unmapped or mistyped or unknown:
            problems = [f"no source for {', '.join(repr(name) for name in unmapped)}" if unmapped else "",
                        "; ".join(f"{name!r} needs a field of type {types[name]}, and {mapped[name].source!r} is "
                                  f"{mapped[name].type or 'not a field of this collection'}" for name in mistyped),
                        f"{', '.join(repr(name) for name in unknown)} is not a natural-key field of the target"
                        if unknown else ""]
            raise collections.CollectionError(
                "UNSUPPORTED_REFERENCE_TARGET",
                f"the target's natural key has the fields {', '.join(key)}, so the reference must map each "
                f"of them in key to a field of this collection: {'; '.join(item for item in problems if item)}"
                + (_proposal(key, types, declaration, source) if unmapped and source is not None else ""),
                {**unsupported, "received": {name: part.source for name, part in mapped.items()} or list(key),
                 "key_fields": list(key), "without_valid_source": [*unmapped, *mistyped, *unknown]},
            )


def _unmatched(target: collections.CollectionManifest) -> list[str]:
    """The natural-key fields of the target that no reference can match, because a reference matches text."""
    schema = target.schema
    return [name for name in schema.natural_key if schema.fields[name].type not in collections.REFERENCE_KEY_TYPES]


def _open_place(name: str, kind: str) -> str:
    """The text that stands for the caller's own field where a mapping needs one for the key field ``name``."""
    return f"<your field for {name}, type {kind}>"


def link_to(target: collections.CollectionManifest) -> dict[str, object] | None:
    """The value for a field in a create's or a new field's ``references`` that links it to a row of the target.

    None when no reference can match the target. The caller has read the target and all of its natural key.
    """
    key = target.schema.natural_key
    if target.semantic_profile != "records" or target.derived or not key or _unmatched(target):
        return None
    places = {name: _open_place(name, target.schema.fields[name].type) for name in key}
    return {"collection": target.collection_id, **({"key": places} if len(key) > 1 else {})}


def _proposal(key: Sequence[str], types: dict[str, str], declaration: collections.ReferenceDeclaration,
              source: collections.CollectionSchema) -> str:
    """The key to consider for a reference that leaves key fields unmapped, as the end of its refusal.

    Equal names are no proof of equal meaning, so the text says that a filled place is a guess to check. A key field
    without a field of its name and type keeps an open place, because only the caller knows which field holds it.
    """
    declaring, sent = declaration.path[0], {part.key: part.source for part in declaration.key}
    if len(declaration.path) != 1 or source.fields[declaring].type != "string":
        return ""  # Only a top-level field that holds one value can take a key.

    def held(name: str) -> str | None:
        spec = source.fields.get(name)
        return name if spec is not None and (name == declaring or spec.type == types[name]) else None

    def kept(name: str) -> str | None:
        """The source that the caller sent, when it can stay.

        It cannot when another place has it too, when its type cannot supply the key field, or when it takes the
        place named like the declaring field while no other place maps that field, which every key must map.
        """
        field = sent.get(name)
        if name == declaring and declaring not in sent.values():
            return None
        spec = source.fields.get(field) if field is not None else None
        fits = spec is not None and (field == declaring or spec.type == types[name])
        return field if fits and [*sent.values()].count(field) == 1 else None

    # A sent source that stays is not offered again for the place of its own name.
    used = {kept(name) for name in key}
    filled = {name: kept(name) or (held(name) if name not in used else None) for name in key}
    if declaring not in filled.values() and None not in filled.values():
        # The declaring field still needs a place, so no guess may take the last one.
        filled = {name: kept(name) for name in key}
    proposed = {"collection": declaration.collection,
                "key": {name: field or _open_place(name, types[name]) for name, field in filled.items()}}
    guessed = [name for name in key if filled[name] and not kept(name)]
    # The reference and its place come first. Agents that read the advice on fields first sent the title again, and
    # agents that were not told the place put the reference into another argument.
    text = (f". A title or id alone does not say which row, so change the reference itself: in the same place where you "
            f"sent the one for {declaring!r}, replace it with {json.dumps(proposed, ensure_ascii=False)}")
    if guessed:
        text += (f". Filled in by name alone: {', '.join(repr(name) for name in guessed)}; check that your field holds "
                 "the same thing")
    if None in filled.values():
        text += ". Put your field in each open place, and add that field to the row when you have none"
    if declaring not in filled.values():
        text += f". One key field must map to {declaring!r}, the field that holds the link"
    identity = set(source.natural_key)
    if identity & set(filled.values()) and not set(filled.values()) <= identity:
        text += ". Put every mapped field in the natural key too, or rows of two parents can share one identity"
    return text
