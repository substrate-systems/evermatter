"""Profile-neutral structured collection contracts and identity primitives."""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import itertools
import json
import logging
import math
import os
import re
import stat
import unicodedata
import uuid
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote

from . import call_spans, context_refs, item_keys, memory_refs, query_compat, reserved_paths, vault
from .collection_profiles import RECORDS_PROFILE, profile_for
from .kbdir import (
    Layout,
    Managed,
    is_managed_root_name,
    managed_join,
    managed_root_label,
    managed_root_rel,
    managed_split,
    managed_split_parts,
)
from .kbdir import bound as bound_managed_root
from .planning_values import PlanningValues, Unavailable

if TYPE_CHECKING:
    from .governance.artifact_census import VaultListing

log = logging.getLogger(__name__)

COLLECTION_VERSION = 1
#: The file that defines a Records collection: structure, not a saved record.
MANIFEST_FILENAME = "_collection.md"
STORAGE_SOURCE_FIELD = "storage.source"
STORAGE_FORMAT_VERSION = 1
RECORDS_READER_VERSION = 2
RECORD_NAMESPACE = "record/"
PLAN_NAMESPACE = "plan/"
RECORD_REF_PREFIX = f"{context_refs.SCHEME}://{RECORD_NAMESPACE}"
PLAN_REF_PREFIX = f"{context_refs.SCHEME}://{PLAN_NAMESPACE}"
_SUPPORTED_PROFILES = frozenset({"records", "planning"})
#: `lifecycle` is a free string in the manifest. These two values are the ones `retire` and `restore` move between,
#: and the one flag every surface reads to leave a retired collection out: `CollectionManifest.retired`.
LIFECYCLE_ACTIVE, LIFECYCLE_RETIRED = "active", "retired"
#: The collection store holds the rows; storage.source names the folder of its bounded summary pages.
SQLITE_STORAGE = "sqlite"
#: The strategy whose items are one Markdown file each, in the folder that storage.source names.
MARKDOWN_ITEMS_STORAGE = "markdown-items"
# The manifest schema fixes this closed set; each value names an adapter or the store, not a vocabulary.
# A vault with a collection store creates only sqlite collections; one without keeps file storage until it has one.
SUPPORTED_STORAGE = frozenset({"markdown-log", MARKDOWN_ITEMS_STORAGE, "dataset", SQLITE_STORAGE})
#: The strategies that keep each item as one row of whole values, an item file's frontmatter or a store row,
#: so a value may hold a line break and a declared table names an array field's child rows. A closed subset
#: of SUPPORTED_STORAGE; markdown-log renders values into a line grammar and dataset keeps foreign files.
ITEM_ROW_STORAGE = frozenset({MARKDOWN_ITEMS_STORAGE, SQLITE_STORAGE})
# The manifest schema fixes these field names: each recipe renders one item view, which summary mode has not.
# Only the record_presentation tables outlive summary mode: they declare child rows, not a rendering.
PER_ITEM_RECIPES = ("record_presentation", "item_filename", "item_presentation")
#: The strategies whose rows Evermatter writes as Markdown files; a vault with a collection store creates none of them.
MARKDOWN_ROW_STORAGE = frozenset({MARKDOWN_ITEMS_STORAGE, "markdown-log"})
_SUPPORTED_FIELD_TYPES = frozenset(
    {
        "string",
        "integer",
        "number",
        "boolean",
        "date",
        "datetime",
        "enum",
        "array",
        "object",
        "link",
    }
)
_PRESENTATION_SCALAR_TYPES = frozenset(
    {"string", "integer", "number", "boolean", "date", "datetime", "enum", "link"}
)
_NON_LINK_SCALAR_TYPES = _PRESENTATION_SCALAR_TYPES - {"link"}
#: The scalar field types whose values read as plain text or numbers, for a reader that shows a row's values.
NON_LINK_SCALAR_TYPES = _NON_LINK_SCALAR_TYPES
_MAX_DISCOVERY_CANDIDATES = 512
_MAX_SCHEMA_FIELDS = 128
#: The most fields one collection holds; a pack is refused above it at preview, and not after a loop that tries each field.
MAX_SCHEMA_FIELDS = _MAX_SCHEMA_FIELDS
_MAX_SCHEMA_DEPTH = 8
_MAX_FROZEN_VALUES = 256
_MAX_INFERENCE_PROVENANCE = 32
_MAX_PATH_BYTES = 1024
_MAX_ITEM_KEY_BYTES = 512
_MAX_MANIFEST_BYTES = 512 * 1024
MANIFEST_READ_REFUSED = "COLLECTION_MANIFEST_READ_REFUSED"
_MAX_SAVED_VIEWS = 32
_MAX_PLAN_JOIN_PAIRS = 4
_MAX_SAVED_VIEW_NAME_BYTES = 128
_MAX_SAVED_VIEW_FILTERS = 128
_MAX_RECORD_PRESENTATION_FIELDS = 32
_MAX_RECORD_PRESENTATION_TABLES = 8
_MAX_RECORD_PRESENTATION_COLUMNS = 16
_MAX_ITEM_FILENAME_FIELDS = 8
_MAX_ITEM_PRESENTATION_FIELDS = 16
_MAX_TITLE_LOOKUP_DETAILS = 16
_MAX_CLAIMS_PER_LIST = 24
_CLAIM_LISTS = ("tags", "terms", "entity_types", "evidence_kinds")
#: Page frontmatter a `claims.match` predicate may test. Closed: a predicate over
#: an arbitrary key would make membership depend on fields no router reads.
_CLAIM_MATCH_KEYS = ("type", "category", "project", "tags")
_MAX_CLAIM_MATCH_VALUES = 24
#: `capture` keys. One today: the vault page that holds how to capture into this collection.
_CAPTURE_KEYS = ("method",)
MAX_CAPTURE_METHOD_CHARS = 512
#: The manifest key that declares how the rows that cite one page add up (`parse_subject`).
SUBJECT_KEY = "subject"
MAX_SUBJECT_SHOW = 4
MAX_SUBJECT_RECENT = 10
DEFAULT_SUBJECT_RECENT = 3
#: The declared field types each `subject` role accepts. They are the schema's own closed type tokens.
_SUBJECT_MEASURE_TYPES = ("integer", "number")
# nosemgrep: ep-word-set -- the item schema's closed field type tokens that hold one exact value to group by.
_SUBJECT_STATE_TYPES = ("enum", "string", "boolean", "integer")
_SUBJECT_ORDER_TYPES = ("date", "datetime")
#: The manifest key that declares which fields mark a date that binds the person (`parse_dated`).
DATED_KEY = "dated"
#: The roles of `dated` that name a date: the schema's own date field types, never a vault value.
_DATED_DATE_TYPES = ("date", "datetime")
# nosemgrep: ep-word-set -- the item schema's closed field type tokens whose value is one exact string.
_DATED_STATE_TYPES = ("enum", "string")
MAX_DATED_CLOSED_STATES = 32
#: At most this many owner values in `follow_up.vault_owner`, as `closed_states` bounds its values.
MAX_VAULT_OWNER_VALUES = 32
#: At most this many characters in each of them: an owner value is a short label, bound into every recall's query.
MAX_VAULT_OWNER_CHARS = 200
#: The manifest key that names who acts on a row and until when the owner put it off (`parse_follow_up`).
FOLLOW_UP_KEY = "follow_up"
#: A reader serves the owner value as stored, so the owner role takes the same one-string types as `dated.state`.
#: A link is left out: its value names a page that a reader would have to resolve.
_FOLLOW_UP_OWNER_TYPES = _DATED_STATE_TYPES
_FOLLOW_UP_NOTE_TYPES = ("string",)
# A link is left out: its value names a page the caller may not be able to read, and the row's own ref rides with it.
_SUBJECT_SHOW_TYPES = tuple(sorted(_NON_LINK_SCALAR_TYPES))
_MUTABLE_FILENAME_FIELDS = frozenset(
    {
        "status",
        "lifecycle",
        "priority",
        "commitment",
        "horizon",
        "health",
        "window",
        "window_start",
        "window_end",
        "starts_on",
        "due_on",
        "completed_on",
    }
)
_PRESENTATION_SYNTHESIZED_FIELDS = frozenset(
    {
        "collection_id",
        "record_id",
        "plan_id",
        "item_version",
        "inferred",
        "ambiguous",
        "parent_record_id",
        "child_field",
        "child_index",
    }
)
_SAVED_VIEW_QUERY_KEYS = frozenset(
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
        "expand_child",
        "limit",
    }
)
# Version-1 query views: the query object is the same one the query engine's
# route.run accepts, minus keys that are request- rather than view-scoped.
_SAVED_VIEW_V1_MAX_BYTES = 16 * 1024
_SAVED_VIEW_SHARED_SYSTEM_FIELDS = frozenset(
    {"collection_id", "item_version", "inferred", "ambiguous", "parent_record_id"}
)
# The query grammar's closed operator set.
_SAVED_VIEW_QUERY_OPS = query_compat.OPS
_SAVED_VIEW_AGGREGATES = frozenset({"min", "max", "sum", "avg", "latest", "distinct", "group"})


@dataclass(slots=True)
class CollectionError(ValueError):
    code: str
    reason: str
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.details = dict(self.details)
        ValueError.__init__(self, f"{self.code}: {self.reason}")


#: A listed name set past this many UTF-8 bytes is summarised, so neither the public Planning
#: message cap (512) nor inspect's 512-byte reason cap cuts a name in half or drops the reason.
LISTED_BUDGET = 300


def listed_within(names: Iterable[str]) -> str:
    """`names` joined by commas, ended with "and N more" once the next name would pass `LISTED_BUDGET` bytes.

    When the first name alone passes the budget, nothing is listed and the text is the count:
    a cut name would read as a real one.
    """
    names = list(names)
    shown: list[str] = []
    for name in names:
        if len(", ".join([*shown, name]).encode("utf-8")) > LISTED_BUDGET:
            break
        shown.append(name)
    if names and not shown:
        return f"{len(names)} item" if len(names) == 1 else f"{len(names)} items"
    more = f" and {len(names) - len(shown)} more" if len(shown) < len(names) else ""
    return f"{', '.join(shown)}{more}"


def enum_listing(options: Iterable[Any]) -> str:
    """An enum's options in their JSON spelling, so `"1"` and `1` read apart as the validator tells them apart."""
    return listed_within(json.dumps(option, ensure_ascii=False) for option in options)


#: The Planning spec caps every Planning refusal message at 512 UTF-8 bytes; `plan_memory` reads it from here. A
#: required-field refusal leaves the field's description out rather than pass it, and the description stays in
#: the declaration.
REFUSAL_MESSAGE_MAX_BYTES = 512


def required_field_refusal(path: str, spec: FieldSpec, *, gap: str = "missing") -> CollectionError:
    """The refusal of a required field left without a value (`gap` is "missing" or "null"), naming what the
    field's declaration says it takes: its type, its allowed values and its description.

    A collection field declares no default, so a value the writer filled in would be invented, and one copied
    from another row would look real and be wrong. The remediation therefore sends the agent to the person.
    """
    declared = f"type {spec.type}" + (f"; allowed: {enum_listing(spec.enum)}" if spec.enum else "")
    reason = f"required field is {gap}: {path} ({declared})"
    if spec.description:
        described = f"{reason[:-1]}; description: {' '.join(spec.description.split())})"
        reason = described if len(described.encode("utf-8")) <= REFUSAL_MESSAGE_MAX_BYTES else reason
    remediation = f"Ask the person for the value of {path}, then send it. Do not fill in a default or a guess."
    return CollectionError("SCHEMA_REQUIRED_FIELD", reason, {"remediation": remediation})


def _own_operation_text(attempted: str, own: str, action: str | None) -> str:
    """What the profile `own` offers in place of `action` on profile `attempted`, spelled for the serving surface.

    An item add stands for the other profile's item add, and any other action for its namesake where
    `own`'s tool has one. Where none matches, the text names the tool alone: no action is invented.
    """
    from . import capabilities, operation_entries

    attempted_profile, own_profile = profile_for(attempted), profile_for(own)
    matching = own_profile.add_action if action == attempted_profile.add_action else action
    if matching is not None and matching in operation_entries.OPERATIONS[own_profile.tool].actions():
        return f"use {capabilities.active_call_text(own_profile.tool, {'action': matching})}"
    return f"its operations belong to {capabilities.active_tools_text(own_profile.tool)}"


def profile_route_reason(
    manifest: CollectionManifest, wanted: str, action: str | None, *, authoring: bool = False
) -> str:
    """The reason the `action` of profile `wanted` refuses `manifest`: the matching operation of its own profile.

    `action` is the attempted action's name on `wanted`'s tool, or None where the caller has no such action.
    `authoring` is for a refusal of a draft, which may instead declare `wanted`.
    """
    own = manifest.semantic_profile
    route = _own_operation_text(wanted, own, action)
    if authoring:
        return (
            f"this manifest declares `semantic_profile: {own}`; {route}, or declare "
            f"`semantic_profile: {wanted}` for a {profile_for(wanted).placement_layer} collection"
        )
    return f"this collection has `semantic_profile: {own}`, not `{wanted}`; {route}"


def sqlite_store_required() -> CollectionError:
    """The refusal for a sqlite manifest that no collection store holds: no file reader stands in for it."""
    return CollectionError(
        "COLLECTION_STORE_REQUIRED",
        "this sqlite collection's rows live only in a collection store, and this vault's store does not hold it",
    )


_FILE_STORAGE_CREATE = (
    "a vault without a collection store creates Records collections with this strategy; "
    "a vault with one refuses it, and its existing collections stay readable"
)


def manifest_authoring_contract(*, store: bool = False) -> dict[str, Any]:
    """Return the deterministic agent-facing contract for collection manifests.

    ``store`` is True for a vault with a collection store: its examples declare sqlite, the
    only strategy such a vault creates.
    """
    field_types = sorted(_SUPPORTED_FIELD_TYPES)
    profiles = sorted(_SUPPORTED_PROFILES)
    storage_strategies = sorted(SUPPORTED_STORAGE)
    view_operators = sorted(_SAVED_VIEW_QUERY_OPS)
    aggregate_forms = [
        "count",
        "profile",
        *[f"{name}:<field>" for name in sorted(_SAVED_VIEW_AGGREGATES)],
    ]
    field_schema: dict[str, Any] = {
        "type": "object",
        "required": ["type"],
        "properties": {
            "type": {"enum": field_types},
            "required": {"type": "boolean", "default": False},
            "retired": {
                "type": "boolean",
                "default": False,
                "description": (
                    "A retired field keeps its stored values and refuses new ones; a query returns it only "
                    "when it names the field in `columns`. A `restructure` `restore_field` clears it."
                ),
            },
            "enum": {
                "type": "array",
                "maxItems": 64,
                "items": {"type": ["string", "integer", "number", "boolean"]},
            },
            "items": {"$ref": "#/$defs/field"},
            "units": {"type": "array", "items": {"type": "string"}},
            # A number or integer field's canonical measurement unit: a `measurement-units` registry key.
            "unit": {"type": "string"},
            "link_kind": {"type": "string"},
            "description": {"type": "string"},
            # A `link` field's relation names a registry relation whose origins include
            # `collection_link`; create and revise list the admissible keys when it names another.
            "relation": {"type": "string"},
            # The S1 specification fixes the location class; declarations never infer it from names.
            "classification": {"enum": [None, "location"]},
            "properties": {"type": "object", "maxProperties": _MAX_SCHEMA_FIELDS,
                           "additionalProperties": {"$ref": "#/$defs/field"}},
            "depends_on": {"type": "array", "maxItems": _MAX_SCHEMA_FIELDS,
                           "items": {"type": "string"}},
            "references": {
                "type": "object",
                "required": ["collection"],
                "properties": {
                    "collection": {"type": "string", "format": "uuid"},
                    "key": {
                        "type": "object",
                        "minProperties": 1,
                        "additionalProperties": {"type": "string"},
                        "description": (
                            "Only for a target whose natural key has several fields: maps every natural-key "
                            "field of the target to a top-level, single-valued field of this collection, as "
                            "{<target key field>: <this field>}. The field that declares the reference must be "
                            "one of them. Refused when the target's natural key is one field."
                        ),
                    },
                },
                "additionalProperties": False,
                "description": (
                    "Declares that the field's values name rows of the collection with this evermatter_id, "
                    "matched on that collection's natural key. With a one-field key, allowed on a string "
                    "field, an array of strings, or a string property of the objects in an array. With a "
                    "several-field key, allowed only on a top-level, single-valued string field, and "
                    "`key` maps each key field of the target to a field of this collection."
                ),
            },
        },
        "additionalProperties": True,
    }
    manifest_schema: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://exomem.dev/contracts/collection-manifest-v1.schema.json",
        "title": "Evermatter collection manifest frontmatter",
        "type": "object",
        "required": [
            "type",
            "title",
            "semantic_profile",
            "collection_version",
            "schema_version",
            "lifecycle",
            "storage",
            "item_schema",
        ],
        "properties": {
            "type": {"const": "collection"},
            # An older manifest holds its identity under the earlier key, which stays valid.
            **{
                key: {
                    "type": "string",
                    "format": "uuid",
                    "description": "Leave it out of a new collection: create assigns one and returns it as "
                                   "collection_id.",
                }
                for key in memory_refs.IDENTITY_KEYS
            },
            "title": {"type": "string", "minLength": 1},
            "semantic_profile": {"enum": profiles},
            "collection_version": {"enum": [COLLECTION_VERSION]},
            "schema_version": {"type": "integer", "minimum": 1},
            "lifecycle": {"type": "string", "minLength": 1, "examples": ["active"]},
            "storage": {
                "type": "object",
                "required": ["strategy", "source", "format_version"],
                "properties": {
                    "strategy": {"enum": storage_strategies},
                    "source": {"type": "string", "minLength": 1},
                    "format_version": {"enum": [STORAGE_FORMAT_VERSION]},
                },
                "additionalProperties": True,
            },
            "item_schema": {
                "type": "object",
                "required": ["natural_key", "fields"],
                "properties": {
                    "natural_key": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 16,
                        "items": {"type": "string"},
                    },
                    "fields": {
                        "type": "object",
                        "minProperties": 1,
                        "maxProperties": _MAX_SCHEMA_FIELDS,
                        "propertyNames": {
                            "not": {"enum": sorted(vault.EXCLUDED_FRONTMATTER_FIELDS)},
                            "description": (
                                "Schema-excluded field names are refused on every "
                                "governed write. Matching ignores case and "
                                "surrounding whitespace, so 'Confidence' and "
                                "' expires_at ' are refused too, and the same names "
                                "are refused as a Markdown-log "
                                "storage.item_heading.note.field."
                            ),
                        },
                        "additionalProperties": {"$ref": "#/$defs/field"},
                    },
                },
                "additionalProperties": False,
            },
            "templates": {"type": "array", "maxItems": 32},
            "views": {"type": "object", "maxProperties": _MAX_SAVED_VIEWS},
            "governance": {"type": "object"},
            "links": {"type": "object"},
            "record_audit": {"type": "object", "readOnly": True},
            "record_presentation": _record_presentation_json_schema(),
            "item_filename": _item_filename_json_schema(),
            "item_presentation": _item_presentation_json_schema(),
            "claims": _claims_json_schema(),
            "capture": _capture_json_schema(),
            "recurrence": {"type": "object"},
            SUBJECT_KEY: _subject_json_schema(),
            DATED_KEY: _dated_json_schema(),
            FOLLOW_UP_KEY: _follow_up_json_schema(),
            "title_lookup": _title_lookup_json_schema(),
        },
        "additionalProperties": True,
        "$defs": {"field": field_schema},
    }
    return {
        "contract_version": COLLECTION_VERSION,
        "manifest_filename": MANIFEST_FILENAME,
        "records_path": managed_join("Records/"),
        "records_action_constraint": {"semantic_profile": "records"},
        "closed_values": {
            "semantic_profile": profiles,
            "collection_version": [COLLECTION_VERSION],
            "storage.strategy": storage_strategies,
            "storage.format_version": [STORAGE_FORMAT_VERSION],
            "item_schema.fields.*.type": field_types,
            "views.*.filters.*.op": view_operators,
            "views.*.aggregate": aggregate_forms,
        },
        "constraints": {
            "lifecycle": {
                "type": "string",
                "min_length": 1,
                "example": "active",
                "closed_enum": False,
            },
            "schema_version": {"type": "integer", "minimum": 1},
            "natural_key": {"declared_fields_only": True, "minimum_items": 1, "maximum_items": 16},
            "records_paths": "manifest and canonical source must stay under Records/ in the managed root",
        },
        "storage_strategies": {
            SQLITE_STORAGE: {
                "canonical_source": "the vault's collection store; no Markdown file per item",
                "source": "folder of the collection's bounded summary pages",
                "view_mode": "summary",
                "required_storage_fields": ["strategy", "source", "format_version"],
                "create": "a vault with a collection store creates Records collections with this strategy",
                "append": True,
                "update": True,
            },
            "markdown-items": {
                "canonical_source": "directory containing one Markdown file per item",
                "required_storage_fields": ["strategy", "source", "format_version"],
                "create": _FILE_STORAGE_CREATE,
                "append": True,
                "update": True,
            },
            "markdown-log": {
                "canonical_source": "one chronological Markdown log",
                "create": _FILE_STORAGE_CREATE,
                "required_descriptor_fields": ["section", "item_heading", "insertion"],
                "insertion_values": ["newest-first", "oldest-first"],
                "child_rows": {
                    "required_fields": ["prefix", "delimiter", "fields", "container_field"],
                    "container_field": "declared array-of-object item field",
                },
                "append": True,
                "update": True,
            },
            "dataset": {
                "canonical_source": "CSV, TSV, or JSON file",
                "descriptor_fields": ["key", "record_path"],
                "append": False,
                "update": False,
            },
        },
        "record_presentation": {
            "available_when": "semantic_profile=records and storage.strategy=markdown-items",
            "version": 1,
            "sections": ["summary", "tables", "notes", "details"],
            "query": "use expand_child for one declared table; expand_children works only when unambiguous",
            "repair": "direct frontmatter edits are canonical; use guarded update refresh_presentation=true after rebaseline",
        },
        "claims": {
            "lists": list(_CLAIM_LISTS),
            "maximum_items_per_list": _MAX_CLAIMS_PER_LIST,
            "purpose": "declared domain vocabulary used for deterministic Records routing",
            "match_keys": list(_CLAIM_MATCH_KEYS),
            "match": (
                "optional frontmatter predicates, e.g. match: {type: [failure], project: [key]}; "
                "every listed key must hold on the page and any listed value may match. A page "
                "satisfying every predicate routes here as strong regardless of word overlap; "
                "predicates only widen routing and two collections declaring the same membership "
                "stay silent"
            ),
        },
        "capture": {
            "keys": list(_CAPTURE_KEYS),
            "purpose": (
                "the one vault page that holds how to capture into this collection; a write or a turn "
                "that routes here names it so the agent reads and follows it. Prefer an evermatter:// ref: it "
                "survives a rename or a move and needs no link resolver. A quoted wiki link, method: "
                "\"[[Page title]]\", may not be served on a turn until the link resolver is warm. "
                "Routing never depends on it"
            ),
        },
        "recurrence": {
            "keys": ["group", "occurred", "outcome", "settled", "settle", "threshold"],
            "available_when": "semantic_profile=records",
            "purpose": (
                "declares that rows group by the pages one link field resolves to. group.field is a "
                "declared link field; group.target holds frontmatter predicates matched as claims.match "
                "matches, so a link forms a group when its page satisfies every predicate; occurred is a "
                "declared date field, outcome a declared enum field, settled the outcome values that close "
                "a row, and settle is row (each row settles itself) or streak (a settled row closes every "
                "earlier row). threshold is the open-row count a finding needs, default 3. An invalid "
                "binding is reported as unevaluated by the audit and leaves the manifest readable"
            ),
        },
        DATED_KEY: {
            "keys": list(_DATED_KEYS),
            "required": ["starts or due"],
            "purpose": (
                "which fields mark a date that binds the person. starts, ends and due name declared date or "
                "datetime fields, and starts or due is required; state names an optional declared string or "
                "enum field that a row shows, closed_states lists the state values that close a row, and label "
                "names a field that titles it. Recall's agenda lists the rows that start, end or fall due "
                "today or in the next seven days. A Planning collection with a window_start field needs no "
                "declaration. A Records collection joins the agenda only when it declares this"
            ),
        },
        FOLLOW_UP_KEY: {
            "keys": list(_FOLLOW_UP_KEYS),
            "required": ["owner, or vault_owner_default: true, or vault_owner: []"],
            "purpose": (
                "who acts on a row and until when the owner put it off. owner names a declared string or enum "
                "field; deferred_until names an optional declared date or datetime field; deferral_note names an "
                "optional declared string field and needs deferred_until. The agenda census serves these values "
                "with each row. No collection type supplies a default: each collection declares its own. A plan "
                "may also declare vault_owner, the owner values that name the vault's owner, and "
                "vault_owner_default: true, which makes a row with no owner value theirs; recall then lists "
                "their agreed items that have no date. vault_owner: [] says no item of the plan is theirs"
            ),
        },
        SUBJECT_KEY: {
            "keys": list(_SUBJECT_KEYS),
            "required": ["field", "measure"],
            "purpose": (
                "how the rows that cite one page add up for that page. field is a declared link field; "
                "measure a declared integer or number field its rows sum; state an optional declared field "
                "whose values split the sums; order an optional date or datetime field that ranks the newest "
                f"rows; show up to {MAX_SUBJECT_SHOW} more fields each newest row carries; recent how many "
                f"newest rows to list (0 to {MAX_SUBJECT_RECENT}, default {DEFAULT_SUBJECT_RECENT}). When a "
                "turn names a page these rows cite and touches this collection's claims, recall serves the "
                "page's sums, unknown counts and newest rows. A field description says what the measure means"
            ),
        },
        "item_representation": {
            "available_when": "storage.strategy=markdown-items",
            "filename_version": 1,
            "presentation_version": 1,
            "identity": "collection_id plus record_id or plan_id; filename and body are projections",
        },
        "held_records": {
            "why": (
                "a Records append or update refused for its own content preserves the "
                "complete candidate instead of discarding it, and returns the reference "
                "beside the unchanged refusal"
            ),
            "location": "<collection directory>/Held/<held_id>.md",
            "frontmatter": [
                "type",
                "collection_id",
                "held_id",
                "attempted_action",
                "target_item_key",
                "held_at",
                "why",
                "candidate_sha256",
                "diagnostics",
            ],
            "body": "one fenced json block carrying the exact candidate",
            "refusal_details": "code, reason, field, issues, held",
            "resume": (
                "append or update with held=<held_id>; item or changes supply shallow "
                "overrides and a null value removes a field"
            ),
            "discard": "discard with collection, held and why removes the candidate",
            "decline": "hold=false refuses without writing a held file",
            "visibility": (
                "held candidates are not items: they are not counted, queried, recalled "
                "or hashed into the audit chain, and holding never advances the audit head"
            ),
            "coverage": "inspect reports coverage.committed, coverage.held and coverage.held_refs",
        },
        "item_identity": {
            "item_key": "the internal UUID identity of an item, not its natural key",
            "omitted": (
                "omit item_key and identity derives from the declared natural key, so a "
                "restated observation replays instead of arriving as a second item"
            ),
            "refusal": (
                "a non-UUID item_key refuses with INVALID_RECORD_ID; when the value is a "
                "natural-key value, or the candidate's natural key is complete, the details "
                "name the declared natural key and say to omit item_key"
            ),
        },
        "plan_links": {
            "reference": "opaque Planning reference stored under links.plans[].reference",
            "query": "bounded Records query descriptor: filters and limit",
            "resolution": (
                "Records stores, validates and returns these descriptors and does not "
                "resolve Planning, compare intent with observations, or infer progress"
            ),
            "join": {
                "shape": "map a declared record field to a plan field name",
                "minimum_pairs": 1,
                "maximum_pairs": _MAX_PLAN_JOIN_PAIRS,
                "record_side": "must be a declared item_schema field",
                "plan_side": (
                    "bounded non-empty text; Records does not check it against the target"
                ),
                "consumer": "the attention surface's unreflected_outcomes family",
            },
        },
        "views": {
            "definition_keys": ["query", "sort", "source_snapshot"],
            "query_keys": sorted(_SAVED_VIEW_QUERY_KEYS),
            "filter_operators": view_operators,
            "aggregate_forms": aggregate_forms,
            "sort_directions": ["asc", "desc"],
            "limit": {"minimum": 1, "maximum": 1_000},
            "sql": _sql_view_contract(),
        },
        "json_schema": manifest_schema,
        "examples": _manifest_authoring_examples(store=store),
    }


def _sql_view_contract() -> dict[str, Any]:
    """How a saved SQL view is declared, saved and selected."""
    from . import capabilities
    from .query_engine import sql_views as sql_view_forms

    return {
        "definition_keys": sorted(sql_view_forms.KEYS),
        "save": f"{capabilities.active_call_text(profile_for('records').tool, {'action': 'save_view'})} with "
                "collection, name, sql and description compiles the statement under your access and writes the view "
                "with the collections, columns and saved views it reads; it needs collections.sql_queries",
        "name": f"an identifier of at most {sql_view_forms.NAME_CHARACTERS} characters",
        "relations": "the statement names each collection as ref:<collection id> and each view as "
                     "<view>@ref:<collection id>, never by title",
        "select": "<view>@<collection title> or <view>@ref:<collection id> as a relation in a SQL statement, or "
                  "options.view on a query of its collection",
    }


def _planning_call(action: str) -> str:
    """One Planning operation, spelled for the surface serving this call."""
    from . import capabilities

    return capabilities.active_call_text(profile_for("planning").tool, {"action": action})


def _manifest_authoring_examples(*, store: bool = False) -> dict[str, dict[str, Any]]:
    """The worked manifests; ``store`` gives the sqlite form that a vault with a collection store creates."""
    strategy = SQLITE_STORAGE if store else "markdown-items"
    per_row = (
        "The store holds one row per observed event and publishes a bounded summary page."
        if store
        else "One ordinary Markdown file per observed event."
    )
    minimal_text = f"""---
type: collection
title: Observed events
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: {strategy}
  source: Events
  format_version: 1
item_schema:
  natural_key: [occurred_on, label]
  fields:
    occurred_on:
      type: date
      required: true
    label:
      type: string
      required: true
    source:
      type: link
---

{per_row}
"""
    laboratory_text = f"""---
type: collection
title: Laboratory panels
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: {strategy}
  source: Panels
  format_version: 1
item_schema:
  natural_key: [panel_on, specimen_id]
  fields:
    panel_on:
      type: date
      required: true
    panel_at:
      type: datetime
    specimen_id:
      type: string
      required: true
    source:
      type: link
      required: true
    analytes:
      type: array
      required: true
      items:
        type: object
---

Each panel is one observed event. Child analytes preserve reported values and provenance without interpretation.
"""
    readable_text = """---
type: collection
title: Readable observations
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Observations
  format_version: 1
item_schema:
  natural_key: [subject]
  fields:
    subject:
      type: string
      required: true
    observations:
      type: array
      required: true
      items:
        type: object
    note:
      type: string
    provenance:
      type: string
record_presentation:
  version: 1
  summary:
    - field: subject
      label: Subject
  tables:
    - field: observations
      label: Observations
      columns:
        - field: name
          type: string
          label: Name
        - field: value
          type: string
          label: Value
        - field: source
          type: link
          link_kind: note
  notes:
    - field: note
      label: Note
  details:
    - field: provenance
      label: Provenance
---

The frontmatter is canonical; the managed Markdown block is a readable projection.
"""
    state_ledger_text = f"""---
type: collection
title: Observed state ledger
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: {strategy}
  source: States
  format_version: 1
item_schema:
  natural_key: [identity, effective_on]
  fields:
    identity:
      type: string
      required: true
    effective_on:
      type: date
      required: true
    status:
      type: enum
      required: true
      enum: [active, paused, ended]
    observed_precision:
      type: enum
      required: true
      enum: [exact, approximate, inferred]
    sources:
      type: array
      required: true
      items:
        type: link
---

One item records the state observed for one identity on one effective date.
"""
    planning_text = f"""---
type: collection
title: Intended work
semantic_profile: planning
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: {strategy}
  source: Items
  format_version: 1
item_schema:
  natural_key: [title]
  fields:
    title:
      type: string
      required: true
    kind:
      type: string
    status:
      type: string
    lifecycle:
      type: string
    priority:
      type: string
    commitment:
      type: string
    horizon:
      type: string
    health:
      type: string
    context:
      type: string
    area:
      type: string
    parent:
      type: string
---

{"The store holds one row per intended item and publishes a bounded summary page." if store else "One ordinary Markdown file per intended outcome, initiative or work item."}
"""
    examples = {
        "minimal": {
            "manifest_path": managed_join("Records/Examples/Events/_collection.md"),
            "manifest_text": minimal_text,
            "append_item": {"occurred_on": "2026-01-01", "label": "Example event"},
        },
        "laboratory_panel": {
            "manifest_path": managed_join("Records/Examples/Laboratory/_collection.md"),
            "manifest_text": laboratory_text,
            "child_item_shape": {
                "name": "string",
                "reported_value": "source-preserved string, including inequality text",
                "numeric_value": "optional derived number",
                "comparator": "optional source-preserved comparator such as <",
                "unit": "source-preserved string",
                "reference_range": "source-preserved string",
                "cancelled": "boolean",
                "qualifier": "optional source-preserved string",
            },
            "append_item": {
                "panel_on": "2026-01-01",
                "specimen_id": "SPECIMEN-EXAMPLE",
                "source": managed_join("Sources/Examples/laboratory-report.md"),
                "analytes": [
                    {
                        "name": "Example analyte",
                        "reported_value": "<18.4",
                        "numeric_value": 18.4,
                        "comparator": "<",
                        "unit": "unit/L",
                        "reference_range": "20-80 unit/L",
                        "cancelled": False,
                        "qualifier": "mild haemolysis",
                    },
                    {
                        "name": "Cancelled assay",
                        "reported_value": "cancelled",
                        "unit": "unit/L",
                        "reference_range": "not reported",
                        "cancelled": True,
                        "qualifier": "insufficient specimen",
                    },
                ],
            },
        },
        "readable_nested_records": {
            "manifest_path": managed_join("Records/Examples/Observations/_collection.md"),
            "manifest_text": readable_text,
            "record_presentation": {
                "version": 1,
                "summary": [{"field": "subject", "label": "Subject"}],
                "tables": [
                    {
                        "field": "observations",
                        "label": "Observations",
                        "columns": [
                            {"field": "name", "type": "string", "label": "Name"},
                            {"field": "value", "type": "string", "label": "Value"},
                            {"field": "source", "type": "link", "link_kind": "note"},
                        ],
                    }
                ],
                "notes": [{"field": "note", "label": "Note"}],
                "details": [{"field": "provenance", "label": "Provenance"}],
            },
            "append_item": {
                "subject": "Example subject",
                "observations": [
                    {"name": "Example observation", "value": "<5", "source": "[[Sources/Example]]"}
                ],
                "note": "Source qualifier retained exactly.",
                "provenance": "Imported from the cited source.",
            },
        },
        "state_ledger": {
            "manifest_path": managed_join("Records/Examples/States/_collection.md"),
            "manifest_text": state_ledger_text,
            "append_item": {
                "identity": "example-subject",
                "effective_on": "2026-01-01",
                "status": "active",
                "observed_precision": "exact",
                "sources": ["evermatter://memory/00000000-0000-4000-8000-000000000001"],
            },
            "backfill_rule": (
                "Approximate or inferred values are never recorded as exact; backfilled "
                "items cite the unit or artifact they were taken from in sources."
            ),
        },
        "planning_work": {
            "manifest_path": managed_join("Planning/Examples/Work/_collection.md"),
            "manifest_text": planning_text,
            "semantic_profile": "planning",
            "route": (
                f"a Planning manifest validates with {_planning_call('validate')} "
                f"and creates with {_planning_call('create')}"
            ),
            "append_item": {"title": "Example outcome", "kind": "outcome"},
        },
    }
    if store:
        # record_presentation renders one item file per row, and a sqlite collection has none.
        del examples["readable_nested_records"]
    return examples


def _claims_json_schema() -> dict[str, Any]:
    claim_list = {
        "type": "array",
        "maxItems": _MAX_CLAIMS_PER_LIST,
        "items": {"type": "string"},
    }
    match_values = {
        "type": "array",
        "minItems": 1,
        "maxItems": _MAX_CLAIM_MATCH_VALUES,
        "items": {"type": "string", "minLength": 1},
    }
    return {
        "type": "object",
        "properties": {
            **{name: dict(claim_list) for name in _CLAIM_LISTS},
            "match": {
                "type": "object",
                "minProperties": 1,
                "properties": {key: dict(match_values) for key in _CLAIM_MATCH_KEYS},
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    }


def _capture_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": list(_CAPTURE_KEYS),
        "properties": {
            "method": {"type": "string", "minLength": 1, "maxLength": MAX_CAPTURE_METHOD_CHARS},
        },
        "additionalProperties": False,
    }


def _subject_json_schema() -> dict[str, Any]:
    name = {"type": "string", "minLength": 1, "maxLength": 128}
    return {
        "type": "object",
        "required": ["field", "measure"],
        "properties": {
            "field": name,
            "measure": name,
            "state": name,
            "order": name,
            "show": {"type": "array", "maxItems": MAX_SUBJECT_SHOW, "uniqueItems": True, "items": name},
            "recent": {"type": "integer", "minimum": 0, "maximum": MAX_SUBJECT_RECENT},
        },
        "additionalProperties": False,
        "description": (
            "Sums the rows that cite one page through a link field, for a turn that names that page and "
            "touches this collection's claims. Every key names a declared field of this collection."
        ),
    }


#: `subject` keys: the link field whose rows a named page's ledger summary covers, and how to sum them. The
#: published schema holds them, so the parser and the schema cannot disagree.
_SUBJECT_KEYS = tuple(_subject_json_schema()["properties"])


def _dated_json_schema() -> dict[str, Any]:
    name = {"type": "string", "minLength": 1, "maxLength": 128}
    return {
        "type": "object",
        "properties": {
            "starts": name,
            "ends": name,
            "due": name,
            "state": name,
            "label": name,
            "closed_states": {
                "type": "array", "maxItems": MAX_DATED_CLOSED_STATES, "uniqueItems": True,
                "items": {"type": "string", "minLength": 1, "maxLength": 128},
            },
        },
        "anyOf": [{"required": ["starts"]}, {"required": ["due"]}],
        "additionalProperties": False,
        "description": (
            "Declares which fields of this collection mark a date that binds the person, so recall can list "
            "what is on today, due and coming. starts, ends and due name declared date or datetime fields, "
            "and at least starts or due is required."
        ),
    }


#: `dated` keys. The published schema holds them, so the parser and the schema cannot disagree.
_DATED_KEYS = tuple(_dated_json_schema()["properties"])


def _follow_up_json_schema() -> dict[str, Any]:
    name = {"type": "string", "minLength": 1, "maxLength": 128}
    return {
        "type": "object",
        "properties": {
            "owner": name, "deferred_until": name, "deferral_note": name,
            "vault_owner": {"type": "array", "maxItems": MAX_VAULT_OWNER_VALUES, "uniqueItems": True,
                            "items": {"type": "string", "minLength": 1, "maxLength": MAX_VAULT_OWNER_CHARS}},
            "vault_owner_default": {"type": "boolean"},
        },
        "anyOf": [
            {"required": ["owner"]},
            {"required": ["vault_owner_default"], "properties": {"vault_owner_default": {"const": True}}},
            {"required": ["vault_owner"], "properties": {"vault_owner": {"maxItems": 0}}},
        ],
        "additionalProperties": False,
        "description": (
            "Declares who acts on a row and until when the owner put it off. owner names a declared string or "
            "enum field; deferred_until a declared date or datetime field; deferral_note a declared string field, "
            "and it needs deferred_until. A plan alone may declare vault_owner, the owner values that name the "
            "vault's owner (it needs owner, and [] says no item is theirs), and vault_owner_default: true, which "
            "makes a row with no owner value theirs. Recall lists their agreed items that have no date. owner is "
            "required unless vault_owner_default is true or vault_owner is []."
        ),
    }


#: `follow_up` keys. The published schema holds them, so the parser and the schema cannot disagree.
_FOLLOW_UP_KEYS = tuple(_follow_up_json_schema()["properties"])
# nosemgrep: ep-word-set -- the follow_up keys the published schema fixes that a plan alone declares.
_VAULT_OWNER_KEYS = ("vault_owner", "vault_owner_default")


def _title_lookup_json_schema() -> dict[str, Any]:
    from .query_engine.ir import ITEM_KEY_FIELD

    name = {"type": "string", "minLength": 1, "maxLength": 128, "not": {"const": ITEM_KEY_FIELD}}
    return {
        "type": "object",
        "required": ["field"],
        "properties": {
            "field": name,
            "details": {"type": "array", "maxItems": _MAX_TITLE_LOOKUP_DETAILS,
                        "uniqueItems": True, "items": name},
        },
        "additionalProperties": False,
        "description": (
            "Opts a native Records collection into exact-title lookup. Name an indexed string field "
            "and any non-link scalar fields that help distinguish matching rows."
        ),
    }


_TITLE_LOOKUP_KEYS = frozenset(_title_lookup_json_schema()["properties"])


def _record_presentation_json_schema() -> dict[str, Any]:
    """Expose the parser's closed, bounded v1 authoring shape."""
    descriptor = {
        "oneOf": [
            {"type": "string", "minLength": 1, "maxLength": 128},
            {
                "type": "object",
                "required": ["field"],
                "properties": {
                    "field": {"type": "string", "minLength": 1, "maxLength": 128},
                    "label": {"type": "string", "minLength": 1, "maxLength": 256},
                },
                "additionalProperties": False,
            },
        ]
    }
    descriptors = {
        "type": "array",
        "maxItems": _MAX_RECORD_PRESENTATION_FIELDS,
        "items": descriptor,
    }
    column = {
        "type": "object",
        "required": ["field", "type"],
        "properties": {
            "field": {"type": "string", "minLength": 1, "maxLength": 128},
            "label": {"type": "string", "minLength": 1, "maxLength": 256},
            "type": {
                "enum": ["boolean", "date", "datetime", "integer", "link", "number", "string"]
            },
            "link_kind": {"type": "string", "minLength": 1, "maxLength": 128},
        },
        "additionalProperties": False,
    }
    table = {
        "type": "object",
        "required": ["field", "columns"],
        "properties": {
            "field": {"type": "string", "minLength": 1, "maxLength": 128},
            "label": {"type": "string", "minLength": 1, "maxLength": 256},
            "columns": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAX_RECORD_PRESENTATION_COLUMNS,
                "items": column,
            },
        },
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "description": "Records markdown-items derived body recipe; frontmatter remains canonical.",
        "required": ["version", "tables"],
        "properties": {
            "version": {"const": 1},
            "summary": descriptors,
            "tables": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAX_RECORD_PRESENTATION_TABLES,
                "items": table,
            },
            "notes": descriptors,
            "details": descriptors,
        },
        "additionalProperties": False,
    }


def _item_filename_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["version", "fields"],
        "properties": {
            "version": {"const": 1},
            "fields": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAX_ITEM_FILENAME_FIELDS,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1, "maxLength": 128},
            },
        },
        "additionalProperties": False,
    }


def _item_presentation_json_schema() -> dict[str, Any]:
    descriptor = {
        "oneOf": [
            {"type": "string", "minLength": 1, "maxLength": 128},
            {
                "type": "object",
                "required": ["field"],
                "properties": {
                    "field": {"type": "string", "minLength": 1, "maxLength": 128},
                    "label": {"type": "string", "minLength": 1, "maxLength": 256},
                },
                "additionalProperties": False,
            },
        ]
    }
    descriptors = {
        "type": "array",
        "maxItems": _MAX_ITEM_PRESENTATION_FIELDS,
        "items": descriptor,
    }
    return {
        "type": "object",
        "required": ["version", "title"],
        "properties": {
            "version": {"const": 1},
            "title": descriptor,
            "summary": descriptors,
            "long_text": descriptors,
            "relationships": descriptors,
        },
        "additionalProperties": False,
    }


@dataclass(frozen=True, slots=True)
class CollectionDiagnostic:
    code: str
    reason: str
    location: str = ""
    #: The reference a saved view names that the manifest does not declare (SAVED_VIEW_REFERENCE_UNDECLARED).
    reference: str = ""


@dataclass(frozen=True, slots=True)
class FieldReference:
    """A field's declaration that its values name rows of one other collection."""

    #: The target's stable collection id, whichever spelling the manifest used.
    collection: str
    #: A composite target's mapping as written: ``(target key field, field of this row)``, sorted by the target's field.
    key: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class FieldSpec:
    type: str
    required: bool = False
    enum: tuple[str | int | float | bool, ...] = ()
    items: FieldSpec | None = None
    units: tuple[str, ...] = ()
    link_kind: str | None = None
    #: A `link` field's declared relation: a registry key whose origins include `collection_link`.
    #: Create and revise check it against the registry; parsing only fixes its shape.
    relation: str | None = None
    #: A datetime field's per-record UTC offset field: the source-local day basis (§3).
    offset: str | None = None
    classification: str | None = None
    properties: Mapping[str, FieldSpec] = field(default_factory=lambda: MappingProxyType({}))
    depends_on: tuple[str, ...] = ()
    references: FieldReference | None = None
    #: A top-level number or integer field's canonical unit: a `measurement-units` registry key. A write converts to
    #: it (`measurement_units`); create and revise check the key against the registry, parsing only fixes its shape.
    unit: str | None = None
    #: What the author says the field means, as written. A reader shows it beside the value (a ledger's
    #: amount says which sign means what); it never changes what a value is, so it is no part of equality.
    description: str | None = field(default=None, compare=False)
    #: Set aside by `retire_field`: the values stay, the schema agents read omits it, and a write may not supply it.
    retired: bool = False


@dataclass(frozen=True, slots=True)
class KeyPart:
    """One entry of a composite reference's mapping: a key field of the target and the field of the row that supplies it."""

    key: str
    source: str
    #: The source field's type in this schema, so a changed type is a changed declaration. None when it has no field.
    type: str | None = None


@dataclass(frozen=True, slots=True)
class ReferenceValue:
    """What one row names through a composite reference: the declaring field's text and each key part it holds.

    A plain ``str`` would compare by text alone, and one shelfmark held in two libraries would collapse
    in every dict, set and counter that resolution and reports key by value. A single-field reference,
    and a canonical row ref, stay plain text.
    """

    text: str
    #: ``(target key field, the row's text for it or None when it holds none)``, in the declaration's order.
    parts: tuple[tuple[str, str | None], ...]

    def __str__(self) -> str:
        return self.text


def reference_text(value: str | ReferenceValue) -> str:
    """The declaring field's text of a reference value, which is what a person typed."""
    return value.text if isinstance(value, ReferenceValue) else value


def reference_sort_key(value: str | ReferenceValue) -> tuple[str, tuple[tuple[str, str], ...]]:
    """An order for reference values that tells two parts lists apart, since a dataclass has none."""
    if isinstance(value, ReferenceValue):
        return value.text, tuple((name, text or "") for name, text in value.parts)
    return value, ()


@dataclass(frozen=True, slots=True)
class ReferenceDeclaration:
    """One declared reference: where a row holds its values, which collection they name, and how many a row holds."""

    #: The field, then for an object property the property: ``("site",)`` or ``("skills", "skill_id")``.
    path: tuple[str, ...]
    collection: str
    many: bool
    #: A composite target's mapping, by target key field; empty for a one-field key.
    key: tuple[KeyPart, ...] = ()

    @property
    def dotted(self) -> str:
        return ".".join(self.path)

    @property
    def location(self) -> str:
        """Where the manifest holds this declaration, for an error that names what to change."""
        name, *member = self.path
        return f"item_schema.fields.{name}" + (f".items.properties.{member[0]}" if member else "")

    @property
    def sources(self) -> tuple[str, ...]:
        """Every top-level field of a row that a read of this reference depends on, the declaring field first."""
        return tuple(dict.fromkeys((self.path[0], *(part.source for part in self.key))))

    @property
    def mapping(self) -> tuple[tuple[str, str], ...]:
        """Which field of the row supplies each key field, without the types that a revise checks separately."""
        return tuple((part.key, part.source) for part in self.key)

    def values(self, row: Mapping[str, Any]) -> tuple[str | ReferenceValue, ...]:
        """The distinct, non-empty values one row's values hold here, in order of appearance.

        A null, absent or empty value names no row, and a value repeated in one array counts once.
        A composite reference gives a `ReferenceValue` that carries every mapped part, or plain
        text when the declaring field holds a canonical row ref, which names its row by itself.
        """
        if self.key:
            head = row.get(self.path[0])
            if type(head) is not str or not head:
                return ()
            if parse_row_ref(head) is not None:
                return (head,)
            return (ReferenceValue(head, tuple(
                (part.key, text if type(text := row.get(part.source)) is str and text else None)
                for part in self.key)),)
        head = row.get(self.path[0])
        if len(self.path) == 2:
            found = [member.get(self.path[1]) for member in (head if isinstance(head, list) else [])
                     if isinstance(member, Mapping)]
        else:
            found = head if isinstance(head, list) else [head]
        return tuple(dict.fromkeys(value for value in found if type(value) is str and value))


#: What an ``item_references`` state row names as its target for a link field: a link names pages, not a collection.
LINK_TARGET = ""


@dataclass(frozen=True, slots=True)
class LinkDeclaration:
    """One ``link`` field: where a row holds its page links and the relation the manifest declares for them.

    It shares the surface of `ReferenceDeclaration` that the derived reference index reads
    (``dotted``, ``collection``, ``values``), so one index code path serves both.
    """

    path: tuple[str, ...]
    relation: str | None = None
    collection: str = LINK_TARGET

    #: A link names pages and maps no key; the index compares this beside a reference's mapping.
    mapping: tuple[tuple[str, str], ...] = ()

    @property
    def dotted(self) -> str:
        return ".".join(self.path)

    def values(self, row: Mapping[str, Any]) -> tuple[str, ...]:
        """The distinct, non-empty text values one row's values hold in this link field, in order of appearance."""
        found: list[str] = []

        def walk(value: Any) -> None:
            if isinstance(value, list | tuple):
                for item in value:
                    walk(item)
            elif type(value) is str and value:
                found.append(value)

        walk(row.get(self.path[0]))
        return tuple(dict.fromkeys(found))


@dataclass(frozen=True, slots=True)
class ItemSchema:
    version: int
    fields: Mapping[str, FieldSpec]
    natural_key: tuple[str, ...] = ()

    def validate(
        self, item: Mapping[str, Any], *, allowed_fields: Iterable[str] = ()
    ) -> dict[str, Any]:
        if not isinstance(item, Mapping):
            raise CollectionError("INVALID_ITEM", "item must be an object")
        value = dict(item)
        unknown = sorted(set(value) - set(self.fields) - set(allowed_fields))
        if unknown:
            raise CollectionError("SCHEMA_UNKNOWN_FIELD", f"field is not declared: {unknown[0]}")
        for name, spec in self.fields.items():
            # A stored row is checked as it was written, so a read or a legacy migration asks for presence only.
            # The non-null rule for written values lives in `records._collect_schema_issues`.
            if spec.required and name not in value:
                raise required_field_refusal(name, spec)
            if name in value:
                _validate_field_value(name, value[name], spec)
        return value


@dataclass(frozen=True, slots=True)
class StorageSpec:
    strategy: str
    source: str
    format_version: int
    descriptor: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def item_rows(self) -> bool:
        """Whether each item is one row of whole values (ITEM_ROW_STORAGE), in a file or in the store."""
        return self.strategy in ITEM_ROW_STORAGE


@dataclass(frozen=True, slots=True)
class TemplateSpec:
    path: str
    default_properties: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class PlanLink:
    reference: str
    query: Mapping[str, Any]
    join: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class CollectionLinks:
    plans: tuple[PlanLink, ...] = ()


@dataclass(frozen=True, slots=True)
class ItemFilename:
    version: int
    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ItemPresentationField:
    field: str
    label: str | None = None


@dataclass(frozen=True, slots=True)
class ItemPresentation:
    version: int
    title: ItemPresentationField
    summary: tuple[ItemPresentationField, ...] = ()
    long_text: tuple[ItemPresentationField, ...] = ()
    relationships: tuple[ItemPresentationField, ...] = ()


@dataclass(frozen=True, slots=True)
class RecordPresentationColumn:
    field: str
    type: str
    label: str | None = None
    link_kind: str | None = None


@dataclass(frozen=True, slots=True)
class RecordPresentationTable:
    field: str
    label: str | None
    columns: tuple[RecordPresentationColumn, ...]


@dataclass(frozen=True, slots=True)
class RecordPresentation:
    """Closed Records-only recipe for a derived Markdown-item body."""

    version: int
    summary: tuple[tuple[str, str | None], ...]
    tables: tuple[RecordPresentationTable, ...]
    notes: tuple[tuple[str, str | None], ...]
    details: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True, slots=True)
class DatedDeclaration:
    """`dated`: which fields of a collection mark a date that binds the person.

    `starts`, `ends` and `due` name date or datetime fields; `state` names the string or enum field a row
    shows, `closed_states` the values of it that close a row, and `label` the field that titles a row.
    """

    starts: str | None = None
    ends: str | None = None
    due: str | None = None
    state: str | None = None
    closed_states: tuple[str, ...] = ()
    label: str | None = None


@dataclass(frozen=True, slots=True)
class FollowUpDeclaration:
    """`follow_up`: which fields of a collection name who acts on a row and until when the owner put it off.

    `owner` names a string or enum field; `deferred_until` a date or datetime field; `deferral_note` a string field.
    A plan's `vault_owner` lists the owner values that name the vault's owner (None: no list, `()`: none of its
    items is the owner's), and `vault_owner_default` says that a row with no owner value is the owner's.
    """

    owner: str | None
    deferred_until: str | None = None
    deferral_note: str | None = None
    vault_owner: tuple[str, ...] | None = None
    vault_owner_default: bool = False


@dataclass(frozen=True, slots=True)
class SubjectDeclaration:
    """`subject`: how the rows that cite one page through a link field add up for that page.

    `field` is a top-level link field; `measure` the number its rows sum; `state` splits the sums by its
    values; `order` ranks the newest rows; `show` names up to four more fields a newest row carries; and
    `recent` how many newest rows a summary lists.
    """

    field: str
    measure: str
    state: str | None = None
    order: str | None = None
    show: tuple[str, ...] = ()
    recent: int = DEFAULT_SUBJECT_RECENT


@dataclass(frozen=True, slots=True)
class TitleLookup:
    """The collection's authored title field and the scalar details that distinguish namesakes."""

    field: str
    details: tuple[str, ...] = ()
    #: Whether the manifest declares an index on just the title field, which exact-title lookup reads.
    indexed: bool = True


@dataclass(frozen=True, slots=True)
class CollectionManifest:
    collection_id: str
    title: str
    semantic_profile: str
    collection_version: int
    lifecycle: str
    path: str
    manifest_version: SourceVersion
    storage: StorageSpec
    schema: ItemSchema
    audit_head: str | None = None
    manifest_stable_hash: str = ""
    templates: tuple[TemplateSpec, ...] = ()
    views: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    normalized_views: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    view_diagnostics: tuple[CollectionDiagnostic, ...] = ()
    #: The saved SQL views (`query_engine.sql_views`), apart from `views`, whose every reader expects a JSON view.
    sql_views: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    governance: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    links: CollectionLinks = field(default_factory=CollectionLinks)
    record_presentation: RecordPresentation | None = None
    #: The child rows that record_presentation.tables declare. They shape child-row queries and saved views
    #: in every view mode, also in summary mode, where the recipe's item rendering does not apply.
    child_tables: tuple[RecordPresentationTable, ...] = ()
    item_filename: ItemFilename | None = None
    item_presentation: ItemPresentation | None = None
    claims: Mapping[str, tuple[str, ...]] | None = None
    #: `claims.match`: frontmatter predicates that declare membership outright.
    claim_match: Mapping[str, tuple[str, ...]] | None = None
    #: `capture.method`: the wiki link or ref of the one vault page that holds how to capture here, as authored.
    capture_method: str | None = None
    #: `recurrence`: the authored binding that groups rows by the pages they link, raw as declared.
    #: Validity is an evaluation verdict (`recurrence.parse_binding`), never a parse refusal, so an
    #: invalid binding leaves the manifest readable.
    recurrence: object = None
    #: `subject`: how the rows citing one page add up for that page, as declared; None when undeclared.
    subject: SubjectDeclaration | None = None
    #: Why the manifest's `subject` value was ignored, for a create or revise to refuse (`require_valid_subject`).
    subject_refusal: CollectionError | None = field(default=None, compare=False, repr=False)
    #: `dated`: which fields mark a date that binds the person, as declared; None when undeclared.
    dated: DatedDeclaration | None = None
    #: Why the manifest's `dated` value was ignored, for a create or revise to refuse (`require_valid_dated`).
    dated_refusal: CollectionError | None = field(default=None, compare=False, repr=False)
    #: `follow_up`: who acts on a row and until when it is put off, as declared; None when undeclared.
    follow_up: FollowUpDeclaration | None = None
    #: Why the manifest's `follow_up` value was ignored, for a create or revise to refuse (`require_valid_follow_up`).
    follow_up_refusal: CollectionError | None = field(default=None, compare=False, repr=False)
    title_lookup: TitleLookup | None = None
    #: The sensitivity classes the definition declares as a floor for every row. Only a store collection can
    #: carry it, in its rows' governance metadata, so a file collection refuses it.
    sensitivity: tuple[str, ...] = ()
    #: `items` (default) renders a view per row; `summary` keeps rows store-only.
    view_mode: str = "items"
    #: A derived summary collection takes rows only from imports and rebuilds them from its import log.
    derived: bool = False
    #: Per-item recipes a summary manifest still carries; summary mode ignores them and reports them.
    ignored_recipes: tuple[str, ...] = ()
    #: How the store derives this collection's item keys. It is store state, not manifest text: the store
    #: records it at creation and the writer overlays it on every manifest it hands out.
    item_key_scheme: str = item_keys.HASHED_V1
    #: The collection a merge moved this one's rows into, by its exomem_id; None when nothing merged it away.
    successor: str | None = None

    @property
    def retired(self) -> bool:
        """The one flag that takes a collection out of recall, routing, the inventory and every new write."""
        return self.lifecycle == LIFECYCLE_RETIRED


def ignored_recipes_diagnostic(manifest: CollectionManifest) -> CollectionDiagnostic | None:
    """The warning that summary mode ignores the manifest's per-item recipes; None when it carries none."""
    if not manifest.ignored_recipes:
        return None
    tables = " Its record_presentation tables still declare child rows." if manifest.child_tables else ""
    return CollectionDiagnostic(
        "SUMMARY_IGNORES_ITEM_RECIPES",
        f"Summary mode ignores {', '.join(manifest.ignored_recipes)} in this manifest: a summary row has "
        f"no item page.{tables}",
        "ignored_recipes",
    )


@dataclass(frozen=True, slots=True)
class ItemIdentity:
    collection_id: str
    key: str
    inferred: bool = False

    def __post_init__(self) -> None:
        normalized = memory_refs.normalize_id(self.collection_id)
        if normalized is None:
            raise ValueError("collection_id must be a UUID")
        object.__setattr__(self, "collection_id", normalized)
        _validate_item_key(self.key)

    def reference(self) -> str:
        return record_ref(self.collection_id, self.key)


@dataclass(frozen=True, slots=True)
class SourceVersion:
    path: str
    hash: str


@dataclass(frozen=True, slots=True)
class SchemaInference:
    fields: Mapping[str, FieldSpec]
    sample_count: int
    provenance: tuple[str, ...]
    advisory: bool = True


@dataclass(frozen=True, slots=True)
class LegacyCollection:
    collection_id: str
    path: str
    inspect_only: bool = True


@dataclass(frozen=True, slots=True)
class UnreadableManifest:
    """One manifest a sweep could not evaluate, carried instead of dropped.

    A manifest the walk could not read is neither a pass nor absent. Reporting
    it as its own row is what lets a caller tell "there is nothing here" apart
    from "there is something here nobody could read".
    """

    path: str
    code: str
    message: str
    #: A store-routed row's profile as its marker entry records it, so a profile-scoped
    #: consumer skips another profile's row; None when unrecorded, which counts for all.
    semantic_profile: str | None = None


@dataclass(frozen=True, slots=True)
class SavedView:
    """A manifest-owned, canonical query definition and its provenance binding."""

    name: str
    definition: Mapping[str, Any]
    identity: str


def load_manifest(vault_root: Path, path: Path | str) -> CollectionManifest:
    """Parse one explicit collection contract without touching canonical items."""
    root = Path(vault_root)
    from .collection_store.preview import selected_writer

    writer = selected_writer(root, path)
    if writer is not None:
        with writer.read_collection(path) as manifest:
            return manifest
    manifest_path, rel = _safe_existing_path(root, path)
    if manifest_path.name != MANIFEST_FILENAME:
        raise CollectionError(
            "INVALID_COLLECTION_MANIFEST", "manifest must be named _collection.md"
        )
    try:
        data, _guard = vault.read_bounded_guarded_bytes(root, rel, limit=_MAX_MANIFEST_BYTES)
    except vault.PathGuardError as error:
        raise CollectionError(
            "COLLECTION_NOT_FOUND", "collection manifest could not be read"
        ) from error
    return parse_manifest_bytes(root, rel, data)


#: Parsed manifests by vault, path, bytes, reader version and layout, with their Planning dependencies.
_MANIFEST_PARSE_CACHE: dict[
    tuple[str, str, str, int, Managed, str], tuple[CollectionManifest, tuple[str, str]]
] = {}
_MANIFEST_PARSE_CACHE_CAP = 256


def assign_missing_id(manifest_text: str) -> tuple[str, str | None]:
    """Give a new collection's manifest an evermatter_id when it names none.

    A client with no shell has no UUID source, so create mints the id. Returns the text to use
    and the assigned id, or the text unchanged and None when the manifest has no frontmatter or
    names an id already: the parser then refuses a malformed id as before.
    """
    try:
        rendered, identity = memory_refs.add_id_to_markdown(manifest_text)
    except (memory_refs.ReferenceError, vault.FrontmatterError):
        return manifest_text, None
    return (rendered, identity) if rendered != manifest_text else (manifest_text, None)


def fill_collection_id(manifest_text: str, collection_id: str | None) -> str:
    """Give a revision's manifest that names no id the revised collection's own.

    A manifest written from an id-less example keeps no id after create, so revising it with the
    same text would otherwise fail. A manifest that names another id is left as it is and refused.
    """
    if collection_id is None:
        return manifest_text
    try:
        return memory_refs.add_id_to_markdown(manifest_text, exomem_id=collection_id)[0]
    except (memory_refs.ReferenceError, vault.FrontmatterError):
        return manifest_text


def note_assigned_id(result: Any, action: str, assigned_id: str | None) -> Any:
    """Tell a validate caller that the id it sees is a placeholder: create mints its own."""
    if assigned_id is None or action != "validate" or not isinstance(result, dict):
        return result
    note = {
        "code": "COLLECTION_ID_ASSIGNED_AT_CREATE",
        "message": "the manifest names no evermatter_id, so create assigns one and reports it as collection_id",
    }
    return {**result, "warnings": [*result.get("warnings", []), note]}


def parse_manifest_bytes(
    vault_root: Path,
    path: Path | str,
    data: bytes,
    *,
    records_reader_version: int = RECORDS_READER_VERSION,
    planning_values: PlanningValues | None = None,
    managed: Managed | None = None,
) -> CollectionManifest:
    """Parse a manifest from caller-held bytes bound by a guarded read."""
    root = Path(vault_root)
    if managed is None:
        managed = bound_managed_root()
    manifest_path = Path(path)
    if not manifest_path.is_absolute():
        manifest_path = root / manifest_path
    try:
        rel = manifest_path.relative_to(root).as_posix()
    except ValueError as error:
        raise CollectionError(
            "INVALID_COLLECTION_PATH", "collection path is outside the governed vault"
        ) from error
    if _governed_spelling(rel, managed=managed) is None:
        raise CollectionError(
            "INVALID_COLLECTION_PATH", "collection path is outside the governed vault"
        )
    if manifest_path.name != MANIFEST_FILENAME:
        raise CollectionError(
            "INVALID_COLLECTION_MANIFEST", "manifest must be named _collection.md"
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise CollectionError("INVALID_COLLECTION_MANIFEST", "manifest is not UTF-8") from error
    digest = hashlib.sha256(data).hexdigest()
    # Same reasoning as `load_manifest`: a pure function of (vault, path, bytes,
    # reader version) returning an immutable value. One Records append re-resolves
    # its manifest a dozen times from the same held bytes.
    key = (str(root), rel, digest, records_reader_version, managed, managed_root_rel(layout=Layout.NESTED))
    if planning_values is None:
        planning_values = PlanningValues(root)
    cached = _MANIFEST_PARSE_CACHE.get(key)
    if cached is not None and planning_values.matches(cached[1]):
        return cached[0]
    audit_name = _profile_owned_audit_name(text)
    if audit_name is not None:
        _validate_audit_source(text, audit_name)
    try:
        frontmatter, _body, marker = vault.parse_frontmatter(text, strict=True)
    except vault.FrontmatterError as error:
        raise CollectionError(error.code, error.reason) from error
    if marker is None:
        raise CollectionError("INVALID_COLLECTION_MANIFEST", "manifest requires YAML frontmatter")
    manifest = _manifest_from_frontmatter(
        root,
        rel,
        frontmatter,
        SourceVersion(path=rel, hash=digest),
        planning_values,
        manifest_stable_hash=_manifest_stable_hash(text),
        records_reader_version=records_reader_version,
        managed=managed,
    )
    if len(_MANIFEST_PARSE_CACHE) >= _MANIFEST_PARSE_CACHE_CAP:
        _MANIFEST_PARSE_CACHE.pop(next(iter(_MANIFEST_PARSE_CACHE)), None)
    _MANIFEST_PARSE_CACHE[key] = (manifest, planning_values.dependency)
    return manifest


def discover_collections(
    vault_root: Path,
    *,
    authorize_path: Callable[[str], bool] | None = None,
    max_candidates: int = _MAX_DISCOVERY_CANDIDATES,
    max_raw_candidates: int = _MAX_DISCOVERY_CANDIDATES,
    reject_duplicates: bool = True,
) -> tuple[CollectionManifest, ...]:
    """Discover releasable manifests, authorizing each candidate before parsing it."""
    manifests, _unreadable = discover_collections_with_errors(
        vault_root,
        authorize_path=authorize_path,
        max_candidates=max_candidates,
        max_raw_candidates=max_raw_candidates,
        reject_duplicates=reject_duplicates,
    )
    return manifests


#: The code a sweep gives a collection that the collection store owns but this call cannot read.
STORE_UNAVAILABLE = "COLLECTION_STORE_UNAVAILABLE"


def discover_collections_with_errors(
    vault_root: Path,
    *,
    authorize_path: Callable[[str], bool] | None = None,
    max_candidates: int = _MAX_DISCOVERY_CANDIDATES,
    max_raw_candidates: int = _MAX_DISCOVERY_CANDIDATES,
    reject_duplicates: bool = True,
    ownership_proof=None,
    semantic_profile: str | None = None,
    listing: VaultListing | None = None,
    title: str | None = None,
) -> tuple[tuple[CollectionManifest, ...], tuple[UnreadableManifest, ...]]:
    """Discover releasable manifests AND the ones this sweep could not read.

    A sweep that aborts on the first bad manifest answers "what is here?" with
    an error about one file and hides every collection behind it -- one
    mislocated `_collection.md` anywhere under the tree blanked the whole
    inventory. A sweep that skips it silently is worse: it hands back a clean
    list for a tree nobody fully read. So an unreadable manifest becomes its own
    row and the walk continues.

    Only the sweep is tolerant. A caller that names a manifest directly still
    fails closed: `load_manifest` and `resolve_collection`'s path branch raise
    exactly as before. The discovery bounds also still raise -- a limit is a
    refusal to look further, not a manifest that was looked at and failed.

    ``semantic_profile`` limits the store's own collections to that profile, for a caller that
    discards the others. Files are still swept whole, and a duplicate identity still refuses
    when it involves a releasable store collection of any profile.

    ``title`` limits the store's own collections to those that carry that title, for a caller
    that discards the others and checks no duplicates: the store's title index names them, so
    no other collection's visibility is decided or its manifest read. Where the index cannot
    answer, the store is read whole. Files are still swept whole, and the unserved rows are the same.
    """
    if (
        type(max_candidates) is not int
        or max_candidates < 1
        or max_candidates > _MAX_DISCOVERY_CANDIDATES
    ):
        raise CollectionError(
            "INVALID_DISCOVERY_LIMIT", "discovery limit is outside supported bounds"
        )
    if (
        type(max_raw_candidates) is not int
        or max_raw_candidates < 1
        or max_raw_candidates > _MAX_DISCOVERY_CANDIDATES
    ):
        raise CollectionError(
            "INVALID_DISCOVERY_LIMIT", "discovery limit is outside supported bounds"
        )
    root = Path(vault_root)
    from .collection_store import ownership
    from .collection_store.preview import bound_writer, production_bound

    writer = bound_writer(root)
    proof = ownership_proof
    if proof is None:
        proof = ownership.current(root, conn=None if writer is None else writer.connection,
                                  private=writer is not None and not production_bound(root))
    stored, store_errors, titled = (), (), None
    if writer is not None:
        with call_spans.span("records.inventory_store_discovery"):
            if title is not None and not reject_duplicates:
                titled = writer.discover_titled(
                    title, authorize_path=authorize_path, max_candidates=max_candidates,
                    max_raw_candidates=max_raw_candidates, semantic_profile=semantic_profile)
            if titled is None:
                stored, store_errors = writer.discover_collections(
                    authorize_path=authorize_path, max_candidates=max_candidates,
                    max_raw_candidates=max_raw_candidates, semantic_profile=semantic_profile)
            else:
                stored = titled[0]
    try:
        return _with_file_manifests(root, writer, proof, stored, store_errors, authorize_path, listing,
                                    max_candidates=max_candidates, max_raw_candidates=max_raw_candidates,
                                    reject_duplicates=reject_duplicates, semantic_profile=semantic_profile,
                                    store_count=len(stored) if titled is None else titled[1])
    except CollectionError as error:
        if titled is None or error.code != "COLLECTION_DISCOVERY_LIMIT":
            raise
        # The title pass bounds the sweep by every admitted collection, a count that only the whole store
        # pass can confirm, so that pass decides whether the sweep is over its bound.
        return discover_collections_with_errors(
            root, authorize_path=authorize_path, max_candidates=max_candidates,
            max_raw_candidates=max_raw_candidates, reject_duplicates=reject_duplicates,
            ownership_proof=ownership_proof, semantic_profile=semantic_profile, listing=listing)


def _with_file_manifests(root, writer, proof, stored, store_errors, authorize_path, listing, *, max_candidates,
                         max_raw_candidates, reject_duplicates, semantic_profile, store_count):
    """Discovery's file half and its unserved rows, after the store pass found ``stored`` of ``store_count``."""
    from .collection_store.preview import store_notice, unserved_notice

    kb = vault.kb_root(root)
    if not kb.is_dir():
        return stored, store_errors
    authorize = authorize_path or (lambda _path: True)
    notice = store_notice(root, authorize)
    manifests: list[CollectionManifest] = list(stored)
    unreadable: list[UnreadableManifest] = list(store_errors)
    visible = {manifest.collection_id for manifest in stored}
    reported = {error.path for error in store_errors}
    message = None
    for entry in proof.entries:
        if entry["collection_id"] in visible or entry["manifest_path"] in reported:
            continue
        if writer is not None and entry["collection_id"] in proof.admitted:
            continue  # The writer already assessed release; an omitted manifest is withheld, not unreadable.
        if notice(entry["manifest_path"]):
            # One notice for the whole pass: a store that opens or fails meanwhile must not mix two in one reply.
            message = message or unserved_notice(root)
            unreadable.append(UnreadableManifest(entry["manifest_path"], STORE_UNAVAILABLE,
                                                 message, entry["semantic_profile"]))
    if store_count + len(unreadable) > max_raw_candidates:
        raise CollectionError("COLLECTION_DISCOVERY_LIMIT", "too many collection manifests to inspect")
    manifests.extend(discover_file_manifests(
        root, proof, authorize, unreadable, listing=listing,
        max_raw_candidates=max_raw_candidates - store_count, max_candidates=max_candidates - store_count))
    if reject_duplicates:
        identities = [manifest.collection_id for manifest in manifests]
        if writer is not None and semantic_profile is not None:
            # The store pass left out the other profile, so a physical manifest reusing its identity is checked here.
            files = {manifest.collection_id for manifest in manifests[len(stored):]}
            identities.extend(writer.released_identities(sorted(files - visible), authorize_path=authorize_path))
        raise_duplicate_ids(identities)
    return tuple(manifests), tuple(unreadable)


def discover_served(
    vault_root: Path, *, authorize_path: Callable[[str], bool] | None = None
) -> tuple[tuple[CollectionManifest, ...], tuple[UnreadableManifest, ...]]:
    """`discover_collections_with_errors` for a pass that no request binds to the store (the due-state full pass).

    The service reads the store's collections in one short slice (`runtime.read_slice`); the pass reads each
    collection's rows in a slice of its own (`record_formats.read_served_snapshot`). Where the store cannot answer,
    the sweep lists every store collection as unreadable (`STORE_UNAVAILABLE`), as it does without a service,
    so a caller reports them unevaluated instead of silent.
    """
    from .collection_store import runtime as store_runtime
    from .governance import artifact_census

    # The walk of the managed folder comes first, so that the slice holds the store only for its own rows.
    listing = artifact_census.vault_listing(Path(vault_root))

    def sweep():
        return discover_collections_with_errors(Path(vault_root), authorize_path=authorize_path, listing=listing)

    try:
        return store_runtime.read_slice(vault_root, sweep)
    except CollectionError as error:
        if error.code != STORE_UNAVAILABLE:
            raise
        return sweep()


def discover_file_manifests(
    root: Path,
    proof,
    authorize: Callable[[str], bool],
    unreadable: list[UnreadableManifest],
    *,
    listing: VaultListing | None = None,
    max_raw_candidates: int = _MAX_DISCOVERY_CANDIDATES,
    max_candidates: int = _MAX_DISCOVERY_CANDIDATES,
) -> list[CollectionManifest]:
    """Load the plain-file manifests that canonical ownership (``proof``) does not select: the file half of discovery.

    It appends each manifest it cannot read to ``unreadable``, whose rows already count against both bounds.
    """
    from .governance import artifact_census
    from .list_trash import TRASH_SUBPATH

    kb = vault.kb_root(root)
    if not kb.is_dir():
        return []
    trash_root = kb / TRASH_SUBPATH
    candidates = []
    # The managed root's listing only proposes: `_declared_candidate_rel` still drops whatever lies
    # outside the managed root first, and the later guards read the disk. Sorted before the bound.
    listing = artifact_census.vault_listing(root) if listing is None else listing
    proposed = sorted(root / rel for rel in listing.files_named(MANIFEST_FILENAME))
    for candidate in proposed:
        rel = _declared_candidate_rel(root, candidate)
        # Recoverable trash retains bytes but declares no live collection ownership.
        if rel is None or candidate.is_relative_to(trash_root):
            continue
        if proof.selected(root, rel) is not None:
            continue  # A physical declaration cannot replace canonical ownership, including an unpublished view.
        if not _is_plain_file_path(root, rel) or not authorize(rel):
            continue
        candidates.append(candidate)
        if len(candidates) + len(unreadable) > max_raw_candidates:
            raise CollectionError(
                "COLLECTION_DISCOVERY_LIMIT", "too many collection manifests to inspect"
            )
    manifests: list[CollectionManifest] = []
    from . import request_budget

    for candidate in candidates:
        # Checked before each manifest read, so a call whose allowance is spent stops at the next one.
        request_budget.checkpoint()
        safe = _safe_candidate_rel(root, candidate)
        if safe is None:
            continue
        _candidate_path, rel = safe
        # Unreadable rows count against the same budget as readable ones: a tree
        # full of broken manifests must not buy an unbounded report.
        if len(manifests) + len(unreadable) >= max_candidates:
            raise CollectionError(
                "COLLECTION_DISCOVERY_LIMIT", "too many collection manifests to inspect"
            )
        try:
            manifests.append(load_manifest(root, candidate))
        except CollectionError as error:
            unreadable.append(UnreadableManifest(rel, error.code, error.reason))
    return manifests


def discover_legacy_trackers(
    vault_root: Path,
    *,
    authorize_path: Callable[[str], bool] | None = None,
    max_raw_candidates: int = 4_096,
    accounted_paths: Container[str] = frozenset(),
    listing: VaultListing | None = None,
    owned_paths: Callable[[tuple[str, ...]], frozenset[str]] | None = None,
) -> tuple[tuple[LegacyCollection, ...], bool]:
    """Discover bounded exact-Records-layer tracker manifests without parsing items.

    Skip the file collections' ``accounted_paths`` and store views found by ``owned_paths``
    before authorizing or parsing. Only visible candidates count toward truncation.
    """
    if type(max_raw_candidates) is not int or not 1 <= max_raw_candidates <= 16_384:
        raise CollectionError(
            "INVALID_DISCOVERY_LIMIT", "legacy discovery limit is outside supported bounds"
        )
    root = Path(vault_root)
    records_root = vault.kb_root(root) / RECORDS_PROFILE.placement_layer
    if not records_root.is_dir():
        return (), False
    authorize = authorize_path or (lambda _path: True)
    from . import request_budget
    from .governance import artifact_census

    request_budget.checkpoint()
    candidates = []
    # The listing only proposes; the guards below read the disk and decide. Sorted before the bound applies.
    records_rel = records_root.relative_to(root).as_posix()
    listing = artifact_census.vault_listing(root, records_rel) if listing is None else listing
    proposed = sorted(
        (rel for rel in listing.files_under(records_rel)
         # Like `rglob("*.md")`: the extension compares by the platform's case rule.
         if os.path.normcase(rel).endswith(".md") and rel not in accounted_paths),
        key=lambda rel: root / rel,
    )
    for start in range(0, len(proposed), max_raw_candidates):
        batch = tuple(proposed[start:start + max_raw_candidates])
        owned = owned_paths(batch) if owned_paths is not None else frozenset()
        for rel in batch:
            if rel in owned:
                continue
            request_budget.checkpoint()
            candidate = root / rel
            safe = _safe_candidate_rel(root, candidate)
            if safe is None or not authorize(safe[1]):
                continue
            candidates.append(candidate)
            if len(candidates) > max_raw_candidates:
                break
        if len(candidates) > max_raw_candidates:
            break
    truncated = len(candidates) > max_raw_candidates
    trackers: list[LegacyCollection] = []
    for candidate in candidates[:max_raw_candidates]:
        if candidate.name == "_collection.md":
            continue
        request_budget.checkpoint()
        # Inspection rechecks the path after authorization, then guards the byte read.
        try:
            with call_spans.span("records.inventory_legacy_inspect"):
                tracker = inspect_legacy_tracker(root, candidate, authorize_path=authorize)
        except CollectionError:
            continue
        trackers.append(tracker)
    request_budget.checkpoint()
    return tuple(trackers), truncated


def resolve_collection(
    vault_root: Path,
    selector: str | Path,
    *,
    authorize_path: Callable[[str], bool] | None = None,
) -> CollectionManifest:
    """Resolve a collection by manifest path, collection UUID, or memory reference."""
    raw = str(selector).strip()
    if not raw:
        raise CollectionError("INVALID_COLLECTION_REFERENCE", "collection selector is required")
    from .collection_store.preview import selected_writer

    writer = selected_writer(vault_root, selector)
    if writer is not None:
        with writer.read_collection(selector) as manifest:
            if authorize_path is not None and not authorize_path(manifest.path):
                raise CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
            return manifest
    authorize = authorize_path or (lambda _path: True)
    identity = memory_refs.parse_memory_ref(raw) or memory_refs.normalize_id(raw)
    if identity is not None:
        from .collection_store import ownership
        from .collection_store.preview import bound_writer, production_bound

        binding = bound_writer(vault_root)
        proof = (ownership.current(vault_root, conn=binding.connection, private=not production_bound(vault_root))
                 if binding is not None else None)
        if proof is not None:
            allowed = authorize

            def authorize(path):
                return proof.selected(vault_root, path) is None and allowed(path)
        matches = [
            manifest
            for manifest in discover_collections(
                vault_root, authorize_path=authorize, reject_duplicates=False
            )
            if manifest.collection_id == identity
        ]
        if not matches:
            raise CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
        raise_duplicate_ids(manifest.collection_id for manifest in matches)
        return matches[0]

    root = Path(vault_root)
    # Order is the whole control here. Withheld-vs-absent is decided by the
    # SPELLING and the exclusion policy, both known without touching the disk;
    # any stat taken before that decision is a bit of existence handed back per
    # guess, which is what a caller probing for a withheld collection wants.
    key = _reference_key(root, raw)
    if key is None:
        raise _spelling_reference_error(raw)
    if not authorize(key):
        raise _unresolvable_reference_error(key)
    try:
        path, rel = _safe_existing_path(root, raw)
    except CollectionError as error:
        if Path(key).name != "_collection.md":
            # Not a manifest spelling at all. The shape decides, exactly as it
            # did for the withheld caller above, and the remediation is allowed
            # to look because this caller is authorized for the reference.
            raise _unresolvable_reference_error(key, root=root, authorize=authorize) from error
        if _absent_leaf(root, key):
            raise _unresolvable_reference_error(key) from error
        # A manifest spelling that names something present but not safe to open
        # -- a directory, a FIFO, a symlinked ancestor. Deliberately its own
        # refusal, kept distinct from absence: the caller is authorized here, so
        # "that path is not safe" tells them nothing they may not know, and it
        # is a different fact from "there is nothing there".
        raise
    if not authorize(rel):
        raise CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    return load_manifest(root, path)


def record_ref(collection_id: str, item_key: str) -> str:
    return _item_ref(RECORD_REF_PREFIX, collection_id, item_key)


def plan_ref(collection_id: str, item_key: str) -> str:
    """Return a canonical collection-scoped Planning item reference."""
    return _item_ref(PLAN_REF_PREFIX, collection_id, item_key)


def _profile_item_ref(profile: str, collection_id: str, item_key: str) -> str:
    # These two owner profiles are fixed native identity protocols, not business vocabulary.
    if profile == "planning":
        return plan_ref(collection_id, item_key)
    if profile == "records":
        return record_ref(collection_id, item_key)
    raise ValueError("native row profile is invalid")


def _item_ref(prefix: str, collection_id: str, item_key: str) -> str:
    normalized = memory_refs.normalize_id(collection_id)
    if normalized is None:
        raise ValueError(f"invalid collection id: {collection_id!r}")
    _validate_item_key(item_key)
    return f"{prefix}{normalized}/{quote(item_key, safe='')}"


def parse_record_ref(value: str) -> tuple[str, str] | None:
    return _parse_item_ref(RECORD_NAMESPACE, value)


def parse_plan_ref(value: str) -> tuple[str, str] | None:
    """Parse only a canonical Planning item reference."""
    return _parse_item_ref(PLAN_NAMESPACE, value)


def parse_row_ref(value: str) -> tuple[str, str, str] | None:
    """The semantic profile, collection id and item key of a canonical record or plan row ref, else None."""
    # These two owner profiles are fixed native identity protocols, not business vocabulary.
    if (parsed := parse_record_ref(value)) is not None:
        return "records", *parsed
    if (parsed := parse_plan_ref(value)) is not None:
        return "planning", *parsed
    return None


def plan_ref_target(collection_id: str, value: Any) -> str | None:
    """The plan id that a stored Planning reference names in this collection, or None."""
    parsed = parse_plan_ref(value) if type(value) is str else None
    return parsed[1] if parsed is not None and parsed[0] == collection_id else None


def plan_ref_spellings(collection_id: str, item_key: str) -> tuple[tuple[str | None, str | None], ...]:
    """Half-open text ranges, None unbounded, that hold every stored reference to one Planning item.

    The canonical reference is ``plan_ref`` in the stored scheme, which every write stores
    (`context_refs.stored`); it also starts the canonical reference with trailing space. Every other
    spelling that ``parse_plan_ref`` reads (the other scheme, another case, a leading space, another
    UUID form) differs from the canonical collection prefix before its end, so it sorts below or above
    that prefix's range. Not held: a spelling inside the canonical prefix that percent-encodes the key
    differently from ``plan_ref``, which writes every reference that Evermatter returns.
    """
    canonical = context_refs.stored(plan_ref(collection_id, item_key))
    prefix = canonical.rpartition("/")[0] + "/"
    return ((canonical, _successor(canonical)), (None, prefix), (_successor(prefix), None))


def _successor(text: str) -> str:
    """The least text above every text that starts with ``text``, whose last character is ASCII."""
    return text[:-1] + chr(ord(text[-1]) + 1)


def _parse_item_ref(namespace: str, value: str) -> tuple[str, str] | None:
    remainder = context_refs.parse_ref(str(value or "").strip(), namespace)
    if remainder is None:
        return None
    collection_id, separator, encoded_key = remainder.partition("/")
    normalized = memory_refs.normalize_id(collection_id)
    if not separator or normalized is None:
        return None
    key = unquote(encoded_key)
    try:
        _validate_item_key(key)
    except ValueError:
        return None
    return normalized, key


def natural_key_serialization(
    schema_version: int,
    fields_in_order: Iterable[str],
    values: Mapping[str, Any],
    *,
    field_types: Mapping[str, str] | None = None,
) -> str:
    if type(schema_version) is not int or schema_version < 1:
        raise ValueError("schema_version must be a positive integer")
    field_types = field_types or {}
    serialized: list[list[Any]] = []
    for name in fields_in_order:
        if type(name) is not str or not name:
            raise ValueError("natural key field names must be non-empty strings")
        if name not in values:
            raise ValueError(f"natural key field is missing: {name}")
        serialized.append([name, _natural_key_value(values[name], field_types.get(name))])
    return json.dumps([schema_version, serialized], ensure_ascii=False, separators=(",", ":"))


def inferred_item_key(collection_id: str, serialized_natural_key: str) -> str:
    normalized = memory_refs.normalize_id(collection_id)
    if normalized is None:
        raise ValueError(f"invalid collection id: {collection_id!r}")
    return str(uuid.uuid5(uuid.UUID(normalized), serialized_natural_key))


def schema_natural_key(schema: ItemSchema, values: Mapping[str, Any]) -> str:
    """Serialise `values` under a schema's declared natural key.

    The read and write paths must agree on identity to the byte, so the
    schema-version / field-order / field-type triple is assembled here once
    instead of at each call site.
    """
    return natural_key_serialization(
        schema.version,
        schema.natural_key,
        values,
        field_types={name: spec.type for name, spec in schema.fields.items()},
    )


def require_same_representation(
    current: CollectionManifest, proposed: CollectionManifest, *, allow_rekey: bool = False,
) -> None:
    """Keep representation stable, with a new key allowed only in a restructure that moves its rows."""
    changed = [name for name, before, after in (
        ("id", current.collection_id, proposed.collection_id),
        ("semantic_profile", current.semantic_profile, proposed.semantic_profile),
        ("storage", current.storage, proposed.storage),
        ("schema_version", current.schema.version, proposed.schema.version),
        ("natural_key", current.schema.natural_key, proposed.schema.natural_key),
    ) if before != after and not (allow_rekey and name == "natural_key")]
    if not changed:
        return
    # An author who adds a field tends to raise the version too, so the reply gives the number to send back.
    version = (f"; schema_version stays {current.schema.version} when fields or references change"
               if "schema_version" in changed else "")
    raise CollectionError(
        "IMMUTABLE_COLLECTION_REPRESENTATION",
        f"a revision cannot change {', '.join(changed)}{version}. Send the same manifest with the current value, "
        "or create a new collection",
        {"unchangeable": changed},
    )


def manifest_natural_key(manifest: CollectionManifest, values: Mapping[str, Any]) -> str:
    """Serialise `values` under the manifest's own declared natural key."""
    return schema_natural_key(manifest.schema, values)


def reference_natural_key(schema: ItemSchema, value: str | ReferenceValue) -> str | None:
    """The natural-key text that a reference value names in a target with this schema, or None when it can name no row.

    Forward resolution and the inverse index both read it, so the two cannot disagree on which row a
    value names. A plain value needs a one-field key, a composite value needs a value for every key
    field, and every key field must be of a type that one text can match. A canonical row ref is no
    natural key; each caller reads it before it comes here.
    """
    key = schema.natural_key
    if isinstance(value, ReferenceValue):
        parts = dict(value.parts)
        if set(parts) != set(key) or None in parts.values():
            return None
    elif len(key) == 1:
        parts = {key[0]: value}
    else:
        return None
    if any((spec := schema.fields.get(name)) is None or spec.type not in REFERENCE_KEY_TYPES for name in key):
        return None
    try:
        return schema_natural_key(schema, parts)
    except (ValueError, CollectionError):
        return None


def _natural_key_incomplete(manifest: CollectionManifest, values: Mapping[str, Any]) -> bool:
    """A missing or `null` component leaves the natural key incomplete: it names no item."""
    return any(values.get(name) is None for name in manifest.schema.natural_key)


def complete_natural_key(manifest: CollectionManifest, values: Mapping[str, Any]) -> str | None:
    """The serialised natural key a write may store and match twins by, or `None` when it is incomplete.

    A stored row's read identity keeps `manifest_natural_key`, which serialises a `null` component
    as rows written before this rule were keyed.
    """
    if _natural_key_incomplete(manifest, values):
        return None
    try:
        return manifest_natural_key(manifest, values)
    except ValueError:
        return None


def derived_item_key(manifest: CollectionManifest, values: Mapping[str, Any]) -> str | None:
    """The identity a complete natural key implies, or `None` when one is absent.

    A partial natural key, with a component missing or `null`, cannot carry identity; the
    caller falls back to a deterministic or random key rather than deriving one from a hole.
    The manifest's `item_key_scheme` decides the key: a hash of the serialization, or an order-preserving encoding.
    """
    if _natural_key_incomplete(manifest, values):
        return None
    try:
        if manifest.item_key_scheme == item_keys.ORDERED_V1:
            return item_keys.spell(item_keys.ordered_key(
                _ordered_components(manifest, values), lambda: manifest_natural_key(manifest, values)))
        serialized = manifest_natural_key(manifest, values)
    except ValueError:
        return None
    return inferred_item_key(manifest.collection_id, serialized)


def _ordered_components(manifest: CollectionManifest, values: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """The natural key's `(field type, normalised value)` in declared order, as the hashed scheme normalises them."""
    components = []
    for name in manifest.schema.natural_key:
        if name not in values:
            raise ValueError(f"natural key field is missing: {name}")
        field_type = manifest.schema.fields[name].type
        components.append((field_type, _natural_key_value(values[name], field_type)))
    return components


def member_position_item_key(manifest: CollectionManifest, member_sha256: str, position: int) -> str:
    """The deterministic key of a derived row whose natural key is incomplete: its member and its place in it."""
    if manifest.item_key_scheme == item_keys.ORDERED_V1:
        return item_keys.spell(item_keys.member_position_key(member_sha256, position))
    return inferred_item_key(manifest.collection_id, f"\0member\0{member_sha256}\0{position}")


def ordered_keys_encode(manifest: CollectionManifest) -> bool:
    """Whether every natural-key field of the manifest has an `ordered-v1` encoding."""
    fields = manifest.schema.fields
    return all(item_keys.encodes(fields[name].type, fields[name].enum) for name in manifest.schema.natural_key)


def item_key_contract(manifest: CollectionManifest) -> dict[str, Any]:
    """What a collection reports about its item keys: the scheme and, for a derived collection, the bytes an index
    holds for one (bounds, not a scan). A collection that keeps its rows in the store holds the key as text, so it has no
    byte length to report."""
    if manifest.item_key_scheme == item_keys.ORDERED_V1:
        return {"scheme": item_keys.ORDERED_V1, "stored_key_bytes": {"min": 1, "max": item_keys.MAX_KEY_BYTES}}
    contract: dict[str, Any] = {"scheme": item_keys.HASHED_V1}
    if manifest.derived:
        contract["stored_key_bytes"] = {"min": 16, "max": 16}
    return contract


def item_key_stored_bytes(manifest: CollectionManifest, key: str) -> int:
    """The bytes a derived row's item key takes in its index: raw for `ordered-v1`, 16 for a UUID."""
    if manifest.item_key_scheme == item_keys.ORDERED_V1:
        return len(item_keys.unspell(key))
    return len(uuid.UUID(key).bytes)


#: Why no item page is named after stored fields that the caller does not read in full. It names no item.
HIDDEN_NAME = "ITEM_NAME_NOT_READABLE"
HIDDEN_NAME_REASON = (
    "you may not read every part of an item's name fields, and a file name made from them would show the rest; "
    "a caller who reads them whole can do this"
)


def names_hidden_text(
    manifest: CollectionManifest, values: Mapping[str, Any], hides_part_of: Callable[[str | None], bool]
) -> bool:
    """Whether the filename recipe names this row after a text that the caller does not read in full
    (`egress.title_hider`)."""
    recipe = manifest.item_filename
    return recipe is not None and any(
        isinstance(value := values.get(name), str) and hides_part_of(value) for name in recipe.fields
    )


def render_item_path(
    manifest: CollectionManifest,
    values: Mapping[str, Any],
    item_key: str,
    *,
    occupied_paths: Iterable[str] = (),
    occupied_path_keys: Container[str] | None = None,
) -> str:
    """Render one human path, optionally using trusted normalized occupancy."""
    recipe = manifest.item_filename
    if recipe is None:
        raise CollectionError("ITEM_FILENAME_NOT_CONFIGURED", "item_filename is not configured")
    parts: list[str] = []
    for name in recipe.fields:
        raw = values.get(name)
        if raw is None:
            continue
        normalized = _natural_key_value(raw, manifest.schema.fields[name].type)
        if normalized is None:
            continue
        if type(normalized) is bool:
            text = "true" if normalized else "false"
        else:
            text = str(normalized).strip()
        if text:
            parts.append(text)
    stem = vault.sanitize_title_filename(unicodedata.normalize("NFKC", " — ".join(parts)))
    if not stem:
        raise CollectionError(
            "UNRENDERABLE_ITEM_FILENAME",
            "item_filename values do not form a portable human filename",
        )

    occupied = occupied_path_keys if occupied_path_keys is not None else {
        _portable_path_key(path) for path in occupied_paths
    }

    initial = _item_path_candidate(manifest, stem)
    return disambiguate_item_path(manifest, initial, item_key, occupied_path_keys=occupied)


def _item_path_candidate(manifest: CollectionManifest, stem: str) -> str:
    relative = f"{manifest.storage.source.rstrip('/')}/{stem}.md"
    if len(relative.encode("utf-8")) > _MAX_PATH_BYTES:
        raise CollectionError(
            "UNRENDERABLE_ITEM_FILENAME", "rendered item path exceeds the path byte limit"
        )
    return relative


def disambiguate_item_path(
    manifest: CollectionManifest,
    initial: str,
    item_key: str,
    *,
    occupied_path_keys: Container[str],
) -> str:
    """Disambiguate an already-rendered path against trusted normalized occupancy."""
    if _portable_path_key(initial) not in occupied_path_keys:
        return initial

    stem = initial.rsplit("/", 1)[-1].removesuffix(".md")
    normalized_id = memory_refs.normalize_id(item_key)
    identity = (
        normalized_id.replace("-", "")
        if normalized_id is not None
        else hashlib.sha256(item_key.encode("utf-8")).hexdigest()
    )
    for length in (8, 12, 16, 24, 32):
        suffix = identity[:length]
        bounded = vault.sanitize_title_filename(
            stem,
            max_length=max(1, vault.SLUG_MAX_LENGTH - len(suffix) - len(" — ")),
        )
        if not bounded:
            break
        rendered = _item_path_candidate(manifest, f"{bounded} — {suffix}")
        if _portable_path_key(rendered) not in occupied_path_keys:
            return rendered
    raise CollectionError(
        "ITEM_FILENAME_COLLISION", "item_filename cannot be disambiguated portably"
    )


def source_version(path: Path | str) -> SourceVersion:
    file_path = Path(path)
    try:
        data = file_path.read_bytes()
    except OSError as error:
        raise CollectionError("SOURCE_NOT_FOUND", "canonical source could not be read") from error
    return SourceVersion(path=str(file_path), hash=hashlib.sha256(data).hexdigest())


def infer_schema(
    rows: Iterable[Mapping[str, Any]],
    *,
    source_paths: Iterable[Path | str] = (),
    max_rows: int = 128,
) -> SchemaInference:
    if type(max_rows) is not int or max_rows < 1 or max_rows > 1024:
        raise ValueError("max_rows is outside supported bounds")
    samples = list(itertools.islice(rows, max_rows))
    provenance = list(itertools.islice(source_paths, _MAX_INFERENCE_PROVENANCE + 1))
    if len(provenance) > _MAX_INFERENCE_PROVENANCE:
        raise CollectionError(
            "SCHEMA_INFERENCE_PROVENANCE_LIMIT", "schema inference has too many source paths"
        )
    observed: dict[str, list[Any]] = {}
    for row in samples:
        if not isinstance(row, Mapping):
            raise ValueError("schema inference rows must be objects")
        for name, value in row.items():
            if type(name) is str and name:
                if name not in observed and len(observed) >= _MAX_SCHEMA_FIELDS:
                    raise CollectionError(
                        "SCHEMA_INFERENCE_FIELD_LIMIT", "schema inference has too many fields"
                    )
                observed.setdefault(name, []).append(value)
    fields = {
        name: FieldSpec(type=_infer_type(values)) for name, values in sorted(observed.items())
    }
    return SchemaInference(
        fields=MappingProxyType(fields),
        sample_count=len(samples),
        provenance=tuple(str(path) for path in provenance),
    )


def inspect_legacy_tracker(
    vault_root: Path,
    path: Path | str,
    *,
    authorize_path: Callable[[str], bool] | None = None,
) -> LegacyCollection:
    """Inspect a manifest-less tracker without making it queryable or mutable."""
    root = Path(vault_root)
    raw = str(path).strip()
    authorize = authorize_path or (lambda _path: True)
    # `record_memory` routes every non-manifest `.md` spelling here instead of
    # to `resolve_collection`, so this route has to make the same
    # withheld-before-stat decision or the two surfaces disagree about the same
    # path -- and the pair of answers is itself the leak.
    key = _reference_key(root, raw)
    if key is None:
        raise _spelling_reference_error(raw)
    with call_spans.span("records.inventory_legacy_authorize"):
        allowed = authorize(key)
    if not allowed:
        # A tracker is not a manifest, so "pass the `_collection.md` path" would
        # be wrong advice here; "no such tracker" is the honest refusal, and it
        # is what an absent one answers below.
        raise CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    try:
        tracker, rel = _safe_existing_path(root, raw)
    except CollectionError as error:
        if _absent_leaf(root, key):
            raise CollectionError("COLLECTION_NOT_FOUND", "collection was not found") from error
        raise
    with call_spans.span("records.inventory_legacy_authorize"):
        allowed = authorize(rel)
    if not allowed:
        raise CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    try:
        data, _guard = vault.read_bounded_guarded_bytes(root, rel, limit=_MAX_MANIFEST_BYTES)
        frontmatter, _body, _marker = vault.parse_frontmatter(data.decode("utf-8"), strict=True)
    except (UnicodeDecodeError, vault.PathGuardError, vault.FrontmatterError) as error:
        raise CollectionError(
            "INVALID_LEGACY_TRACKER", "legacy tracker could not be read"
        ) from error
    if frontmatter.get("type") not in {"tracker", "record-index"}:
        raise CollectionError("NOT_LEGACY_TRACKER", "path is not a legacy tracker")
    return LegacyCollection(
        collection_id=f"legacy-{uuid.uuid5(uuid.NAMESPACE_URL, rel)}",
        path=rel,
    )


def lifecycle_of(text: str) -> str:
    """The lifecycle that a manifest's text declares, for a reader that needs no more of it."""
    try:
        frontmatter, _body, _marker = vault.parse_frontmatter(text, strict=True)
    except vault.FrontmatterError as error:
        raise CollectionError(error.code, error.reason) from error
    return _nonempty_string(frontmatter.get("lifecycle"), "lifecycle")


def sets_aside(text: str) -> bool:
    """Whether a manifest's text retires the collection or one of its fields: a field retires only at the top level."""
    if lifecycle_of(text) == LIFECYCLE_RETIRED:
        return True
    schema = vault.parse_frontmatter(text, strict=True)[0].get("item_schema")
    fields = schema.get("fields") if isinstance(schema, Mapping) else None
    if not isinstance(fields, Mapping):
        raise CollectionError("INVALID_ITEM_SCHEMA", "item_schema.fields must be a mapping")
    return any(isinstance(spec, Mapping) and spec.get("retired") is True for spec in fields.values())


def _manifest_from_frontmatter(
    root: Path,
    manifest_rel: str,
    frontmatter: Mapping[str, Any],
    manifest_version: SourceVersion,
    planning_values: PlanningValues,
    manifest_stable_hash: str = "",
    records_reader_version: int = RECORDS_READER_VERSION,
    *,
    managed: Managed,
) -> CollectionManifest:
    # The manifest grammar fixes `type: collection`, which the collection writer records.
    if frontmatter.get("type") != "collection":
        raise CollectionError(
            "INVALID_COLLECTION_MANIFEST",
            "manifest type must be collection",
            {
                "field": "type",
                "received": frontmatter.get("type"),
                "allowed": ["collection"],
                "example": "type: collection",
            },
        )
    held = memory_refs.read_identity(frontmatter)
    collection_id = held.id
    if collection_id is None:
        raise CollectionError(
            "INVALID_COLLECTION_ID",
            "manifest requires a UUID evermatter_id",
            {
                "field": memory_refs.ID_FIELD,
                "received": held.raw if held.present else None,
                "expected": "UUID string",
                "example": f"{memory_refs.ID_FIELD}: 15dd81cd-9ae2-488c-bd9e-14771d86343e",
            },
        )
    title = _nonempty_string(frontmatter.get("title"), "title")
    profile = _nonempty_string(frontmatter.get("semantic_profile"), "semantic_profile")
    if profile not in _SUPPORTED_PROFILES:
        raise CollectionError(
            "UNSUPPORTED_COLLECTION_PROFILE",
            "semantic profile is not supported",
            {
                "field": "semantic_profile",
                "received": profile,
                "allowed": sorted(_SUPPORTED_PROFILES),
                "example": "semantic_profile: records",
            },
        )
    version = frontmatter.get("collection_version")
    if version != COLLECTION_VERSION:
        raise CollectionError(
            "UNSUPPORTED_COLLECTION_VERSION",
            "collection version is not supported",
            {
                "field": "collection_version",
                "received": version,
                "allowed": [COLLECTION_VERSION],
                "example": f"collection_version: {COLLECTION_VERSION}",
            },
        )
    lifecycle = _nonempty_string(frontmatter.get("lifecycle"), "lifecycle")
    successor = _parse_successor(frontmatter.get("successor"))
    schema_version = frontmatter.get("schema_version")
    if type(schema_version) is not int or schema_version < 1:
        raise CollectionError(
            "INVALID_SCHEMA_VERSION",
            "schema_version must be a positive integer",
            {
                "field": "schema_version",
                "received": schema_version,
                "expected": "positive integer",
                "example": "schema_version: 1",
            },
        )
    storage = _parse_storage(root, manifest_rel, frontmatter.get("storage"), managed)
    _require_profile_layer(profile, manifest_rel, "manifest", managed)
    _require_profile_layer(profile, storage.source, STORAGE_SOURCE_FIELD, managed)
    if _portable_path_key(storage.source) == _portable_path_key(manifest_rel):
        raise CollectionError(
            "INVALID_COLLECTION_PATH", "storage.source must not alias the collection manifest"
        )
    schema = _parse_schema(schema_version, frontmatter.get("item_schema"))
    links = _parse_links(frontmatter.get("links", {}), schema)
    # A sqlite collection has no item files, so summary is its only view mode and its default.
    default_view_mode = "summary" if storage.strategy == SQLITE_STORAGE else "items"
    view_mode = _parse_view_mode(frontmatter.get("view_mode", default_view_mode), storage, links)
    # Summary rows have no item view, so a per-item recipe left in the manifest has nothing to
    # render: the manifest stays readable and reports the recipe as ignored.
    ignored_recipes = (
        tuple(name for name in PER_ITEM_RECIPES if frontmatter.get(name) is not None)
        if view_mode == "summary" else ()
    )
    # The record_presentation tables declare child rows, so they parse and apply in summary mode too.
    declared_presentation = _parse_record_presentation(
        frontmatter.get("record_presentation"), profile, storage, schema
    )
    child_tables = () if declared_presentation is None else declared_presentation.tables
    presentation = None if ignored_recipes else declared_presentation
    item_filename = None if ignored_recipes else _parse_item_filename(
        frontmatter.get("item_filename"), profile, storage, schema
    )
    item_presentation = None if ignored_recipes else _parse_item_presentation(
        frontmatter.get("item_presentation"), storage, schema
    )
    if presentation is not None and item_presentation is not None:
        raise CollectionError(
            "INVALID_ITEM_PRESENTATION",
            "record_presentation and item_presentation cannot both be active",
        )
    audit_head = _audit_head(frontmatter, "record_audit" if profile == "records" else "plan_audit")
    if profile == "records":
        _require_records_reader_version(frontmatter, records_reader_version)
    templates = _parse_templates(root, manifest_rel, frontmatter.get("templates", []), managed)
    views, normalized_views, view_diagnostics, sql_views = _parse_saved_views(
        frontmatter.get("views", {}), schema, storage, profile, planning_values, child_tables
    )
    claims = _parse_claims(frontmatter.get("claims"))
    claim_match = _parse_claim_match(frontmatter.get("claims"))
    capture_method = parse_capture(frontmatter.get("capture"))
    derived = _parse_derived(frontmatter.get("derived", False), view_mode)
    title_lookup = _parse_title_lookup(frontmatter, profile, storage, schema, derived=derived)
    try:
        subject, subject_refusal = parse_subject(frontmatter.get(SUBJECT_KEY), schema, derived=derived,
                                                 profile=profile), None
    except CollectionError as error:
        # A manifest that used the key before it declared a ledger stays readable: a reader ignores the value,
        # and only a create or a revise refuses it.
        log.debug("collection %s: subject ignored: %s", collection_id, error.reason)
        subject, subject_refusal = None, error
    try:
        dated, dated_refusal = parse_dated(frontmatter.get(DATED_KEY), schema, derived=derived), None
    except CollectionError as error:
        # As `subject`: a manifest that used the key before it meant a declaration stays readable, and only a
        # create or a revise refuses it.
        log.debug("collection %s: dated ignored: %s", collection_id, error.reason)
        dated, dated_refusal = None, error
    try:
        follow_up, follow_up_refusal = parse_follow_up(frontmatter.get(FOLLOW_UP_KEY), schema, derived=derived,
                                                       profile=profile), None
    except CollectionError as error:
        # As `dated`: a stored invalid declaration keeps the collection readable with no owner values, and a
        # reader that reports coverage names it; only a create or a revise refuses it.
        log.debug("collection %s: follow_up ignored: %s", collection_id, error.reason)
        follow_up, follow_up_refusal = None, error
    if derived and (found := declared_references(schema)):
        raise CollectionError(
            "INVALID_FIELD_REFERENCE",
            "a derived collection keeps its rows outside the store, so its fields cannot declare references",
            {"field": f"{found[0].location}.references", "received": "derived: true",
             "expected": "a collection whose rows live in the store", "example": "remove the references declaration"},
        )
    return CollectionManifest(
        collection_id=collection_id,
        title=title,
        semantic_profile=profile,
        collection_version=version,
        lifecycle=lifecycle,
        successor=successor,
        path=manifest_rel,
        manifest_version=manifest_version,
        storage=storage,
        schema=schema,
        audit_head=audit_head,
        manifest_stable_hash=manifest_stable_hash,
        templates=templates,
        views=views,
        normalized_views=normalized_views,
        view_diagnostics=view_diagnostics,
        sql_views=sql_views,
        governance=_freeze_mapping(frontmatter.get("governance", {}), "governance"),
        links=links,
        record_presentation=presentation,
        child_tables=child_tables,
        item_filename=item_filename,
        item_presentation=item_presentation,
        claims=claims,
        claim_match=claim_match,
        capture_method=capture_method,
        recurrence=(
            _freeze_mapping(raw_recurrence, "recurrence")
            if isinstance(raw_recurrence := frontmatter.get("recurrence"), Mapping)
            else raw_recurrence
        ),
        subject=subject,
        subject_refusal=subject_refusal,
        dated=dated,
        dated_refusal=dated_refusal,
        follow_up=follow_up,
        follow_up_refusal=follow_up_refusal,
        title_lookup=title_lookup,
        view_mode=view_mode,
        derived=derived,
        ignored_recipes=ignored_recipes,
        sensitivity=_parse_sensitivity(frontmatter.get("sensitivity")),
    )


def _parse_sensitivity(value: object) -> tuple[str, ...]:
    """`sensitivity: [class, ...]`: the shape only. The registry that holds the class keys checks them on create and revise."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise CollectionError(
            "INVALID_COLLECTION_MANIFEST", "sensitivity must be a list of class keys",
            {"field": "sensitivity", "received": value, "example": "sensitivity: [health]"},
        )
    return tuple(value)


def _parse_derived(value: object, view_mode: str) -> bool:
    """`derived: true` keeps a summary collection's rows outside the store, rebuilt from its imports."""
    if type(value) is not bool:
        raise CollectionError(
            "INVALID_DERIVED_COLLECTION", "derived must be true or false",
            {"field": "derived", "received": value, "allowed": [True, False], "example": "derived: true"},
        )
    if value and view_mode != "summary":
        raise CollectionError(
            "INVALID_DERIVED_COLLECTION", "a derived collection needs view_mode: summary",
            {"field": "derived", "received": value, "example": "view_mode: summary"},
        )
    return value


def _parse_view_mode(value: object, storage: StorageSpec, links: CollectionLinks) -> str:
    """`items` keeps a view per row; `summary` has no per-row view or recipe to render.

    A summary collection carries no planning join: each joined write would load
    every summary row to find its partners. Joins are designed after S1.
    """
    if value not in ("items", "summary"):
        raise CollectionError(
            "INVALID_VIEW_MODE", "view_mode must be items or summary",
            {"field": "view_mode", "received": value, "allowed": ["items", "summary"],
             "example": "view_mode: summary"},
        )
    if value == "items" and storage.strategy == SQLITE_STORAGE:
        raise CollectionError(
            "UNSUPPORTED_VIEW_MODE", "a sqlite collection has no item files, so its view mode is summary",
            {"field": "view_mode", "received": value, "allowed": ["summary"], "example": "view_mode: summary"},
        )
    if value == "summary" and not storage.item_rows:
        raise CollectionError(
            "UNSUPPORTED_VIEW_MODE", "summary view mode needs a sqlite or markdown-items collection",
            {"field": "view_mode", "received": value},
        )
    joined = next((index for index, plan in enumerate(links.plans) if plan.join), None)
    if value == "summary" and joined is not None:
        raise CollectionError(
            "UNSUPPORTED_VIEW_MODE", "a summary collection cannot carry a planning join",
            {"field": f"links.plans[{joined}].join", "received": value},
        )
    return value


def resolve_saved_view(
    manifest: CollectionManifest, name: str, *, readable: CollectionManifest | None = None
) -> SavedView:
    """Resolve one manifest view into the exact definition used for query provenance.

    A view's names are its author's, so it resolves against `manifest`. Pass `readable`, the
    manifest after the caller's field plan, exactly when that plan withholds a field; leave it
    None for a caller who reads every field whole. For a caller with `readable`, a view that names
    a part `readable` lacks, or a view that is invalid for its author, refuses exactly as an
    undeclared view does, so the reply never tells which withheld names exist.
    """
    if type(name) is not str or not name or len(name.encode("utf-8")) > _MAX_SAVED_VIEW_NAME_BYTES:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view name is invalid")
    for diagnostic in manifest.view_diagnostics:
        if diagnostic.location == f"views.{name}":
            # A reason is free text that can name any field of the view, and the view never parsed,
            # so its names cannot be checked against `readable`: only a caller who reads every field sees it.
            if readable is not None:
                raise saved_view_not_found()
            raise CollectionError(diagnostic.code, diagnostic.reason)
    definition = manifest.normalized_views.get(name)
    if definition is None:
        definition = manifest.views.get(name)
    if definition is None:
        raise saved_view_not_found()
    if not isinstance(definition, Mapping):  # Defensive: manifests normalize this on load.
        raise CollectionError("INVALID_SAVED_VIEW", "saved view definition is invalid")
    plain_definition = _plain_json_value(definition)
    assert isinstance(plain_definition, dict)
    normalized_definition = _normalize_saved_view_against(manifest, plain_definition)
    if readable is not None:
        try:
            _normalize_saved_view_against(readable, plain_definition)
        except CollectionError:
            # The view resolved against the whole manifest, so only a withheld name can fail here.
            raise saved_view_not_found() from None
    canonical = json.dumps(
        {
            "collection_id": manifest.collection_id,
            "manifest_path": manifest.path,
            "manifest_hash": manifest.manifest_version.hash,
            "name": name,
            "definition": normalized_definition,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return SavedView(
        name=name,
        definition=normalized_definition,
        identity=hashlib.sha256(canonical).hexdigest(),
    )


#: The refusal of `limit` beside a JSON view: only a SQL view run by name takes it.
JSON_VIEW_LIMIT = ("view excludes shaping fields: limit; a JSON view pages with continuation at the limit its own "
                   "query sets, and only a SQL view takes limit")


def saved_view_not_found() -> CollectionError:
    """The reply for a saved view the caller cannot read, the same as for one that does not exist."""
    return CollectionError("SAVED_VIEW_NOT_FOUND", "saved view was not found")


def _normalize_saved_view_against(
    manifest: CollectionManifest, definition: dict[str, Any]
) -> dict[str, Any]:
    """`definition` normalized against the fields, child tables and references `manifest` declares."""
    return _normalize_saved_view(
        definition,
        _saved_view_fields(
            manifest.schema,
            manifest.storage,
            manifest.semantic_profile,
        ),
        _saved_view_child_shapes(manifest.storage, manifest.child_tables),
        frozenset(declaration.dotted for declaration in declared_references(manifest.schema)),
    )


def _parse_saved_views(
    value: object,
    schema: ItemSchema,
    storage: StorageSpec,
    semantic_profile: str,
    planning_values: PlanningValues,
    child_tables: tuple[RecordPresentationTable, ...] = (),
) -> tuple[Mapping[str, Any], Mapping[str, Any], tuple[CollectionDiagnostic, ...], Mapping[str, Any]]:
    """The JSON views, their normalized forms and every view's diagnostics, then the SQL views.

    The limit on saved views counts both kinds, which share the `views` mapping and its names.
    """
    from .query_engine import sql_views as sql_view_forms

    views = _mapping(value, "views")
    if len(views) > _MAX_SAVED_VIEWS:
        raise CollectionError("INVALID_SAVED_VIEW", "too many saved views")
    fields = _saved_view_fields(schema, storage, semantic_profile)
    child_shapes = _saved_view_child_shapes(storage, child_tables)
    accepted: dict[str, Any] = {}
    normalized: dict[str, Any] = {}
    sql: dict[str, Any] = {}
    diagnostics: list[CollectionDiagnostic] = []
    for name, definition in views.items():
        location = f"views.{name}" if type(name) is str else "views"
        if sql_view_forms.is_sql_view(definition):
            try:
                parsed = sql_view_forms.parse(name, definition)
                if any(name.casefold() == other.casefold() for other in sql):
                    # SQL reads a name without its case, so two such views would be one relation.
                    raise CollectionError("INVALID_SAVED_VIEW",
                                          "another saved SQL view has this name in another case")
                sql[name] = parsed
            except CollectionError as error:
                diagnostics.append(CollectionDiagnostic(error.code, error.reason, location))
            continue
        try:
            if (
                type(name) is not str
                or not name
                or len(name.encode("utf-8")) > _MAX_SAVED_VIEW_NAME_BYTES
            ):
                raise CollectionError("INVALID_SAVED_VIEW", "saved view name is invalid")
            normalized_view = _freeze_mapping(
                _normalize_saved_view(definition, fields, child_shapes,
                                      frozenset(d.dotted for d in declared_references(schema)))
            )
            _validate_saved_view_literals(
                normalized_view, schema, semantic_profile, planning_values
            )
            accepted[name] = definition
            normalized[name] = normalized_view
        except CollectionError as error:
            diagnostics.append(CollectionDiagnostic(
                error.code, error.reason, location, error.details.get("reference", "")))
    return (
        _freeze_mapping(accepted, "views"),
        _freeze_mapping(normalized, "views"),
        tuple(diagnostics),
        MappingProxyType(sql),
    )


def _validate_saved_view_literals(
    definition: Mapping[str, Any],
    schema: ItemSchema,
    semantic_profile: str,
    planning_values: PlanningValues,
) -> None:
    query = definition.get("query")
    if not isinstance(query, Mapping):
        return
    filters = query.get("filters")
    if not isinstance(filters, list | tuple):
        return
    for predicate in filters:
        if not isinstance(predicate, Mapping):
            continue
        field_name = predicate.get("column")
        operator = predicate.get("op")
        if type(field_name) is not str or operator not in {"eq", "ne", "in", "nin"}:
            continue
        field = schema.fields.get(field_name)
        raw = predicate.get("value")
        candidates = raw if operator in {"in", "nin"} and isinstance(raw, list | tuple) else (raw,)
        if semantic_profile == "planning" and field_name == "horizon":
            valid = all(_registered_horizon(planning_values, item) for item in candidates)
            allowed = ""
        elif field is not None and field.enum:
            valid = all(item in field.enum for item in candidates)
            allowed = f"; allowed: {enum_listing(field.enum)}"
        else:
            continue
        if not valid:
            raise CollectionError(
                "INVALID_SAVED_VIEW",
                f"saved view {field_name} literal is outside the profile vocabulary{allowed}",
            )


def _registered_horizon(planning_values: PlanningValues, value: Any) -> bool:
    """A saved view may name any registered horizon, deprecated ones included."""
    try:
        return planning_values.find("horizon", value) is not None
    except Unavailable:
        return False


def _saved_view_fields(
    schema: ItemSchema,
    storage: StorageSpec,
    semantic_profile: str,
) -> set[str]:
    fields = set(schema.fields) | set(_SAVED_VIEW_SHARED_SYSTEM_FIELDS)
    fields.add(profile_for(semantic_profile).item_id_property)
    if storage.strategy != "markdown-log":
        return fields
    heading = storage.descriptor.get("item_heading")
    if isinstance(heading, Mapping):
        note = heading.get("note")
        if isinstance(note, Mapping) and type(note.get("field")) is str:
            fields.add(note["field"])
    return fields


def _saved_view_child_shapes(
    storage: StorageSpec, child_tables: tuple[RecordPresentationTable, ...]
) -> Mapping[str, frozenset[str]]:
    if storage.item_rows:
        return MappingProxyType(
            {table.field: frozenset(column.field for column in table.columns) for table in child_tables}
        )
    if storage.strategy == "markdown-log":
        children = storage.descriptor.get("child_rows")
        if (
            isinstance(children, Mapping)
            and type(children.get("container_field")) is str
            and isinstance(children.get("fields"), (list, tuple))
        ):
            return MappingProxyType(
                {
                    children["container_field"]: frozenset(
                        field for field in children["fields"] if type(field) is str
                    )
                }
            )
    return MappingProxyType({})


def _saved_view_child_fields(
    storage: StorageSpec, child_tables: tuple[RecordPresentationTable, ...]
) -> frozenset[str]:
    return frozenset(_saved_view_child_shapes(storage, child_tables))


def _saved_view_selected_fields(
    fields: set[str],
    child_shapes: Mapping[str, frozenset[str]],
    selected_child: str | None,
) -> set[str]:
    if selected_child is None:
        return set(fields)
    selected = child_shapes.get(selected_child)
    if selected is None:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view expand_child is invalid")
    all_child_columns = set().union(*child_shapes.values()) if child_shapes else set()
    return (
        set(fields) - all_child_columns - {selected_child}
        | set(selected)
        | {"parent_record_id", "child_field", "child_index"}
    )


def _v1_view_field_names(query: Mapping) -> tuple[set[str], list[str]]:
    """Every field name a version-1 view query uses: (names, related entries)."""

    def leaves(node):
        if isinstance(node, Mapping):
            if type(node.get("field")) is str:
                yield node["field"]
            for key in ("all", "any", "not"):
                yield from leaves(node.get(key))
        elif isinstance(node, (list, tuple)):
            for child in node:
                yield from leaves(child)

    names: set[str] = set()
    for item in query.get("select") or ():
        if type(item) is str:
            names.add(item)
    names.update(leaves(query.get("where")))
    for key in ("order_by", "group_by"):
        for item in query.get(key) or ():
            if isinstance(item, Mapping) and type(item.get("field")) is str:
                names.add(item["field"])
    aggregates = query.get("aggregates")
    if isinstance(aggregates, Mapping):
        for spec in aggregates.values():
            if not isinstance(spec, Mapping):
                continue
            if type(spec.get("field")) is str:
                names.add(spec["field"])
            names.update(leaves(spec.get("where")))
    related = []
    for entry in query.get("related") or ():
        if type(entry) is str:
            related.append(entry)
        elif isinstance(entry, Mapping) and type(entry.get("field")) is str:
            related.append(entry["field"])
    return names, related


def _validate_v1_related_entry(entry, position: int) -> None:
    """One ``related`` entry's shape: a string, a forward expansion or an inverse expansion.

    The declaration the entry names is not checked — it belongs to another collection's
    schema and surfaces as SAVED_VIEW_STALE at run time (D9).
    """
    at = f"related[{position}]"
    if type(entry) is str:
        return
    if not isinstance(entry, Mapping):
        raise CollectionError("INVALID_SAVED_VIEW", f"saved view {at} is invalid")
    keys = set(entry)
    forward = keys == {"field"} or keys == {"field", "limit"}
    inverse = keys == {"inverse"} or keys == {"inverse", "limit"}
    if not (forward or inverse):
        raise CollectionError("INVALID_SAVED_VIEW", f"saved view {at} is invalid")
    if "limit" in entry and (type(entry["limit"]) is not int
                             or not 1 <= entry["limit"] <= 50):
        raise CollectionError("INVALID_SAVED_VIEW", f"saved view {at} limit is invalid")
    if forward:
        if type(entry["field"]) is not str:
            raise CollectionError("INVALID_SAVED_VIEW", f"saved view {at} is invalid")
        return
    target = entry["inverse"]
    if (not isinstance(target, Mapping) or set(target) != {"collection", "field"}
            or type(target["collection"]) is not str or type(target["field"]) is not str):
        raise CollectionError("INVALID_SAVED_VIEW", f"saved view {at} is invalid")


def _normalize_saved_view_v1(
    raw_query: Mapping,
    fields: set[str],
    reference_names: frozenset,
) -> dict[str, Any]:
    """Structural check of a version-1 query view: shape, grammar keys and reference heads.

    Target-side fields are not checked — they belong to another collection's schema and
    surface as SAVED_VIEW_STALE at run time.
    """
    from .query_engine import validation  # it imports this module, so it loads here, not at the top

    try:
        encoded = json.dumps(raw_query, ensure_ascii=False, sort_keys=True).encode("utf-8")
    except (TypeError, ValueError):
        raise CollectionError(
            "INVALID_SAVED_VIEW", "saved view query is not JSON-encodable") from None
    if len(encoded) > _SAVED_VIEW_V1_MAX_BYTES:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view query exceeds 16 KiB")
    if raw_query.get("version") != 1:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view query version must be 1")
    if not _mapping_has_only_keys(raw_query, validation.VIEW_KEYS):
        raise CollectionError("INVALID_SAVED_VIEW", "saved view query has unknown fields")
    page = raw_query.get("page")
    if page is not None and (not isinstance(page, Mapping) or "after" in page):
        raise CollectionError("INVALID_SAVED_VIEW", "saved view query must not pin a page cursor")
    for position, entry in enumerate(raw_query.get("related") or ()):
        _validate_v1_related_entry(entry, position)
    names, related = _v1_view_field_names(raw_query)
    for name in sorted(names):
        if name in fields:
            continue
        if "." in name:
            head = name.split(".", 1)[0]
            if head in reference_names:
                continue
            raise CollectionError(
                "SAVED_VIEW_REFERENCE_UNDECLARED",
                f"saved view field '{name}' uses undeclared reference '{head}'",
                {"reference": head},
            )
        raise CollectionError(
            "INVALID_SAVED_VIEW", f"saved view field '{name}' is not declared")
    for entry in related:
        if entry not in reference_names:
            raise CollectionError(
                "SAVED_VIEW_REFERENCE_UNDECLARED",
                f"saved view related entry '{entry}' uses undeclared reference '{entry}'",
                {"reference": entry},
            )
    return {"query": json.loads(encoded)}


def _normalize_saved_view(
    value: object,
    fields: set[str],
    child_shapes: Mapping[str, frozenset[str]] = MappingProxyType({}),
    reference_names: frozenset = frozenset(),
) -> dict[str, Any]:
    if (
        not isinstance(value, Mapping)
        or not value
        or not _mapping_has_only_keys(value, {"query", "sort", "source_snapshot"})
    ):
        raise CollectionError("INVALID_SAVED_VIEW", "saved view definition is invalid")
    raw_query = value.get("query", {})
    if not isinstance(raw_query, Mapping):
        raise CollectionError("INVALID_SAVED_VIEW", "saved view query is invalid")
    if "version" in raw_query:
        # A version-1 view is its engine query verbatim; sort/source_snapshot stay out.
        if not _mapping_has_only_keys(value, {"query"}):
            raise CollectionError(
                "INVALID_SAVED_VIEW", "version-1 saved view takes only a query object")
        return _normalize_saved_view_v1(raw_query, fields, reference_names)
    if not _mapping_has_only_keys(raw_query, _SAVED_VIEW_QUERY_KEYS):
        raise CollectionError("INVALID_SAVED_VIEW", "saved view query has unknown fields")
    expand_children = raw_query.get("expand_children")
    if expand_children is not None and type(expand_children) is not bool:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view expand_children is invalid")
    expand_child = raw_query.get("expand_child")
    if expand_child is not None and (
        type(expand_child) is not str or expand_child not in child_shapes
    ):
        raise CollectionError("INVALID_SAVED_VIEW", "saved view expand_child is invalid")
    if expand_children is True and expand_child is not None:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view child selectors conflict")
    if expand_children is True and len(child_shapes) != 1:
        reason = (
            "saved view expand_children is ambiguous"
            if child_shapes
            else "saved view expand_children has no eligible child field"
        )
        raise CollectionError("INVALID_SAVED_VIEW", reason)
    selected_child = (
        expand_child
        if type(expand_child) is str
        else next(iter(child_shapes))
        if expand_children is True
        else None
    )
    fields = _saved_view_selected_fields(fields, child_shapes, selected_child)
    query: dict[str, Any] = {"filters": []}
    if "expand_children" in raw_query:
        query["expand_children"] = expand_children
    if type(expand_child) is str:
        query["expand_child"] = expand_child
    if "filters" in raw_query:
        query["filters"] = _normalize_saved_view_filters(raw_query["filters"], fields)
    if "columns" in raw_query:
        columns = raw_query["columns"]
        if (
            not isinstance(columns, list)
            or not columns
            or len(columns) > len(fields)
            or any(type(column) is not str or column not in fields for column in columns)
            or len(set(columns)) != len(columns)
        ):
            raise CollectionError("INVALID_SAVED_VIEW", "saved view columns are invalid")
        query["columns"] = list(columns)
    for key in ("sort_by", "date_column"):
        if key in raw_query:
            column = raw_query[key]
            if type(column) is not str or column not in fields:
                raise CollectionError("INVALID_SAVED_VIEW", f"saved view {key} is invalid")
            query[key] = column
    for key in ("date_from", "date_to"):
        if key in raw_query:
            bound = raw_query[key]
            if type(bound) is not str or not bound or len(bound.encode("utf-8")) > 128:
                raise CollectionError("INVALID_SAVED_VIEW", f"saved view {key} is invalid")
            query[key] = bound
    for key in ("descending",):
        if key in raw_query:
            if type(raw_query[key]) is not bool:
                raise CollectionError("INVALID_SAVED_VIEW", f"saved view {key} is invalid")
            query[key] = raw_query[key]
    if "aggregate" in raw_query:
        aggregate = _normalize_saved_view_aggregate(raw_query["aggregate"], fields)
        query["aggregate"] = aggregate
    if "limit" in raw_query:
        limit = raw_query["limit"]
        if type(limit) is not int or not 1 <= limit <= 1_000:
            raise CollectionError("INVALID_SAVED_VIEW", "saved view limit is invalid")
        query["limit"] = limit
    if "sort" in value:
        sort = value["sort"]
        if (
            not isinstance(sort, (list, tuple))
            or len(sort) != 2
            or type(sort[0]) is not str
            or sort[0] not in fields
            or type(sort[1]) is not str
            or sort[1] not in {"asc", "desc"}
            or "sort_by" in query
            or "descending" in query
        ):
            raise CollectionError("INVALID_SAVED_VIEW", "saved view sort is invalid")
        query["sort_by"] = sort[0]
        query["descending"] = sort[1] == "desc"
    if not query:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view requires query or sort")
    normalized: dict[str, Any] = {"query": query}
    if "source_snapshot" in value:
        snapshot = value["source_snapshot"]
        if type(snapshot) is not str or re.fullmatch(r"[0-9a-f]{64}", snapshot) is None:
            raise CollectionError("INVALID_SAVED_VIEW", "saved view source snapshot is invalid")
        normalized["source_snapshot"] = snapshot
    return normalized


def _normalize_saved_view_filters(value: object, fields: set[str]) -> list[dict[str, Any]]:
    if isinstance(value, Mapping):
        if not all(type(column) is str for column in value):
            raise CollectionError("INVALID_SAVED_VIEW", "saved view filters are invalid")
        raw_filters = [
            {"column": column, "op": "eq", "value": item} for column, item in sorted(value.items())
        ]
    elif isinstance(value, list):
        raw_filters = value
    else:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view filters are invalid")
    if len(raw_filters) > _MAX_SAVED_VIEW_FILTERS:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view has too many filters")
    filters: list[dict[str, Any]] = []
    for raw in raw_filters:
        if not isinstance(raw, Mapping) or not _mapping_has_only_keys(
            raw, {"column", "op", "value"}
        ):
            raise CollectionError("INVALID_SAVED_VIEW", "saved view filter is invalid")
        column = raw.get("column")
        operator = raw.get("op", query_compat.DEFAULT_OP)
        if (
            type(column) is not str
            or column not in fields
            or type(operator) is not str
            or operator not in _SAVED_VIEW_QUERY_OPS
        ):
            raise CollectionError("INVALID_SAVED_VIEW", "saved view filter is invalid")
        if operator not in {"exists", "missing"} and "value" not in raw:
            raise CollectionError("INVALID_SAVED_VIEW", "saved view filter value is required")
        if "value" in raw and not _is_json_value(raw["value"]):
            raise CollectionError("INVALID_SAVED_VIEW", "saved view filter value is invalid")
        normalized = {"column": column, "op": operator}
        if "value" in raw:
            normalized["value"] = raw["value"]
        filters.append(normalized)
    return filters


def _mapping_has_only_keys(value: Mapping[Any, Any], allowed: set[str] | frozenset[str]) -> bool:
    return all(type(key) is str and key in allowed for key in value)


def _normalize_saved_view_aggregate(value: object, fields: set[str]) -> str:
    if type(value) is not str:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view aggregate is invalid")
    aggregate = value.strip()
    if aggregate in {"count", "profile"}:
        return aggregate
    function, separator, column = aggregate.partition(":")
    if not separator or function not in _SAVED_VIEW_AGGREGATES or column not in fields:
        raise CollectionError("INVALID_SAVED_VIEW", "saved view aggregate is invalid")
    return f"{function}:{column}"


def _require_records_reader_version(frontmatter: Mapping[str, Any], reader_version: int) -> None:
    if type(reader_version) is not int or reader_version < 1:
        raise CollectionError(
            "RECORDS_READER_VERSION_UNSUPPORTED", "Records reader version is unsupported"
        )
    audit = frontmatter.get("record_audit")
    if (
        isinstance(audit, Mapping)
        and type(audit.get("version")) is int
        and audit["version"] > reader_version
    ):
        raise CollectionError(
            "RECORDS_READER_VERSION_UNSUPPORTED", "Records reader version is unsupported"
        )


def plan_audit_head(frontmatter: Mapping[str, Any]) -> str | None:
    """Validate the optional Planning manifest audit mapping and return its head."""
    return _audit_head(frontmatter, "plan_audit")


_AUDIT_HEAD_LENGTH = 24
_AUDIT_HEAD_PATTERN = re.compile(r"[0-9a-f]{24}")


def _audit_head(frontmatter: Mapping[str, Any], name: str) -> str | None:
    code = "INVALID_RECORD_AUDIT" if name == "record_audit" else "INVALID_COLLECTION_AUDIT"
    audit = frontmatter.get(name)
    if audit is None:
        return None
    if not isinstance(audit, Mapping) or set(audit) != {"version", "head"}:
        raise CollectionError(code, "collection audit state is invalid")
    head = audit.get("head")
    if type(head) is int:
        # Recover a head written before it was quoted. The id is 24 characters
        # of uuid4 hex, so about one in 79,000 contains no letter and YAML typed
        # the bare scalar as an integer -- and the collection has been unreadable
        # ever since, because the check below requires a str (#549). The width is
        # fixed at 24, so zero-padding restores the original exactly.
        #
        # Not recoverable: an id that began with 0 and used only digits 0-7 was
        # read as octal, and its decimal rendering is a different string. That is
        # far rarer still, and it keeps failing here rather than loading a head
        # that was never written.
        head = str(head).zfill(_AUDIT_HEAD_LENGTH)
    supported_versions = {1, 2}
    if (
        type(audit.get("version")) is not int
        or audit["version"] not in supported_versions
        or not isinstance(head, str)
    ):
        raise CollectionError(code, "collection audit state is invalid")
    if _AUDIT_HEAD_PATTERN.fullmatch(head) is None:
        raise CollectionError(code, "collection audit head is invalid")
    return head


def _profile_owned_audit_name(text: str) -> str | None:
    """Find the declared profile without constructing YAML audit mappings."""
    text = text.removeprefix("\ufeff")
    opening = re.match(r"\A---\r?\n", text)
    if opening is None:
        return None
    closing = re.search(r"(?m)^---\r?$", text[opening.end() :])
    if closing is None:
        return None
    try:
        document = vault.yaml.compose(text[opening.end() : opening.end() + closing.start()])
    except vault.yaml.YAMLError:
        return None
    if not isinstance(document, vault.yaml.nodes.MappingNode):
        return None
    for key, value in document.value:
        if (
            isinstance(key, vault.yaml.nodes.ScalarNode)
            and key.value == "semantic_profile"
            and isinstance(value, vault.yaml.nodes.ScalarNode)
        ):
            if value.value == "records":
                return "record_audit"
            if value.value == "planning":
                return "plan_audit"
    return None


def _validate_audit_source(
    text: str, expected_name: str | None = None
) -> vault.yaml.nodes.MappingNode | None:
    """Validate profile audit mappings without assuming Records semantics."""
    text = text.removeprefix("\ufeff")
    opening = re.match(r"\A---\r?\n", text)
    if opening is None:
        return None
    closing = re.search(r"(?m)^---\r?$", text[opening.end() :])
    if closing is None:
        return None
    try:
        document = vault.yaml.compose(text[opening.end() : opening.end() + closing.start()])
    except vault.yaml.YAMLError as error:
        raise CollectionError(
            "INVALID_COLLECTION_MANIFEST", "manifest requires valid frontmatter"
        ) from error
    if not isinstance(document, vault.yaml.nodes.MappingNode):
        return None
    names = (expected_name,) if expected_name is not None else ("record_audit", "plan_audit")
    result = None
    for name in names:
        node = _validate_audit_document(document, name)
        if node is not None:
            result = node
    return result


def _validate_audit_document(
    document: vault.yaml.nodes.MappingNode, name: str
) -> vault.yaml.nodes.MappingNode | None:
    code = "INVALID_RECORD_AUDIT" if name == "record_audit" else "INVALID_COLLECTION_AUDIT"
    matches = [
        value
        for key, value in document.value
        if isinstance(key, vault.yaml.nodes.ScalarNode) and key.value == name
    ]
    if len(matches) > 1:
        raise CollectionError(code, "collection audit state is duplicated")
    if not matches:
        return None
    audit = matches[0]
    if not isinstance(audit, vault.yaml.nodes.MappingNode):
        raise CollectionError(code, "collection audit state is invalid")
    keys = [
        key.value for key, _value in audit.value if isinstance(key, vault.yaml.nodes.ScalarNode)
    ]
    if len(keys) != 2 or set(keys) != {"version", "head"}:
        raise CollectionError(code, "collection audit state is invalid")
    return audit


def _manifest_stable_hash(text: str) -> str:
    """Hash manifest bytes with only its optional audit mapping removed."""
    opening = re.match(r"\A---\r?\n", text)
    if opening is None:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    closing = re.search(r"(?m)^---\r?$", text[opening.end() :])
    if closing is None:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    start = opening.end()
    end = start + closing.start()
    frontmatter = text[start:end]
    try:
        document = vault.yaml.compose(frontmatter)
    except vault.yaml.YAMLError:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    if not isinstance(document, vault.yaml.nodes.MappingNode):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    profile = next(
        (
            value.value
            for key, value in document.value
            if isinstance(key, vault.yaml.nodes.ScalarNode)
            and key.value == "semantic_profile"
            and isinstance(value, vault.yaml.nodes.ScalarNode)
        ),
        None,
    )
    audit_name = "plan_audit" if profile == "planning" else "record_audit"
    matches = [
        (key, value)
        for key, value in document.value
        if isinstance(key, vault.yaml.nodes.ScalarNode) and key.value == audit_name
    ]
    if len(matches) != 1:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    key, value = matches[0]
    remove_end = value.end_mark.index
    if frontmatter[remove_end : remove_end + 2] == "\r\n":
        remove_end += 2
    elif frontmatter[remove_end : remove_end + 1] == "\n":
        remove_end += 1
    stable = (
        text[:start] + frontmatter[: key.start_mark.index] + frontmatter[remove_end:] + text[end:]
    )
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def _parse_storage(root: Path, manifest_rel: str, value: object, managed: Managed) -> StorageSpec:
    storage = _mapping(value, "storage")
    strategy = _nonempty_string(storage.get("strategy"), "storage.strategy")
    if strategy not in SUPPORTED_STORAGE:
        raise CollectionError(
            "UNSUPPORTED_STORAGE_STRATEGY",
            "storage strategy is not supported",
            {
                "field": "storage.strategy",
                "received": strategy,
                "allowed": sorted(SUPPORTED_STORAGE),
                "example": "strategy: markdown-items",
            },
        )
    format_version = storage.get("format_version")
    if format_version != STORAGE_FORMAT_VERSION:
        raise CollectionError(
            "UNSUPPORTED_STORAGE_FORMAT_VERSION",
            "storage format version is not supported",
            {
                "field": "storage.format_version",
                "received": format_version,
                "allowed": [STORAGE_FORMAT_VERSION],
                "example": f"format_version: {STORAGE_FORMAT_VERSION}",
            },
        )
    source = _vault_relative_path(root, manifest_rel, storage.get("source"), STORAGE_SOURCE_FIELD, managed, in_layer=True)
    descriptor = {
        key: value
        for key, value in storage.items()
        if key not in {"strategy", "source", "format_version"}
    }
    return StorageSpec(strategy, source, format_version, _freeze_mapping(descriptor))


def _parse_schema(version: int, value: object) -> ItemSchema:
    schema = _mapping(value, "item_schema")
    raw_fields = _mapping(schema.get("fields"), "item_schema.fields")
    if not raw_fields or len(raw_fields) > _MAX_SCHEMA_FIELDS:
        raise CollectionError("INVALID_ITEM_SCHEMA", "item schema has an invalid field count")
    fields: dict[str, FieldSpec] = {}
    for name, raw_spec in raw_fields.items():
        if type(name) is not str or not name or len(name.encode("utf-8")) > 128:
            raise CollectionError(
                "INVALID_ITEM_SCHEMA", "item schema contains an invalid field name"
            )
        fields[name] = _parse_field_spec(raw_spec, 0, f"item_schema.fields.{name}")
        _require_reference_positions(name, fields[name])
    def validate_dependencies(spec):
        if any(name not in fields for name in spec.depends_on):
            raise CollectionError("INVALID_ITEM_SCHEMA", "field dependencies must name declared fields")
        for child in spec.properties.values():
            validate_dependencies(child)
        if spec.items is not None:
            validate_dependencies(spec.items)

    for spec in fields.values():
        validate_dependencies(spec)
        if spec.offset is not None and getattr(fields.get(spec.offset), "type", None) != "string":
            raise CollectionError("INVALID_ITEM_SCHEMA", "a datetime offset must name a declared string field")
    natural_raw = schema.get("natural_key", ())
    if not isinstance(natural_raw, list) or not natural_raw:
        raise CollectionError("INVALID_NATURAL_KEY", "item schema requires a natural_key list")
    natural_key = tuple(natural_raw)
    if len(natural_key) > 16 or any(name not in fields for name in natural_key):
        raise CollectionError("INVALID_NATURAL_KEY", "natural key must name declared fields")
    if any(fields[name].retired for name in natural_key):
        raise CollectionError("INVALID_NATURAL_KEY", "a natural key field cannot be retired: it identifies every row")
    return ItemSchema(version, MappingProxyType(fields), natural_key)


def _parse_item_filename(
    value: object,
    profile: str,
    storage: StorageSpec,
    schema: ItemSchema,
) -> ItemFilename | None:
    if value is None:
        return None
    if storage.strategy != "markdown-items":
        raise CollectionError(
            "INVALID_ITEM_FILENAME",
            "item_filename is available only to markdown-items collections",
        )
    raw = _mapping(value, "item_filename")
    if set(raw) != {"version", "fields"} or raw.get("version") != 1:
        raise CollectionError("INVALID_ITEM_FILENAME", "item_filename shape is invalid")
    fields = raw.get("fields")
    if (
        not isinstance(fields, list)
        or not fields
        or len(fields) > _MAX_ITEM_FILENAME_FIELDS
        or any(type(name) is not str or not name or name not in schema.fields for name in fields)
        or len(set(fields)) != len(fields)
    ):
        raise CollectionError("INVALID_ITEM_FILENAME", "item_filename fields are invalid")
    names = tuple(fields)
    if any(schema.fields[name].type not in _PRESENTATION_SCALAR_TYPES - {"link"} for name in names):
        raise CollectionError(
            "INVALID_ITEM_FILENAME", "item_filename fields must be portable scalar values"
        )
    if set(names) & _MUTABLE_FILENAME_FIELDS:
        raise CollectionError(
            "INVALID_ITEM_FILENAME", "item_filename cannot use mutable workflow fields"
        )
    if profile == "planning":
        if names != ("title",) or "title" not in schema.natural_key:
            raise CollectionError(
                "INVALID_ITEM_FILENAME", "Planning item_filename must use only title"
            )
    elif any(name not in schema.natural_key for name in names):
        raise CollectionError(
            "INVALID_ITEM_FILENAME", "item_filename fields must belong to the natural key"
        )
    return ItemFilename(1, names)


def _parse_title_lookup(frontmatter: Mapping[str, Any], profile: str, storage: StorageSpec,
                        schema: ItemSchema, *, derived: bool) -> TitleLookup | None:
    from .query_engine.indexes import IndexDeclarationError, normalize_indexes
    from .query_engine.ir import ITEM_KEY_FIELD

    value = frontmatter.get("title_lookup")
    if value is None:
        return None
    if profile != "records" or storage.strategy != SQLITE_STORAGE or derived:
        raise CollectionError(
            "INVALID_TITLE_LOOKUP", "Remove title_lookup unless this is a native Records collection with stored rows."
        )
    if not isinstance(value, Mapping) or value.keys() - _TITLE_LOOKUP_KEYS:
        raise CollectionError("INVALID_TITLE_LOOKUP", "Set title_lookup to a mapping with field and optional details.")
    name = value.get("field")
    if name == ITEM_KEY_FIELD:
        raise CollectionError("INVALID_TITLE_LOOKUP", f"Choose a title field other than {ITEM_KEY_FIELD}, which names row identity.")
    if type(name) is not str or name not in schema.fields or schema.fields[name].type != "string":
        raise CollectionError("INVALID_TITLE_LOOKUP", "Set title_lookup.field to a declared string field.")
    details = value.get("details", [])
    if isinstance(details, list) and ITEM_KEY_FIELD in details:
        raise CollectionError("INVALID_TITLE_LOOKUP", f"Remove {ITEM_KEY_FIELD} from title_lookup.details.")
    if (not isinstance(details, list) or len(details) > _MAX_TITLE_LOOKUP_DETAILS
            or any(type(detail) is not str or detail == name or detail not in schema.fields
                   or schema.fields[detail].type not in _NON_LINK_SCALAR_TYPES
                   or schema.fields[detail].references is not None for detail in details)
            or len(set(details)) != len(details)):
        raise CollectionError(
            "INVALID_TITLE_LOOKUP",
            f"Set title_lookup.details to at most {_MAX_TITLE_LOOKUP_DETAILS} distinct non-link scalar fields "
            "other than the title field.",
        )
    if schema.fields[name].references is not None:
        raise CollectionError("INVALID_TITLE_LOOKUP", "Set title_lookup.field to a string field without a row reference.")
    try:
        indexes = normalize_indexes(frontmatter["item_schema"]["fields"], frontmatter.get("indexes", {}))
    except IndexDeclarationError as error:
        raise CollectionError(error.code, f"{error.reason} at {error.at}") from error
    indexed = any(len(index.keys) == 1 and index.keys[0].field == name for index in indexes)
    return TitleLookup(name, tuple(details), indexed)


def _parse_item_presentation(
    value: object,
    storage: StorageSpec,
    schema: ItemSchema,
) -> ItemPresentation | None:
    if value is None:
        return None
    if storage.strategy != "markdown-items":
        raise CollectionError(
            "INVALID_ITEM_PRESENTATION",
            "item_presentation is available only to markdown-items collections",
        )
    raw = _mapping(value, "item_presentation")
    if set(raw) - {"version", "title", "summary", "long_text", "relationships"}:
        raise CollectionError("INVALID_ITEM_PRESENTATION", "item_presentation has unknown fields")
    if raw.get("version") != 1 or "title" not in raw:
        raise CollectionError("INVALID_ITEM_PRESENTATION", "item_presentation shape is invalid")
    title = _item_presentation_descriptor(raw.get("title"), schema, "title", {"string"})
    used = {title.field}
    summary = _item_presentation_descriptors(
        raw.get("summary", []), schema, "summary", _PRESENTATION_SCALAR_TYPES, used
    )
    long_text = _item_presentation_descriptors(
        raw.get("long_text", []), schema, "long_text", {"string"}, used
    )
    relationships = _item_presentation_descriptors(
        raw.get("relationships", []), schema, "relationships", {"link"}, used
    )
    return ItemPresentation(1, title, summary, long_text, relationships)


def _item_presentation_descriptors(
    value: object,
    schema: ItemSchema,
    section: str,
    allowed_types: Iterable[str],
    used: set[str],
) -> tuple[ItemPresentationField, ...]:
    if not isinstance(value, list) or len(value) > _MAX_ITEM_PRESENTATION_FIELDS:
        raise CollectionError(
            "INVALID_ITEM_PRESENTATION", f"item_presentation {section} is invalid"
        )
    result: list[ItemPresentationField] = []
    allowed = set(allowed_types)
    for raw in value:
        descriptor = _item_presentation_descriptor(raw, schema, section, allowed)
        if descriptor.field in used:
            raise CollectionError(
                "INVALID_ITEM_PRESENTATION",
                f"item_presentation field is duplicated: {descriptor.field}",
            )
        used.add(descriptor.field)
        result.append(descriptor)
    return tuple(result)


def _item_presentation_descriptor(
    value: object,
    schema: ItemSchema,
    section: str,
    allowed_types: Iterable[str],
) -> ItemPresentationField:
    if type(value) is str:
        name, label = value, None
    else:
        descriptor = _mapping(value, f"item_presentation {section} descriptor")
        if set(descriptor) - {"field", "label"}:
            raise CollectionError(
                "INVALID_ITEM_PRESENTATION",
                f"item_presentation {section} has unknown fields",
            )
        name = descriptor.get("field")
        label = _presentation_label_for_item(descriptor.get("label"))
    if type(name) is not str or not name or name not in schema.fields:
        raise CollectionError(
            "INVALID_ITEM_PRESENTATION",
            f"item_presentation {section} must name a declared field",
        )
    if schema.fields[name].type not in set(allowed_types):
        raise CollectionError(
            "INVALID_ITEM_PRESENTATION",
            f"item_presentation {section} field has an incompatible type",
        )
    return ItemPresentationField(name, label)


def _presentation_label_for_item(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or not value.strip() or len(value.encode("utf-8")) > 256:
        raise CollectionError("INVALID_ITEM_PRESENTATION", "item_presentation label is invalid")
    return value


def _parse_record_presentation(
    value: object, profile: str, storage: StorageSpec, schema: ItemSchema
) -> RecordPresentation | None:
    """Parse the small derived-body contract without widening item authority."""
    if value is None:
        return None
    if profile != "records" or not storage.item_rows:
        raise CollectionError(
            "INVALID_RECORD_PRESENTATION",
            "record_presentation is available only to Records with markdown-items or sqlite storage",
        )
    raw = _mapping(value, "record_presentation")
    if set(raw) - {"version", "summary", "tables", "notes", "details"}:
        raise CollectionError(
            "INVALID_RECORD_PRESENTATION", "record_presentation has unknown fields"
        )
    if raw.get("version") != 1:
        raise CollectionError(
            "INVALID_RECORD_PRESENTATION", "record_presentation version is unsupported"
        )
    summary = _parse_presentation_descriptors(raw.get("summary", []), schema, "summary")
    notes = _parse_presentation_descriptors(raw.get("notes", []), schema, "notes")
    details = _parse_presentation_descriptors(raw.get("details", []), schema, "details")
    tables_raw = raw.get("tables", [])
    if not isinstance(tables_raw, list) or len(tables_raw) > _MAX_RECORD_PRESENTATION_TABLES:
        raise CollectionError("INVALID_RECORD_PRESENTATION", "presentation tables are invalid")
    tables: list[RecordPresentationTable] = []
    names: set[str] = set()
    for table_raw in tables_raw:
        table = _mapping(table_raw, "presentation table")
        if set(table) - {"field", "label", "columns"}:
            raise CollectionError(
                "INVALID_RECORD_PRESENTATION", "presentation table has unknown fields"
            )
        field = _presentation_field(table.get("field"), schema, "table field")
        if field in names:
            raise CollectionError(
                "INVALID_RECORD_PRESENTATION", "presentation table field is duplicated"
            )
        names.add(field)
        spec = schema.fields[field]
        if spec.type != "array" or spec.items is None or spec.items.type != "object":
            raise CollectionError(
                "INVALID_RECORD_PRESENTATION", "presentation table must name an array of objects"
            )
        label = _presentation_label(table.get("label"))
        columns_raw = table.get("columns")
        if (
            not isinstance(columns_raw, list)
            or not columns_raw
            or len(columns_raw) > _MAX_RECORD_PRESENTATION_COLUMNS
        ):
            raise CollectionError(
                "INVALID_RECORD_PRESENTATION", "presentation table columns are invalid"
            )
        columns: list[RecordPresentationColumn] = []
        column_names: set[str] = set()
        for column_raw in columns_raw:
            column = _mapping(column_raw, "presentation column")
            if set(column) - {"field", "label", "type", "link_kind"}:
                raise CollectionError(
                    "INVALID_RECORD_PRESENTATION", "presentation column has unknown fields"
                )
            name = _nonempty_string(column.get("field"), "presentation column field")
            if len(name.encode("utf-8")) > 128 or name in column_names:
                raise CollectionError(
                    "INVALID_RECORD_PRESENTATION", "presentation column field is invalid"
                )
            if name in _PRESENTATION_SYNTHESIZED_FIELDS:
                raise CollectionError(
                    "INVALID_RECORD_PRESENTATION",
                    "presentation column collides with a system field",
                )
            column_names.add(name)
            kind = column.get("type")
            if type(kind) is not str or kind not in _PRESENTATION_SCALAR_TYPES - {"enum"}:
                raise CollectionError(
                    "INVALID_RECORD_PRESENTATION", "presentation column type is invalid"
                )
            link_kind = column.get("link_kind")
            if kind == "link":
                if (
                    type(link_kind) is not str
                    or not link_kind
                    or len(link_kind.encode("utf-8")) > 128
                ):
                    raise CollectionError(
                        "INVALID_RECORD_PRESENTATION", "presentation link kind is invalid"
                    )
            elif link_kind is not None:
                raise CollectionError(
                    "INVALID_RECORD_PRESENTATION", "only link columns may declare link_kind"
                )
            columns.append(
                RecordPresentationColumn(
                    name, kind, _presentation_label(column.get("label")), link_kind
                )
            )
        tables.append(RecordPresentationTable(field, label, tuple(columns)))
    if not tables:
        raise CollectionError("INVALID_RECORD_PRESENTATION", "presentation requires a table")
    return RecordPresentation(1, summary, tuple(tables), notes, details)


def _presentation_field(value: object, schema: ItemSchema, name: str) -> str:
    field = _nonempty_string(value, name)
    if field not in schema.fields:
        raise CollectionError(
            "INVALID_RECORD_PRESENTATION", f"presentation {name} must name an item field"
        )
    return field


def _presentation_label(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or not value.strip() or len(value.encode("utf-8")) > 256:
        raise CollectionError("INVALID_RECORD_PRESENTATION", "presentation label is invalid")
    return value


def _parse_presentation_descriptors(
    value: object, schema: ItemSchema, name: str
) -> tuple[tuple[str, str | None], ...]:
    if not isinstance(value, list) or len(value) > _MAX_RECORD_PRESENTATION_FIELDS:
        raise CollectionError("INVALID_RECORD_PRESENTATION", f"presentation {name} is invalid")
    result: list[tuple[str, str | None]] = []
    fields: set[str] = set()
    for raw in value:
        if type(raw) is str:
            field, label = _presentation_field(raw, schema, name), None
        else:
            descriptor = _mapping(raw, f"presentation {name} descriptor")
            if set(descriptor) - {"field", "label"}:
                raise CollectionError(
                    "INVALID_RECORD_PRESENTATION", f"presentation {name} has unknown fields"
                )
            field, label = (
                _presentation_field(descriptor.get("field"), schema, name),
                _presentation_label(descriptor.get("label")),
            )
        if field in fields:
            raise CollectionError(
                "INVALID_RECORD_PRESENTATION", f"presentation {name} field is duplicated"
            )
        if schema.fields[field].type not in _PRESENTATION_SCALAR_TYPES:
            raise CollectionError(
                "INVALID_RECORD_PRESENTATION",
                f"presentation {name} must name a scalar-compatible item field",
            )
        fields.add(field)
        result.append((field, label))
    return tuple(result)


def _parse_field_spec(value: object, depth: int = 0, at: str = "item_schema.fields.*") -> FieldSpec:
    if depth > _MAX_SCHEMA_DEPTH:
        raise CollectionError("INVALID_ITEM_SCHEMA", "item schema nesting is too deep")
    raw = _mapping(value, "item_schema field")
    kind = _nonempty_string(raw.get("type"), "item_schema field type")
    if kind not in _SUPPORTED_FIELD_TYPES:
        raise CollectionError(
            "UNSUPPORTED_FIELD_TYPE",
            "item schema field type is not supported",
            {
                "field": "item_schema.fields.*.type",
                "received": kind,
                "allowed": sorted(_SUPPORTED_FIELD_TYPES),
                "example": "type: string",
            },
        )
    required = raw.get("required", False)
    if type(required) is not bool:
        raise CollectionError("INVALID_ITEM_SCHEMA", "required must be boolean")
    retired = raw.get("retired", False)
    if type(retired) is not bool or (retired and (depth or required)):
        # A retired field is a whole top-level field that no write must supply, so it is never a required one.
        raise CollectionError("INVALID_ITEM_SCHEMA", "retired must be boolean, on an optional top-level field")
    enum_raw = raw.get("enum", [])
    if enum_raw is None:
        enum_raw = []
    if not isinstance(enum_raw, list) or len(enum_raw) > 64:
        raise CollectionError("INVALID_ITEM_SCHEMA", "enum values must be bounded")
    enum = tuple(enum_raw)
    if any(type(value) not in {str, int, float, bool} for value in enum):
        raise CollectionError("INVALID_ITEM_SCHEMA", "enum values must be scalar")
    if kind == "enum" and not enum:
        raise CollectionError("INVALID_ITEM_SCHEMA", "enum fields require values")
    if kind != "enum" and enum:
        raise CollectionError("INVALID_ITEM_SCHEMA", "only enum fields may declare values")
    items = _parse_field_spec(raw["items"], depth + 1, f"{at}.items") if "items" in raw else None
    if kind == "array" and items is None:
        raise CollectionError("INVALID_ITEM_SCHEMA", "array field requires an items schema")
    units_raw = raw.get("units", [])
    if units_raw is None:
        units_raw = []
    if not isinstance(units_raw, list) or any(type(unit) is not str for unit in units_raw):
        raise CollectionError("INVALID_ITEM_SCHEMA", "units must be a string list")
    link_kind = raw.get("link_kind")
    if link_kind is not None and type(link_kind) is not str:
        raise CollectionError("INVALID_ITEM_SCHEMA", "link_kind must be a string")
    relation = raw.get("relation")
    if relation is not None and (kind != "link" or type(relation) is not str or not relation.strip()):
        from . import relation_registry
        from .collection_store import link_declarations

        # The parser has no vault, so its example names a shipped relation; create and revise check the overlay.
        admissible = link_declarations.admissible_relations(relation_registry.core_registry())
        raise CollectionError(
            "INVALID_ITEM_SCHEMA",
            "relation is a non-empty registry relation key, and only a link field declares it",
            {"field": f"{at}.relation", "received": relation if kind == "link" else f"a {kind} field",
             "expected": "a link field with relation: <registry relation key>",
             "example": link_declarations.example(at.rsplit(".", 1)[-1], admissible)},
        )
    offset = raw.get("offset")
    if offset is not None and (kind != "datetime" or depth or type(offset) is not str):
        raise CollectionError("INVALID_ITEM_SCHEMA", "offset names a top-level datetime field's offset field")
    classification = raw.get("classification")
    # Location is the fixed S1 field-protection class, not an inferred customer vocabulary.
    if classification not in (None, "location"):
        raise CollectionError("INVALID_ITEM_SCHEMA", "unsupported field classification")
    properties = raw.get("properties", {})
    if not isinstance(properties, dict) or (properties and kind != "object") or len(properties) > _MAX_SCHEMA_FIELDS:
        raise CollectionError("INVALID_ITEM_SCHEMA", "properties must declare bounded object fields")
    if any(not isinstance(name, str) or not name or len(name.encode()) > 128 for name in properties):
        raise CollectionError("INVALID_ITEM_SCHEMA", "invalid object property")
    unit = raw.get("unit")
    if unit is not None and (type(unit) is not str or not unit.strip() or depth or kind not in UNIT_FIELD_TYPES):
        raise CollectionError(
            "INVALID_ITEM_SCHEMA",
            "unit is a measurement-units registry key, and only a top-level number or integer field declares it",
            {"field": f"{at}.unit", "received": unit if not depth and kind in UNIT_FIELD_TYPES else f"a {kind} field",
             "expected": "a top-level number or integer field with unit: <measurement-units key>",
             "example": "mass: {type: number, unit: gram}"},
        )
    dependencies = raw.get("depends_on", [])
    if not isinstance(dependencies, list) or len(dependencies) > _MAX_SCHEMA_FIELDS or any(not isinstance(name, str) or not name for name in dependencies):
        raise CollectionError("INVALID_ITEM_SCHEMA", "depends_on must name declared fields")
    return FieldSpec(kind, required, enum, items, tuple(units_raw), link_kind, relation, offset, classification,
                     MappingProxyType({name: _parse_field_spec(spec, depth + 1, f"{at}.properties.{name}")
                                       for name, spec in properties.items()}),
                     tuple(dependencies), references=_parse_field_reference(raw.get("references"), at), unit=unit,
                     # Free text that field declarations have always accepted unread; a non-string stays unread.
                     description=description if type(description := raw.get("description")) is str else None,
                     retired=retired)


def _parse_successor(value: object) -> str | None:
    """Read `successor`: the evermatter_id of the collection a merge moved this one's rows into, or None when it names none."""
    if value is None:
        return None
    target = memory_refs.normalize_id(value) if type(value) is str else None
    if target is None:
        raise CollectionError(
            "INVALID_COLLECTION_MANIFEST",
            "successor must be the evermatter_id of another collection",
            {"field": "successor", "received": value, "expected": "UUID string",
             "example": "successor: 15dd81cd-9ae2-488c-bd9e-14771d86343e"},
        )
    return target


def parse_field_spec(value: Mapping[str, Any]) -> FieldSpec:
    """One top-level field's declaration, checked as the manifest that holds it is parsed."""
    return _parse_field_spec(value)


def _parse_field_reference(value: object, at: str) -> FieldReference | None:
    """Read ``references: {collection: <id>, key: {...}}``; the target is named by its stable id, never by a path.

    ``key`` only has its shape fixed here, so a stored manifest stays readable whatever its target holds;
    create and revise check it against the target.
    """
    if value is None:
        return None
    target = None
    key: tuple[tuple[str, str], ...] | None = ()
    if isinstance(value, Mapping) and "collection" in value and set(value) <= {"collection", "key"}:
        if type(value["collection"]) is str:
            target = memory_refs.parse_memory_ref(value["collection"]) or memory_refs.normalize_id(value["collection"])
        if "key" in value:
            raw = value["key"]
            key = tuple(sorted(raw.items())) if isinstance(raw, Mapping) and raw and all(
                type(name) is str and name and type(source) is str and source
                for name, source in raw.items()) else None
    if target is None or key is None:
        raise CollectionError(
            "INVALID_FIELD_REFERENCE",
            "references must be a mapping with the key collection, holding the target collection's evermatter_id, "
            "and optionally the key key, mapping each key field of the target to a field of this collection",
            {
                "field": f"{at}.references",
                "received": value,
                "expected": "{collection: <evermatter_id of the target collection>} or, for a target whose natural "
                            "key has several fields, {collection: <evermatter_id>, key: {<target key field>: <field>}}",
                "example": "references: {collection: 15dd81cd-9ae2-488c-bd9e-14771d86343e}",
            },
        )
    return FieldReference(target, key)


#: The field types whose values are numbers, the only ones a measurement unit applies to.
# nosemgrep: ep-word-set -- the manifest schema's closed field types fix which fields hold numbers
UNIT_FIELD_TYPES = frozenset({"number", "integer"})

#: The natural-key field types whose values one text value can match, which fixes what a reference may target.
# nosemgrep: ep-word-set -- the manifest schema's closed field types fix which natural keys one text value can match
REFERENCE_KEY_TYPES = ("string", "date", "datetime")


def _reference_slots(name: str, spec: FieldSpec) -> Iterable[tuple[tuple[str, ...], FieldSpec, bool]]:
    """Where one top-level field may declare a reference: ``(path, the spec that carries it, many)``.

    The slots are a closed set of shapes: a string, an array of strings (declared on the array),
    and a string property of the objects in an array.
    """
    if spec.type == "string":
        yield (name,), spec, False
    elif spec.type == "array" and spec.items is not None:
        if spec.items.type == "string":
            yield (name,), spec, True
        elif spec.items.type == "object":
            for member, child in spec.items.properties.items():
                if child.type == "string":
                    yield (name, member), child, True


def declared_references(schema: ItemSchema) -> tuple[ReferenceDeclaration, ...]:
    """Every reference a schema declares, in field order."""
    return tuple(
        ReferenceDeclaration(path, carrier.references.collection, many, tuple(
            KeyPart(target, source, schema.fields[source].type if source in schema.fields else None)
            for target, source in carrier.references.key))
        for name, spec in schema.fields.items()
        for path, carrier, many in _reference_slots(name, spec)
        if carrier.references is not None
    )


def _link_spec(spec: FieldSpec) -> FieldSpec | None:
    """The spec that makes this field a link: itself, or the items of an array of links, however nested."""
    if spec.type == "link":
        return spec
    if spec.type == "array" and spec.items is not None:
        return _link_spec(spec.items)
    return None


def declared_links(schema: ItemSchema) -> tuple[LinkDeclaration, ...]:
    """Every top-level link field a schema declares (a link or an array of links), in field order."""
    return tuple(
        LinkDeclaration((name,), carrier.relation)
        for name, spec in schema.fields.items()
        if (carrier := _link_spec(spec)) is not None
    )


def indexed_fields(
    schema: ItemSchema, *, derived: bool = False
) -> tuple[ReferenceDeclaration | LinkDeclaration, ...]:
    """The fields whose values the derived ``item_references`` index holds: references, then links.

    A derived collection keeps its rows outside the store's maintained write path, so its links
    are not indexed and its inspection says so.
    """
    return (*declared_references(schema), *(() if derived else declared_links(schema)))


def _require_reference_positions(name: str, spec: FieldSpec) -> None:
    """Refuse a declaration that the reader would never look at, so it cannot be accepted and ignored."""
    slots = {id(carrier): path for path, carrier, _ in _reference_slots(name, spec)}

    def visit(node: FieldSpec, at: str) -> None:
        if node.references is not None:
            path = slots.get(id(node))
            if node.references.key and (path is None or len(path) != 1 or node.type != "string"):
                raise CollectionError(
                    "INVALID_FIELD_REFERENCE",
                    "a reference with a key goes on a top-level string field that holds one value; an array, "
                    "or a property of the objects in an array, cannot map several fields of one row",
                    {
                        "field": f"{at}.references.key",
                        "received": node.type if path is None else f"the name {'.'.join(path)!r}",
                        "expected": "a top-level string field",
                        "example": "item_mark: {type: string, references: {collection: "
                                   "15dd81cd-9ae2-488c-bd9e-14771d86343e, key: {library: lending_library, "
                                   "shelfmark: item_mark}}}",
                    },
                )
            if path is None or any("." in part for part in path):
                raise CollectionError(
                    "INVALID_FIELD_REFERENCE",
                    "references go on a string field, on an array of strings, or on a string property of the "
                    "objects in an array, and no name along the way may contain a dot",
                    {
                        "field": f"{at}.references",
                        "received": node.type if path is None else f"the name {'.'.join(path)!r}",
                        "expected": "a top-level string field, a top-level array of strings (declared on the "
                                    "array itself), or a string property of a top-level array of objects",
                        "example": "site: {type: string, references: {collection: "
                                   "15dd81cd-9ae2-488c-bd9e-14771d86343e}}",
                    },
                )
        for member, child in node.properties.items():
            visit(child, f"{at}.properties.{member}")
        if node.items is not None:
            visit(node.items, f"{at}.items")

    visit(spec, f"item_schema.fields.{name}")


def _parse_claims(value: object) -> Mapping[str, tuple[str, ...]] | None:
    if value is None:
        return None
    raw = _mapping(value, "claims")
    unknown = sorted(set(raw) - set(_CLAIM_LISTS) - {"match"})
    if unknown:
        raise CollectionError(
            "INVALID_COLLECTION_CLAIMS", f"claims has unknown list: {unknown[0]}"
        )
    claims: dict[str, tuple[str, ...]] = {}
    for name in _CLAIM_LISTS:
        if name not in raw:
            continue
        entries = raw[name]
        if not isinstance(entries, list):
            raise CollectionError(
                "INVALID_COLLECTION_CLAIMS", f"claims.{name} must be a list; offending entry: {entries!r}"
            )
        if len(entries) > _MAX_CLAIMS_PER_LIST:
            raise CollectionError(
                "INVALID_COLLECTION_CLAIMS",
                f"claims.{name} exceeds {_MAX_CLAIMS_PER_LIST} entries; offending entry: {entries[_MAX_CLAIMS_PER_LIST]!r}",
            )
        for entry in entries:
            if type(entry) is not str:
                raise CollectionError(
                    "INVALID_COLLECTION_CLAIMS",
                    f"claims.{name} requires strings; offending entry: {entry!r}",
                )
        claims[name] = tuple(entries)
    return MappingProxyType(claims)


def _parse_claim_match(value: object) -> Mapping[str, tuple[str, ...]] | None:
    """Parse `claims.match`: every key must hold, any listed value may match."""
    if not isinstance(value, Mapping) or "match" not in value:
        return None
    raw = value["match"]
    if not isinstance(raw, Mapping) or not raw:
        raise CollectionError(
            "INVALID_COLLECTION_CLAIMS",
            f"claims.match must be a mapping of {', '.join(_CLAIM_MATCH_KEYS)}; offending entry: {raw!r}",
        )
    unknown = sorted(str(key) for key in raw if key not in _CLAIM_MATCH_KEYS)
    if unknown:
        raise CollectionError(
            "INVALID_COLLECTION_CLAIMS", f"claims.match has unknown key: {unknown[0]}"
        )
    match: dict[str, tuple[str, ...]] = {}
    for key in _CLAIM_MATCH_KEYS:
        if key not in raw:
            continue
        entries = raw[key]
        if not isinstance(entries, list) or not entries or len(entries) > _MAX_CLAIM_MATCH_VALUES:
            raise CollectionError(
                "INVALID_COLLECTION_CLAIMS",
                f"claims.match.{key} must be a list of 1 to {_MAX_CLAIM_MATCH_VALUES} strings; "
                f"offending entry: {entries!r}",
            )
        for entry in entries:
            if type(entry) is not str or not entry.strip():
                raise CollectionError(
                    "INVALID_COLLECTION_CLAIMS",
                    f"claims.match.{key} requires strings; offending entry: {entry!r}",
                )
        match[key] = tuple(entries)
    return MappingProxyType(match)


def parse_capture(value: object) -> str | None:
    """Parse `capture`: the one page that holds how to capture here, kept as the author wrote it.

    Resolving the reference is the reader's job (`capture_method`): the manifest is parsed far more often
    than a write or a turn routes to it, and a page's existence is not manifest validity.
    """
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise CollectionError(
            "INVALID_COLLECTION_CAPTURE", f"capture must be a mapping of {', '.join(_CAPTURE_KEYS)}; offending entry: {value!r}"
        )
    unknown = sorted(str(key) for key in value if key not in _CAPTURE_KEYS)
    if unknown:
        raise CollectionError("INVALID_COLLECTION_CAPTURE", f"capture has unknown key: {unknown[0]}")
    if "method" not in value:
        raise CollectionError("INVALID_COLLECTION_CAPTURE", "capture.method is required")
    method = value["method"]
    if type(method) is not str or not method.strip():
        raise CollectionError(
            "INVALID_COLLECTION_CAPTURE",
            f"capture.method must be a string naming one page (quote a wiki link); offending entry: {method!r}",
        )
    if len(method) > MAX_CAPTURE_METHOD_CHARS:
        raise CollectionError(
            "INVALID_COLLECTION_CAPTURE", f"capture.method exceeds {MAX_CAPTURE_METHOD_CHARS} characters"
        )
    return method.strip()


def _subject_error(key: str, message: str, received: object, expected: str, example: str) -> CollectionError:
    return CollectionError("INVALID_COLLECTION_SUBJECT", f"subject.{key} {message}",
                           {"field": f"subject.{key}", "received": received, "expected": expected,
                            "example": f"subject: {{{example}}}"})


def _subject_field(value: object, key: str, schema: ItemSchema, kinds: tuple[str, ...], example: str) -> str:
    """One `subject` role's field: a declared top-level field of one of `kinds`, named exactly."""
    candidates = sorted(name for name, spec in schema.fields.items() if spec.type in kinds)
    if type(value) is not str or value not in schema.fields or schema.fields[value].type not in kinds:
        found = schema.fields.get(value) if type(value) is str else None
        problem = "names no declared field" if found is None else f"names the {found.type} field {value}"
        expected = f"a declared {' or '.join(kinds)} field"
        if candidates:
            expected += f", one of: {', '.join(candidates)}"
        raise _subject_error(key, f"{problem}; it must name {expected}", value, expected, example)
    return value


def require_valid_subject(manifest: CollectionManifest) -> None:
    """Refuse a manifest being created or revised whose `subject` every reader ignores, naming what to change."""
    refused = manifest.subject_refusal
    if refused is not None:
        raise CollectionError(refused.code, refused.reason, refused.details)


def require_valid_dated(manifest: CollectionManifest) -> None:
    """Refuse a manifest being created or revised whose `dated` every reader ignores, naming what to change."""
    refused = manifest.dated_refusal
    if refused is not None:
        raise CollectionError(refused.code, refused.reason, refused.details)


def require_valid_follow_up(manifest: CollectionManifest) -> None:
    """Refuse a manifest being created or revised whose `follow_up` every reader ignores, naming what to change."""
    refused = manifest.follow_up_refusal
    if refused is not None:
        raise CollectionError(refused.code, refused.reason, refused.details)


def _dated_error(key: str, message: str, received: object, expected: str, example: str, *,
                 declaration: str = DATED_KEY, code: str = "INVALID_COLLECTION_DATED") -> CollectionError:
    """A refusal of one role of a field declaration (`dated`, `follow_up`), naming what to change."""
    return CollectionError(code, f"{declaration}.{key} {message}",
                           {"field": f"{declaration}.{key}", "received": received, "expected": expected,
                            "example": f"{declaration}: {{{example}}}"})


def _dated_field(value: object, key: str, schema: ItemSchema, kinds: tuple[str, ...], example: str, *,
                 declaration: str = DATED_KEY, code: str = "INVALID_COLLECTION_DATED") -> str:
    """One role's field in a field declaration: a declared top-level field of one of `kinds`, named exactly."""
    candidates = sorted(name for name, spec in schema.fields.items() if spec.type in kinds)
    if type(value) is not str or value not in schema.fields or schema.fields[value].type not in kinds:
        found = schema.fields.get(value) if type(value) is str else None
        problem = "names no declared field" if found is None else f"names the {found.type} field {value}"
        expected = f"a declared {' or '.join(kinds)} field"
        if candidates:
            expected += f", one of: {', '.join(candidates)}"
        raise _dated_error(key, f"{problem}; it must name {expected}", value, expected, example,
                           declaration=declaration, code=code)
    return value


def parse_follow_up(value: object, schema: ItemSchema, *, derived: bool = False,
                    profile: str = "records") -> FollowUpDeclaration | None:
    """Parse `follow_up` against the collection's own fields; every name it holds must be declared and of its kind.

    Nothing here knows a field name or a value: the declaration names the fields, and the schema types them.
    """
    if value is None:
        return None
    code = "INVALID_COLLECTION_FOLLOW_UP"
    example = "owner: assignee, deferred_until: snooze_until, deferral_note: why"
    if not isinstance(value, Mapping):
        raise CollectionError(
            code, f"follow_up must be a mapping of {', '.join(_FOLLOW_UP_KEYS)}; offending entry: {value!r}",
            {"field": FOLLOW_UP_KEY, "received": value, "expected": "a mapping",
             "example": f"follow_up: {{{example}}}"},
        )
    unknown = sorted(str(key) for key in value if key not in _FOLLOW_UP_KEYS)
    if unknown:
        raise CollectionError(
            code,
            f"follow_up has unknown key {unknown[0]}; remove it (follow_up takes only {', '.join(_FOLLOW_UP_KEYS)})",
            {"field": f"follow_up.{unknown[0]}", "received": unknown[0], "allowed": list(_FOLLOW_UP_KEYS),
             "example": f"follow_up: {{{example}}}"},
        )
    if derived:
        raise CollectionError(
            code, "a derived collection keeps its rows outside the store, so no reader serves its owner values; "
            "remove follow_up",
            {"field": FOLLOW_UP_KEY, "received": "derived: true", "expected": "a collection whose rows live in the store",
             "example": "remove the follow_up declaration"},
        )
    refuse = functools.partial(_dated_error, example=example, declaration=FOLLOW_UP_KEY, code=code)
    declared = [key for key in _VAULT_OWNER_KEYS if value.get(key) is not None]
    if declared and profile != "planning":
        raise refuse(declared[0], "is declared by a plan only: keep the owner's follow-up in a plan item, and "
                     "remove it here", value[declared[0]], "semantic_profile: planning")
    default = value.get("vault_owner_default", False)
    if type(default) is not bool:
        raise refuse("vault_owner_default", "must be true or false", default, "a boolean")
    listed = value.get("vault_owner")
    if listed is not None and (not isinstance(listed, list) or len(listed) > MAX_VAULT_OWNER_VALUES
                               or not all(type(item) is str and 0 < len(item) <= MAX_VAULT_OWNER_CHARS
                                          for item in listed)):
        raise refuse("vault_owner", f"must be a list of at most {MAX_VAULT_OWNER_VALUES} owner values, each of 1 "
                     f"to {MAX_VAULT_OWNER_CHARS} characters",
                     listed, "a list of values of the owner field")
    if listed == [] and default:
        raise refuse("vault_owner_default", "contradicts vault_owner: []: one says no item is the owner's, the "
                     "other that unowned items are; keep one", default, "vault_owner: [] or vault_owner_default")
    role = functools.partial(_dated_field, schema=schema, example=example, declaration=FOLLOW_UP_KEY, code=code)
    if value.get("owner") is None and not default and listed != []:
        raise refuse("owner", "is required: name the field that holds who acts on a row, or set "
                     "vault_owner_default: true in a plan whose rows with no owner are the vault owner's", None,
                     "a declared string or enum field, or vault_owner_default: true")
    owner = role(value["owner"], "owner", kinds=_FOLLOW_UP_OWNER_TYPES) if value.get("owner") is not None else None
    if listed and owner is None:
        raise refuse("vault_owner", "needs follow_up.owner: name the field whose values it lists", listed,
                     "follow_up.owner naming a declared string or enum field")
    choices = schema.fields[owner].enum if owner is not None else ()
    unknown_values = [item for item in listed or () if choices and item not in choices]
    if unknown_values:
        raise refuse("vault_owner", f"lists {unknown_values[0]}, which is not a choice of {owner}",
                     unknown_values[0], f"values of {owner}: {', '.join(map(str, choices))}")
    if listed is not None and len(set(listed)) != len(listed):
        raise refuse("vault_owner", "names a value twice; list each value once", listed, "distinct values")
    until = (role(value["deferred_until"], "deferred_until", kinds=_DATED_DATE_TYPES)
             if value.get("deferred_until") is not None else None)
    note = (role(value["deferral_note"], "deferral_note", kinds=_FOLLOW_UP_NOTE_TYPES)
            if value.get("deferral_note") is not None else None)
    if note is not None and until is None:
        raise _dated_error("deferral_note", "needs follow_up.deferred_until: a note with no date says nothing about "
                           "when to come back", note, "follow_up.deferred_until naming a declared date or datetime "
                           "field", example, declaration=FOLLOW_UP_KEY, code=code)
    return FollowUpDeclaration(owner, until, note, tuple(listed) if listed is not None else None, default)


def parse_dated(value: object, schema: ItemSchema, *, derived: bool = False) -> DatedDeclaration | None:
    """Parse `dated` against the collection's own fields; every name it holds must be declared and of its kind.

    Nothing here knows a field name or a state value: the declaration names them, and the schema types them.
    """
    if value is None:
        return None
    example = "starts: begins_on, ends: ends_on, state: status, closed_states: [cancelled]"
    if not isinstance(value, Mapping):
        raise CollectionError(
            "INVALID_COLLECTION_DATED",
            f"dated must be a mapping of {', '.join(_DATED_KEYS)}; offending entry: {value!r}",
            {"field": "dated", "received": value, "expected": "a mapping", "example": f"dated: {{{example}}}"},
        )
    unknown = sorted(str(key) for key in value if key not in _DATED_KEYS)
    if unknown:
        raise CollectionError(
            "INVALID_COLLECTION_DATED",
            f"dated has unknown key {unknown[0]}; remove it (dated takes only {', '.join(_DATED_KEYS)})",
            {"field": f"dated.{unknown[0]}", "received": unknown[0], "allowed": list(_DATED_KEYS),
             "example": f"dated: {{{example}}}"},
        )
    if derived:
        raise CollectionError(
            "INVALID_COLLECTION_DATED",
            "a derived collection keeps its rows outside the store, so its dates cannot be indexed; remove dated",
            {"field": "dated", "received": "derived: true", "expected": "a collection whose rows live in the store",
             "example": "remove the dated declaration"},
        )
    if value.get("starts") is None and value.get("due") is None:
        raise _dated_error("starts", "or dated.due is required: a declaration needs a date to list", None,
                           "starts or due, naming a declared date or datetime field", example)
    roles = {
        role: (_dated_field(value[role], role, schema, _DATED_DATE_TYPES, example)
               if value.get(role) is not None else None)
        for role in ("starts", "ends", "due")
    }
    state = (_dated_field(value["state"], "state", schema, _DATED_STATE_TYPES, example)
             if value.get("state") is not None else None)
    label = (_dated_field(value["label"], "label", schema, _DATED_STATE_TYPES, example)
             if value.get("label") is not None else None)
    closed_raw = value.get("closed_states", [])
    if (not isinstance(closed_raw, list) or len(closed_raw) > MAX_DATED_CLOSED_STATES
            or not all(type(item) is str and item for item in closed_raw)):
        raise _dated_error("closed_states", f"must be a list of at most {MAX_DATED_CLOSED_STATES} state values",
                           closed_raw, "a list of values of the state field", "..., closed_states: [cancelled]")
    if closed_raw and state is None:
        raise _dated_error("closed_states", "needs dated.state: name the field whose values it lists", closed_raw,
                           "dated.state naming a declared field", example)
    choices = schema.fields[state].enum if state is not None else ()
    unknown_states = [item for item in closed_raw if choices and item not in choices]
    if unknown_states:
        raise _dated_error("closed_states", f"lists {unknown_states[0]}, which is not a choice of {state}",
                           unknown_states[0], f"values of {state}: {', '.join(map(str, choices))}", example)
    if len(set(closed_raw)) != len(closed_raw):
        raise _dated_error("closed_states", "names a value twice; list each value once", closed_raw,
                           "distinct values", "..., closed_states: [cancelled]")
    return DatedDeclaration(roles["starts"], roles["ends"], roles["due"], state, tuple(closed_raw), label)


def parse_subject(value: object, schema: ItemSchema, *, derived: bool = False,
                  profile: str = "records") -> SubjectDeclaration | None:
    """Parse `subject` against the collection's own fields; every name it holds must be declared and of its kind.

    Nothing here knows a field name or a state value: the declaration names them, and the schema types them.
    """
    if value is None:
        return None
    example = "field: person, measure: amount, state: status, order: date"
    if not isinstance(value, Mapping):
        raise CollectionError(
            "INVALID_COLLECTION_SUBJECT",
            f"subject must be a mapping of {', '.join(_SUBJECT_KEYS)}; offending entry: {value!r}",
            {"field": "subject", "received": value, "expected": "a mapping", "example": f"subject: {{{example}}}"},
        )
    unknown = sorted(str(key) for key in value if key not in _SUBJECT_KEYS)
    if unknown:
        raise CollectionError(
            "INVALID_COLLECTION_SUBJECT",
            f"subject has unknown key {unknown[0]}; remove it (subject takes only {', '.join(_SUBJECT_KEYS)})",
            {"field": f"subject.{unknown[0]}", "received": unknown[0], "allowed": list(_SUBJECT_KEYS),
             "example": f"subject: {{{example}}}"},
        )
    if profile != "records":
        raise CollectionError(
            "INVALID_COLLECTION_SUBJECT",
            "only a Records collection declares subject; remove it",
            {"field": "subject", "received": f"semantic_profile: {profile}", "expected": "semantic_profile: records",
             "example": "remove the subject declaration"},
        )
    if derived:
        raise CollectionError(
            "INVALID_COLLECTION_SUBJECT",
            "a derived collection keeps its rows outside the store, so no page's rows can be summed; remove subject",
            {"field": "subject", "received": "derived: true", "expected": "a collection whose rows live in the store",
             "example": "remove the subject declaration"},
        )
    for required in ("field", "measure"):
        if required not in value:
            raise _subject_error(required, "is required", None, "a declared field name", example)
    links = [d.dotted for d in declared_links(schema)]
    field_name = value["field"]
    if type(field_name) is not str or field_name not in links:
        expected = "a declared link field" + (f", one of: {', '.join(links)}" if links else "; declare one first")
        found = schema.fields.get(field_name) if type(field_name) is str else None
        problem = "names no declared field" if found is None else f"names the {found.type} field {field_name}"
        raise _subject_error("field", f"{problem}; it must name {expected}", field_name, expected, example)
    measure = _subject_field(value["measure"], "measure", schema, _SUBJECT_MEASURE_TYPES, example)
    state = (_subject_field(value["state"], "state", schema, _SUBJECT_STATE_TYPES, example)
             if value.get("state") is not None else None)
    order = (_subject_field(value["order"], "order", schema, _SUBJECT_ORDER_TYPES, example)
             if value.get("order") is not None else None)
    show_raw = value.get("show", [])
    if not isinstance(show_raw, list) or len(show_raw) > MAX_SUBJECT_SHOW:
        raise _subject_error("show", f"must be a list of at most {MAX_SUBJECT_SHOW} field names", show_raw,
                             f"a list of at most {MAX_SUBJECT_SHOW} declared fields", "..., show: [note]")
    show = tuple(_subject_field(name, "show", schema, _SUBJECT_SHOW_TYPES, "..., show: [note]") for name in show_raw)
    if len(set(show)) != len(show):
        raise _subject_error("show", "names a field twice; list each field once", show_raw,
                             "distinct declared fields", "..., show: [note]")
    recent = value.get("recent", DEFAULT_SUBJECT_RECENT)
    if type(recent) is not int or not 0 <= recent <= MAX_SUBJECT_RECENT:
        raise _subject_error("recent", f"must be a whole number from 0 to {MAX_SUBJECT_RECENT}", recent,
                             f"an integer 0..{MAX_SUBJECT_RECENT}", "..., recent: 3")
    return SubjectDeclaration(field_name, measure, state, order, show, recent)


def _parse_templates(root: Path, manifest_rel: str, value: object, managed: Managed) -> tuple[TemplateSpec, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > 32:
        raise CollectionError("INVALID_TEMPLATES", "templates must be a bounded list")
    templates: list[TemplateSpec] = []
    for raw in value:
        template = _mapping(raw, "template")
        templates.append(
            TemplateSpec(
                path=_vault_relative_path(
                    root, manifest_rel, template.get("path"), "template.path", managed
                ),
                default_properties=_freeze_mapping(
                    template.get("default_properties", {}), "template.default_properties"
                ),
            )
        )
    return tuple(templates)


def _parse_links(value: object, schema: ItemSchema) -> CollectionLinks:
    links = _mapping(value, "links")
    plans = links.get("plans", [])
    if plans is None:
        return CollectionLinks()
    if not isinstance(plans, list) or len(plans) > 32:
        raise CollectionError("INVALID_COLLECTION_LINKS", "plans must be a bounded list")
    result: list[PlanLink] = []
    for index, raw in enumerate(plans):
        link = _mapping(raw, "plan link")
        reference = _nonempty_string(link.get("reference"), "plan link reference")
        query = _freeze_mapping(link.get("query"), "plan link query")
        result.append(PlanLink(reference, query, _parse_plan_join(link.get("join"), schema, index)))
    return CollectionLinks(tuple(result))


def _parse_plan_join(value: object, schema: ItemSchema, index: int) -> Mapping[str, str] | None:
    """Validate the authored record-field → plan-field pairs, or return `None`.

    The record side is checked against this manifest's own schema because a pair
    naming a field that does not exist can never match anything. The plan side is
    deliberately unchecked text: resolving it here would make Records read
    Planning, which is exactly what the opaque-reference contract forbids.
    """
    if value is None:
        return None
    field = f"links.plans[{index}].join"
    if not isinstance(value, Mapping) or not 1 <= len(value) <= _MAX_PLAN_JOIN_PAIRS:
        raise CollectionError(
            "INVALID_COLLECTION_LINKS",
            "plan link join must hold one to four pairs",
            {"field": field, "maximum_pairs": _MAX_PLAN_JOIN_PAIRS},
        )
    join: dict[str, str] = {}
    for record_field, plan_field in value.items():
        if type(record_field) is not str or record_field not in schema.fields:
            raise CollectionError(
                "INVALID_COLLECTION_LINKS",
                "plan link join names a record field the schema does not declare",
                {"field": field, "record_field": record_field},
            )
        if (
            type(plan_field) is not str
            or not plan_field.strip()
            or len(plan_field.encode("utf-8")) > 128
        ):
            raise CollectionError(
                "INVALID_COLLECTION_LINKS",
                "plan link join plan-side name must be bounded non-empty text",
                {"field": field, "record_field": record_field},
            )
        join[record_field] = plan_field
    return MappingProxyType(join)


def _validate_field_value(name: str, value: Any, spec: FieldSpec, non_null: bool = False) -> None:
    if value is None:
        return
    if spec.type not in _SUPPORTED_FIELD_TYPES:
        raise CollectionError("SCHEMA_FIELD_TYPE", f"field has unsupported type: {name}")
    if spec.type == "string" and type(value) is not str:
        raise CollectionError("SCHEMA_FIELD_TYPE", f"field has wrong type: {name}")
    if spec.type == "integer" and (type(value) is not int):
        raise CollectionError("SCHEMA_FIELD_TYPE", f"field has wrong type: {name}")
    if spec.type == "number" and (
        type(value) not in {int, float} or (type(value) is float and not math.isfinite(value))
    ):
        raise CollectionError("SCHEMA_FIELD_TYPE", f"field has wrong type: {name}")
    if spec.type == "boolean" and type(value) is not bool:
        raise CollectionError("SCHEMA_FIELD_TYPE", f"field has wrong type: {name}")
    if spec.type == "date":
        _normalize_date(value)
    if spec.type == "datetime":
        _normalize_datetime(value)
    if spec.type == "array":
        if not isinstance(value, list):
            raise CollectionError("SCHEMA_FIELD_TYPE", f"field has wrong type: {name}")
        assert spec.items is not None
        for item in value:
            _validate_field_value(name, item, spec.items, non_null)
    if spec.type == "object":
        if not isinstance(value, Mapping) or not _is_json_value(value):
            raise CollectionError("SCHEMA_FIELD_TYPE", f"field has wrong type: {name}")
        for child, child_spec in spec.properties.items():
            path = f"{name}.{child}"
            if child_spec.required and child not in value:
                raise required_field_refusal(path, child_spec)
            if child_spec.required and non_null and value[child] is None:
                raise required_field_refusal(path, child_spec, gap="null")
            if child in value:
                _validate_field_value(path, value[child], child_spec, non_null)
    if spec.type == "link" and type(value) is not str:
        raise CollectionError("SCHEMA_FIELD_TYPE", f"field has wrong type: {name}")
    if spec.enum and not any(
        type(value) is type(option) and value == option for option in spec.enum
    ):
        raise CollectionError("SCHEMA_ENUM", f"field is outside its enum: {name}; allowed: {enum_listing(spec.enum)}")


def validate_field_value(name: str, value: Any, spec: FieldSpec, *, non_null: bool = False) -> None:
    """Validate one declared field, raising the same refusal `validate` raises.

    Exposed so an aggregating validator can run the shipped per-field rules
    field by field, and address each failure by path, without a second copy of
    those rules drifting away from this one. With `non_null`, for a value being
    written, a required nested field must also hold a value.
    """
    _validate_field_value(name, value, spec, non_null)


def normalize_item_values(schema: ItemSchema, values: Mapping[str, Any]) -> dict[str, Any]:
    """Project validated item values into their canonical comparison form.

    Dates and datetimes go through the schema's own normalization so a candidate
    and its parsed round-trip compare on meaning rather than on which Python type
    the YAML reader happened to produce.
    """
    return {
        name: _normalize_item_value(value, schema.fields.get(name))
        for name, value in values.items()
    }


def _normalize_item_value(value: Any, spec: FieldSpec | None) -> Any:
    if value is None:
        return None
    if spec is not None and spec.type == "date":
        return _normalize_date(value)
    if spec is not None and spec.type == "datetime":
        return _normalize_datetime(value)
    if spec is not None and spec.type == "array" and isinstance(value, list | tuple):
        return [_normalize_item_value(item, spec.items) for item in value]
    if type(value) is dt.datetime:
        return value.isoformat()
    if type(value) is dt.date:
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _normalize_item_value(item, None) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_normalize_item_value(item, None) for item in value]
    return value


def _natural_key_value(value: Any, field_type: str | None) -> Any:
    if value is None:
        return None
    if field_type == "date":
        return _normalize_date(value)
    if field_type == "datetime":
        return _normalize_datetime(value)
    if field_type == "link" and type(value) is str:
        # A link names one row whichever scheme its ref is spelled in, so the key hashes the stored spelling.
        # Left over: a key that a build hashed from a new-scheme ref now derives another; no released build wrote one.
        return context_refs.stored(unicodedata.normalize("NFC", value))
    if type(value) is str:
        return unicodedata.normalize("NFC", value)
    if type(value) is float and not math.isfinite(value):
        raise ValueError("natural key numbers must be finite")
    if type(value) in {int, float, bool}:
        return value
    if type(value) is dt.datetime:
        return _normalize_datetime(value)
    if type(value) is dt.date:
        return _normalize_date(value)
    raise ValueError("natural key values must be JSON scalars")


def _normalize_date(value: Any) -> str:
    if type(value) is dt.datetime:
        raise CollectionError("SCHEMA_FIELD_TYPE", "date field cannot contain a datetime")
    if type(value) is dt.date:
        return value.isoformat()
    if type(value) is not str:
        raise CollectionError("SCHEMA_FIELD_TYPE", "date field must be an ISO date")
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError as error:
        raise CollectionError("SCHEMA_FIELD_TYPE", "date field must be an ISO date") from error


def _normalize_datetime(value: Any) -> str:
    if type(value) is dt.datetime:
        return value.isoformat()
    if type(value) is not str:
        raise CollectionError("SCHEMA_FIELD_TYPE", "datetime field must be ISO 8601")
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
    except ValueError as error:
        raise CollectionError("SCHEMA_FIELD_TYPE", "datetime field must be ISO 8601") from error


def _infer_type(values: list[Any]) -> str:
    non_null = [value for value in values if value is not None]
    if not non_null:
        return "string"
    if all(type(value) is bool for value in non_null):
        return "boolean"
    if all(type(value) is int for value in non_null):
        return "integer"
    if all(type(value) in {int, float} for value in non_null):
        return "number"
    if all(isinstance(value, list) for value in non_null):
        return "array"
    if all(isinstance(value, Mapping) for value in non_null):
        return "object"
    if all(_is_date(value) for value in non_null):
        return "date"
    if all(_is_datetime(value) for value in non_null):
        return "datetime"
    return "string"


def _is_date(value: Any) -> bool:
    try:
        _normalize_date(value)
    except CollectionError:
        return False
    return True


def _is_datetime(value: Any) -> bool:
    try:
        _normalize_datetime(value)
    except CollectionError:
        return False
    return True


def _safe_existing_path(root: Path, path: Path | str) -> tuple[Path, str]:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    safe = _safe_candidate_rel(root, candidate)
    if safe is None:
        raise CollectionError(
            "INVALID_COLLECTION_PATH", "collection path is outside the governed vault"
        )
    return safe


def _reference_key(root: Path, raw: str, *, managed: Managed | None = None) -> str | None:
    """The one vault-relative spelling a reference is judged by, before any stat.

    Every decision that must not depend on what is on disk -- withheld against
    absent, manifest against not -- reads this and nothing else. It folds the
    same way the success path does, because `Path` collapses a trailing
    separator, a doubled one and a bare `.`; the pre-check and the success path
    disagreeing about what spelling was given is exactly how the trailing-slash
    form came to answer one thing withheld and the opposite absent.
    """
    candidate = Path(str(raw).replace("\\", "/"))
    if candidate.is_absolute():
        try:
            candidate = Path(candidate.relative_to(root))
        except ValueError:
            return None
    return _governed_spelling(candidate.as_posix(), managed=managed)


def _governed_spelling(relative: str, *, managed: Managed | None = None) -> str | None:
    """`relative` when it is a safe path under a governed layer of the vault, else None; it reads no disk."""
    if managed is None:
        managed = bound_managed_root()
    return None if (
        managed_split(relative, layout=managed.layout, unmanaged=managed.unmanaged) is None
        or _unsafe_relative(relative)
    ) else relative


def reference_spelling_refusal(raw: str) -> CollectionError | None:
    """The refusal that `resolve_collection` gives a relative path from its spelling alone, else None.

    A busy save is refused with this before it queues. A reference, a UUID or an absolute path is left to
    the resolver: judging it needs the vault's identities, its root or its collection store.
    """
    spelled = raw.strip()
    if not spelled or memory_refs.names_reference(spelled) or memory_refs.normalize_id(spelled) is not None:
        return None
    relative = Path(spelled.replace("\\", "/"))
    if relative.is_absolute() or _governed_spelling(relative.as_posix()) is not None:
        return None
    return _spelling_reference_error(spelled)


def _spelling_reference_error(raw: str) -> CollectionError:
    """Judge a reference that never named a vault path, from its spelling alone."""
    return (
        _non_path_reference_error(raw)
        or _product_reference_error(raw)
        or CollectionError(
            "INVALID_COLLECTION_PATH", "collection path is outside the governed vault"
        )
    )


def _product_reference_error(raw: str) -> CollectionError | None:
    """A product reference that selects no collection, such as an item reference, never named a path either.

    `resolve_collection` takes a collection's memory reference before it judges a spelling, so a
    reference that reaches here is not one: it is malformed or names another kind of thing.
    """
    if not memory_refs.names_reference(raw):
        return None
    accepted = f"`{memory_refs.REF_PREFIX}<collection-uuid>`, the bare collection UUID or the collection's `_collection.md` manifest path"
    return CollectionError(
        "INVALID_COLLECTION_PATH",
        f"a collection is selected by {accepted}; this reference names something else",
        {"remediation": f"pass {accepted}"},
    )


def _unresolvable_reference_error(
    key: str,
    *,
    root: Path | None = None,
    authorize: Callable[[str], bool] | None = None,
) -> CollectionError:
    """What a reference of this SHAPE answers when it names nothing usable.

    Withheld and absent both come through here, and the shape of the spelling is
    the only thing that picks the code and the message, so neither can be told
    from the other. `root`/`authorize` arrive only once the caller is known to
    be authorized for the reference itself: they let the remediation NAME the
    manifest, and then only when that manifest is authorized for this caller AND
    safe to open. A withheld caller passes neither, so nothing is stat'd on
    their behalf and the generic form is all they ever see.
    """
    if Path(key).name == "_collection.md":
        return CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    remediation = "pass the collection's `_collection.md` manifest path"
    if root is not None and authorize is not None:
        manifest_rel = f"{key}/_collection.md"
        if authorize(manifest_rel) and _safe_candidate_rel(root, root / manifest_rel) is not None:
            remediation = manifest_rel
    return CollectionError(
        "INVALID_COLLECTION_PATH",
        "collection reference must be the collection's `_collection.md` manifest path",
        {"remediation": remediation},
    )


def _non_path_reference_error(raw: str) -> CollectionError | None:
    """A reference with no separator never named a path, so it cannot have escaped one.

    Telling a caller who passed the collection's *title* that their path left
    the governed vault describes a path they never wrote, and sends them
    checking a boundary that was never in question. A title miss only shows
    what the connected catalogue can resolve. Report that limit uniformly for
    absent and withheld titles.

    A traversal spelled as one segment is still a traversal, though. `..`, `.`,
    a drive prefix and a NUL-bearing segment carry no separator but are not
    names either, so they stay on the path side and keep the boundary message
    -- judged by the same `_unsafe_relative` the vault-relative form uses, so
    the two spellings cannot drift apart.
    """
    spelled = raw.replace("\\", "/")
    if "/" in spelled or spelled == "_collection.md" or _unsafe_relative(spelled):
        return None
    return CollectionError(
        "INVALID_COLLECTION_PATH",
        "This collection title is unavailable in the connected catalogue.",
        {
            "remediation": "Check the connected vault if you used this collection before. "
            "Use a collection title, manifest path, or UUID from the current catalogue.",
        },
    )


def collection_remediation(error: CollectionError) -> str | None:
    """The parser-owned remediation fact an error carries, for public envelopes."""
    value = error.details.get("remediation")
    return value if type(value) is str and value else None


def _absent_leaf(root: Path, key: str) -> bool:
    """Whether this spelling names a safe, simply-missing leaf.

    Only ever consulted AFTER the caller is authorized for the reference, so the
    existence it reports is existence they may already learn. It exists because
    "no such tracker" and "that path is not safe to open" are genuinely
    different refusals, and the legacy-tracker route pins both.
    """
    current = root
    parts = Path(key).parts
    for index, part in enumerate(parts):
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
        ):
            return False
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            return False
        if index == len(parts) - 1 and not stat.S_ISREG(info.st_mode):
            return False
    return False


def _declared_candidate_rel(root: Path, candidate: Path) -> str | None:
    """The candidate's vault-relative path when its spelling is admissible; touches no disk."""
    try:
        rel = candidate.relative_to(root).as_posix()
    except ValueError:
        return None
    if managed_split(rel) is None or _unsafe_relative(rel):
        return None
    if reserved_paths.classify_logical(rel).blocked:
        return None
    return rel


def _is_plain_file_path(root: Path, rel: str) -> bool:
    """Whether `rel` is a regular, singly linked file reached through no link or reparse point."""
    current = root
    try:
        parts = Path(rel).parts
        for index, part in enumerate(parts):
            current /= part
            info = current.lstat()
            attributes = getattr(info, "st_file_attributes", 0)
            if stat.S_ISLNK(info.st_mode) or attributes & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
            ):
                return False
            if index < len(parts) - 1:
                if not stat.S_ISDIR(info.st_mode):
                    return False
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False
    except OSError:
        return False
    return True


def _safe_candidate_rel(root: Path, candidate: Path) -> tuple[Path, str] | None:
    rel = _declared_candidate_rel(root, candidate)
    if rel is None or not _is_plain_file_path(root, rel):
        return None
    return candidate, rel


def _vault_relative_path(
    root: Path, manifest_rel: str, value: object, name: str, managed: Managed, *, in_layer: bool = False
) -> str:
    """The vault path of ``value``: a vault path as it is, else a path relative to the manifest's folder.

    ``in_layer`` marks a value that lives in the manifest's own layer, as ``storage.source`` does. Only a root
    vault reads it: there a first segment that is not the manifest's layer keeps the value manifest-relative,
    and one that names the nested layout's wrapper folder is refused as a carried-over spelling. Staying in
    the layer is ``_require_profile_layer``'s check on the result, not this one's.
    """
    if type(value) is not str or not value or len(value.encode("utf-8")) > _MAX_PATH_BYTES:
        raise CollectionError("INVALID_COLLECTION_PATH", f"{name} must be a bounded relative path")
    raw = value.replace("\\", "/")
    vault_path = managed_split(raw, layout=managed.layout, unmanaged=managed.unmanaged) is not None
    if in_layer and managed.layout is Layout.ROOT:
        # A root vault has no prefix that marks a vault path, so a bare "Items" would read as the vault's top
        # folder: there only a path that starts with the manifest's layer is a vault path, and "Items" stays
        # beside it. A path that starts with the nested layout's wrapper folder is a carried-over spelling —
        # read beside the manifest it would name a folder nobody wrote — so it is refused by name.
        head = raw.partition("/")[0]
        if head != manifest_rel.partition("/")[0] and is_managed_root_name(
            head, key=str.casefold, layout=Layout.NESTED
        ):
            tail = raw.partition("/")[2]
            # Only a tail that starts with the manifest's layer names the same folder once the prefix goes; a
            # bare tail would read beside the manifest, so it gets no spelling hint.
            same_folder = tail.partition("/")[0] == manifest_rel.partition("/")[0]
            raise CollectionError(
                "INVALID_COLLECTION_PATH",
                f"{name} must drop the nested vault's {managed_root_label(layout=Layout.NESTED)} prefix"
                + (f"; spell it {tail}" if same_folder else ""),
            )
        vault_path = vault_path and head == manifest_rel.partition("/")[0]
    if vault_path:
        rel = raw
    else:
        rel = (Path(manifest_rel).parent / raw).as_posix()
    if _governed_spelling(rel, managed=managed) is None:
        raise CollectionError(
            "INVALID_COLLECTION_PATH", f"{name} must stay under {managed_root_label(layout=managed.layout)}"
        )
    target = root / rel
    if not _is_safe_vault_target(root, target):
        raise CollectionError("INVALID_COLLECTION_PATH", f"{name} must not traverse a symlink")
    return rel


def _require_records_layer(path: str, name: str) -> None:
    """Keep Records paths in the exact portable layer used by recall policy."""
    parts = path.split("/")
    below = managed_split_parts(parts)
    if below is None or len(below) < 2 or below[0] != RECORDS_PROFILE.placement_layer:
        raise CollectionError(
            "INVALID_COLLECTION_PATH", f"{name} must stay under {managed_join('Records')}"
        )


def _require_profile_layer(profile: str, path: str, name: str, managed: Managed) -> None:
    layer = profile_for(profile).placement_layer
    parts = path.split("/")
    below = managed_split_parts(parts, layout=managed.layout, unmanaged=managed.unmanaged)
    if below is None or len(below) < 2 or below[0] != layer:
        raise CollectionError(
            "INVALID_COLLECTION_PATH", f"{name} must stay under {managed_join(layer, layout=managed.layout)}"
        )


# Pure function of one string; the cache keeps marker-wide lookups linear in collection count.
@functools.lru_cache(maxsize=8192)
def _portable_path_key(path: str) -> str:
    return "/".join(unicodedata.normalize("NFKC", part).casefold() for part in path.split("/"))


def _is_safe_vault_target(root: Path, target: Path) -> bool:
    try:
        rel = target.relative_to(root)
        current = root
        for part in rel.parts:
            current /= part
            try:
                info = current.lstat()
            except FileNotFoundError:
                return True
            if stat.S_ISLNK(info.st_mode):
                return False
            if getattr(info, "st_file_attributes", 0) & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
            ):
                return False
        return True
    except (OSError, ValueError):
        return False


def _unsafe_relative(value: str) -> bool:
    return (
        not value
        or value.startswith("/")
        or "\x00" in value
        or re.match(r"^[A-Za-z]:", value) is not None
        or any(part in {"", ".", ".."} for part in value.split("/"))
    )


def _mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CollectionError("INVALID_COLLECTION_MANIFEST", f"{name} must be an object")
    if len(value) > _MAX_SCHEMA_FIELDS:
        raise CollectionError("INVALID_COLLECTION_MANIFEST", f"{name} is too large")
    return MappingProxyType(dict(value))


def _freeze_mapping(value: object, name: str = "value") -> Mapping[str, Any]:
    mapping = _mapping(value, name)
    frozen = _freeze(mapping, active=set(), count=[0])
    assert isinstance(frozen, Mapping)
    return frozen


def _freeze(value: Any, *, active: set[int], count: list[int], depth: int = 0) -> Any:
    count[0] += 1
    if count[0] > _MAX_FROZEN_VALUES:
        raise CollectionError("INVALID_COLLECTION_MANIFEST", "manifest value is too large")
    if depth > _MAX_SCHEMA_DEPTH:
        raise CollectionError("INVALID_COLLECTION_MANIFEST", "manifest value is too deep")
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in active:
            raise CollectionError(
                "INVALID_COLLECTION_MANIFEST", "manifest value contains an alias cycle"
            )
        active.add(identity)
        try:
            return MappingProxyType(
                {
                    key: _freeze(item, active=active, count=count, depth=depth + 1)
                    for key, item in value.items()
                }
            )
        finally:
            active.remove(identity)
    if isinstance(value, list | tuple):
        identity = id(value)
        if identity in active:
            raise CollectionError(
                "INVALID_COLLECTION_MANIFEST", "manifest value contains an alias cycle"
            )
        active.add(identity)
        try:
            return tuple(
                _freeze(item, active=active, count=count, depth=depth + 1) for item in value
            )
        finally:
            active.remove(identity)
    return value


def _is_json_value(value: Any) -> bool:
    if value is None or type(value) in {str, int, bool}:
        return True
    if type(value) is float:
        return math.isfinite(value)
    if isinstance(value, list | tuple):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, Mapping):
        return all(type(key) is str and _is_json_value(item) for key, item in value.items())
    return False


def _plain_json_value(value: Any) -> Any:
    """Detach frozen manifest values before hashing or returning provenance."""
    if isinstance(value, Mapping):
        return {str(key): _plain_json_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain_json_value(item) for item in value]
    return value


def _nonempty_string(value: object, name: str) -> str:
    if type(value) is not str or not value.strip():
        examples = {
            "title": "title: Observed events",
            "semantic_profile": "semantic_profile: records",
            "lifecycle": "lifecycle: active",
            "storage.strategy": "strategy: markdown-items",
        }
        raise CollectionError(
            "INVALID_COLLECTION_MANIFEST",
            f"{name} must be a non-empty string",
            {
                "field": name,
                "received": value,
                "expected": "non-empty string",
                "example": examples.get(name, f"{name}: <value>"),
            },
        )
    return value


def _nested_size(value: Mapping[str, Any], depth: int = 0) -> int:
    if depth > _MAX_SCHEMA_DEPTH:
        return _MAX_SCHEMA_FIELDS + 1
    total = 0
    for _key, item in value.items():
        total += 1
        if isinstance(item, Mapping):
            total += _nested_size(item, depth + 1)
        elif isinstance(item, list):
            total += len(item)
    return total


def _validate_item_key(value: object) -> None:
    if type(value) is not str or not value or len(value.encode("utf-8")) > _MAX_ITEM_KEY_BYTES:
        raise ValueError("item key must be a bounded non-empty string")


def raise_duplicate_ids(collection_ids: Iterable[str]) -> None:
    """Refuse a set of releasable manifests in which one collection identity appears twice."""
    seen: dict[str, int] = {}
    for collection_id in collection_ids:
        seen[collection_id] = seen.get(collection_id, 0) + 1
    duplicate_count = max(seen.values(), default=0)
    if duplicate_count > 1:
        raise CollectionError(
            "AMBIGUOUS_COLLECTION",
            f"collection identity appears in {duplicate_count} releasable manifests",
        )
