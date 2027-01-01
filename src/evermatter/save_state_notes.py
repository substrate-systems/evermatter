"""State what a save of a note takes from the vault's registries and layout, as `src/note/rules.rs` reads it.

No vocabulary stands in the engine: every kind, category, status, note type, relation and folder that a save decides by
is named here, from the registries that Python itself resolves them with. What a registry says only for some projects or
page types is left out, so the engine gives such a call back.
"""

from __future__ import annotations

import inspect
import itertools
import json
import os
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import TYPE_CHECKING

from . import (
    activation_manifest,
    capture_method,
    collection_claims,
    commands,
    compiled_history,
    due_state,
    entity_recurrence,
    epistemic_graph,
    find_corpus,
    homes,
    indexes,
    kbdir,
    layout,
    lifecycle_statuses,
    memory_refs,
    memory_schema,
    note,
    note_types,
    page_fields,
    positions,
    project_keys,
    record_governance,
    relation_endpoints,
    relation_registry,
    relation_review,
    review_state,
    save_state_classes,
    save_state_entities,
    save_state_fields_note,
    save_state_records,
    save_state_typed,
    save_watch,
    semantic_contract,
    semantic_kinds,
    semantic_language_registry,
    sensitivity_classes,
    source_corrections,
    source_custody,
    standing_rules,
    structure_promotion,
    structured_collections,
    tag_variants,
    title_occupancy,
    unit_edges,
    vault,
    vocabulary_authority,
    vocabulary_fold,
    vocabulary_resolution,
)
from .collection_store import runtime
from .governance import artifact_census, policy, scrubber, trusted_views
from .kbdir import managed_join, managed_relative
from .vault_store import ownership
from .vault_store.read import snapshot
from .vocabulary import instances, registry

if TYPE_CHECKING:
    from .vault_store.read import StoreSnapshot


def _kinds(language: semantic_language_registry.SemanticLanguageRegistry) -> dict[str, str]:
    """Each spelling of a kind that a new observation may have, by the kind it names."""
    normal = semantic_language_registry.normalize_label
    spelled = {*map(normal, semantic_kinds.heading_aliases()), *language.core_kinds, *language._kind_labels()[1]}
    found = {label: language.resolve_kind(label) for label in spelled - set(semantic_kinds.compact_kinds())}
    return {
        label: str(resolution.resolved) for label, resolution in found.items()
        if resolution.status in {"core", "alias"} and resolution.resolved
        and not language.has(resolution.resolved, "credence")
    }


def _dated_kind(language: semantic_language_registry.SemanticLanguageRegistry) -> str | None:
    """The kind of a dated observation whose caller names none. None where a kind of the vault may own its section."""
    (kind,), section = language.kinds_with("dated_default"), semantic_language_registry.normalize_label("Observations")
    is_owned = section in {*language.kinds, *language.kind_aliases, *language.heading_aliases}
    return None if is_owned or language.resolve_heading(section).resolved else kind


def _reads_as_shipped(language: semantic_language_registry.SemanticLanguageRegistry) -> bool:
    """Whether the engine reads this vault's pages as Python does: it knows only the shipped kinds, labels and traits.

    Categories that the vault adds change nothing here, because the state names each of them (`_own_categories`).
    """
    own = (language.kinds, language.kind_label_entries, language.category_trait_entries, *language.label_entries.values())
    return not language.findings and not any(own)


def _own_categories(
    language: semantic_language_registry.SemanticLanguageRegistry, *, is_public: bool = True,
) -> tuple[set[str], list[str]]:
    """The categories of the vault that the engine knows as Python does, and the spellings of all others.

    A category is known when it is active, holds for every page, has one name, and has only traits that the engine's part
    of a save does not read. Another trait may change the claim by which its page is compared with other pages.
    ``is_public`` says that each page reads these registries. Elsewhere the engine cannot tell which page does.
    """
    unread = {positions.TRAIT, standing_rules.TRAIT}
    known = {
        key for key, definition in language.categories.items()
        if is_public and language.resolve_category(key).status == "extension"
        and not definition.aliases and definition.traits <= unread
    }
    return known, sorted({*language.categories, *language.category_aliases} - known)


def _categories(
    language: semantic_language_registry.SemanticLanguageRegistry, own: set[str],
) -> dict[str, list[str]]:
    """Each known spelling of a category, with the category it names and how. ``own`` holds those that the vault adds."""
    found = {label: language.resolve_category(label)
             for label in {*language.core_categories, *language.core_category_aliases, *own}}
    return {label: [str(resolution.resolved), resolution.status] for label, resolution in found.items()}


def _relations(relations: relation_registry.RelationRegistry) -> dict[str, dict[str, object]]:
    """What each relation says beyond its meaning, which the inputs of the derivation hold."""
    roles = {note_type.role for note_type in note_types.shipped(lambda _type: True)} - {relation_endpoints.ENTITY_ROLE}
    cited_in = (epistemic_graph.declared_sources_binding()[0], "forward")

    def unfit(key: str, relation: relation_registry.RelationDefinition, *, in_header: bool = False) -> list[str]:
        """Why such a relation connects no note, in the words of `semantic_contract.qualify_relation`."""
        return [reason for reason, holds in (
            ("excluded_family", relations.has(key, "associative")),
            ("generic_relation", relation.generic),
            ("frontmatter_not_supersession", in_header and not relations.has(key, "replaces")),
        ) if holds]

    def fitting(key: str) -> dict[str, list[str]] | None:
        """The roles that each end may have; an entity's own type also counts, so no list names that role."""
        endpoints = relations.endpoints_of(key)
        return endpoints and {
            side: sorted(role for role in roles if relation_endpoints.fits(
                endpoints.side(side), relation_endpoints.PageKind(role), None) is not False)
            for side in ("subject", "object")
        }

    return {
        key: {
            "family": relation.family,
            "instance": "core" if key in relations.core else instances.PUBLIC_INSTANCE,
            "unfit": unfit(key, relation),
            "unfit_in_header": unfit(key, relation, in_header=True),
            "is_generic": relation.generic,
            # `relation_barrier` refuses the others, or asks for a preview first.
            "is_addable": not relation.generic
            and not any(relations.has(key, behaviour) for behaviour in ("plain_link", "fallback")),
            # `observe_memory._liftable_frontmatter_targets`.
            "is_citation": relations.has(key, "sources") and cited_in in relation.frontmatter_fields,
            "symmetric": relation.direction == "symmetric",
            "endpoints": fitting(key),
        }
        for key, relation in {**relations.core, **relations.extensions}.items()
        # An alias that the vault adds may take a shipped spelling for its own relation.
        if relation.status == "active" and relations.resolve(key, origin="semantic_relation").canonical == key
    }


def relation_meaning(registry: relation_registry.RelationRegistry, spelling: str, origin: str) -> dict[str, object]:
    """What the registry makes of a spelling at an origin, as `derive::inputs::Meaning` reads it."""
    found = registry.resolve(spelling, origin=origin)
    return {
        "canonical": found.canonical, "parent": found.parent, "status": found.status,
        "replacement": found.replacement, "findings": list(found.findings),
    }


def _own_relations(
    relations: relation_registry.RelationRegistry, *, is_public: bool = True,
) -> dict[str, dict[str, dict[str, object]]]:
    """The spellings that this vault reads in another way than the shipped registry, which the inputs hold.

    Each one has its meaning by the origin at which a page states it. Without any, Python alone judges it: the relation is
    no longer in use, holds for some pages only, or says which note replaces which. ``is_public`` is as in
    `_own_categories`.
    """
    shipped, origins = relation_registry.core_registry(), sorted(relation_registry.WRITTEN_ORIGINS)

    def is_known(label: str) -> bool:
        definition = relations.resolve(label).definition
        return is_public and definition is not None and definition.status == "active" \
            and not (definition.projects or definition.page_types or definition.source_kinds or definition.target_kinds) \
            and not relations.has(definition.key, "replaces")

    return {
        label: {origin: relation_meaning(relations, label, origin) for origin in origins} if is_known(label) else {}
        for label in sorted({*relations.aliases, *relations.extensions})
        if relations.resolve(label) != shipped.resolve(label)
    }


def _lets_the_engine_relate(relations: relation_registry.RelationRegistry, own: Collection[str]) -> bool:
    """Whether a save may go to the engine beside what is wrong with the vault's relations.

    Python saves with a warning and says so in its answer (`registry_findings`). It refuses a new note for an error, and
    an edit then answers in another way. The engine counts the plain links of a text, and reads which note replaces which,
    without a look at the registry, so the vault may not give the name of such a relation to one of its own.
    """
    by_itself = {relations.link_key, *relation_registry.core_registry().keys_with("replaces")}
    return by_itself.isdisjoint(own) and all(finding["severity"] == "warning" for finding in relations.findings)


def missing() -> dict[str, object]:
    """What an answer says of a note that no typed relation connects, in the words of the surface that serves the call.

    Two apps spell the same call in different ways, so this is stated for each save and never kept for the next one."""
    page = SimpleNamespace(path="")
    return {"untyped": semantic_contract._typed_edge_absent(page).as_dict(),
            "generic": semantic_contract._authored_all_generic(page).as_dict(),
            "relate": note.relation_debt_advice()}


def editor(vault_root: Path) -> dict[str, object]:
    """The files that an editor lists though no link leads to them, and whether it opens the managed folder itself."""
    return {
        "others": sorted({path for group in vault._machinery_index(vault_root).values() for path in group}),
        "is_inside": vault.obsidian_uses_kb_root(vault_root),
    }


def watch(vault_root: Path) -> save_watch.Watch | None:
    """A check that what the state of a page is read from beside the store is as it is now: the Markdown files where the
    store keeps no pages, and the registries of the vault. No commit moves with a file that a person puts there.

    A link may name such a file and a new page may not take its name. A file that somebody puts among the store's pages
    is read by no writer before it has a row, and that row is a commit. None for a tree of which nobody can take the census
    safely, as in a vault with an alias of a folder: no save there can be the core's."""

    registries: list[str] = []
    folders: list[str] = []

    def look() -> tuple[object, ...]:
        listing = artifact_census.vault_listing(vault_root)
        found = save_state_records.registry_files(listing)
        registries[:], folders[:] = registries or found, folders or save_state_records.registry_folders(listing)
        return semantic_contract._disk_page_census(vault_root), save_state_records.stamps(vault_root, found)  # noqa: SLF001

    made = save_watch.Watch(vault_root, look, lambda: save_state_records.standing(vault_root, registries),
                            lambda: save_state_records.standing(vault_root, folders))
    made.census = made.seen[0]
    return None if made.census is None else made


class Titles:
    """The titles that `loose` reads, kept for the next save while the files they are in stand as they were.

    A title comes from the bytes of one file and its path alone, and the files of the walk from how the vault is laid out.
    Nobody's access decides either, so what was read for one caller holds for each other one."""

    def __init__(self) -> None:
        self._walk: tuple[object, tuple[str, ...]] = (None, ())
        self._files: dict[str, tuple[object, str]] = {}
        self._stored: dict[tuple[object, str, str], str | None] = {}

    def in_files(self, vault_root: Path) -> Iterator[tuple[str, Callable[[], str | None]]]:
        """Each file that the store does not own, with the reading of its title.

        A save writes the page of its collection, so a file is judged alone: its title is read again when its own marks
        have moved. The walk runs again when a file came or went, or may be one that the walk leaves out now, and for each
        save in a tree with an alias of a folder, which has no marks."""
        # The marks first: a file that changes after them has others at the next save.
        census = semantic_contract._disk_page_census(vault_root)  # noqa: SLF001
        layout = kbdir.managed_state()
        marks = {entry[0]: (layout, *entry) for entry in census or ()}
        where = (vault_root, layout, frozenset((entry[0], *entry[4:]) for entry in census or ()))
        walked, names = self._walk  # at once, as another save may put its own there
        if census is None or walked != where:
            names = tuple(_outside(vault_root))
            self._walk = None if census is None else where, names
            self._files = {path: held for path in names if (held := self._files.get(path)) is not None}
        return ((path, partial(self._in_file, self._files, vault_root, path, marks.get(path))) for path in names)

    @staticmethod
    def _in_file(files: dict[str, tuple[object, str]], vault_root: Path, path: str, mark: object) -> str | None:
        held = files.get(path)
        if held is not None and held[0] == mark and mark is not None:
            return held[1]
        title = vault.WikilinkResolver.read_title(vault_root / path)
        if title is not None:  # one that could not be read is read again
            files[path] = (mark, title)
        return title

    def in_store(self, rows: Iterable[tuple[str, str]], body: Callable[[str], bytes]) -> dict[str, str | None]:
        """The title of each stored page of ``rows``, by its path and the digest of its bytes."""
        held, found, layout = self._stored, {}, kbdir.managed_state()  # the path of a skill's page decides its title too
        for path, digest in rows:
            key = (layout, path, digest)
            found[key] = held[key] if key in held else vault.display_title_from_bytes(body(path), path)
        self._stored = found
        return {path: title for (_layout, path, _digest), title in found.items()}


def _outside(vault_root: Path) -> Iterator[str]:
    """The Markdown files of the vault that the store does not own."""
    owned = ownership.page_classifier()
    for file in vault.walk_vault_md(vault_root, skip=lambda path: owned(vault.relative_posix(path, vault_root))):
        yield vault.relative_posix(file, vault_root)


def loose(
    vault_root: Path, store: sqlite3.Connection, titles: Titles | None = None,
) -> dict[str, tuple[str | None, bool]]:
    """The files that a writer's link may name and that have no row, such as a collection's own page.

    Each one with its title, and whether it holds its name and title against a new page. ``titles`` are those that the
    caller kept from its last save: then only what changed since is read.
    """
    listed = find_corpus.stored_page_lister("vault")
    stored, pages = (trusted_views.source(store, table) for table in ("store_pages", "pages"))
    rows = store.execute(
        f"SELECT path, sha256 FROM {stored} WHERE path IN (SELECT path FROM {stored} WHERE path LIKE '%.md'"  # noqa: S608
        f" EXCEPT SELECT path FROM {pages} WHERE in_vault = 1)").fetchall()  # the store's own table names

    def body(path: str) -> bytes:
        return bytes(store.execute(f"SELECT body FROM {stored} WHERE path = ?", (path,)).fetchone()[0])  # noqa: S608

    found = (titles or Titles()).in_store((row for row in rows if listed(row[0])), body)
    files = ((path, partial(vault.WikilinkResolver.read_title, vault_root / path)) for path in _outside(vault_root)) \
        if titles is None else titles.in_files(vault_root)
    for path, title in files:
        if store.execute(f"SELECT 1 FROM {pages} WHERE path = ? AND in_vault = 1", (path,)).fetchone() is None:  # noqa: S608
            found[path] = title()
    holds_name = title_occupancy.owned_pages(vault_root)
    return {path: ((title or "").strip() or None, holds_name(path)) for path, title in found.items()}


def has_torn_file(vault_root: Path, store: sqlite3.Connection) -> bool:
    """Whether the file of a row that Records refused cannot be read, so that the census of ids refuses.

    A build of the corpus then refuses every note, and a corpus that was built before goes on taking them. Only Python
    knows which one it has, and the store has no text of that file, so the engine leaves the notes to Python. A header
    with a repeated key is no reason: the census reads it leniently, as every read does (`semantic_contract._page_header`).
    """
    for (path,) in store.execute("SELECT path FROM projection_state WHERE kind = 'held'"):
        try:
            semantic_contract._read_corpus_source(vault_root, vault_root / path)
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError, activation_manifest.ActivationManifestError):
            return True
    return False


#: The review family of the pages that a collection claims and no row cites.
CLAIMED = "unreflected_observations"


def _counted(manifest: structured_collections.CollectionManifest) -> dict[str, dict[str, object]]:
    """The fields whose repeated values `effective_claims` takes as words of the collection."""
    return {
        name: {"most": record_governance.MAX_DERIVED_VALUES if spec.type == "string" else None,
               "is_list": spec.type == "array"}
        for name, spec in manifest.schema.fields.items()
        if spec.type in {"enum", "string"}
        or (name == "tags" and spec.type == "array" and spec.items is not None and spec.items.type == "string")
    }


def _targets(vault_root: Path) -> list[dict[str, object]]:
    """The collections that declare which pages are theirs, as the route of a save sees them."""
    projection = due_state._load_shared(vault_root) or {}
    rows = projection.get("claims")
    if not isinstance(rows, Mapping):
        rows = due_state._recompute_claims(vault_root)
    readable = due_state.routing_visibility(vault_root)
    targets = []
    for target in due_state.routing_targets(vault_root, payload={"claims": rows}, projected=True):
        if not target.match:
            continue
        manifest = structured_collections.load_manifest(vault_root, vault_root / target.collection)
        named = target.capture_method
        method = capture_method.resolve(vault_root, named, readable=readable) if named else None
        targets.append({
            "id": str(manifest.collection_id),
            "path": target.collection,
            "title": target.title,
            "declares": {key: sorted(values) for key, values in target.match.items()},
            "claims": sorted(target.declared),
            "natural_key": list(target.natural_key),
            "has_whole_rows": rows[target.collection].get("complete") is True,
            "fields": _counted(manifest),
            "method": [method.title, method.ref] if method else None,
        })
    return targets


def words() -> dict[str, list[str]]:
    return {"glue": sorted(structure_promotion._STOPWORDS), "singular": sorted(vocabulary_fold.EXCEPTIONS)}


def route(
    targets: list[dict[str, object]], manifests: dict[str, str], *, is_quiet: bool = False,
) -> dict[str, object]:
    return {
        "is_quiet": is_quiet,
        "words": words(),
        "layers": sorted(collection_claims.LAYER_TYPES),
        "hollow": sorted(structure_promotion.BREADTH_TAGS | record_governance._GENERIC_CLAIM_TERMS),
        "min_shared": collection_claims.MIN_CLAIM_COVERAGE,
        "max_shown": collection_claims.MAX_MATCHED_TERMS,
        "targets": targets,
        "manifests": manifests,
    }


def routing(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
    manifests = store.execute(
        "SELECT c.collection_id, m.manifest_hash FROM collections c JOIN collection_manifests m"
        " ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version")
    reviewed = review_state.disposition_for(CLAIMED, payload=review_state.ReviewStateStore(vault_root).load())
    targets = runtime.read_served(vault_root, lambda: _targets(vault_root), queue=True)
    return route(targets, dict(manifests), is_quiet=reviewed != "normal")


def _areas(vault_root: Path) -> dict[str, tuple[note_types.NoteType, str]]:
    """Each type that a new note may have, with its folder."""
    lay, basis = layout.of(vault_root), note_types.Basis(vault_root)
    found = {}
    for key in basis.keys(note_types.writable):
        made = basis.resolve(key).note_type
        if (area := layout.area_folder(made, lay)) is not None:
            # What a project or a domain adds is looked up below, once for all of them.
            found[key] = made, vault.respell_new_path(vault_root, managed_join(area), leaf_is_folder=True)
    return found


#: What files a page below the folder of its type, where the engine may save it.
_PARTS = frozenset({"project", "domain"})


def _by_part(
    vault_root: Path, made: note_types.NoteType, folder: str, domains: Mapping[str, str],
) -> dict[str, str] | None:
    """The folder of each project or domain by which the type files its pages. None where the type alone does."""
    if made.partition not in _PARTS or layout.of(vault_root) is layout.Layout.ROOT:
        return None
    if made.partition == "project":
        projects = project_keys.load_project_registry(vault_root)
        named = {project: projects.folder_for(project) or project.capitalize() for project in projects.keys}
    else:
        named = dict(domains)
    return {part: f"{folder}/{name}" for part, name in named.items()}


def projects(vault_root: Path) -> list[str]:
    """The project keys that a call may name. Python refuses a key in another form, although the registry has it, and each key
    while the registry does not load (`project_keys.UnreadableProjectKeysError`). A missing registry names none either: Python
    writes it anew with the save and says so."""
    registered = project_keys.load_project_registry(vault_root)
    return sorted(filter(project_keys._SLUG_RE.fullmatch, registered.keys)) if registered.readable and registered.declared else []


def folders(vault_root: Path) -> list[str]:
    """Every folder that a save files a new note in."""
    domains = (save_state_typed.domains(vault_root) or {}).get("places", {})
    return sorted({
        path for made, folder in _areas(vault_root).values()
        for path in (folder, *(_by_part(vault_root, made, folder, domains) or {}).values())
    })


def names_in(vault_root: Path, view: StoreSnapshot, folder: str) -> frozenset[str]:
    """The names in a folder, in the store or on the disk: a stored page or attachment may have no file yet."""
    try:
        listed = os.listdir(vault_root / folder)
    except OSError:
        listed = []
    return frozenset(listed).union(vault.stored_names(view, folder))


def siblings(vault_root: Path) -> list[str]:
    """The folders whose names decide how a new note's folder is spelled, and which one its domain names."""
    is_flat = layout.of(vault_root) is layout.Layout.ROOT
    named = {vocabulary_resolution._experiments_parent(vault_root).relative_to(vault_root).as_posix()}
    for made, folder in _areas(vault_root).values():
        named.update(at.as_posix() for at in PurePosixPath(folder).parents)
        if made.partition in _PARTS and not is_flat:
            named.add(folder)
    return sorted(named - {"."}) + [""]


def _new_types(vault_root: Path, owners: tuple[indexes._NotesOwner, ...]) -> dict[str, dict[str, object]]:
    """Each type that a new page may have, with its folder and its values.

    Python alone saves a page that is filed by its medium or named by the month of its save. Such a page starts with a
    status that waits, and its save has no review and another answer.
    """
    found = {}
    topics, verdicts = save_state_typed.topics(vault_root), save_state_typed.verdicts(vault_root)
    domains = save_state_typed.domains(vault_root)
    for key, (made, folder) in _areas(vault_root).items():
        if made.skill_folder or note_types.profile(made) or made.stem == "dated" \
                or made.partition not in {"none", *_PARTS} \
                or made.partition == "domain" and domains is None \
                or made.stem == "started" and "started" not in made.required_fields:
            continue
        below = note_types.folder_below_notes(managed_relative(folder))
        owner = indexes._owner_of(owners, below)
        # The index counts a new page only where a listed folder holds it.
        if owner is None or owner.parts != below or vault.folder_split_warnings(vault_root, vault_root / folder):
            continue
        by_part = _by_part(vault_root, made, folder, (domains or {}).get("places", {}))
        if by_part is not None:
            with snapshot(vault_root) as view:
                by_part = save_state_typed.lone(names_in(vault_root, view, folder), {
                    part: path for part, path in by_part.items()
                    if indexes._owner_of(owners, (*below, PurePosixPath(path).name)) is owner
                })
        found[key] = {
            "folder": folder,
            "partition": made.partition,
            "by_part": by_part,
            "domains": domains if made.partition == "domain" else None,
            "row": owner.token,
            "status": made.statuses[0],
            "shows_status": made.statuses != note_types.default_statuses(),
            "projects": made.project_field,
            "needs_sources": note_types.sources_required(made),
            "typed": save_state_typed.typed(made, topics, verdicts),
        }
    return found


def corrected(vault_root: Path) -> list[str]:
    """The ids of the Sources that another one corrected. A citation of such a one goes to its successor."""
    return sorted(source_corrections.replaced_identities(vault_root))


def new(vault_root: Path) -> dict[str, object] | None:
    """What places, names and describes a new page, or None in a vault where this engine does not work that out."""
    home_set = homes.load(vault_root)
    if home_set.homes or home_set.findings or vault.derived_filename_style(vault_root) != ("title", None) \
            or not policy.load(vault_root).empty:
        return None
    disclosure = sensitivity_classes.report(
        vault_root, sensitivity_classes.classify_capture(vault_root, None), rel_path=None)
    return {
        "types": _new_types(vault_root, indexes._notes_owners(home_set, vault_root)),
        "default_type": inspect.signature(commands.op_remember).parameters["note_type"].default,
        "projects": projects(vault_root),
        "names": {
            "reserved": "".join(sorted(vault._RESERVED_FILENAME_CHARS)),
            "link_marks": "".join(sorted(vault.LINK_FILENAME_REFUSED)),
            "devices": sorted(vault._RESERVED_DEVICE_NAMES),
            "max_chars": vault.SLUG_MAX_LENGTH,
            "max_bytes": vault.MAX_FILENAME_BYTES,
            # A breadth suffix changes what a page may do.
            "breadth": sorted(structure_promotion.BREADTH_SLUG_SUFFIXES),
            # `title_occupancy.TitleCheck.vault_wide`.
            "is_vault_wide": layout.of(vault_root) is layout.Layout.ROOT,
        },
        "untagged": sorted(f"/{name.lower()}/" for name in tag_variants._owned_names()),
        "corrected": corrected(vault_root),
        "custody": source_custody.manifest_root(vault_root).relative_to(vault_root).as_posix(),
        "id_field": memory_refs.identity_entry("")[0],
        # As text, because an answer keeps the order of the fields.
        "sensitivity": json.dumps(disclosure, ensure_ascii=False, separators=(",", ":")),
        "classes": save_state_classes.state(vault_root),
    }


def index_pages(vault_root: Path) -> dict[str, str]:
    """The index pages that a save of a note writes anew, by what they list."""
    pages = {"top": managed_join("index.md"),
             "sources": indexes.sources_index_path(vault_root).relative_to(vault_root).as_posix(),
             "entities": f"{entity_recurrence.entities_prefix()}index.md"}
    if hub := note_types.compiled_parent():
        pages["notes"] = managed_join("/".join((*hub, "index.md")))
    return pages


def listing(vault_root: Path, store: sqlite3.Connection) -> dict[str, object] | None:
    """The rows of the index pages that count a new note, by the row of its type.

    None where Python's next refresh would change more than those counts, for the engine only adds one to each.
    """
    from .save_state_sources import census
    from .vault_store import read

    pages = index_pages(vault_root)
    held = {name: store.execute("SELECT body, sha256 FROM store_pages WHERE path = ?", (path,)).fetchone()
            for name, path in pages.items()}
    if held["top"] is None:
        return None
    text = {name: bytes(page[0]).decode("utf-8") for name, page in held.items() if page is not None}
    writes, refreshed = indexes.compute_subindex_writes(vault_root, top_index_text=text["top"])
    if writes or refreshed != text["top"] or any("\r" in page for page in text.values()):
        return None
    home_set, entity_registry = homes.load(vault_root), indexes.load_entity_types(vault_root)
    owners = indexes._notes_owners(home_set, vault_root)
    areas = indexes._listing_areas(vault_root, owners)
    stored = indexes._stored_index_folders(
        areas.sources, areas.notes, areas.entities, vault_root=vault_root, only=areas.only) or {}
    counts = indexes._listing_counts(vault_root, areas, stored, home_set=home_set, registry=entity_registry)
    # Each count gets a number of its own, so that a listing drawn with them shows which rows it drives.
    numbers = itertools.count(10**9)
    marked = replace(
        counts, notes={owner.token: next(numbers) for owner in owners},
        notes_by_subfolder={area: {name: next(numbers) for name in inner}
                            for area, inner in counts.notes_by_subfolder.items()})
    drawn = {name: indexes._render_listing(
        name, text[name], marked, vault_root=vault_root, owners=owners, registry=entity_registry).split("\n")
        for name in ("top", "notes") if name in text}
    rows = {owner.token: _rows(text["top"], drawn["top"], marked.notes, owner.token) for owner in owners}
    headings = {owner.token: _heading(text["notes"].split("\n"), drawn["notes"], marked, owner)
                # nosemgrep: ep-lexical-intent -- the key of an index page that the vault has or lacks
                for owner in owners} if "notes" in text else {}
    with read.snapshot(vault_root, join_request=False) as view:
        counted = census(vault_root, view, areas, areas.sources)
    return {
        "pages": {pages[name]: page[1] for name, page in held.items() if page is not None},
        "census": counted,
        **{name: pages[name] for name in ("top", "sources", "entities")},
        # nosemgrep: ep-lexical-intent -- the key of an index page that the vault has or lacks
        "notes": pages["notes"] if "notes" in text else None,
        "rows": {token: found for token, found in rows.items() if found is not None},
        "headings": {token: found[0] for token, found in headings.items() if found is not None},
    }


def _rows(text: str, drawn: list[str], counts: Mapping[str, int], token: str) -> list[str] | None:
    """The rows of the top index that count a page of the type ``token``, or None for a row in an odd place."""
    lines = text.split("\n")
    total, section = sum(counts.values()), indexes.INDEX_COUNTS_HEADER
    found = [line for line, was in zip(drawn, lines, strict=False)
             if line != was and line.endswith((f": {counts[token]}", f": {total}"))]
    names = [line.removeprefix("- ").rpartition(": ")[0] for line in found]
    below = text.partition(f"\n{section}\n")[2].partition("\n## ")[0]
    is_plain = len(drawn) == len(lines) and all(
        text.count(f"\n- {name}: ") == 1 == f"\n{below}".count(f"\n- {name}: ") for name in names)
    return names if is_plain else None


def _heading(
    lines: list[str], drawn: list[str], counts: indexes._ListingCounts, owner: indexes._NotesOwner,
) -> tuple[str | None] | None:
    """The heading, without its count, of the section of the hub that counts the pages of ``owner``.

    None where the section is not a heading with one row for each folder below it, up to the next heading.
    """
    def driven(number: int) -> list[int]:
        return [at for at, (line, was) in enumerate(zip(drawn, lines, strict=False))
                if line != was and f" ({number})" in line]

    heads, folders = driven(counts.notes[owner.token]), counts.notes_by_subfolder.get(owner.parts[0], {})
    if len(owner.parts) != 1 or len(drawn) != len(lines) or len(heads) > 1:
        return None
    if not heads:
        return None if any(map(driven, folders.values())) else (None,)
    start = heads[0] + 1
    end = next((at for at in range(start, len(lines)) if lines[at].startswith("#")), len(lines))
    rows = [(row.group("name"), at, int(row.group("count"))) for at in range(start, end)
            if (row := indexes._PLAIN_FOLDER_BULLET.fullmatch(lines[at]))]
    at_row = {name: at for name, at, _count in rows}
    # A folder without pages has no count, and the first page in it then sets its row to one.
    if len(at_row) != len(rows) or any(count for name, _at, count in rows if name not in folders) \
            or any(driven(number) != [at_row[name]] if name in at_row else driven(number)
                   for name, number in folders.items()):
        return None
    head = lines[heads[0]].rpartition(" (")[0]
    return (head,) if sum(line.startswith(f"{head} (") for line in lines) == 1 else None


def rules(vault_root: Path) -> dict[str, object]:
    """What the registries and the layout say, whatever the store holds."""
    language, relations = semantic_language_registry.load_registry(vault_root), relation_registry.load_registry(vault_root)
    is_public, basis = instances.is_every_page_public(vault_root), note_types.Basis(vault_root)
    own_relations = _own_relations(relations, is_public=is_public)
    known_categories, other_categories = _own_categories(language, is_public=is_public)
    statuses = registry.load(lifecycle_statuses.SPEC, None).entries
    manifest = activation_manifest.manifest_path(vault_root)
    return {
        "vault": str(vault_root),
        "is_sound": _reads_as_shipped(language) and _lets_the_engine_relate(relations, own_relations)
        and vocabulary_authority.VocabularyAuthority(vault_root).runtime_status().mode == "v1",
        "has_contracts": bool(memory_schema.load_saved_contracts(vault_root)),
        "manifest": manifest.relative_to(vault_root).as_posix(),
        "kinds": _kinds(language),
        "dated_kind": _dated_kind(language),
        "replacement": {
            "kind": semantic_kinds.replacement_kind(),
            "relation": unit_edges.supersession_edge(relations, "")[0],
            "relations": sorted(relations.keys_with("replaces")),
        },
        "categories": _categories(language, known_categories),
        "own_categories": other_categories,
        "relations": _relations(relations),
        "own_relations": own_relations,
        # `source_closure._eligible_path`.
        "citable": [managed_join(folder) for folder in ("Sources/", "Evidence/")],
        # An answer names these on every page.
        "registry_findings": [semantic_contract.registry_finding(found, "").as_dict() for found in relations.findings],
        "entity_ends": save_state_entities.stated(vault_root, relations),
        "registry": f"{relations.core_version}:{relations.extension_hash}",
        "statuses": {key: str(entry.attributes["class"]) for key, entry in statuses.items()},
        "types": {
            key: {"role": basis.resolve(key).note_type.role,
                  "is_compiled": key in basis.keys(note_types.compiled),
                  "takes_units": key in basis.keys(note_types.accepts_unit_writes),
                  "qualifies": key in basis.keys(note_types.governed_endpoint),
                  "is_connectable": key in basis.keys(note_types.connectable),
                  "is_raw": key in basis.keys(note_types.raw),
                  "is_profile": key in basis.keys(note_types.profile)}
            for key in basis.keys(lambda _type: True)
        },
        "reviews": managed_join("/".join(relation_review.REVIEW_FOLDER)),
        "history": compiled_history.history_root(),
        "log": managed_join("log.md"),
        "entities": entity_recurrence.entities_prefix(),
        "foreign_fields": sorted(
            {"stance"} | page_fields.SHIPPED_IDENTITY_FIELDS | page_fields.identity_fields(vault_root)),
        "fields": save_state_fields_note.kept(vault_root),
        "name_fields": save_state_fields_note.name_fields(),
        "secrets": [
            [list(form.anchors), list(form.also_requires), form.pattern] for form in scrubber.CREDENTIAL_PATTERNS
        ],
    }


def state(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
    return {
        **rules(vault_root),
        **missing(),
        "editor": editor(vault_root),
        "loose": loose(vault_root, store),
        "has_torn_file": has_torn_file(vault_root, store),
        "routing": routing(vault_root, store),
        "new": new(vault_root),
        "listing": listing(vault_root, store),
    }
