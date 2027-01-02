"""Governed note types: the shipped pack, the vault overlay and one operation's basis.

A note type is the `type:` value of a governed page. Each entry may declare a
note-type role and three attributes. Code selects pages through the predicates
below, which read only those closed values and never an entry key.

The predicates keep each consumer's purpose. They select exactly the sets the
code fixed before the registry existed:

- A, compiled material for ranking, claim scope and contradictions:
  `ranks_as_compiled`.
- B, the semantic contract's compiled pages: `compiled`.
- C, governed graph endpoints, relation debt and stable identity:
  `governed_endpoint`; C+, connectable relation targets: `connectable`.
- D, stale review: `stale_reviewed`.
- E, pages that must cite their sources: `sources_required`.
- G, the source rank penalty: `ranks_as_source`.
- H, raw and append-only pages: `raw`.
- I, captured Sources whose compilation the attention queue tracks: `captured_source`.
- J, pages whose file name follows their frontmatter title: `titled_name`.
- K, entity pages: `entity`.
- L, a collection's manifest page, a relation target only where the relation names collections:
  `collection_manifest`.

Typed inputs accept aliases from the shipped pack. Stored frontmatter uses
type keys, with no reinterpretation of older values.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import yaml

from . import bounded_yaml, capabilities, kbdir, word_match
from .cli_ops import OpError
from .vocabulary import registry

if TYPE_CHECKING:
    from .layout import Managed

PACK = "note-types.yaml"
# nosemgrep: ep-word-set -- The note-type registry schema fixes these five closed roles.
ROLES = frozenset({"compiled", "entity", "source", "evidence", "collection"})
#: The role only the shipped pack declares, like the `profile` attribute: it marks a collection's
#: manifest page, and only the product writes one.
PACK_ONLY_ROLE = "collection"
# The note-type registry schema fixes the two `sources` values.
SOURCES_VALUES = frozenset({"required", "optional"})
# nosemgrep: ep-word-set -- The typed writer implements these partition kinds; a pack entry picks one.
PARTITIONS = frozenset({"project", "domain", "medium", "none"})
# nosemgrep: ep-word-set -- The typed writer implements these stem kinds; a pack entry picks one.
STEMS = frozenset({"slug", "dated", "started"})
#: The type that a new note gets when the request names none.
DEFAULT_TYPE = "insight"
#: The parent folder that a compiled area sits in under the `nested` layout.
NOTES_FOLDER = "Notes"
#: The `nested` layout's generated hub page, below the managed root.
NOTES_HUB_PAGE = f"{NOTES_FOLDER}/index.md"
# nosemgrep: ep-word-set -- The typed writer renders these project shapes; a pack entry picks one.
PROJECT_FIELDS = frozenset({"single", "list"})
#: The typed arguments the writer renders, each at the position code fixes: `lead` after `updated`,
#: `tail` after the project list. A pack entry names which of them its pages carry.
WRITER_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "started": "lead",
        "duration": "lead",
        "concluded": "lead",
        "outcome": "lead",
        "n": "lead",
        "hypothesis": "lead",
        "recorded": "lead",
        "published": "lead",
        "host": "lead",
        "editor": "lead",
        "severity": "tail",
        "pattern_type": "tail",
    }
)


@cache
def default_statuses() -> tuple[str, ...]:
    """The statuses a type takes when its entry names none, from the shipped pack."""
    return tuple(bounded_yaml.safe_load(registry.pack_text(PACK))["default_statuses"])


def folder_below_notes(folder: str) -> tuple[str, ...]:
    """The segments of a type or home `folder` below the `Notes/` parent.

    A folder value names its area with or without the parent: `Notes/Insights` and `Insights`
    read the same. The parent belongs to the `nested` layout, so a reader that needs a layout's
    path takes the area from here and adds the parent itself (`layout.area_folder`).
    """
    parts = PurePosixPath(folder).parts
    return parts[1:] if parts[:1] == (NOTES_FOLDER,) else parts


def compiled_parent(layout: kbdir.Layout | str | None = None) -> tuple[str, ...]:
    """The folders that hold the compiled areas, below the managed root: the `Notes/` parent in `nested`, none in `root`.

    Without `layout` it reads the managed root that the process is bound to.
    """
    chosen = kbdir.bound().layout if layout is None else kbdir.Layout(layout)
    return (NOTES_FOLDER,) if chosen is kbdir.Layout.NESTED else ()


def nested_folder(folder: str) -> str:
    """`folder` as the `nested` layout spells it, below the `Notes/` parent."""
    return "/".join((NOTES_FOLDER, *folder_below_notes(folder)))


def registry_path(root: Path) -> Path:
    from . import layout  # imported here: `layout` imports this module

    return Path(root) / layout.schema_relpath(root, PACK)


def overlay_path(root: Path) -> Path:
    """The overlay the selected public instance reads; the default path when none is selected."""
    from .vocabulary import instances

    try:
        return instances.select(Path(root), SPEC).overlay(Path(root))
    except registry.RegistryError:
        return registry_path(root)


@dataclass(frozen=True, slots=True)
class NoteType:
    """One registered type's closed note-type role and attributes."""

    key: str
    role: str | None = None
    folder: str | None = None
    #: The registry entry's one-line description.
    description: str = ""
    time_bounded: bool = False
    sources: str = "optional"
    #: What splits the type folder into sub-folders: the page's project, domain or medium.
    partition: str = "none"
    #: How the file stem is built from the slug: bare, month-prefixed or start-month-prefixed.
    stem: str = "slug"
    #: The token of the type's row in the top index Counts. Rows written before the pack named
    #: the research type `research-note` use `research`.
    index_row: str = ""
    #: Whether the type's pages are the owner's preference profiles. Only the shipped pack sets it.
    profile: bool = False
    #: The registered type this type was promoted under; "" for a root type.
    parent: str = ""
    #: The registry entry's status: `active`, or `deprecated` once the owner retires the type.
    status: str = "active"
    #: The type that replaces a deprecated one; "" when the deprecation named none.
    replaced_by: str = ""
    #: The statuses the typed writer accepts; the first is the write default. `_note_type` fills
    #: in the pack's `default_statuses` when the entry names none.
    statuses: tuple[str, ...] = ()
    #: How pages record their projects: `project` (one key), `projects` (a list) or neither.
    project_field: str | None = None
    #: The writer fields the type's pages carry, in render order, and the ones a write must name.
    fields: tuple[str, ...] = ()
    required_fields: tuple[str, ...] = ()
    #: A field's accepted values: (field, values) rows. A field without a row takes any value.
    field_values: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: The H2 sections, lower-cased, that carry a page's conclusion, in priority order.
    claim_sections: tuple[str, ...] = ()
    #: The headings of a draft scaffold for the type.
    outline: tuple[str, ...] = ()
    #: The frontmatter fields the audit expects on every page of the type.
    required_frontmatter: tuple[str, ...] = ()
    #: Pages store their projects only as the plural `projects`; a singular `project` is a finding.
    projects_only: bool = False
    #: Pages that legitimately gather many candidates, so the episode sink report skips them.
    sink_exempt: bool = False
    #: Pages that record one bounded trial: a start, a window and an outcome.
    trial: bool = False
    #: The managed folder in which the typed writer saves each page as an Agent Skills page,
    #: `<skill_folder>/<name>/SKILL.md`; "" for a type the writer saves as a note.
    skill_folder: str = ""

    def values_of(self, field_name: str) -> tuple[str, ...] | None:
        """The values the type accepts for a field, or None when it takes any."""
        return next((values for name, values in self.field_values if name == field_name), None)


def _strings(attributes: Mapping[str, Any], name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    value = attributes.get(name)
    return default if value is None else tuple(value)


def _note_type(entry: registry.Entry) -> NoteType:
    attributes = entry.attributes
    partition, stem = attributes.get("partition", "none"), attributes.get("stem", "slug")
    if partition not in PARTITIONS or stem not in STEMS:
        # Only the shipped pack sets these, so a bad value is a build defect.
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} has partition {partition!r} or stem {stem!r} "
            "that the typed writer does not implement"
        )
    return NoteType(
        key=entry.key,
        description=entry.description or "",
        role=attributes.get("role"),
        folder=attributes.get("folder"),
        time_bounded=bool(attributes.get("time_bounded", False)),
        sources=str(attributes.get("sources", "optional")),
        partition=partition,
        stem=stem,
        index_row=str(attributes.get("index_row") or entry.key),
        profile=bool(attributes.get("profile", False)),
        parent=entry.parent or "",
        status=entry.status,
        replaced_by=entry.replaced_by or "",
        statuses=_strings(attributes, "statuses", default_statuses()),
        project_field=attributes.get("project_field"),
        fields=_strings(attributes, "fields"),
        required_fields=_strings(attributes, "required_fields"),
        field_values=tuple(
            (name, tuple(values)) for name, values in (attributes.get("field_values") or {}).items()
        ),
        claim_sections=_strings(attributes, "claim_sections"),
        outline=_strings(attributes, "outline"),
        required_frontmatter=_strings(attributes, "required_frontmatter"),
        projects_only=bool(attributes.get("projects_only", False)),
        sink_exempt=bool(attributes.get("sink_exempt", False)),
        trial=bool(attributes.get("trial", False)),
        skill_folder=str(attributes.get("skill_folder") or ""),
    )


# --------------------------------------------------------------------------- #
# Predicates: each one keeps the purpose of the set it replaced.
# --------------------------------------------------------------------------- #


def ranks_as_compiled(note_type: NoteType) -> bool:
    """Set A: ranking, claim scope and contradictions treat entities as compiled material."""
    return note_type.role == "compiled" or note_type.role == "entity"


def compiled(note_type: NoteType) -> bool:
    """Set B: destination-bound conclusions that carry the semantic-unit obligation."""
    return note_type.role == "compiled"


def writable(note_type: NoteType) -> bool:
    """A type a new typed page may use: a compiled type the owner has not deprecated."""
    return compiled(note_type) and note_type.status != "deprecated"


def entity_role(note_type: NoteType) -> bool:
    return note_type.role == "entity"


def accepts_unit_writes(note_type: NoteType) -> bool:
    """Set J: pages `observe_memory` mutates at unit level: compiled pages and entity hubs."""
    return compiled(note_type) or note_type.role == "entity"


def governed_endpoint(note_type: NoteType) -> bool:
    """Set C: active governed graph endpoints, relation debt and stable identity."""
    return note_type.role == "compiled" or note_type.role == "entity"


def connectable(note_type: NoteType) -> bool:
    """Set C+: a relation target; citing a captured source is a real connection."""
    return governed_endpoint(note_type) or note_type.role == "source"


def stale_reviewed(note_type: NoteType) -> bool:
    """Set D: conclusions that can go stale; a time-bounded record cannot."""
    return (compiled(note_type) and not note_type.time_bounded) or note_type.role == "entity"


def sources_required(note_type: NoteType) -> bool:
    """Set E: pages whose type requires them to cite their sources."""
    return note_type.sources == "required"


def ranks_as_source(note_type: NoteType) -> bool:
    """Set G: raw captures that rank below compiled material."""
    return note_type.role == "source"


def raw(note_type: NoteType) -> bool:
    """Set H: raw and append-only captures."""
    return note_type.role == "source" or note_type.role == "evidence"


def captured_source(note_type: NoteType) -> bool:
    """Set I: captured Sources whose compilation the attention queue tracks.

    Evidence is raw too, but it records proof and owes no compiled note, so the
    coverage rule selects `source` alone. Set G has the same members today and a
    different purpose (ranking); the two change for different reasons.
    """
    return note_type.role == "source"


def profile(note_type: NoteType) -> bool:
    """Set K: preference profiles, one domain each or the global one, served as session context."""
    return note_type.profile


def entity(note_type: NoteType) -> bool:
    """Set L: entity pages, whose type groups live below the entity area."""
    return note_type.role == "entity"


def sink_exempt(note_type: NoteType) -> bool:
    """Pages that gather many candidates by design, so the episode sink report skips them."""
    return note_type.sink_exempt


def trial(note_type: NoteType) -> bool:
    """Pages that record one bounded trial, whose window can close without an outcome."""
    return note_type.trial


def titled_name(note_type: NoteType) -> bool:
    """Set J: pages whose file name is built from their frontmatter title.

    Evidence keeps the name of its original, and a type without a role has no naming rule, so
    both stay out. The root layout re-derives the names of this set and keeps every other name.
    """
    return note_type.role == "compiled" or note_type.role == "entity" or note_type.role == "source"


def agent_skill(note_type: NoteType) -> bool:
    """Set M: a type whose new pages are Agent Skills pages, saved as `<skill_folder>/<name>/SKILL.md`.

    A deprecated one saves no new page, as `writable` holds for a compiled type.
    """
    return bool(note_type.skill_folder) and note_type.status != "deprecated"


def collection_manifest(note_type: NoteType) -> bool:
    """Set L: a structured collection's manifest page, which no other role predicate selects."""
    return note_type.role == PACK_ONLY_ROLE


Predicate = Callable[[NoteType], bool]


# --------------------------------------------------------------------------- #
# The registry
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class NoteTypeRegistry:
    entries: Mapping[str, registry.Entry]
    findings: tuple[Mapping[str, Any], ...] = ()
    types: Mapping[str, NoteType] = field(default_factory=dict)
    #: Each compiled folder's casefolded name, mapped to the type that owns it.
    folders: Mapping[str, str] = field(default_factory=dict)
    #: The casefolded name of each area that a source, evidence or entity type declares.
    held: frozenset[str] = frozenset()
    aliases: Mapping[str, str] = field(default_factory=dict)


def _folder_name(folder: object, key: str) -> str:
    """The casefolded area name that a type's `folder` declares, with or without its `Notes/` parent."""
    below = folder_below_notes(folder) if isinstance(folder, str) else ()
    # `.` and `..` are the relative-path tokens the filesystem fixes, not vocabulary.
    if len(below) != 1 or below[0] in {".", ".."}:
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_FOLDER: {key} needs a single area name as its folder "
            f"({NOTES_FOLDER}/<Name> or <Name>)"
        )
    return below[0].casefold()


def _check_attributes(entry: registry.Entry, *, shipped: bool = False) -> None:
    attributes = entry.attributes
    role = attributes.get("role")
    if role is not None and (role not in ROLES or (role == PACK_ONLY_ROLE and not shipped)):
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ROLE: {entry.key} has note-type role {role!r}; "
            f"a role is one of {', '.join(sorted(ROLES - {PACK_ONLY_ROLE}))}"
        )
    if not isinstance(attributes.get("time_bounded", False), bool):
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} time_bounded must be true or false"
        )
    if not isinstance(attributes.get("profile", False), bool):
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} profile must be true or false"
        )
    if attributes.get("sources", "optional") not in SOURCES_VALUES:
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} sources must be required or optional"
        )
    if attributes.get("partition", "none") not in PARTITIONS or attributes.get(
        "stem", "slug"
    ) not in STEMS:
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} has partition "
            f"{attributes.get('partition')!r} or stem {attributes.get('stem')!r} "
            "that the typed writer does not implement"
        )
    _check_writer_shape(entry)
    skill_folder = attributes.get("skill_folder")
    if skill_folder is not None and (
        not isinstance(skill_folder, str)
        or len(PurePosixPath(skill_folder).parts) != 1
        or skill_folder in {".", ".."}  # nosemgrep: ep-word-set -- the relative-path tokens the filesystem fixes
        or role is not None
    ):
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} skill_folder must be a single folder name, "
            "on a type with no note-type role"
        )
    index_row = attributes.get("index_row")
    if index_row is not None and (
        not isinstance(index_row, str) or registry.token(index_row) != index_row
    ):
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} index_row must be a token"
        )
    # Only a compiled type must name its area. A source, evidence or entity type may name an area,
    # and a type with no role has no area that anything reads.
    if (role == "compiled" and "folder" not in attributes) or (
        role is None and "folder" in attributes
    ):
        raise registry.RegistryError(
            f"INVALID_NOTE_TYPE_FOLDER: {entry.key} must declare a folder when its note-type role "
            "is compiled, and may declare a folder only with a note-type role"
        )


def _check_writer_shape(entry: registry.Entry) -> None:
    """Refuse a writer attribute that has the wrong shape; only the shipped pack sets them."""
    attributes = entry.attributes

    def refuse(detail: str) -> registry.RegistryError:
        return registry.RegistryError(f"INVALID_NOTE_TYPE_ATTRIBUTE: {entry.key} {detail}")

    for name in ("projects_only", "sink_exempt", "trial"):
        if not isinstance(attributes.get(name, False), bool):
            raise refuse(f"{name} must be true or false")
    for name in (
        "statuses", "fields", "required_fields", "claim_sections", "outline", "required_frontmatter"
    ):
        value = attributes.get(name)
        if value is not None and not (
            isinstance(value, list | tuple) and value and all(isinstance(item, str) for item in value)
        ):
            raise refuse(f"{name} must be a list of strings")
    if attributes.get("project_field") not in {None, *PROJECT_FIELDS}:
        raise refuse(f"project_field must be one of {', '.join(sorted(PROJECT_FIELDS))}")
    fields = _strings(attributes, "fields")
    if unknown := sorted(set(fields) - set(WRITER_FIELDS)):
        raise refuse(f"fields {', '.join(unknown)} are not writer fields")
    if unnamed := sorted(set(_strings(attributes, "required_fields")) - set(fields)):
        raise refuse(f"required_fields {', '.join(unnamed)} are not in fields")
    values = attributes.get("field_values") or {}
    if not isinstance(values, Mapping) or any(
        name not in fields
        or not isinstance(rows, list | tuple)
        or not rows
        or not all(isinstance(row, str) for row in rows)
        for name, rows in values.items()
    ):
        raise refuse("field_values must map each field in fields to a list of strings")


def _check_routable(entry: registry.Entry) -> None:
    """Refuse a compiled folder that the semantic contract's router never selects."""
    # semantic_contract imports this module, so this import waits for a save or load.
    from .semantic_contract import compiled_route_exempt

    folder = entry.attributes.get("folder")
    # The router selects compiled pages only, so a source, evidence or entity area is never routed.
    if entry.attributes.get("role") == "compiled" and isinstance(folder, str) and compiled_route_exempt(folder):
        raise registry.RegistryError(
            f"NOTE_TYPE_FOLDER_RESERVED: the write gate never routes {folder}, so no "
            f"{entry.key} page could be written there"
        )


def _resolved_entry(
    entry: registry.Entry, entries: Mapping[str, registry.Entry]
) -> registry.Entry:
    """The entry with its parent's attributes underneath its own, except three that never inherit.

    A promoted type files in its own folder, counts in its own notes-index row and is never a
    preference profile, so `folder`, `index_row` and `profile` stay with the parent.
    """
    parent = entries.get(entry.parent) if entry.parent else None
    if parent is None:
        return entry
    inherited = {
        key: value
        for key, value in parent.attributes.items()
        # nosemgrep: ep-word-set -- The note-type registry schema fixes these attribute names.
        if key not in {"folder", "index_row", "profile"}
    }
    return replace(entry, attributes={**inherited, **entry.attributes})


def _index(
    entries: Mapping[str, registry.Entry],
) -> tuple[dict[str, NoteType], dict[str, str], frozenset[str]]:
    types: dict[str, NoteType] = {}
    folders: dict[str, str] = {}
    held: set[str] = set()
    for key, entry in entries.items():
        note_type = _note_type(entry)
        types[key] = note_type
        if note_type.folder is None:
            continue
        name = _folder_name(note_type.folder, key)
        if note_type.role == "compiled":
            if name in folders:
                raise registry.RegistryError(
                    f"NOTE_TYPE_FOLDER_TAKEN: {note_type.folder} already belongs to {folders[name]}"
                )
            folders[name] = key
        else:
            held.add(name)
    return types, folders, frozenset(held)


def _registry(
    entries: Mapping[str, registry.Entry],
    findings: tuple = (),
    resolved: Mapping[str, registry.Entry] | None = None,
) -> NoteTypeRegistry:
    """The registry over its raw entries, typed from each entry with its parent's attributes.

    `entries` stays as the overlay wrote it, so a later save patches the vault's own row and
    never writes an inherited pack-only attribute back.
    """
    types, folders, held = _index(entries if resolved is None else resolved)
    return NoteTypeRegistry(
        MappingProxyType(dict(entries)),
        findings,
        MappingProxyType(types),
        MappingProxyType(folders),
        held,
        MappingProxyType({alias.casefold(): entry.key for entry in entries.values() for alias in entry.aliases}),
    )


class _Adapter:
    def normalize_key(self, raw_key: str) -> str:
        key = registry.token(raw_key)
        if not key or len(key) > 64 or not key[0].isalpha():
            raise registry.RegistryError("INVALID_REGISTRY_KEY: note-type keys start with a letter")
        return key

    def document(self, text: str | None) -> dict[str, Any]:
        if text is None:
            return {"schema_version": 1, "entries": {}}
        try:
            value = bounded_yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise registry.RegistryError(
                "INVALID_REGISTRY_OVERLAY: note-types YAML is invalid"
            ) from error
        if (
            not isinstance(value, dict)
            or value.get("schema_version") != 1
            # The note-type overlay schema fixes these two document fields.
            or set(value) - {"schema_version", "entries"}
            or not isinstance(value.get("entries", {}), dict)
        ):
            raise registry.RegistryError(
                "INVALID_REGISTRY_OVERLAY: expected schema_version and entries"
            )
        # Shared history represents a missing overlay with schema_version alone.
        return {**value, "entries": value.get("entries", {})}

    def parse(self, text: str | None, digest: str) -> NoteTypeRegistry:
        try:
            return self.parse_document(self.document(text))
        except registry.RegistryError as error:
            return _registry(
                shipped_registry().entries,
                (
                    {
                        "code": "invalid_note_type_registry",
                        "path": "entries",
                        "severity": "error",
                        "detail": str(error),
                    },
                ),
            )

    def parse_document(self, document: Mapping[str, Any]) -> NoteTypeRegistry:
        entries = {entry.key: entry for entry in registry.pack_entries(PACK)}
        overlay_keys: list[str] = []
        for raw_key, row in document["entries"].items():
            if not isinstance(raw_key, str) or self.normalize_key(raw_key) != raw_key:
                raise registry.RegistryError("INVALID_REGISTRY_KEY: note-type key is not canonical")
            if raw_key in entries:
                raise registry.RegistryError(
                    "PACK_ENTRY_FIXED: shipped note types cannot be overridden"
                )
            entry = registry._patch(SPEC, raw_key, row, None)
            entries[raw_key] = entry
            overlay_keys.append(raw_key)
        findings: list[Mapping[str, Any]] = []
        resolved = dict(entries)
        for key in overlay_keys:
            entry = entries[key]
            parent = entries.get(entry.parent) if entry.parent else None
            if entry.parent and (
                parent is None
                or parent.parent
                or (parent.status or "active") != "active"
            ):
                findings.append(
                    {
                        "code": "invalid_parent",
                        "path": key,
                        "severity": "error",
                        "detail": (
                            f"{key} names parent {entry.parent!r}; a parent must be a "
                            "registered type with no parent of its own"
                        ),
                    }
                )
            else:
                resolved[key] = _resolved_entry(entry, entries)
            _check_attributes(resolved[key])
        registry.validate_replacements(SPEC, entries)
        typed = _registry(entries, tuple(findings), resolved)
        for key in overlay_keys:
            _check_routable(resolved[key])
        return typed

    def entries(self, typed: NoteTypeRegistry) -> Mapping[str, registry.Entry]:
        return typed.entries

    def findings(self, typed: NoteTypeRegistry) -> tuple[Mapping[str, Any], ...]:
        return typed.findings

    def area_folders(self, typed: NoteTypeRegistry) -> frozenset[str]:
        """The folders that make an area of a `root` vault (`layout.areas_of`)."""
        return frozenset(note_type.folder for note_type in typed.types.values() if compiled(note_type) and note_type.folder)

    def admission(
        self, vault_root: Path, candidate: NoteTypeRegistry, touched: Mapping[str, registry.Entry]
    ) -> list[dict[str, str]]:
        """Refuse an area that another role holds in a `root` vault, for the types a save touches.

        The refusal needs the vault's layout, which the pack grammar cannot see, and it holds only
        for a touched type: a type that already sits there stays usable until someone edits it.
        """
        from . import layout  # imported here: `layout` imports this module

        findings: list[dict[str, str]] = []
        for key in touched:
            note_type = candidate.types.get(key)
            if note_type is None or note_type.folder is None or candidate.entries[key].status != "active":
                continue
            area = PurePosixPath(str(layout.area_folder(note_type, layout.Layout.ROOT))).parts[0]
            holder = layout.area_holder(
                vault_root, area, types=candidate.types, own_key=key, role=note_type.role
            )
            if holder is not None:
                findings.append({
                    "code": "NOTE_TYPE_AREA_COLLIDES",
                    "path": f"entries.{key}",
                    "severity": "error",
                    "detail": (
                        f"{key} files its pages in {area}/, which is {holder}, and a root vault "
                        "has a single folder namespace. Change `attributes.folder` of "
                        f"{key} to a name that no other role uses."
                    ),
                })
        return findings

    def put(
        self, document: dict[str, Any], key: str, entry: registry.Entry, *, existing: bool
    ) -> None:
        if key in shipped_registry().entries:
            raise registry.RegistryError("PACK_ENTRY_FIXED: shipped note types cannot be changed")
        row = entry.as_dict()
        row.pop("key")
        row.pop("origin")
        document["entries"][key] = row

    def remove(self, document: dict[str, Any], key: str) -> None:
        document["entries"].pop(key, None)

    def render(self, document: Mapping[str, Any]) -> str:
        return yaml.safe_dump(dict(document), allow_unicode=True, sort_keys=True)


def _usage(vault_root: Path, snapshot: registry.Snapshot) -> Any:
    from .vocabulary import usage

    return usage.note_types(vault_root, snapshot)


# The registry save protocol fixes field names; authored note-type keys stay pack/overlay data.
SPEC = registry.RegistrySpec(
    name="note-types",
    stem="note-types",
    overlay=registry_path,
    adapter=_Adapter(),
    fields=frozenset(
        {"label", "description", "status", "replaced_by", "attributes", "guidance", "parent"}
    ),
    # The note-type registry schema fixes these attribute names. A vault type takes `partition`
    # and `stem` from its parent only, because the fields they file by come from the pack, and
    # counts in the notes-index row its own key names, so it never shares a shipped row.
    attributes=frozenset({"role", "folder", "time_bounded", "sources"}),
    # Pages and derived rows already rely on a type's lineage, role, folder and period.
    immutable=frozenset(
        # The note-type registry schema fixes these attribute names.
        {"parent", "attributes.role", "attributes.folder", "attributes.time_bounded"}
    ),
    usage=_usage,
    # The authoring contract and search guidance already list the shipped keys.
    summarize_keys=False,
)


@cache
def shipped_registry() -> NoteTypeRegistry:
    """The shipped pack alone; a malformed pack is a build defect and raises."""
    entries = {entry.key: entry for entry in registry.pack_entries(PACK)}
    for entry in entries.values():
        _check_attributes(entry, shipped=True)
    return _registry(entries)


def shipped(predicate: Predicate | None = None) -> tuple[NoteType, ...]:
    """The shipped types in pack order, optionally only those a predicate selects."""
    return tuple(
        note_type
        for note_type in shipped_registry().types.values()
        if predicate is None or predicate(note_type)
    )


# --------------------------------------------------------------------------- #
# One operation's basis
# --------------------------------------------------------------------------- #


class NoteTypeUnavailable(OpError):
    """A write needs a note-type definition that the vault's registry cannot supply."""


def unavailable_error(*, unassigned: bool = False) -> NoteTypeUnavailable:
    if unassigned:
        return NoteTypeUnavailable(
            "NOTE_TYPE_DEFINITION_UNAVAILABLE",
            "The note-type registry needs assignment through connector-boundary arming, "
            "so the definition this write needs is unavailable.",
            "Assign the registry's namespace through stopped connector-boundary arming, "
            "or use a shipped note type.",
        )
    return NoteTypeUnavailable(
        "NOTE_TYPE_DEFINITION_UNAVAILABLE",
        "The note-type overlay is invalid, so the definition this write needs is unavailable.",
        "Fix the findings that "
        f"{capabilities.active_call_text('schema_memory', {'subject': 'note-types', 'operation': 'inspect'})} "
        "reports, or use a shipped note type.",
    )


@dataclass(frozen=True)
class Resolution:
    """What one authored type value means for the caller."""

    note_type: NoteType | None = None
    available: bool = True
    unregistered: bool = False
    unassigned: bool = False

    def require(self) -> NoteType | None:
        """The definition, None when unregistered, untyped or withheld; raises when unavailable."""
        if not self.available:
            raise unavailable_error(unassigned=self.unassigned)
        return self.note_type

    def selects(self, predicate: Predicate) -> bool:
        """Read-side selection: an unavailable or unregistered type matches nothing."""
        return self.note_type is not None and predicate(self.note_type)


_UNTYPED = Resolution()
_UNAVAILABLE = Resolution(available=False)
_UNASSIGNED = Resolution(available=False, unassigned=True)
_UNREGISTERED = Resolution(unregistered=True)


@dataclass
class Basis:
    """One operation's lazy, admitted registry; shipped types need only the pack.

    A caller who may not read the overlay, and a library call that no surface
    bound, classify against the shipped pack only. Any other value then has no
    definition for them: selection leaves such a page out, ranking keeps it
    neutral, and the write gate judges it as a page of no registered type. The
    owner's audit reports what such a write skipped.

    An admitted caller whose overlay is invalid cannot tell a vault type from an
    unknown one, so a write that needs a non-shipped definition refuses until
    the overlay is fixed.

    `owner_local` marks a producer of shared state that no caller reads except
    through a per-caller serve (the activation census, stored graph and
    artifact-role bits). It admits the overlay as the owner-local producer.

    `refuses` is False for a page the operation only reads or rewrites links in
    (see `reading`): an invalid overlay then leaves the value without a
    definition, as on the read side, instead of refusing.

    The overlay is the one the selected public instance reads, the same one
    `registry.load` reads. A selection or binding error makes the vault's types
    unavailable, as an invalid overlay does.
    """

    root: Path | None
    owner_local: bool = False
    refuses: bool = True
    _snapshot: registry.Snapshot | None = field(default=None, init=False, repr=False)
    _attempted: bool = field(default=False, init=False, repr=False)
    _selection_error: registry.RegistryError | None = field(default=None, init=False, repr=False)
    _managed: Managed | None = field(default=None, init=False, repr=False)

    def managed(self) -> Managed | None:
        """The `layout.Managed` of this basis's vault, read once; None for a basis bound to no vault.

        The write gate asks which layout routes a page, and it judges a supplied page state
        without reading the vault. Enrichment, which does read, asks first and keeps the answer here.
        """
        if self.root is None:
            return None
        if self._managed is None:
            from . import layout  # imported here: `layout` imports this module

            self._managed = layout.managed_of(self.root)
        return self._managed

    def _load(self) -> None:
        self._attempted = True
        self._snapshot, self._selection_error = None, None
        if self.root is None:
            return
        if not self.root.is_dir():
            # A vault that does not exist has no overlay to admit or read.
            self._snapshot = registry.load(SPEC, None)
        elif not self.owner_local:
            self._load_selected(self.root)
        else:
            from .governance.principal import owner_local_producer

            with owner_local_producer(self.root, "note_type_definitions"):
                self._load_selected(self.root)

    def _load_selected(self, root: Path) -> None:
        from .vocabulary import instances
        from .vocabulary.contract import admission_refusal

        # Admit the instance the read selects, then read it under the same admission.
        try:
            spec = instances.select(root, SPEC)
            if admission_refusal(root, spec) is None:
                self._snapshot = registry.load(spec, root)
        except registry.RegistryError as error:
            self._selection_error = error

    def _extension(self) -> NoteTypeRegistry | None:
        if not self._attempted:
            self._load()
        snapshot = self._snapshot
        if snapshot is None or snapshot.findings:
            return None
        return snapshot.typed

    def reading(self) -> Basis:
        """This basis for a page the operation only reads or rewrites links in."""
        reading = replace(self, refuses=False)
        reading._managed = self._managed
        return reading

    def _withheld(self) -> Resolution:
        from .governance.principal import current_principal
        from .vocabulary import instances

        # Without admission the value has no definition, as before the registry.
        # A library call that no surface bound has no audience to refuse for.
        withheld = self._snapshot is None and self._selection_error is None
        if withheld or not self.refuses or current_principal() is None:
            return _UNTYPED
        if isinstance(self._selection_error, instances.AssignmentRequired):
            return _UNASSIGNED
        return _UNAVAILABLE

    def resolve(self, value: object) -> Resolution:
        if not isinstance(value, str) or not value:
            return _UNTYPED
        # Every lookup case-folds and strips; `type: Insight ` resolves to `insight`.
        key = value.strip().casefold()
        shipped_type = shipped_registry().types.get(key)
        if shipped_type is not None:
            return Resolution(shipped_type)
        extension = self._extension()
        if extension is None:
            return self._withheld()
        note_type = extension.types.get(key)
        return Resolution(note_type) if note_type is not None else _UNREGISTERED

    def resolve_input(self, value: object) -> Resolution:
        """Resolve an input alias, once the vault's own types are known to hold no such key."""
        resolution = self.resolve(value)
        if resolution.unregistered and isinstance(value, str):
            shipped = shipped_registry()
            if alias := shipped.aliases.get(value.strip().casefold()):
                return Resolution(shipped.types[alias])
            if (meant := self._meant(value)) is not None:
                return self.resolve(meant)
        return resolution

    def _meant(self, value: str) -> str | None:
        """The type that `value` names in another spelling, or can only be a slip of, which the reply then tells."""
        shipped = shipped_registry()
        spellings = word_match.known(self.keys(lambda _type: True), shipped.aliases)
        if (same := word_match.same_word(value, spellings, word_match.known(shipped.types, shipped.aliases))) is not None:
            return same
        if (near := word_match.meant_word(value, spellings, shipped.types)) is None:
            return None
        word_match.note(f"Its type is {near}, read from {value!r}")
        return near

    def selects(self, value: object, predicate: Predicate) -> bool:
        return self.resolve(value).selects(predicate)

    def route(self, name: str) -> Resolution:
        """The compiled type that owns the folder `Notes/<name>` (casefolded name)."""
        key = shipped_registry().folders.get(name)
        if key is not None:
            return Resolution(shipped_registry().types[key])
        extension = self._extension()
        if extension is None:
            return self._withheld()
        key = extension.folders.get(name)
        return Resolution(extension.types[key]) if key is not None else _UNREGISTERED

    def holds_area(self, name: str) -> bool:
        """Whether a source, evidence or entity type declares the area `name` (casefolded).

        An overlay that cannot be admitted leaves the shipped areas only, as `keys` does.
        """
        return name in (self._extension() or shipped_registry()).held

    def filed_by(self, partition: str) -> tuple[NoteType, ...]:
        """Every type, shipped or the vault's own, whose folder `partition` splits."""
        own = self._extension()
        known = {**{kind.key: kind for kind in shipped()}, **(dict(own.types) if own is not None else {})}
        return tuple(kind for kind in known.values() if kind.partition == partition and kind.folder)

    def keys(self, predicate: Predicate) -> tuple[str, ...]:
        """Every type key the predicate selects, for a query over stored type keys.

        A derived store holds the type key and no role, so a query expands the
        predicate into keys. A caller who cannot admit the overlay gets the
        shipped keys only.
        """
        extension = self._extension()
        types = (extension or shipped_registry()).types
        return tuple(key for key, note_type in types.items() if predicate(note_type))

    @property
    def dependency(self) -> tuple[str, str]:
        if self._attempted:
            return (
                ("effective", self._snapshot.effective_digest)
                if self._snapshot is not None and not self._snapshot.findings
                else (registry.UNAVAILABLE, "")
            )
        return ("public", registry.load(SPEC, None).effective_digest)

    def loaded_dependency(self) -> tuple[str, str]:
        """`dependency` after this basis has read the overlay.

        `dependency` stays "public" while nothing needed the overlay. A cache that
        keeps this basis object, not only results computed from it, records this
        instead, because a later read through the kept basis loads the overlay.
        State that every audience shares records it for the same reason.
        """
        if not self._attempted:
            self._load()
        return self.dependency

    def matches(self, dependency: tuple[str, str]) -> bool:
        """Re-admit before comparing a cached result's private dependency.

        A withheld or invalid overlay never matches, as for lifecycle statuses: an
        admitted caller must refuse an invalid overlay itself, never inherit a
        result computed without it.
        """
        if dependency[0] == "public":
            return dependency == ("public", registry.load(SPEC, None).effective_digest)
        self._load()
        return (
            self._snapshot is not None
            and not self._snapshot.findings
            and dependency == self.dependency
        )


def meant_status(definition: NoteType, status: str) -> str:
    """The status of `definition` that `status` names in another spelling or as a slip, else `status` as it was sent."""
    spellings = word_match.known(definition.statuses)
    shipped = shipped_registry().types.get(definition.key)
    shipped_statuses = shipped.statuses if shipped is not None else ()
    if (same := word_match.same_word(status, spellings, shipped_statuses)) is not None:
        return same
    if (near := word_match.meant_word(status, spellings, shipped_statuses)) is None:
        return status
    word_match.note(f"Its status is {near}, read from {status!r}")
    return near


def new_note_status(definition: NoteType, status: str | None) -> str:
    """The status a new note of `definition` gets: the one sent, else the first that the type lists.

    A word that is no status of the type comes back as it was sent, and the writer refuses it with the list: `finished`
    must not become `active`.
    """
    return definition.statuses[0] if status is None else meant_status(definition, status)


def write_refusal(basis: Basis, value: object, definition: NoteType | None) -> str | None:
    """Why the typed writer refuses `value` for a new page, naming what to write instead.

    None when the type is writable. A deprecated type refuses a new page only; a page that already
    has the type keeps reading, ranking and updating as before.
    """
    if definition is not None and writable(definition):
        return None
    field = capabilities.active_field("note_type")
    if definition is not None and agent_skill(definition):
        # This writer saves no skill; naming the type among the valid ones would invite this same call again.
        return (
            f"{field} {value!r} saves a skill, which this call cannot write. Save the skill with create_note, "
            "or give this save a note type that is not a skill."
        )
    valid = list(basis.keys(lambda note_type: writable(note_type) or agent_skill(note_type)))
    category = _line_category(basis, value) if definition is None else None
    entity_type, dated = _entity_type(basis, value) if definition is None and category is None else (None, True)
    if entity_type or (definition is not None and entity_role(definition)):
        # The type list alone sent an agent to `profile`, the owner's own page, for a fact about another person.
        if not capabilities.has_doors():
            find = capabilities.active_tool("connect_memory", {"operation": "resolve-entity"})
            create = capabilities.active_tool("connect_memory", {"operation": "create-entity"})
            return (
                f"{field} {value!r} is an entity page, which create_note does not write. Find the entity with {find}; add "
                f"the fact to it with {capabilities.active_tools_text('observe_memory')}, or create it with {create} when no "
                f"entity matches.{_life_date_rule(basis) if dated else ''}"
            )
        return (
            f"{field} {value!r} is an entity page, which create_note does not write. Find the entity with "
            "inspect_memory operation=\"connections.resolve_entity\"; add the fact to it with "
            f"{capabilities.active_tools_text('observe_memory')}, or create it with manage_memory "
            "operation=\"connections.create_entity\" and arguments "
            f"{{entity_type{f': {entity_type!r}' if entity_type else ''}, name, summary, facets}} when no entity matches."
            f"{_life_date_rule(basis) if dated else ''}"
        )
    if category is not None:
        # A stated decision or constraint lands as a line on its subject's page (where recall's
        # standing-rules block reads it), not as a page; the type list alone sent agents to a note-only fallback.
        return (
            f"{field} {value!r} is not a kind of page: it is the line category {category!r}. Add it with "
            f"{capabilities.active_tools_text('observe_memory')} as a [{category}] line on the page of what it is "
            f"about; if that page does not exist yet, create it first as one of {valid}."
        )
    if definition is None or not compiled(definition):
        return f"{field} {value!r} is not supported. Valid: {valid}."
    # The replacement first, else the parent; a replacement may itself be deprecated, and the
    # registry makes every replacement chain end in an active type.
    current, seen = definition, set()
    while current.status == "deprecated" and current.key not in seen:
        seen.add(current.key)
        successor = basis.resolve(current.replaced_by or current.parent).note_type
        if successor is None:
            break
        current = successor
    if current is definition or not writable(current):
        return f"{field} {value!r} is deprecated. Write new pages as one of {valid}."
    named = "its replacement" if definition.replaced_by else "its parent type"
    return f"{field} {value!r} is deprecated. Write new pages as {current.key!r}, {named}."


def _entity_type(basis: Basis, value: object) -> tuple[str | None, bool]:
    """The active entity type `value` names in the caller's admitted registry, if any, and whether it has a life span."""
    if not isinstance(value, str) or not value.strip():
        return None, False
    from . import entity_types
    from .vocabulary.contract import selected_admission_refusal

    root = basis.root
    if root is not None and selected_admission_refusal(root, entity_types.SPEC):
        root = None
    types = entity_types.load_entity_types(root)
    found = types.resolve(value)
    if found is None or found.status != "active":
        return None, False
    return found.id, types.has_life_span(found.id)


def _life_date_rule(basis: Basis) -> str:
    """How the entity takes a birthday, an age or a death; an agent that lands here has not read the vocabulary."""
    from . import life_dates, page_fields

    rule = life_dates.bootstrap_rule(page_fields.admitted_life_date_fields(basis.root))
    return f" Life dates go in facets, not only in the text. {rule}" if rule else ""


def _line_category(basis: Basis, value: object) -> str | None:
    """The semantic category `value` names in the caller's admitted language, or None.

    Read from the categories registry, never a list here: a vault that adds a category gets the same
    redirect. An unreadable registry answers None, so the refusal falls back to the type list.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    from . import semantic_language_registry

    language = (
        semantic_language_registry.load_admitted(basis.root) if basis.root is not None
        else semantic_language_registry.load_registry(None)
    )
    if language is None:
        return None
    resolution = language.resolve_category(value)
    return resolution.resolved if resolution.definition is not None else None


def entity_hub(value: object) -> bool:
    """Whether a page's `type` value makes a page in `Entities/` an entity hub.

    The shipped pack decides, because every hub reader must agree with the recurrence index, which
    reads fact rows that carry no vault root. `manage_memory_file create` can still file a page of
    a type promoted under `entity` in `Entities/`. Such a page is no hub: hub lists, entity-type
    counts and the recurrence index leave it out.
    """
    return Basis(None).selects(value, entity_role)


def entity_hub_keys() -> tuple[str, ...]:
    """The `type` keys `entity_hub` selects, for a query over stored type keys."""
    return Basis(None).keys(entity_role)
