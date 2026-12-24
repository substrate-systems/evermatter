"""What a door states of the vault with a save of a vocabulary registry, as `src/schema/mod.rs` reads it.

It holds what Python has in memory: the closed values of the registry's spec, the shipped entries, and the texts of the
calls that a reply names. So the engine names no registry, no key and no attribute. The overlay's own text is a page of
the store, and the engine reads it there. ``digest`` says what Python read in it.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    access,
    capture_dates,
    collection_profiles,
    context_catalogue,
    document_forms,
    entity_recurrence,
    entity_types,
    envelope,
    export_parsers,
    held_fs,
    homes,
    kbdir,
    layout,
    lifecycle_statuses,
    markdown_relations,
    measurement_units,
    note_types,
    page_fields,
    planning_values,
    project_keys,
    registry_history,
    relation_registry,
    relationship_roles,
    semantic_blocks,
    semantic_contract,
    semantic_kinds,
    semantic_labels,
    semantic_language_registry,
    source_formats,
    source_taxonomy,
    sync_providers,
    topic_carriers,
    vocabulary_resolution,
    vocabulary_topics,
)
from .collection_store import connection
from .governance import lifecycle, policy
from .vault_store import read, rederive
from .vocabulary import contract, instances, registry, registry_specs

#: Plain words that stand in the texts where the engine puts a version and a key.
_VERSION, _KEY = "VersionOfTheRegistry", "KeyOfTheEntry"

#: What the engine knows of each adapter's own check: the check whole, as the values that its attributes may have, or
#: the fields that it reads beside the attributes. By a check of the second kind an entry may only stay as it was, and
#: the entries that are left may only be fewer: neither check finds fault with an entry that is missing.
_CHECKS: dict[Callable[..., None], dict[str, Any]] = {
    document_forms._check: {"values": {}, "paths": []},  # noqa: SLF001 - an entry of a vault has no attribute
    sync_providers._check: {  # noqa: SLF001
        "values": {"evidence": sorted(sync_providers.EVIDENCE_KINDS)}, "paths": ["value"]},
    measurement_units._check: {"reads": ["label", "aliases"]},  # noqa: SLF001
    capture_dates._check: {"reads": ["description"]},  # noqa: SLF001
}


#: What an adapter without a check of its own asks of an entry.
_NO_CHECK: dict[str, Any] = {"values": {}}


class _Grammar(NamedTuple):
    """How the engine reads and writes the overlay of an adapter's registries (`src/schema/grammar/`)."""

    #: The engine's word for it.
    name: str
    #: Whether the engine has every rule of this registry that hangs on the adapter.
    serves: Callable[[Path, registry.RegistrySpec], bool]
    #: The closed values of the grammar, for one call.
    state: Callable[[Path, registry.RegistrySpec, Mapping[str, Any]], dict[str, Any]]
    #: The adapter's own check of an entry, as `_CHECKS` says it.
    check: Callable[[registry.RegistrySpec], dict[str, Any]]
    #: The rules of `_RULES` that ``serves``, ``state`` and the engine's grammar answer for between them.
    rules: frozenset[str] = frozenset()
    #: Whether a derived row may read the registry (`RegistrySpec.page_input`), as `Grammar::feeds_rows` says it.
    feeds_rows: bool = True


def _claims(spec: registry.RegistrySpec) -> list[str]:
    """The attributes that claim a name for their entry, as its key and its label do."""
    probe = registry.Entry(key=_KEY, attributes={name: f"{_VERSION} {name}" for name in spec.attributes})
    fields = contract._tokens(probe).values()  # noqa: SLF001
    return [field.removeprefix("attributes.") for field in fields if field != "key"]


def _sharing(root: Path, spec: registry.RegistrySpec) -> list[registry.RegistrySpec]:
    """Each registry that the overlay of ``spec`` holds, in the order in which a restore names them."""
    overlay = spec.overlay(root)
    return [other for other in registry_specs().values() if other.overlay(root) == overlay]


def _is_alone(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether the overlay holds this registry only, and nothing of it has rules of another adapter's registry."""
    return not (spec.removal_usage or spec.owner_attributes) and [other.name for other in _sharing(root, spec)] == [spec.name]


def _is_plain(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether nothing counts the uses of a key, no entry has a parent, and none claims a name by an attribute."""
    return not any((spec.usage, "parent" in spec.fields, _claims(spec))) and _is_alone(root, spec)


def _serves_fixed(root: Path, spec: registry.RegistrySpec) -> bool:
    return spec.adapter._check in _CHECKS and _is_plain(root, spec)  # noqa: SLF001


def _counts(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, int] | None:
    """How many pages use each key. Only the answer to a proposal shows it."""
    if call.get("operation") != "schema.preview":
        return None
    usage = contract._usage(root, spec, registry.load(spec, root))  # noqa: SLF001
    return dict(usage.counts) if usage.available else None


def _entity_types(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `entity_types` reads an overlay by."""
    return {
        "optional_fields": sorted(entity_types.SUPPORTED_OPTIONAL_FRONTMATTER),
        "unsafe_characters": "".join(sorted(entity_types._RESERVED_PATH_CHARS)),  # noqa: SLF001
        "unsafe_names": sorted(entity_types._RESERVED_WINDOWS_NAMES),  # noqa: SLF001
        "facets": {
            "most": entity_types.MAX_ENTITY_FACETS,
            "reserved": sorted(entity_types.RESERVED_ENTITY_FRONTMATTER | set(page_fields.identity_fields(None))),
            "reserved_prefix": _FACET_PREFIX,
            "cardinalities": list(entity_types.FACET_CARDINALITIES),
            "kinds": list(entity_types.FACET_VALUE_KINDS),
        },
        "claims": _claims(spec),
        "counts": _counts(root, spec, call),
    }


#: The attributes of a vault's own type that the engine judges. Any other one comes from a shipped parent, whose
#: attributes Python has judged together.
_TYPE_ATTRIBUTES = frozenset({"role", "folder", "time_bounded", "sources"})


def _serves_note_types(root: Path, spec: registry.RegistrySpec) -> bool:
    return spec.attributes <= _TYPE_ATTRIBUTES and _is_alone(root, spec)


def _note_types(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `note_types` reads an overlay by."""
    layers = {held_fs.vault_name_key(profile.placement_layer) for profile in collection_profiles.PROFILES.values()}
    return {
        "roles": sorted(note_types.ROLES - {note_types.PACK_ONLY_ROLE}),
        "sources": sorted(note_types.SOURCES_VALUES),
        "folder_parent": note_types.NOTES_FOLDER,
        "unrouted": sorted(semantic_contract._SEMANTIC_UNIT_EXEMPT_PARTS),  # noqa: SLF001
        # Where the areas share the top of the vault with the collections (`layout.area_holder`), else None.
        "layers": sorted(layers) if layout.managed_of(root).layout is layout.Layout.ROOT else None,
        "claims": _claims(spec),
        "counts": _counts(root, spec, call),
    }


#: What only one axis of the source taxonomy reads in a row, beside its owner's value
#: (`source_taxonomy._definition_from_entry`).
_READS = {"source_kind": ["sensitivity"], "domain": ["parent"]}


def _serves_taxonomy(root: Path, spec: registry.RegistrySpec) -> bool:
    # The engine reads every section of the overlay, so it has to know each registry that has one there.
    return all(
        type(other.adapter) is source_taxonomy._Adapter  # noqa: SLF001
        and len(other.owner_attributes) <= 1 and other.owner_attributes <= set(envelope.RANGES)
        for other in _sharing(root, spec)
    )


def _taxonomy(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `source_taxonomy` reads an overlay by, for every registry with a section there."""
    def section(shared: registry.RegistrySpec) -> dict[str, Any]:
        owned = sorted(shared.owner_attributes)
        return {
            "name": shared.name,
            "section": shared.adapter.section,
            "reads": _READS[shared.adapter.axis],
            "owner_value": {"field": owned[0], "values": list(envelope.RANGES[owned[0]])} if owned else None,
            "shipped": _shipped(shared),
            "digest": registry.load(shared, root).effective_digest,
        }

    header = source_taxonomy._BOOTSTRAP_HEADER.splitlines(keepends=True)  # noqa: SLF001
    return {
        "own": spec.name,
        "header": "".join(line for line in header if line.startswith("#")),
        "schema_version": source_taxonomy.SCHEMA_VERSION,
        "sections": [section(shared) for shared in _sharing(root, spec)],
        "max_key": source_taxonomy.MAX_KEY_LENGTH,
        "reserved_names": sorted(source_taxonomy._RESERVED_DEVICE_NAMES),  # noqa: SLF001
        "claims": _claims(spec),
        "counts": _counts(root, spec, call),
    }


def _serves_relations(root: Path, spec: registry.RegistrySpec) -> bool:
    # The guard asks something only under a policy with a class, and `_is_open` asks for an empty one, now and in the turn.
    return _is_alone(root, spec) and spec.commit_guard is relation_registry._require_owner_rule_change  # noqa: SLF001


def _relations(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `relation_registry` reads an overlay by."""
    plain = relation_registry.RelationDefinition("", "", "")
    return {
        "directions": sorted(relation_registry._DIRECTIONS),  # noqa: SLF001
        "plain_direction": plain.direction,
        "origins": sorted(relation_registry._ORIGINS),  # noqa: SLF001
        "plain_origins": sorted(plain.origins),
        "behaviours": sorted(relation_registry.RELATION_BEHAVIOURS),
        "not_inherited": relation_registry.NOT_INHERITED_BEHAVIOUR,
        "roles": sorted(note_types.ROLES),
        "shipped_prefix": relation_registry.CORE_PREFIX,
        "needs_replacement": spec.replacement_required,
        "claims": _claims(spec),
        "counts": _counts(root, spec, call),
    }


def _named(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any], attribute: str) -> set[str]:
    """What the entries that the call can touch have under ``attribute``: those of the overlay and the rows of the call."""
    proposal = call["arguments"].get("proposal")
    verbs = [verb for verb in proposal.values() if isinstance(verb, Mapping)] if isinstance(proposal, Mapping) else []
    held = registry.load(spec, root).entries
    given = [row.get("attributes") for verb in verbs for row in verb.values() if isinstance(row, Mapping)]
    given += [held[key].attributes for verb in verbs for key in verb if key in held]
    return {value for each in given if isinstance(each, Mapping) and isinstance(value := each.get(attribute), str)}


def _homes(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `homes` judges a home by, and in a `root` vault the folders that something else holds."""
    areas = None
    if layout.of(root) is layout.Layout.ROOT:
        try:
            types = registry.load(note_types.SPEC, root).typed.types
        except registry.RegistryError:  # as `homes._Adapter.admission` does
            types = note_types.shipped_registry().types
        folders = {key: layout.area_folder(note_type, layout.Layout.ROOT) for key, note_type in types.items()}
        areas = {
            "layers": sorted({held_fs.vault_name_key(profile.placement_layer)
                              for profile in collection_profiles.PROFILES.values()}),
            "types": [{"owner": key, "name": held_fs.vault_name_key(folder.split("/")[0]),
                       "is_compiled": note_types.compiled(types[key])} for key, folder in folders.items() if folder],
        }
    return {
        "parent": note_types.NOTES_FOLDER,
        "exempt": sorted(semantic_contract._SEMANTIC_UNIT_EXEMPT_PARTS),  # noqa: SLF001
        "shipped": sorted(note_types.shipped_registry().folders),
        "areas": areas,
        "claims": _claims(spec),
        "counts": _counts(root, spec, call),
    }


def _serves_language(root: Path, spec: registry.RegistrySpec) -> bool:
    # The engine reads the whole file for each registry, so it has to know each one that has a section there.
    return all(
        type(other.adapter) in _LANGUAGE and not (other.removal_usage or other.owner_attributes or _claims(other))
        for other in _sharing(root, spec)
    )


def _language(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `semantic_language_registry` reads its file by, for every registry with a section there."""
    language = semantic_language_registry

    def section(shared: registry.RegistrySpec) -> dict[str, Any]:
        labels = shared.adapter._labels if type(shared.adapter) is language._LabelRegistryAdapter else None  # noqa: SLF001
        return {
            "name": shared.name,
            # The categories have an adapter of their own, whose section has the registry's name.
            "section": getattr(shared.adapter, "_section", shared.name),
            "holds": _LANGUAGE[type(shared.adapter)],
            "beside_probabilities": labels is not None and labels.beside_probabilities,
            "has_members": labels is not None and labels.has_members,
            "shipped": _shipped(shared),
            "digest": registry.load(shared, root).effective_digest,
        }

    return {
        "own": spec.name,
        "schema_version": language.SCHEMA_VERSION,
        "sections": [section(shared) for shared in _sharing(root, spec)],
        "traits": sorted(semantic_kinds.KIND_TRAITS),
        "shipped_only_traits": sorted(language._SHIPPED_ONLY_TRAITS),  # noqa: SLF001
        "max_teach": language.CATEGORY_TEACH_MAX_CHARS,
        "max_skill": language.CATEGORY_SKILL_MAX_CHARS,
        "max_spelling": semantic_labels.MAX_SPELLING,
        "heading_aliases": dict(language._core_heading_aliases()),  # noqa: SLF001
        "compact_kinds": sorted(semantic_kinds.compact_kinds()),
        "reserved_heading": language.normalize_label(markdown_relations.RELATIONS_HEADING),
        "families": sorted(relation_registry.core_registry().core_families),
        "unit_keys": sorted(semantic_blocks.GOVERNED_UNIT_METADATA_KEYS),
        "every_kind": semantic_labels.ALL_KINDS,
        "display": sorted(semantic_labels.DISPLAY_BEHAVIOURS),
        "needs_replacement": spec.replacement_required,
        "counts": _counts(root, spec, call),
    }


def _domains(root: Path) -> list[str]:
    """The domains that a topic can name by their own key."""
    taxonomy = source_taxonomy.load_taxonomy(root)
    return sorted(key for key in taxonomy.domains
                  if vocabulary_resolution.resolve_topics(taxonomy, (key,)).resolved == (key,))


def _carried_folders(root: Path, matches: set[str]) -> dict[str, str]:
    """Each folder in which `topic_carriers._folder_findings` finds no fault, with the page of an entry that it holds."""
    protected = topic_carriers.protected_folders(root) if matches else []
    catalogue = context_catalogue.ContextCatalogue(root)
    found = {}
    try:
        for match in sorted(matches):
            folder = layout.read_selector(match)
            if topic_carriers.protection(protected, topic_carriers.fold_folder(folder)) or not catalogue.built():
                continue
            if ids := catalogue.reached_ids(topic_carriers.KIND_FOLDER, folder):
                found[match] = min(entry.path for entry in catalogue.entries_by_id(ids))
    finally:
        catalogue.close()
    return found


def _trail_end(root: Path) -> int | None:
    """The last row of the audit trail, if there is one. Read it before what it is to date."""
    if not connection.store_path(root).exists():
        return None
    with read.snapshot(root) as view:
        if view.connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'store_audit'").fetchone() is None:
            return None
        return view.connection.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]


def _carriers(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `topic_carriers` judges a carrier by, and what the vault holds of those in the call."""
    matches, kinds = _named(root, spec, call, "match"), _named(root, spec, call, "kind")
    projects = {}
    if topic_carriers.KIND_PROJECT in kinds:
        known = project_keys.load_project_registry(root)
        projects = {key: list(known.domains_for(key)) for key in sorted(matches & set(known.keys))}
    folders = matches if topic_carriers.KIND_FOLDER in kinds else set()
    as_of = _trail_end(root) if folders else None
    areas = layout.selector_areas()
    return {
        "kinds": {"project": topic_carriers.KIND_PROJECT, "folder": topic_carriers.KIND_FOLDER,
                  "tag": topic_carriers.KIND_TAG},
        "origins": sorted(topic_carriers.ORIGINS),
        "max_match": topic_carriers.MAX_MATCH_CHARS,
        "selector": None if areas is None else {
            "wrapper": kbdir.kb_prefix(), "parent": note_types.NOTES_FOLDER, "areas": sorted(areas.names)},
        "domains": _domains(root),
        "projects": projects,
        "folders": _carried_folders(root, folders) if folders else {},
        "as_of": as_of,
        "counts": _counts(root, spec, call),
    }


#: What the section of each adapter of the semantic language file holds, in the engine's words.
_LANGUAGE: dict[type, str] = {
    semantic_language_registry._CategoryAdapter: "categories",  # noqa: SLF001
    semantic_language_registry._KindAdapter: "kinds",  # noqa: SLF001
    semantic_language_registry._LabelRegistryAdapter: "labels",  # noqa: SLF001
}

@cache
def _planning_attributes() -> dict[str, dict[str, Any]]:
    """What `planning_values` asks of each attribute: the one field whose values may have it, whether they must, and what
    it holds. The shipped values and Python's own check say it, so that no field and no value is named here."""
    spec, shipped = planning_values.SPEC, planning_values._pack()  # noqa: SLF001

    def is_sound(field: str, attributes: dict[str, Any]) -> bool:
        row = {f"{field}.{registry.token(_KEY)}": {"attributes": attributes}}
        try:
            spec.adapter.parse_document({"schema_version": 1, "entries": row})
        except registry.RegistryError:
            return False
        return True

    def asked(name: str) -> dict[str, Any]:
        example = next((entry for entry in shipped.values() if name in entry.attributes), None)
        if example is None:
            raise registry.RegistryError(f"REGISTRY_UNAVAILABLE: no shipped value shows what {name} holds")
        field, held = example.key.partition(".")[0], example.attributes[name]
        others = {other: value for other, value in example.attributes.items() if other != name}
        holds = {bool: "mark", list: "siblings", str: {"one_of": sorted(planning_values.CLASSES)}}.get(type(held))
        if holds is None:
            raise registry.RegistryError(f"REGISTRY_UNAVAILABLE: the engine has no word for what {name} holds")
        return {"field": field, "is_required": not is_sound(field, others), "holds": holds}

    return {name: asked(name) for name in sorted(spec.attributes)}


def _planning(_root: Path, _spec: registry.RegistrySpec, _call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `planning_values` reads an overlay by."""
    return {"fields": list(planning_values._fields()), "attributes": _planning_attributes()}  # noqa: SLF001


def _statuses(_root: Path, spec: registry.RegistrySpec, _call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `lifecycle_statuses` reads an overlay by."""
    return {
        # Each class with the shipped status that takes the place of a status of that class (`revert_replacement`).
        "classes": {name: lifecycle_statuses.pack_status_for_class(name) for name in sorted(lifecycle_statuses.CLASSES)},
        "replacement_required": spec.replacement_required,
    }


def _topics(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `vocabulary_topics` judges a tie by, and the keys that a tie of the call can reach."""
    tieable = vocabulary_topics._tieable()  # noqa: SLF001
    # A restore can bring back a tie to any of them.
    names = tieable if call.get("operation") == "schema.restore" else tieable & _named(root, spec, call, "registry")
    live = {}
    for name in sorted(names):
        held = vocabulary_topics._admitted(root, registry_specs()[name], None)  # noqa: SLF001
        if held is not None:
            live[name] = sorted(key for key in held.entries
                                if vocabulary_topics._survivor(held.entries, key) is not None)  # noqa: SLF001
    return {
        "registries": sorted(tieable),
        "max_key": vocabulary_topics.MAX_KEY_CHARS,
        "domains": _domains(root),
        "live": live,
        "counts": _counts(root, spec, call),
    }


def _narrowed(
    spec: registry.RegistrySpec, call: Mapping[str, Any], changes: Sequence[str] = (), *, adds_names: bool = False,
) -> dict[str, Any]:
    """What a row may say of a shipped entry: its status, the attributes in ``changes``, and more aliases with ``adds_names``."""
    given = _first_row(call["arguments"].get("proposal")).get("attributes")
    return {
        # As text, since the frame of the call loses the order of an object's fields.
        "shipped": json.dumps(_shipped(spec), ensure_ascii=False, separators=(",", ":")),
        "changes": list(changes),
        "adds_names": adds_names,
        "map_order": {name: [*held] for name, held in given.items() if isinstance(name, str) and isinstance(held, Mapping)}
        if isinstance(given, Mapping) else {},
        "unicode": unicodedata.unidata_version,
    }


def _page_fields(_root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    return {"narrowed": _narrowed(spec, call)}


#: The form of each attribute, as `source_formats._fact_shape` and `source_formats._check` judge it. The attribute that
#: names the parser has none, because the parsers themselves are its values.
_PARSER, _PATTERN = "parser", "file_glob"
_PHRASE = {"kind": "text", "most": source_formats._MAX_LABEL_CHARS}  # noqa: SLF001
_LIMIT = {"kind": "number", "least": 1, "most": source_formats._MAX_NAME_LIMIT}  # noqa: SLF001
_SHAPES: dict[str, dict[str, Any]] = {
    _PATTERN: {"kind": "text", "most": 255, "without": "/\\"},
    "item_keys": {"kind": "texts", "most": 128, "least_items": 1},
    "root": {"kind": "text", "most": 128, "is_word": True},
    "label_header": {"kind": "text", "most": 128, "without": ":", "is_word": True},
    "skip_labels": {"kind": "texts", "most": 128, "most_items": source_formats._MAX_SKIP_LABELS},  # noqa: SLF001
    "item_kind": {"kind": "text", "most": 64},
    "suffix_word": {"kind": "text", "most": 64, "without": "./\\()", "is_word": True, "is_ascii": True},
    "sidecar_name_limit": _LIMIT,
    "media_name_limit": _LIMIT,
    "replaced": {"kind": "letters", "most_items": source_formats._MAX_REPLACED},  # noqa: SLF001
    "roles": {"kind": "labels", "most_key": 64, "most": source_formats._MAX_LABEL_CHARS},  # noqa: SLF001
    "words": {"kind": "words", "most": source_formats._MAX_LABEL_CHARS},  # noqa: SLF001
    "untitled": _PHRASE,
    "attachment": _PHRASE,
}


def _serves_formats(root: Path, spec: registry.RegistrySpec) -> bool:
    return _is_plain(root, spec) and {_PARSER, *_SHAPES} == spec.attributes


def _formats(_root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The closed values that `source_formats` judges an entry by."""
    common = source_formats._COMMON  # noqa: SLF001
    return {
        "narrowed": _narrowed(spec, call, source_formats._CHANGEABLE),  # noqa: SLF001
        "parser": _PARSER,
        "pattern": _PATTERN,
        "parsers": {name: {"needs": sorted(common | parser.needs), "words": sorted(parser.words)}
                    for name, parser in export_parsers.PARSERS.items()},
        "shapes": _SHAPES,
    }


def _roles(_root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    """The bounds that `relationship_roles` holds the forms of a role to."""
    bare = relationship_roles._BARE  # noqa: SLF001
    return {
        "narrowed": _narrowed(spec, call, [bare], adds_names=True),
        "bare": bare,
        "most_forms": relationship_roles.MAX_FORMS,
        "most_words": relationship_roles.MAX_FORM_TOKENS,
        "most_letters": relationship_roles.MAX_FORM_CHARS,
    }


#: How a name begins that no facet has (`entity_types._reserved_facet_name`).
_FACET_PREFIX = "exomem"

_GRAMMARS: dict[type, _Grammar] = {
    registry.FixedPackAdapter: _Grammar(
        "fixed", _serves_fixed, lambda _root, _spec, _call: {}, lambda spec: _CHECKS[spec.adapter._check]),  # noqa: SLF001
    # Its reader finds every fault of an entry, and the engine reads as it does.
    entity_types._Adapter: _Grammar(  # noqa: SLF001
        "entity_types", _is_alone, _entity_types, lambda _spec: _NO_CHECK),
    note_types._Adapter: _Grammar(  # noqa: SLF001
        "note_types", _serves_note_types, _note_types, lambda _spec: _NO_CHECK),
    source_taxonomy._Adapter: _Grammar(  # noqa: SLF001
        "source_taxonomy", _serves_taxonomy, _taxonomy, lambda _spec: _NO_CHECK),
    # What a removal turns into hangs on two of the rules. The engine makes none, since only Python counts the uses.
    relation_registry._Adapter: _Grammar(  # noqa: SLF001
        "relations", _serves_relations, _relations, lambda _spec: _NO_CHECK,
        rules=frozenset({"replacement_required", "root_revert", "revert_replacement", "commit_guard"})),
    **dict.fromkeys(_LANGUAGE, _Grammar(
        "semantic_language", _serves_language, _language, lambda _spec: _NO_CHECK,
        # A root that a revert may leave without a replacement is met only by `remove`, which is Python's.
        rules=frozenset({"replacement_required", "root_revert"}))),
    planning_values._Adapter: _Grammar(  # noqa: SLF001
        "planning_values", _is_plain, _planning, lambda _spec: _NO_CHECK),
    lifecycle_statuses._Adapter: _Grammar(  # noqa: SLF001
        "statuses", _is_plain, _statuses, lambda _spec: _NO_CHECK, rules=frozenset({"replacement_required", "revert_replacement"})),
    # The plain grammar, and the adapter's own check whole.
    homes._Adapter: _Grammar("homes", _is_alone, _homes, lambda _spec: _NO_CHECK),  # noqa: SLF001
    topic_carriers._Adapter: _Grammar("topic_carriers", _is_alone, _carriers, lambda _spec: _NO_CHECK),  # noqa: SLF001
    vocabulary_topics._Adapter: _Grammar(  # noqa: SLF001
        "vocabulary_topics", _is_alone, _topics, lambda _spec: _NO_CHECK, rules=frozenset({"cross_registry"}), feeds_rows=False),
    page_fields._Adapter: _Grammar(  # noqa: SLF001
        "page_fields", _is_plain, _page_fields, lambda _spec: _NO_CHECK),
    source_formats._Adapter: _Grammar(  # noqa: SLF001
        "source_formats", _serves_formats, _formats, lambda _spec: _NO_CHECK),
    relationship_roles._Adapter: _Grammar(  # noqa: SLF001
        "relationship_roles", _is_plain, _roles, lambda _spec: _NO_CHECK),
}

#: Rules that no registry has but those whose grammar names them. One that gains such a rule goes back to Python.
_RULES = ("root_revert", "revert_replacement", "commit_guard", "replacement_required", "cross_registry")


def state(vault_root: Path, call: Mapping[str, Any]) -> dict[str, Any]:
    """The registry that ``call`` names, and whether any rule of access has to judge its pages."""
    root = Path(vault_root).resolve()
    arguments = call.get("arguments")
    subject = arguments.get("subject") if isinstance(arguments, Mapping) else None
    spec = registry_specs().get(subject) if isinstance(subject, str) else None
    try:
        if spec is None or not _is_served(root, spec):
            return {"is_open": True, "registry": None}
        if not _is_open(root, spec):
            return {"is_open": False, "registry": None}
        return {"is_open": True, "registry": _registry(root, spec, call)}
    except registry.RegistryError:  # Python gives the caller its own words for it
        return {"is_open": True, "registry": None}


def _is_served(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether the engine has every rule of this registry, for the vault's one public instance."""
    grammar = _GRAMMARS.get(type(spec.adapter))
    if grammar is None or instances.configuration(root) is not None:
        return False
    return (
        not any(getattr(spec, rule) for rule in _RULES if rule not in grammar.rules)
        and grammar.serves(root, spec)
        and rederive.is_overlay_source(root, spec.overlay(root).relative_to(root).as_posix()) == grammar.feeds_rows
    )


def _shipped(spec: registry.RegistrySpec) -> list[dict[str, Any]]:
    return [entry.as_dict() for entry in registry.effective_entries(spec, None).values()]


def _is_open(root: Path, spec: registry.RegistrySpec) -> bool:
    """Whether the owner sees every page and no rule could say otherwise."""
    _fingerprint, tiers, is_blocked = access._policy_state(root)  # noqa: SLF001
    return (
        policy.load(root).empty
        and not lifecycle.tombstoned_paths(root)
        and not is_blocked
        and not any(tiers.values())
        and contract.queues_for_owner(root) is None
        and contract.raw_registry_refusal(root, spec) is None
        and contract.admission_refusal(root, spec) is None
        and contract.history_refusal(root, spec) is None
    )


def _registry(root: Path, spec: registry.RegistrySpec, call: Mapping[str, Any]) -> dict[str, Any]:
    grammar = _GRAMMARS[type(spec.adapter)]
    snapshot = registry.load(spec, root)
    overlay = spec.overlay(root).relative_to(root).as_posix()
    text = snapshot.overlay_text
    tie = vocabulary_topics.tie_offer(spec, [_KEY])
    return {
        "name": spec.name,
        "overlay": overlay,
        "kept": registry_history.history_dir(root, spec.stem).relative_to(root).as_posix(),
        "log": kbdir.managed_join("log.md"),
        "title": kbdir.managed_relative(overlay),
        "entities": entity_recurrence.entities_prefix(),
        "fields": sorted(spec.fields),
        # One that only the owner may set is no attribute of a proposal, and its save goes back.
        "attributes": sorted(spec.attributes - spec.owner_attributes),
        "immutable": sorted(spec.immutable),
        "cap": spec.cap,
        "max_bytes": registry.MAX_OVERLAY_BYTES,
        "holds_labels": spec.promotion == "auto-register",
        "check": {"values": None, "paths": [], "reads": [], **grammar.check(spec)},
        "grammar": grammar.name,
        "grammar_state": grammar.state(root, spec, call),
        "shipped": _shipped(spec),
        "contract": json.dumps(contract.save_contract(spec), ensure_ascii=False, separators=(",", ":")),
        "principal": registry_history._principal_fields(),  # noqa: SLF001
        "route": contract._restore_route(spec, _VERSION).split(_VERSION),  # noqa: SLF001
        "tie": None if tie is None else tie.split(_KEY),
        # What the store held when Python read it, and what it found there.
        "sha256": None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "digest": snapshot.effective_digest,
        "is_clean": not snapshot.findings,
        "attribute_order": _attribute_order(call["arguments"].get("proposal")),
    }


def _first_row(proposal: Any) -> Mapping[str, Any]:
    """The one new row of the proposal. A proposal with several is Python's."""
    rows = proposal.get("upsert") if isinstance(proposal, Mapping) else None
    row = next(iter(rows.values()), None) if isinstance(rows, Mapping) else None
    return row if isinstance(row, Mapping) else {}


def _attribute_order(proposal: Any) -> list[str]:
    """The attributes of the one new row in the order in which the caller gave them, which the frame does not keep."""
    given = _first_row(proposal).get("attributes")
    return [name for name in given if isinstance(name, str)] if isinstance(given, Mapping) else []
