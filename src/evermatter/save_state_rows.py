"""State what the derived rows of a page take from outside the page, as `src/derive/inputs.rs` reads it.

It names folders, pages and Entities of the store, so it is as private as the store itself.
"""

from __future__ import annotations

import json
import os
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from importlib.metadata import version
from pathlib import Path
from typing import Any

from . import (
    access,
    activation,
    capture_dates,
    capture_metadata,
    compiled_history,
    context_refs,
    document_containers,
    entity_recurrence,
    epistemic_graph,
    kbdir,
    layout,
    lexstore,
    media_engines,
    media_types,
    memory_refs,
    name_mentions,
    note_types,
    picture_terms,
    preserve,
    recall_policy,
    recap_folder,
    registry_history,
    relation_registry,
    relation_review,
    relayout_record,
    reserved_paths,
    save_state_entity_names,
    save_state_notes,
    semantic_contract,
    semantic_index,
    semantic_kinds,
    semantic_labels,
    semantic_language_registry,
    semantic_units,
    sensitivity_classes,
    source_corrections,
    structure_promotion,
    title_occupancy,
    vault,
    vault_skills,
)
from .collection_profiles import PROFILES
from .collection_store import ownership as collections
from .governance import (
    connector_boundary,
    membership,
    page_admission,
    policy,
    raw_protection,
    scope_sets,
)
from .governance.membership import FRONTMATTER_INPUTS
from .structured_collections import _portable_path_key
from .vault_store import ownership, read, sensitivity_lineage
from .vocabulary import instances, registry_specs


class Unstated(Exception):
    """The vault is in a state that the engine has no form for, so Python serves the save."""


def _headings(language: semantic_language_registry.SemanticLanguageRegistry) -> dict[str, list[str]]:
    """The spellings that `semantic_blocks._resolve_block_type` knows, by the normalization it looks them up in."""
    aliases, kinds = semantic_kinds.heading_aliases(), semantic_kinds.block_kinds()
    spelled = {
        *map(semantic_language_registry.normalize_label, aliases), *language.core_kinds, *language._kind_labels()[1],
    }
    return {
        "written": sorted(key for key in {*aliases, *kinds} if aliases.get(key, key) in kinds),
        "resolved": sorted(
            key for key in spelled
            if language.resolve_heading(key).resolved not in {None, *semantic_kinds.compact_kinds()}
        ),
    }


def _relations() -> dict[str, object]:
    """What the core registry makes of each spelling at each origin that an edge may have."""
    registry = relation_registry.core_registry()
    scoped = [
        key for key, relation in registry.core.items()
        if relation.projects or relation.page_types or relation.source_kinds or relation.target_kinds
    ]
    if scoped:
        raise Unstated(f"these relations are scoped by more than an origin, which the engine does not read: {scoped}")
    explicit = {relation_registry.CORE_PREFIX + key for key in registry.core}
    origins = {origin for relation in registry.core.values() for origin in relation.origins}
    origins |= {"frontmatter", "wikilink", "semantic_relation", "semantic_block", "semantic_unit", "name_mention"}

    return {
        "core_version": registry.core_version,
        "extension_hash": registry.extension_hash,
        "meanings": {
            origin: {spelling: save_state_notes.relation_meaning(registry, spelling, origin)
                     for spelling in {*registry.core, *registry.aliases, *explicit}}
            for origin in origins
        },
        "labels": sorted({*registry.core, *registry.aliases}),
        "fields": [[field, *binding] for field, binding in registry.frontmatter_fields().items()],
        "mention": registry.name_mention_key,
    }


def _scopes(basis: note_types.Basis) -> dict[str, list[str]]:
    """The fields that `ParsedPage.scope_under` reads for each type, in its order; `` is any other type."""
    fields = ("projects", "domain", "medium", "entity_type", "source_type")

    def read_fields(note_type: str) -> list[str]:
        read, left = [], list(fields)
        while True:
            page = epistemic_graph.find_module.ParsedPage.__new__(epistemic_graph.find_module.ParsedPage)
            object.__setattr__(page, "frontmatter", {"type": note_type, **{field: field for field in left}})
            found = page.scope_under(basis)
            if found is None:
                return read
            read.append(found)
            left.remove(found)

    other = read_fields("a type that no registry holds")
    scopes = {key: read_fields(key) for key in basis.keys(lambda _type: True)}
    return {"": other, **{key: read for key, read in scopes.items() if read != other}}


def _layout(vault_root: Path) -> dict[str, object]:
    _fingerprint, policy, fail_closed = access._policy_state(vault_root)
    if fail_closed:
        raise Unstated("the access policy does not read, so every page is excluded")
    named = layout.tier_selectors((*policy["excluded"], *policy["readonly"]))
    heads = {prefix.replace("\\", "/").strip("/") for prefix in named}
    return {
        "prefix": kbdir.managed_join(""),
        "outside": [kbdir.IMPORT_STAGE_DIRNAME, *kbdir.managed_state()[1]],
        "curated": sorted(head for head in heads if head and vault._is_curated_top_level(vault_root, head)),
    }


def rules(vault_root: Path) -> dict[str, object]:
    """What the registries, the layout and the access policy say, whatever the store holds."""
    language = semantic_language_registry.core_registry()
    language_hash, relation_hash = semantic_index._registry_hashes(language, relation_registry.core_registry())
    basis = lexstore.catalogue_type_basis(vault_root)
    skill = next(iter(note_types.shipped(note_types.agent_skill)), None)
    return {
        "versions": {
            "unicode": unicodedata.unidata_version,
            "stemmer": version("snowballstemmer"),
            "linkify": f'{version("linkify-it-py")} {version("uc-micro-py")}',
            "parser": semantic_index.PARSER_VERSION,
            "admission_facts": page_admission.FACTS_VERSION,
            "graph": epistemic_graph.SCHEMA_VERSION,
            "dependencies": epistemic_graph._DEPENDENCY_FORMAT,
        },
        "generation": {
            "schema": semantic_index._GENERATION_SCHEMA,
            "language_registry": language_hash,
            "relation_registry": relation_hash,
        },
        "note_types": {
            "captured_sources": sorted(basis.keys(note_types.captured_source)),
            "skill": skill and skill.key,
            "entities": sorted(basis.keys(note_types.entity_role)),
            "governed_endpoints": sorted(basis.keys(note_types.governed_endpoint)),
            "scopes": _scopes(basis),
        },
        "relations": _relations(),
        "lineage": _lineage(vault_root),
        "layout": _layout(vault_root),
        "breadth_tags": sorted(structure_promotion.BREADTH_TAGS),
        "compact_kind": semantic_kinds.compact_kind(),
        "max_categories": semantic_units.MAX_CATEGORIES,
        "headings": _headings(language),
        "verdicts": language._labels(semantic_labels.VERDICTS)[1],
        "structural_fields": sorted({*FRONTMATTER_INPUTS, "registry_scope", "status", "entity_type"}),
        "unit_metadata": list(semantic_units.GOVERNED_UNIT_METADATA_KEYS),
        "media": {
            "picture": picture_terms.PICTURE_KIND,
            "read_by_model": sorted(
                kind for kind in media_types.KINDS if media_engines.engine_for(kind) in media_engines.MODEL_ENGINES
            ),
            "captured": sorted(capture_metadata.KINDS),
            "day_sources": {
                producer.replace("-", "_"): capture_dates.source_for(producer)
                for producer in ("file-metadata", "saved-name", "captured-field")
            },
            "artifact_trees": sorted(tree.casefold() for tree in preserve._ARTIFACT_TREES),
        },
    }


class _Placed:
    """A page of which only the path speaks."""

    tags = ()

    def __init__(self, vault_root: Path, path: str) -> None:
        self.path, self.rel_path = vault_root / path, path


def _place(
    vault_root: Path, path: str, body: Callable[[], bytes], types: note_types.Basis, holds_name: Callable[[str], bool],
) -> dict[str, object]:
    """What the path decides. Only a collection's own page is admitted by its ``body`` too."""
    in_kb, in_vault = lexstore.page_membership(path)
    lane = vault.in_append_only_tree(path)
    owned = ownership.classify(path) is ownership.Ownership.PAGE
    structured, page = recall_policy.is_structured_only_path(vault_root, path), _Placed(vault_root, path)
    route = None
    if not semantic_contract._path_excluded_from_semantic_minimum(path):
        route = semantic_contract._route_name(path, types)
    return {
        "in_kb": in_kb,
        "in_vault": in_vault,
        "admitted": (in_kb or in_vault)
        and recall_policy.admits_markdown_content(vault_root, path, body() if structured else b""),
        "lane": lane and lane.lower(),
        "skill": vault_skills.is_skill_file(path),
        "identified": memory_refs.is_scanned_page(path),
        "walked": read.walk_member(path),
        "owned": owned,
        "graphed": in_kb and epistemic_graph._is_graph_page(path),
        "tier": access.access_tier(vault_root, path),
        "placed": activation.structurally_placed(vault_root, page),
        "structured": structured,
        "plain": owned and ownership.is_markdown(path) and not (
            document_containers.in_payload_tree(path) or collections.relevant(path) or raw_protection.marked(path)
        ),
        "routed": route is not None and types.route(route).note_type is not None,
        "linkable": activation.structurally_placed(vault_root, page, tiers=activation.CONNECTABLE_TIERS),
        "holds_name": holds_name(path),
    }


def place(stated: Mapping[str, Any], path: str) -> dict[str, object] | None:
    """The place that the engine reads for a page that was there before the save (`Inputs::stated`)."""
    kind = stated["paths"].get(path)
    return None if kind is None else stated["kinds"][kind]


def _placed(
    vault_root: Path, stated: Mapping[str, Any], paths: Iterable[str], body: Callable[[str], bytes],
) -> tuple[dict[str, Any], dict[str, int]]:
    """``stated`` with every kind of place that the paths have, and the number of each path's kind."""
    kinds = [*stated["kinds"]]
    numbers = {tuple(kind.values()): number for number, kind in enumerate(kinds)}
    types, holds_name, found = note_types.Basis(vault_root), title_occupancy.owned_pages(vault_root), {}
    for path in paths:
        kind = _place(vault_root, path, lambda path=path: body(path), types, holds_name)
        found[path] = numbers.setdefault(tuple(kind.values()), len(kinds))
        if found[path] == len(kinds):
            kinds.append(kind)
    return {**stated, "kinds": kinds}, found


def with_places(vault_root: Path, stated: Mapping[str, Any], pages: Mapping[str, bytes]) -> dict[str, Any]:
    """``stated`` with the places of ``pages``, which are given with their bytes."""
    placed, found = _placed(vault_root, stated, pages, pages.__getitem__)
    return {**placed, "paths": {**placed["paths"], **found}}


def _beside(vault_root: Path, store: sqlite3.Connection, path: str) -> bytes | None:
    """The text of a collection's own page, which has its place by the text too, so none is kept for a later save.

    None for a page that the store holds: Python makes a save that needs the place of one.
    """
    if store.execute("SELECT 1 FROM store_pages WHERE path = ?", (path,)).fetchone():
        return None
    try:
        return (vault_root / path).read_bytes()
    except OSError:
        return None


class Places:
    """The places of the pages that saves touch, each worked out once the core has asked for it.

    A save touches few pages, and only the core knows which: its reply names those that have no place here
    (`SaveReply.unplaced`), and the save is asked again with them. So this work grows with the saves and not with the
    vault, also after a start. A place holds until a registry or the access policy changes, which `forget` is for.
    """

    #: How many paths go with each save. The oldest are dropped, and a save that needs one asks for it again.
    KEPT = 1024

    def __init__(self, vault_root: Path) -> None:
        self._root = Path(vault_root)
        self._stated: dict[str, Any] | None = None

    def forget(self) -> None:
        self._stated = None

    def at(self, store: sqlite3.Connection, asked: Iterable[str] = ()) -> dict[str, Any]:
        """The places so far, with those of ``asked``. A later call gives a new value and leaves this one."""
        as_of = _trail_end(store)  # first, so that a page which comes from here on is one that the core asks for
        if self._stated is None:
            self._stated = _new_pages(self._root)
        structured = {path for path in asked if recall_policy.is_structured_only_path(self._root, path)}
        if by_path := [path for path in asked if path not in structured]:
            stated, found = _placed(self._root, self._stated, by_path, lambda _path: b"")
            paths = [*{**stated["paths"], **found}.items()][-max(self.KEPT, len(found)):]
            self._stated = {**stated, "paths": dict(paths)}
        if beside := {path: body for path in structured if (body := _beside(self._root, store, path)) is not None}:
            return {**with_places(self._root, self._stated, beside), "as_of": as_of}
        return {**self._stated, "as_of": as_of}


def _new_pages(vault_root: Path) -> dict[str, Any]:
    """The places of the pages that saves make, and of no other page yet."""
    probes = {(folder, ending): f"{folder}a-new-page{ending}" for folder, ending in _made(vault_root)}
    stated, found = _placed(vault_root, {"kinds": [], "paths": {}, "made": {}}, probes.values(), lambda _path: b"")
    for (folder, ending), probe in probes.items():
        stated["made"].setdefault(folder, {})[ending] = found[probe]
    return stated


def _trail_end(store: sqlite3.Connection) -> int | None:
    """The last row of the audit trail. None for a store without one."""
    if store.execute("SELECT 1 FROM sqlite_master WHERE name = 'store_audit'").fetchone() is None:
        return None
    return store.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]


def every_place(vault_root: Path, store: sqlite3.Connection) -> dict[str, Any]:
    """The place of each path that the store or its audit trail names, for a comparison that goes over a whole store."""
    def body(path: str) -> bytes:
        held = store.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
        return bytes(held[0]) if held else b""

    as_of, named = _trail_end(store), "SELECT path FROM store_pages"
    if as_of is not None:
        named += " UNION SELECT path FROM store_audit WHERE path IS NOT NULL"
    stated, found = _placed(vault_root, _new_pages(vault_root), [path for (path,) in store.execute(named)], body)
    return {**stated, "paths": found, "as_of": as_of}


def trail(vault_root: Path, after: int | None) -> dict[str, object]:
    """Which changes later than the audit row ``after`` may leave Python stating something else now.

    The rules, the vocabularies, the names of Entities and what the collections claim come from pages, and the access
    rules from a file that the store records. The engine reads every other page itself, so it can plan with one that
    changed since, but not with one of these.
    """
    return {
        "after": after,
        "read_from": [
            kbdir.managed_join("_Schema/"), access.access_config_path(vault_root).relative_to(vault_root).as_posix(),
            entity_recurrence.entities_prefix(), *vault._machinery_prefixes(),
            f"{source_corrections.receipt_root(vault_root).relative_to(vault_root).as_posix()}/",
            *(kbdir.managed_join(f"{layer}/") for layer in sorted({profile.placement_layer for profile in PROFILES.values()})),
        ],
        # Saves add to these, and nothing is stated from them.
        "not_from": [kbdir.managed_join("/".join(relation_review.REVIEW_FOLDER)) + "/", compiled_history.history_root() + "/"],
    }


def _made(vault_root: Path) -> list[tuple[str, str]]:
    """The folders that saves make pages in, under names of their own, and the ending of those names.

    A folder below which the access policy names a path is left out, so the engine gives such a save back.
    """
    reviews = kbdir.managed_join("/".join(relation_review.REVIEW_FOLDER))
    folders = [(compiled_history.history_root(), ".json"), (reviews, ".json"), (recap_folder.shared_folder(), ".md")]
    folders += [(folder, ".md") for folder in save_state_notes.folders(vault_root)]
    _fingerprint, tiers, _fail_closed = access._policy_state(vault_root)
    return [
        (f"{folder}/", ending) for folder, ending in folders
        if None not in {access.matches_below(tiers[tier], f"{folder}/") for tier in ("excluded", "readonly")}
    ]


def relayouts(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
    def record(path: str) -> bytes | None:
        found = store.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
        return found and bytes(found[0])

    held = relayout_record.load(vault_root, read_bytes=record)
    return {"by_id": held.by_id, "by_new_path": held.by_new_path}


def _lineage(vault_root: Path) -> dict[str, object]:
    """Each spelling that a claim may be written in, by what the registry makes of it."""
    rules = sensitivity_lineage.claim_rules(vault_root)
    registry = rules.registry
    keys = {*registry.core, *registry.aliases, *registry.extensions}
    spellings = {
        relation_registry.normalize_relation(key)
        for key in keys | {relation_registry.CORE_PREFIX + key for key in registry.core}
    }
    return {
        "inherits": sorted(filter(rules.inherits, spellings)),
        "symmetric": sorted(filter(rules.symmetric, spellings)),
        "fields": [
            {
                "name": name,
                "is_reverse": binding.direction == "reverse",
                "is_symmetric": rules.symmetric(binding.relation),
            }
            for name, binding in registry.frontmatter_fields().items() if rules.inherits(binding.relation)
        ],
        "classes": sorted(sensitivity_classes.held_keys(vault_root)),
    }


def _selectors(scope: policy.Scope, prefix: str) -> dict[str, object]:
    """One side of a scope in the forms that `membership._scope_matches` compares."""
    def values(name: str) -> tuple[str, ...]:
        return getattr(scope, prefix + name)

    def folded(name: str) -> list[str]:
        return sorted({value.lower() for value in values(name)})

    def places(read: Callable[[tuple[str, ...]], tuple[str, ...]]) -> dict[str, list[str]]:
        return {"paths": list(read(values("paths"))),
                "named": sorted(membership._normalized_refs(read(refs), membership.managed_root_rel()))}

    refs = values("refs")
    return {
        "places": places(layout.read_selectors),
        # A scope that serves a view keeps its one place (`membership._other_place_scopes`).
        "other_places": places(layout.other_places if scope.serves_view is None else lambda _values: ()),
        "refs": sorted({context_refs.stored(ref) for ref in refs}),
        "by_identity": any(memory_refs.parse_memory_ref(ref) is not None for ref in refs),
        "projects": folded("projects"),
        "tags": folded("tags"),
        "types": folded("types"),
        "classes": folded("classes"),
    }


def policy_scopes(vault_root: Path) -> dict[str, object]:
    """What gives a page its scopes."""
    compiled = policy.load(vault_root)
    basis = scope_sets.current_basis(vault_root, compiled)
    if basis is None or basis.blocked:
        raise Unstated("the governance policy or its registry binding does not read, so no page has scopes")
    former = kbdir.bound().former
    if former and not compiled.empty and not layout.at_former_place(reserved_paths.name_key(former)):
        # A page there has a place now, and each place that its old path names adds scopes (`layout.former_places`).
        raise Unstated("the vault uses the name of the folder that it was moved out of")
    requirement = connector_boundary.read_requirement(vault_root)
    bindings = None
    if requirement is not None and requirement["version"] != 1:
        bindings = [
            {"scope": scope, "namespace": namespace, "folders": sorted(folders), "files": sorted(files)}
            for scope, namespace, folders, files in instances._bound_storage(vault_root, requirement["vocabulary"])
        ]
    files, folders = _public_storage(vault_root) if compiled.residual_scope_id is not None else (set(), set())
    return {
        "epoch": basis.epoch,
        "former_folder": layout.former_folder(),
        "scopes": [] if compiled.empty else [
            {
                "id": key,
                "residual": scope.residual,
                "sensitivity": sorted(scope.sensitivity),
                "includes": _selectors(scope, ""),
                "excludes": _selectors(scope, "exclude_"),
            }
            for key, scope in compiled.scopes.items()
        ],
        "bindings": bindings,
        "public_files": sorted(files),
        "public_folders": sorted(folders),
    }


def _public_storage(vault_root: Path) -> tuple[set[str], set[str]]:
    """The files and folders of `instances.public_storage`."""
    files, folders = set(), set()
    for spec in registry_specs().values():
        try:
            chosen = instances.select(vault_root, spec)
        except instances.AssignmentRequired:
            chosen = spec
        history = registry_history.history_dir(vault_root, chosen.stem)
        files.add(_portable_path_key(chosen.overlay(vault_root).relative_to(vault_root).as_posix()))
        folders.add(_portable_path_key(history.relative_to(vault_root).as_posix()))
    return files, folders


def entity_pages() -> tuple[str, tuple[str, str]]:
    """The condition, with its values, for the stored pages below the Entities folder."""
    first = entity_recurrence.entities_prefix()
    return "path >= ? AND path < ? ORDER BY path", (first, f"{first.removesuffix('/')}0")  # `0` follows `/`


def _frontmatter(body: bytes) -> dict:
    """The fields that the store holds for a page: none when its bytes are not text or its header does not parse."""
    try:
        return vault.parse_frontmatter(body.decode("utf-8"))[0]
    except (UnicodeDecodeError, vault.FrontmatterError):
        return {}


def entity_names(vault_root: Path, store: sqlite3.Connection) -> dict[str, list[str]]:
    """The spellings that name each Entity in prose, from the frontmatter of the pages that the store holds."""
    held = {row[1] for row in store.execute("PRAGMA table_info(store_pages)")}
    column = "frontmatter_json" if "frontmatter_json" in held else "body"
    below, bounds = entity_pages()
    rows = store.execute(f"SELECT path, {column} FROM store_pages WHERE {below}", bounds)
    if column == "frontmatter_json":
        pages = ((path, json.loads(front or "{}")) for path, front in rows)
    else:
        pages = ((path, _frontmatter(bytes(body))) for path, body in rows if path.lower().endswith(".md"))
    names = name_mentions.index_frontmatter(vault_root, pages).names_by_path
    return {path: sorted(spellings) for path, spellings in names.items()}


def loose_files(vault_root: Path, store: sqlite3.Connection) -> list[str]:
    """The Markdown files that a link may name though the store does not own them."""
    owned = ownership.page_classifier()
    entries = (os.path.join(folder, name) for folder, folders, files in os.walk(vault_root)
               for name in (*folders, *files) if name.endswith(".md"))
    found = [path for entry in entries if not owned(path := vault.relative_posix(entry, vault_root))]
    held = "SELECT 1 FROM store_pages WHERE path = ?"
    return sorted(path for path in found if store.execute(held, (path,)).fetchone() is None)


def state(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
    """Everything that the engine derives any page's rows with, apart from the store's own rows."""
    places = every_place(vault_root, store)
    return {
        **rules(vault_root),
        "trail": trail(vault_root, places["as_of"]),
        "relayouts": relayouts(vault_root, store),
        "policy": policy_scopes(vault_root),
        "entity_names": entity_names(vault_root, store),
        "entity_types": save_state_entity_names.stated(vault_root),
        "loose_files": loose_files(vault_root, store),
        "places": places,
    }
