"""L6-only governance boundary shared by future Records command surfaces."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import sqlite3
import stat
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from functools import partial
from math import isfinite
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast, get_args
from urllib.parse import quote, unquote

from . import (
    access,
    automatic_collection,
    call_spans,
    capabilities,
    collection_claims,
    collection_profiles,
    context_refs,
    find_corpus,
    freshness,
    measurement_units,
    memory_refs,
    mutation_terminal,
    query_compat,
    query_data,
    record_formats,
    record_page,
    request_budget,
    state_paths,
    structure_promotion,
    vault,
)
from . import structured_collections as collections
from .collection_store import capability, connection, ownership
from .collection_store.preview import (
    QUERY_RECEIPT_BOUNDARY,
    bound_writer,
    canonical_read,
    is_unserved_notice,
    production_bound,
    require_file_collection,
    selected_writer,
)
from .collection_store.types import reference_fields
from .governance import egress, scrubber
from .governance.principal import OWNER_AUDIENCE, effective_principal, invocation_served
from .kbdir import managed_join, managed_split
from .query_compat import DEFAULT_DATE_COLUMN

_PUBLIC_LINK_INDEX_RAW_CANDIDATES = 512
_INTERNAL_LINK_INDEX_RAW_CANDIDATES = 4_096
_PUBLIC_LINK_INDEX_AUTHORIZED_CANDIDATES = 256
_INTERNAL_LINK_INDEX_AUTHORIZED_CANDIDATES = 2_048
_PUBLIC_LINK_INDEX_AUTHORIZED_BYTES = 4 * 1024 * 1024
_INTERNAL_LINK_INDEX_AUTHORIZED_BYTES = 32 * 1024 * 1024
_MAX_LINK_INDEX_ENTRY_BYTES = 256 * 1024
_PRESENTATION_FINDING_LIMIT = 128
#: Held references are a route back to a blocked candidate, not a listing of one.
_HELD_REFERENCE_LIMIT = 20
_OBSERVATION_REFERENCE_LIMIT = 20
#: Why coverage is unknown, and what ends it. A recompute ends an incomplete
#: projection by itself; only the owner's declaration ends the other one.
_UNKNOWN_COVERAGE = {
    "no_declaration": {
        "reason": "no_declaration",
        "next_action": (
            "When pages feed this collection, propose `claims.match` to the owner, with the "
            "type, category, project or page tags that those pages carry. Until it is declared, "
            "no page is compared with this collection."
        ),
    },
    "incomplete": {"reason": "incomplete"},
    "not_measured": {
        "reason": "not_measured",
        "next_action": (
            "This listing ran out of time before it compared this collection with pages. Inspect the "
            "collection on its own to read its coverage."
        ),
    },
}
MAX_DERIVED_VALUES = 12  # PROVISIONAL
MIN_CLAIM_TERMS = 2  # PROVISIONAL
_CLAIM_LISTS = frozenset({"tags", "terms", "entity_types", "evidence_kinds"})
_GENERIC_CLAIM_TERMS = frozenset({"other", "unknown"})


@dataclass(frozen=True, slots=True)
class _RecordEnvelope:
    payload: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return dict(self.payload)


_INSPECTION_KEYS = frozenset(
    {
        "kind",
        "report_only",
        "contract",
        "legacy",
        "snapshot",
        "source_versions",
        "diagnostics",
        "audit",
        "saved_views",
        "lifecycle_guards",
        "presentation",
        "observed_values",
        "coverage",
        "references",
        "inbound",
        "natural_key",
        "fields",
    }
)
_INSPECTION_VIEW_QUERY_KEYS = frozenset(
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
_INSPECTION_VIEW_FILTER_KEYS = frozenset({"column", "op", "value"})
# The query grammar's closed operator set.
_INSPECTION_VIEW_OPS = query_compat.OPS
_INSPECTION_INVALID = object()


#: Where the first Planning collection goes when a vault has none. A path, not a vocabulary: the agent may
#: name its own collection, and this is only the ready default it can call without guessing the layout.
_FIRST_PLANNING_FOLDER = "Planning/Inbox"


def _first_planning_collection_route() -> dict[str, Any]:
    """The one call that makes a vault's first Planning collection, spelled for the serving surface.

    Without it an empty inventory left the agent to guess a manifest path; real-model runs on 2026-12-15 sent
    `Planning/Tasks`, were refused as outside the vault, and saved a stated commitment as a plain note.
    """
    if not capabilities.has_doors():
        # The one tool that creates a plan here writes the collection itself.
        create = capabilities.active_tool("plan_memory", {"action": "create"})
        return {
            "state": "no_planning_collection",
            "say": f"No plan collection exists yet. To keep a commitment, create one with {create}, then add the item.",
        }
    path = managed_join(f"{_FIRST_PLANNING_FOLDER}/_collection.md")
    describe = capabilities.active_call_text("record_memory", {"action": "describe"})
    create = capabilities.active_tools_text("plan_memory", "write")
    return {
        "state": "no_planning_collection",
        "say": (
            f"No plan collection exists yet. To keep a commitment, create one with {create} (plans.create), "
            f"manifest_path {path!r} and the planning example from {describe} as manifest_text, then add the item."
        ),
        "manifest_path": path,
    }


def _inspection_string(value: Any, *, maximum: int, nonempty: bool = True) -> str | None:
    if type(value) is not str:
        return None
    try:
        if len(value.encode("utf-8")) > maximum:
            return None
    except UnicodeEncodeError:
        return None
    if nonempty and not value:
        return None
    return value


def _inspection_path(value: Any) -> str | None:
    path = _inspection_string(value, maximum=2_048)
    if (
        path is None
        or path.startswith(("/", "\\"))
        or re.match(r"^[A-Za-z]:", path) is not None
        or "\\" in path
        or "\0" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        return None
    return path


def _inspection_hash(value: Any) -> str | None:
    return value if type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) else None


def _inspection_identifier(value: Any) -> str | None:
    normalized = memory_refs.normalize_id(value)
    return normalized if normalized == value else None


def _inspection_json(value: Any, *, depth: int = 0, nodes: list[int] | None = None) -> Any:
    """Return only bounded plain JSON; never stringify an arbitrary object."""
    nodes = [0] if nodes is None else nodes
    nodes[0] += 1
    if nodes[0] > 256 or depth > 8:
        return _INSPECTION_INVALID
    if value is None or type(value) in {bool, int}:
        return value
    if type(value) is float:
        return value if isfinite(value) else _INSPECTION_INVALID
    if type(value) is str:
        return value if len(value.encode("utf-8")) <= 16 * 1024 else _INSPECTION_INVALID
    if isinstance(value, list | tuple):
        list_result = [_inspection_json(item, depth=depth + 1, nodes=nodes) for item in value]
        return (
            list_result
            if all(item is not _INSPECTION_INVALID for item in list_result)
            else _INSPECTION_INVALID
        )
    if isinstance(value, Mapping):
        mapping_result: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str or len(key.encode("utf-8")) > 512:
                return _INSPECTION_INVALID
            projected = _inspection_json(item, depth=depth + 1, nodes=nodes)
            if projected is _INSPECTION_INVALID:
                return _INSPECTION_INVALID
            mapping_result[key] = projected
        return mapping_result
    return _INSPECTION_INVALID


def _inspection_field_name(value: Any) -> str | None:
    return _inspection_string(value, maximum=128)


def _inspection_fields(value: Any) -> dict[str, dict[str, Any]] | None:
    """Rebuild the fields that `inspection_schema` reports: each one's type, unit and required flag."""
    if not isinstance(value, Mapping) or len(value) > collections._MAX_SCHEMA_FIELDS:
        return None
    normalized: dict[str, dict[str, Any]] = {}
    for name, spec in value.items():
        if (
            _inspection_field_name(name) is None
            or not isinstance(spec, Mapping)
            or not {"type"} <= set(spec) <= {"type", "unit", "required"}
            or any(_inspection_string(spec[part], maximum=512) is None for part in set(spec) - {"required"})
            or spec.get("required", True) is not True
        ):
            return None
        normalized[name] = dict(spec)
    return normalized


def _inspection_observed_values(value: Any) -> dict[str, dict[str, Any]] | None:
    """Re-validate the free-string vocabulary summary before it reaches egress."""
    if not isinstance(value, Mapping) or len(value) > collections._MAX_SCHEMA_FIELDS:
        return None
    normalized: dict[str, dict[str, Any]] = {}
    for name, summary in value.items():
        field = _inspection_field_name(name)
        if (
            field is None
            or not isinstance(summary, Mapping)
            or set(summary) != {"values", "truncated"}
            or type(summary.get("truncated")) is not bool
            or not isinstance(summary.get("values"), list)
            or len(summary["values"]) > record_formats._MAX_OBSERVED_VALUES
        ):
            return None
        entries: list[dict[str, Any]] = []
        for entry in summary["values"]:
            if not isinstance(entry, Mapping) or set(entry) != {
                "value",
                "count",
                "value_truncated",
            }:
                return None
            # Deliberately looser than the producer's 120-CHARACTER cut: this is a
            # byte ceiling on a string that may be 120 wide characters, so it must
            # not double as a re-assertion of the cut.
            observed = _inspection_string(entry.get("value"), maximum=512)
            count, cut = entry.get("count"), entry.get("value_truncated")
            if observed is None or type(count) is not int or count < 1 or type(cut) is not bool:
                return None
            # Distinctness is NOT asserted here: two distinct values sharing the
            # display window collapse to the same display string, and both are
            # flagged. The invariant lives at the producer instead --
            # observed_field_values keys its counter on the full stripped
            # value, so one entry per distinct full value is structural.
            entries.append({"value": observed, "count": count, "value_truncated": cut})
        normalized[field] = {"values": entries, "truncated": summary["truncated"]}
    return normalized


def _inspection_claims(value: Any) -> dict[str, list[str]] | None:
    if not isinstance(value, Mapping) or set(value) - _CLAIM_LISTS:
        return None
    claims: dict[str, list[str]] = {}
    for name, raw in value.items():
        if not isinstance(raw, list) or len(raw) > 24:
            return None
        entries = [_inspection_string(entry, maximum=512, nonempty=False) for entry in raw]
        if any(entry is None for entry in entries):
            return None
        claims[str(name)] = [entry for entry in entries if entry is not None]
    return claims


def _inspection_declared_capture(value: Any) -> dict[str, str] | None:
    """The `capture` block as the manifest declares it: one bounded reference, never resolved here."""
    if not isinstance(value, Mapping) or set(value) != {"method"}:
        return None
    method = value["method"]
    # The manifest parser bounds the reference in characters; inspection holds it to the same bound.
    if type(method) is not str or not method or len(method) > collections.MAX_CAPTURE_METHOD_CHARS:
        return None
    return {"method": method}


def declared_claims(claims: Mapping[str, Iterable[str]] | None) -> frozenset[str]:
    """The claim terms a manifest's `claims` lists declare, compared as `effective_claims` compares them."""
    terms: set[str] = set()
    for values in (claims or {}).values():
        terms.update(collection_claims.normalize_terms(values))
    return frozenset(terms - structure_promotion.BREADTH_TAGS - _GENERIC_CLAIM_TERMS)


def effective_claims(
    manifest: collections.CollectionManifest,
    observed: Mapping[str, Mapping[Any, Any]] | None,
) -> frozenset[str]:
    """Return declared plus recurring observed claim terms from complete values."""
    declared = declared_claims(manifest.claims)
    if observed is None:
        return declared
    terms = set(declared)

    for name, spec in manifest.schema.fields.items():
        counts = observed.get(name)
        if not isinstance(counts, Mapping) or "values" in counts or "truncated" in counts:
            continue
        eligible = spec.type == "enum" or spec.type == "string"
        eligible = eligible or (
            name == "tags"
            and spec.type == "array"
            and spec.items is not None
            and spec.items.type == "string"
        )
        if not eligible or (spec.type == "string" and len(counts) > MAX_DERIVED_VALUES):
            continue
        for value, count in counts.items():
            if type(count) is not int or count < 2 or type(value) not in {str, int, float, bool}:
                continue
            terms.update(collection_claims.normalize_terms([value]))
    return frozenset(terms - structure_promotion.BREADTH_TAGS - _GENERIC_CLAIM_TERMS)


def is_routing_target(
    manifest: collections.CollectionManifest, claims: Iterable[str]
) -> bool:
    """Active, and claiming enough vocabulary or declaring `claims.match` membership."""
    return manifest.lifecycle == "active" and (
        len(frozenset(claims)) >= MIN_CLAIM_TERMS or bool(manifest.claim_match)
    )


def _inspection_legacy_identifier(value: Any) -> str | None:
    if type(value) is not str or not value.startswith("legacy-"):
        return None
    suffix = value.removeprefix("legacy-")
    return value if _inspection_identifier(suffix) == suffix else None


def _inspection_saved_view(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping) or set(value) != {"name", "definition", "identity"}:
        return None
    name = _inspection_string(value.get("name"), maximum=128)
    identity = _inspection_hash(value.get("identity"))
    definition = value.get("definition")
    if name is None or identity is None or not isinstance(definition, Mapping):
        return None
    if set(definition) - {"query", "source_snapshot"} or "query" not in definition:
        return None
    query = definition.get("query")
    if not isinstance(query, Mapping) or not query or set(query) - _INSPECTION_VIEW_QUERY_KEYS:
        return None
    normalized_query: dict[str, Any] = {}
    for key, value_ in query.items():
        if key == "filters":
            if not isinstance(value_, list) or len(value_) > 32:
                return None
            filters: list[dict[str, Any]] = []
            for raw in value_:
                if not isinstance(raw, Mapping) or set(raw) - _INSPECTION_VIEW_FILTER_KEYS:
                    return None
                column = _inspection_field_name(raw.get("column"))
                operation = raw.get("op")
                if (
                    column is None
                    or type(operation) is not str
                    or operation not in _INSPECTION_VIEW_OPS
                ):
                    return None
                if operation not in {"exists", "missing"} and "value" not in raw:
                    return None
                if "value" in raw:
                    projected = _inspection_json(raw["value"])
                    if projected is _INSPECTION_INVALID:
                        return None
                    filters.append({"column": column, "op": operation, "value": projected})
                else:
                    filters.append({"column": column, "op": operation})
            normalized_query[key] = filters
        elif key == "columns":
            if not isinstance(value_, list) or not value_ or len(value_) > 128:
                return None
            columns = [_inspection_field_name(column) for column in value_]
            if any(column is None for column in columns) or len(set(columns)) != len(columns):
                return None
            normalized_query[key] = [column for column in columns if column is not None]
        elif key in {"sort_by", "date_column"}:
            column = _inspection_field_name(value_)
            if column is None:
                return None
            normalized_query[key] = column
        elif key in {"date_from", "date_to", "aggregate"}:
            text = _inspection_string(value_, maximum=256)
            if text is None:
                return None
            normalized_query[key] = text
        elif key in {"descending", "expand_children"}:
            if type(value_) is not bool:
                return None
            normalized_query[key] = value_
        elif key == "expand_child":
            column = _inspection_field_name(value_)
            if column is None:
                return None
            normalized_query[key] = column
        elif key == "limit":
            if type(value_) is not int or not 1 <= value_ <= query_data.HARD_ROW_CAP:
                return None
            normalized_query[key] = value_
    normalized: dict[str, Any] = {
        "name": name,
        "definition": {"query": normalized_query},
        "identity": identity,
    }
    if "source_snapshot" in definition:
        snapshot = _inspection_hash(definition["source_snapshot"])
        if snapshot is None:
            return None
        normalized["definition"]["source_snapshot"] = snapshot
    return normalized


def _inspection_plan_descriptor(value: Any) -> dict[str, Any] | None:
    if (
        not isinstance(value, Mapping)
        or not set(value) <= {"reference", "query", "join"}
        or not {
        "reference",
        "query",
        }
        <= set(value)
    ):
        return None
    join = _inspection_plan_join(value["join"]) if "join" in value else None
    if "join" in value and join is None:
        return None
    reference = _opaque_plan_reference(value.get("reference"))
    query = value.get("query")
    if (
        reference is None
        or not isinstance(query, Mapping)
        or not query
        or set(query) - {"filters", "limit"}
    ):
        return None
    limit = query.get("limit")
    if type(limit) is not int or not 1 <= limit <= query_data.HARD_ROW_CAP:
        return None
    normalized_query: dict[str, Any] = {"limit": limit}
    if "filters" in query:
        filters = query["filters"]
        if not isinstance(filters, Mapping) or len(filters) > 128:
            return None
        normalized_filters: dict[str, Any] = {}
        for name, filter_value in filters.items():
            field = _inspection_field_name(name)
            projected = _inspection_json(filter_value)
            if field is None or projected is _INSPECTION_INVALID:
                return None
            normalized_filters[field] = projected
        normalized_query = {"filters": normalized_filters, "limit": limit}
    descriptor = {"reference": reference, "query": normalized_query}
    if join is not None:
        descriptor["join"] = join
    return descriptor


def _inspection_plan_join(value: Any) -> dict[str, str] | None:
    """Re-validate the authored join on the way out; no Planning side is read."""
    if not isinstance(value, Mapping) or not 1 <= len(value) <= 4:
        return None
    join: dict[str, str] = {}
    for record_field, plan_field in value.items():
        field = _inspection_field_name(record_field)
        if (
            field is None
            or type(plan_field) is not str
            or not plan_field.strip()
            or len(plan_field.encode("utf-8")) > 128
        ):
            return None
        join[field] = plan_field
    return join


def _inspection_scalar(value: Any) -> bool:
    return value is None or type(value) in (str, int, float, bool)


def _inspection_key(value: Any) -> bool:
    """Whether an unresolved composite value's ``key`` is absent or a bounded mapping of scalars."""
    return value is None or (
        isinstance(value, Mapping) and len(value) <= 16
        and all(type(name) is str and _inspection_scalar(part) for name, part in value.items()))


def valid_call_route(value: Any) -> bool:
    """Whether ``value`` has a shape of `capabilities.active_call_route`: a call, or the app that can make it."""
    if not isinstance(value, Mapping):
        return False
    if set(value) == {"use"}:
        return type(value["use"]) is str
    return set(value) == {"tool", "args"} and type(value["tool"]) is str and isinstance(value["args"], Mapping)


def _unresolved_rest(value: Any) -> bool:
    """Whether a cut list of unresolved values names its remaining rows by closed entries of one call each."""
    return isinstance(value, list) and len(value) <= 16 and all(
        isinstance(item, Mapping) and set(item) == {"reference", "shows", "call"}
        and type(item["reference"]) is str and type(item["shows"]) is str
        and valid_call_route(item["call"])
        for item in value
    )


def inspection_references(value: Any) -> list[dict[str, Any]] | None:
    """Bounded declared-reference report entries: scalars and one level of bounded containers."""
    if not isinstance(value, list) or len(value) > 64:
        return None
    out: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping) or len(item) > 32:
            return None
        normalized: dict[str, Any] = {}
        for key, entry in item.items():
            if type(key) is not str or len(key.encode("utf-8")) > 64:
                return None
            if _inspection_scalar(entry):
                if type(entry) is str and len(entry.encode("utf-8")) > 256:
                    return None
                normalized[key] = entry
            elif isinstance(entry, Mapping) and len(entry) <= 16:
                if any(type(k) is not str for k in entry):
                    return None
                nested = {}
                for k2, v2 in entry.items():
                    if _inspection_scalar(v2):
                        nested[k2] = v2
                    elif k2 == "rest" and _unresolved_rest(v2):
                        nested[k2] = v2
                    elif isinstance(v2, list) and len(v2) <= 64 and all(
                        isinstance(v3, Mapping) and set(v3) - {"value", "rows", "reference", "key"} == set()
                        and all(_inspection_scalar(x) for name, x in v3.items() if name != "key")
                        and _inspection_key(v3.get("key"))
                        for v3 in v2
                    ):
                        nested[k2] = [{name: dict(x) if name == "key" else x for name, x in v3.items()} for v3 in v2]
                    else:
                        return None
                normalized[key] = nested
            else:
                return None
        out.append(normalized)
    return out


def inspection_inbound(value: Any) -> dict[str, Any] | None:
    """The bounded inbound report: up to INBOUND_LIMIT declarations, plus truncation and total."""
    from .collection_store.reference_index import INBOUND_LIMIT

    if not isinstance(value, Mapping) or set(value) != {"declarations", "truncated", "total"}:
        return None
    items, truncated, total = value["declarations"], value["truncated"], value["total"]
    if (not isinstance(items, list) or len(items) > INBOUND_LIMIT or type(truncated) is not bool
            or type(total) is not int or total < len(items)
            or truncated != (total > INBOUND_LIMIT)):
        return None
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping) or set(item) != {"collection", "field", "state"}:
            return None
        if type(item["collection"]) is not str or type(item["field"]) is not str:
            return None
        if item["state"] not in {"ready", "warming"}:
            return None
        out.append({"collection": item["collection"], "field": item["field"],
                    "state": item["state"]})
    return {"declarations": out, "truncated": truncated, "total": total}


def _validate_record_inspection(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Reconstruct the report-only inspection union before it reaches egress."""
    kind = payload.get("kind")
    if (
        set(payload) - _INSPECTION_KEYS
        or type(kind) is not str
        or kind not in {"collection", "legacy_tracker"}
    ):
        return None
    if payload.get("report_only") is not True or not isinstance(
        payload.get("source_versions"), list
    ):
        return None
    versions = payload["source_versions"]
    if len(versions) > _MAX_ITEM_ENTRIES:
        return None
    normalized_versions: list[dict[str, str]] = []
    seen_paths: set[str] = set()
    for value in versions:
        if not isinstance(value, Mapping) or set(value) != {"path", "hash"}:
            return None
        path, digest = _inspection_path(value.get("path")), _inspection_hash(value.get("hash"))
        if path is None or digest is None or path in seen_paths:
            return None
        seen_paths.add(path)
        normalized_versions.append({"path": path, "hash": digest})
    diagnostics = payload.get("diagnostics")
    if not isinstance(diagnostics, list) or len(diagnostics) > 64:
        return None
    normalized_diagnostics: list[dict[str, str]] = []
    for value in diagnostics:
        if not isinstance(value, Mapping) or set(value) != {"code", "reason"}:
            return None
        code, reason = (
            _inspection_string(value.get("code"), maximum=128),
            _inspection_string(value.get("reason"), maximum=512),
        )
        if code is None or reason is None or re.fullmatch(r"[A-Z][A-Z0-9_]*", code) is None:
            return None
        normalized_diagnostics.append({"code": code, "reason": reason})
    audit = payload.get("audit")
    if not isinstance(audit, Mapping) or set(audit) - {
        "status",
        "gaps",
        "discontinuity",
        "discontinuities",
    }:
        return None
    status, gaps = audit.get("status"), audit.get("gaps")
    if (
        type(status) is not str
        or status
        not in {"baseline", "ok", "gap", "acknowledged_gap", "history_incomplete", "not_applicable"}
        or not isinstance(gaps, list)
        or len(gaps) > 32
    ):
        return None
    if status in {"history_incomplete", "not_applicable"} and gaps:
        return None
    normalized_gaps = [_inspection_string(gap, maximum=256) for gap in gaps]
    if any(gap is None for gap in normalized_gaps):
        return None
    guards = payload.get("lifecycle_guards")
    if guards is not None and (
        not isinstance(guards, Mapping)
        or set(guards) != {"expected_manifest_hash", "expected_container_hash"}
        or any(_inspection_hash(guards.get(name)) is None for name in guards)
    ):
        return None
    views = payload.get("saved_views")
    if not isinstance(views, list) or len(views) > 32:
        return None
    normalized_views = [_inspection_saved_view(view) for view in views]
    if any(view is None for view in normalized_views):
        return None
    references = payload.get("references")
    normalized_references = inspection_references(references) if references is not None else None
    inbound = payload.get("inbound")
    normalized_inbound = inspection_inbound(inbound) if inbound is not None else None
    if inbound is not None and normalized_inbound is None:
        return None
    if references is not None and normalized_references is None:
        return None
    presentation = payload.get("presentation")
    if presentation is not None and (
        not isinstance(presentation, Mapping)
        or not valid_presentation_shape(presentation)
    ):
        return None
    items, counts = (
        (presentation.get("items"), presentation.get("counts"))
        if isinstance(presentation, Mapping)
        else ([], {})
    )
    states = {
        "missing",
        "stale",
        "stale_recipe",
        "stale_item",
        "authored_presentation",
        "malformed",
        "unrenderable",
        "unresolved_relationship",
        "filename_drift",
        "filename_collision",
        "orphan_presentation",
    }
    if (
        not isinstance(items, list)
        or len(items) > _PRESENTATION_FINDING_LIMIT
        or not isinstance(counts, Mapping)
        or (presentation is not None and type(presentation.get("truncated")) is not bool)
    ):
        return None
    normalized_presentation: list[dict[str, Any]] = []
    for item in items:
        if (
            not isinstance(item, Mapping)
            or set(item) - {"item_key", "path", "version", "state", "remedy", "location"}
            or not {"item_key", "path", "version", "state", "remedy"} <= set(item)
        ):
            return None
        key, path, version, state = (
            _inspection_string(item.get("item_key"), maximum=512),
            _inspection_path(item.get("path")),
            _inspection_hash(item.get("version")),
            item.get("state"),
        )
        if key is None or path is None or version is None or state not in states:
            return None
        remedies = {
            "guarded_refresh",
            "rebaseline_then_refresh",
            "repair_markers_then_refresh",
            "guarded_value_update",
            "guarded_manifest_revision",
            "structured_files_preview",
        }
        remedy = item.get("remedy")
        if remedy not in remedies:
            return None
        normalized_item: dict[str, Any] = {
            "item_key": key,
            "path": path,
            "version": version,
            "state": state,
            "remedy": remedy,
        }
        location = item.get("location")
        if location is not None:
            if (
                state != "unrenderable"
                or not isinstance(location, Mapping)
                or set(location) != {"table", "column", "child_index"}
                or _inspection_string(location.get("table"), maximum=128) is None
                or _inspection_string(location.get("column"), maximum=128) is None
                or type(location.get("child_index")) is not int
                or location["child_index"] < 0
            ):
                return None
            normalized_item["location"] = dict(location)
        normalized_presentation.append(normalized_item)
    if presentation is not None and (not counts or not set(counts) <= states):
        return None
    normalized_counts = {state: counts[state] for state in counts}
    if any(type(value) is not int or value < 0 for value in normalized_counts.values()):
        return None
    snapshot = payload.get("snapshot")
    if snapshot is not None and _inspection_hash(snapshot) is None:
        return None
    natural_key, fields = payload.get("natural_key"), payload.get("fields")
    normalized_fields = None if fields is None else _inspection_fields(fields)
    if fields is not None and normalized_fields is None:
        return None
    if natural_key is not None and (
        type(natural_key) is not list
        or any(type(name) is not str or name not in (normalized_fields or {}) for name in natural_key)
    ):
        return None
    observed_values = payload.get("observed_values")
    normalized_observed = (
        None if observed_values is None else _inspection_observed_values(observed_values)
    )
    if observed_values is not None and normalized_observed is None:
        return None
    coverage = payload.get("coverage")
    normalized_coverage = None if coverage is None else _inspection_coverage(coverage)
    if coverage is not None and normalized_coverage is None:
        return None
    contract, legacy = payload.get("contract"), payload.get("legacy")
    if kind == "collection":
        if legacy is not None or not isinstance(contract, Mapping):
            return None
        if set(contract) - {
            "collection_id",
            "path",
            "title",
            "semantic_profile",
            "schema_version",
            "storage",
            "plans",
            "claims",
            "capture",
        } or not {
            "collection_id",
            "path",
            "title",
            "semantic_profile",
            "schema_version",
            "storage",
            "plans",
        } <= set(contract):
            return None
        collection_id = _inspection_identifier(contract.get("collection_id"))
        path, title = (
            _inspection_path(contract.get("path")),
            _inspection_string(contract.get("title"), maximum=512),
        )
        profile, version, storage = (
            contract.get("semantic_profile"),
            contract.get("schema_version"),
            contract.get("storage"),
        )
        if (
            collection_id is None
            or path is None
            or not path.endswith("/_collection.md")
            or title is None
            or type(profile) is not str
            or profile not in {"records", "planning"}
            or type(version) is not int
            or not 1 <= version <= 1_000_000
            or not isinstance(storage, Mapping)
            or set(storage) != {"strategy", "source", "format_version"}
        ):
            return None
        strategy, source, format_version = (
            storage.get("strategy"),
            _inspection_path(storage.get("source")),
            storage.get("format_version"),
        )
        if (
            type(strategy) is not str
            or strategy not in collections.SUPPORTED_STORAGE
            or source is None
            or format_version != 1
        ):
            return None
        plans = contract.get("plans")
        if not isinstance(plans, list) or len(plans) > 32:
            return None
        normalized_plans = [_inspection_plan_descriptor(plan) for plan in plans]
        if any(plan is None for plan in normalized_plans):
            return None
        claims = _inspection_claims(contract.get("claims")) if "claims" in contract else None
        if "claims" in contract and claims is None:
            return None
        capture = _inspection_declared_capture(contract.get("capture")) if "capture" in contract else None
        if "capture" in contract and capture is None:
            return None
        normalized_contract: dict[str, Any] | None = {
            "collection_id": collection_id,
            "path": path,
            "title": title,
            "semantic_profile": profile,
            "schema_version": version,
            "storage": {"strategy": strategy, "source": source, "format_version": format_version},
            "plans": [plan for plan in normalized_plans if plan is not None],
            **({"claims": claims} if claims is not None else {}),
            **({"capture": capture} if capture is not None else {}),
        }
        normalized_legacy: dict[str, Any] | None = None
        if status == "not_applicable":
            return None
    else:
        if (
            contract is not None
            or not isinstance(legacy, Mapping)
            or set(legacy) != {"collection_id", "path", "inspect_only"}
        ):
            return None
        collection_id, path = (
            _inspection_legacy_identifier(legacy.get("collection_id")),
            _inspection_path(legacy.get("path")),
        )
        if (
            collection_id is None
            or path is None
            or legacy.get("inspect_only") is not True
            or snapshot is not None
            or normalized_observed is not None
            or normalized_versions
            or normalized_views
            or status != "not_applicable"
        ):
            return None
        normalized_contract = None
        normalized_legacy = {"collection_id": collection_id, "path": path, "inspect_only": True}
    normalized_audit: dict[str, Any] = {
        "status": status,
        "gaps": [gap for gap in normalized_gaps if gap is not None],
    }
    if status == "acknowledged_gap" and isinstance(audit.get("discontinuity"), Mapping):
        discontinuity = audit["discontinuity"]
        required = {
            "provenance_continuity",
            "prior_head",
            "acknowledged_gap_codes",
            "rationale",
            "checkpoint_transition",
            "gap_fingerprint",
            "checkpoint_snapshot_hash",
        }
        if (
            set(discontinuity) != required
            or discontinuity.get("provenance_continuity") is not False
        ):
            return None
        normalized_audit["discontinuity"] = dict(discontinuity)
        discontinuities = audit.get("discontinuities", [discontinuity])
        if not isinstance(discontinuities, list) or not 1 <= len(discontinuities) <= 16:
            return None
        normalized_audit["discontinuities"] = [
            dict(item) for item in discontinuities if isinstance(item, Mapping)
        ]
        if len(normalized_audit["discontinuities"]) != len(discontinuities):
            return None
    elif status == "acknowledged_gap":
        return None
    result: dict[str, Any] = {
        "kind": kind,
        "report_only": True,
        "contract": normalized_contract,
        **({"natural_key": list(natural_key)} if natural_key is not None else {}),
        **({"fields": normalized_fields} if normalized_fields is not None else {}),
        "legacy": normalized_legacy,
        "snapshot": snapshot,
        "source_versions": normalized_versions,
        "diagnostics": normalized_diagnostics,
        "audit": normalized_audit,
        "saved_views": [view for view in normalized_views if view is not None],
        **(
            {
                "presentation": {
                    "items": normalized_presentation,
                    "counts": normalized_counts,
                    "truncated": presentation["truncated"],
                    **{name: presentation[name] for name in _PRESENTATION_REST if name in presentation},
                }
            }
            if presentation is not None
            else {}
        ),
        **({"lifecycle_guards": dict(guards)} if guards is not None else {}),
        **({"observed_values": normalized_observed} if normalized_observed is not None else {}),
        **({"coverage": normalized_coverage} if normalized_coverage is not None else {}),
        **({"references": normalized_references} if normalized_references is not None else {}),
        **({"inbound": normalized_inbound} if normalized_inbound is not None else {}),
    }
    return result


def _inspection_coverage(value: Any) -> dict[str, Any] | None:
    """Rebuild the coverage block; a reference names a candidate, never its values."""
    if not isinstance(value, Mapping):
        return None
    explained = {key: value[key] for key in ("reason", "next_action") if key in value}
    if set(value) - set(explained) != {
        "committed",
        "held",
        "held_refs",
        "unreadable",
        "unreflected",
        "unreflected_refs",
        "pending",
        "pending_refs",
        "state",
    }:
        return None
    committed, held, references = value["committed"], value["held"], value["held_refs"]
    unreadable = value["unreadable"]
    unreflected, pending = value["unreflected"], value["pending"]
    unreflected_refs, pending_refs = value["unreflected_refs"], value["pending_refs"]
    if (
        type(committed) is not int
        or committed < 0
        or type(held) is not int
        or held < 0
        or type(unreadable) is not int
        or not 0 <= unreadable <= held
        or not isinstance(references, list)
        or len(references) > _HELD_REFERENCE_LIMIT
        or len(references) > held
        or not _observation_count(unreflected, unreflected_refs)
        or not _observation_count(pending, pending_refs)
        or value.get("state") not in {"complete", "partial", "blocked", "unknown"}
        # Only an unknown state is explained, and only by what `observation_coverage` says.
        or explained
        not in (_UNKNOWN_COVERAGE.values() if value["state"] == "unknown" else ({},))
        or not all(
            context_refs.parse_ref(ref) is not None and len(ref) <= 256
            for ref in [*unreflected_refs, *pending_refs]
        )
    ):
        return None
    normalized: list[dict[str, Any]] = []
    for reference in references:
        if not isinstance(reference, Mapping) or set(reference) != {
            "held_id",
            "held_at",
            "attempted_action",
            "diagnostics",
        }:
            return None
        held_id = _inspection_identifier(reference.get("held_id"))
        held_at = _inspection_string(reference.get("held_at"), maximum=64)
        action = reference.get("attempted_action")
        summary = _inspection_string(
            reference.get("diagnostics"), maximum=256, nonempty=False
        )
        if held_id is None or held_at is None or action not in {"append", "update"}:
            return None
        if summary is None:
            return None
        normalized.append(
            {
                "held_id": held_id,
                "held_at": held_at,
                "attempted_action": action,
                "diagnostics": summary,
            }
        )
    return {
        "committed": committed,
        "held": held,
        "unreadable": unreadable,
        "held_refs": normalized,
        "unreflected": unreflected,
        "unreflected_refs": list(unreflected_refs),
        "pending": pending,
        "pending_refs": list(pending_refs),
        "state": value["state"],
        **explained,
    }


def _observation_count(count: Any, references: Any) -> bool:
    """Whether a count and its references fit each other; an unknown count is null, never 0."""
    return (
        isinstance(references, list)
        and len(references) <= _OBSERVATION_REFERENCE_LIMIT
        and (count is None or (type(count) is int and count >= len(references)))
    )


egress.register_projector(
    "record_query",
    (
        "collection_id",
        "snapshot",
        "rows",
        "returned",
        "total_matched",
        "truncated",
        "continuation",
        "derived",
        "rendered",
        "aggregate",
        "query",
        "source_versions",
        "view",
        "agent_history",
        "unresolved_links",
        "links_without_page",
        "units",
        "unresolved_units",
        "projection",
    ),
)
egress.register_projector(
    "record_inspection",
    (
        "kind",
        "report_only",
        "contract",
        "legacy",
        "snapshot",
        "source_versions",
        "diagnostics",
        "audit",
        "saved_views",
        "lifecycle_guards",
        "presentation",
        "observed_values",
        "coverage",
        "references",
        "inbound",
        "natural_key",
        "fields",
    ),
    validator=_validate_record_inspection,
)
egress.register_projector(
    "record_manifest",
    ("collection_id", "path", "title", "storage", "templates", "plans", "views", "governance"),
)
egress.register_projector("record_template", ("collection_id", "path", "content"))
egress.register_projector(
    "record_mutation",
    (
        "operation",
        "collection_id",
        "item_key",
        "held_id",
        "before_item_hash",
        "after_item_hash",
        "before_manifest_hash",
        "after_manifest_hash",
        "before_container_hash",
        "after_container_hash",
        "affected_paths",
        "payload_hash",
        "outcome",
        "audit_correlation",
        "named_item_hash",
        "applied_to_current",
        "continuity",
        "acknowledged_gap_codes",
        "gap_fingerprint",
        "checkpoint_snapshot_hash",
        "minimum_reader_version",
    ),
)


#: Item entries a Records operation will enumerate before it refuses.
_MAX_ITEM_ENTRIES = 2_000

def full_release_filter(vault_root: Path, *, items_under: str | None = None) -> Callable[[str], bool]:
    """Return the Records full-content gate without the normal L5 walk floor.

    The policy is loaded ONCE for the life of the filter and handed to every
    decision, the way `egress.release_walk_filter` already does for a walk. The
    plane does not move while one pass runs, and the per-path load was 7,480
    authoring-guard probes -- 8.9 s -- of a single structured write's delta.
    Semantics are untouched: the same `refuse_if_excluded` and the same
    `LEVEL_FULL` floor, decided against the same policy every path would have
    loaded for itself.
    """
    root = Path(vault_root)
    writer = bound_writer(root)
    if writer is not None:
        def canonical_allowed(relative: str) -> bool:
            with writer.read_snapshot():
                return writer._operation.allows_file(relative)
        return canonical_allowed
    policy = egress.policy_module.load(root)
    tombstones = egress.lifecycle.tombstoned_paths(root)

    def allowed(relative: str) -> bool:
        return not _access_refused(root, relative) and _file_mode_full(
            root, relative, policy=policy, tombstones=tombstones, item=_within(relative, items_under)
        )

    return allowed


def _file_mode_full(
    root: Path, relative: str, *, policy: Any | None, tombstones: frozenset[str] | None,
    receipt: bool = False, item: bool = False,
) -> bool:
    """Whether a vault without a bound store writer releases `relative` whole to the caller.

    A Markdown page is placed by its bytes, as a read of it places it; this is the one place that
    asks, so the full-content filter and the per-item authorizer cannot disagree. `item` marks a
    Records item reader, the one caller for which the owner keeps an item whose bytes it refuses.
    Debt: these item readers still decide with the plain verdict (`full_release_filter` without
    `items_under`), so they skip such an item for its owner instead of reporting its error: the planning
    add, update and triage validation snapshots, `plan_progress`, the `working_set_index` planning pages,
    `agent_audit_history`, the audit-chain check and the inventory counts.
    """
    return (
        egress.release_level_for_file(
            root, relative, receipt_decision="release_authorized" if receipt else None,
            policy=policy, tombstones=tombstones, keep_unreadable_for_owner=item,
        )
        == egress.LEVEL_FULL
    )


#: The policy and tombstone set one Records operation decided against, keyed by
#: vault root. Both are read once per pass because the plane does not move
#: while the pass runs; per-path they cost a governance-root probe and a stat of
#: every tombstone and event file, which made one append O(items).
_AUTHORIZATION_PASS: ContextVar[tuple[Path, Any, frozenset[str], dict[str, bool]] | None] = (
    ContextVar("exomem_records_authorization_pass", default=None)
)


def _access_refused(root: Path, relative: str) -> bool:
    """`access.refuse_if_excluded`, decided once per path within an authorization pass.

    The access policy is re-validated on every call, and one Records append asks the
    same question about every item three times (visibility, pre-commit, snapshot).
    """
    active = _AUTHORIZATION_PASS.get()
    if active is None or active[0] != Path(root):
        return access.refuse_if_excluded(root, relative)
    memo = active[3]
    refused = memo.get(relative)
    if refused is None:
        refused = memo[relative] = access.refuse_if_excluded(root, relative)
    return refused


@contextmanager
def authorization_pass(vault_root: Path) -> Iterator[None]:
    """Read the policy and tombstones once for every `_authorize` in the block."""
    root = Path(vault_root)
    active = _AUTHORIZATION_PASS.get()
    if active is not None and active[0] == root:
        yield
        return
    with state_paths.resolution_scope(), ownership.read_scope(root, finalize=True):
        token = _AUTHORIZATION_PASS.set(
            (root, egress.policy_module.load(root), egress.lifecycle.tombstoned_paths(root), {})
        )
        try:
            yield
        finally:
            _AUTHORIZATION_PASS.reset(token)


def _authorize(
    root: Path, relative: str, *, receipt: bool = False, policy: Any | None = None,
    items_under: str | None = None,
) -> bool:
    """Whether the caller may read `relative` whole.

    `items_under` is the item folder of the collection a Records item reader reads; a path inside it is
    decided as that reader's item (`_file_mode_full`), and any other path, such as a link target the same
    authorizer is handed, gets the plain verdict.
    """
    writer = bound_writer(root)
    if writer is not None:
        with writer.read_snapshot():
            return writer._operation.allows_file(relative)
    if _access_refused(root, relative):
        return False
    tombstones: frozenset[str] | None = None
    active = _AUTHORIZATION_PASS.get()
    if active is not None and active[0] == Path(root):
        if policy is None:
            policy = active[1]
        tombstones = active[2]
    return _file_mode_full(root, relative, policy=policy, tombstones=tombstones, receipt=receipt,
                           item=_within(relative, items_under))


def _items_under(manifest: collections.CollectionManifest) -> str | None:
    """The item folder of a collection whose items are Markdown files, else None.

    A markdown-log collection's source is its one log file, which every path check would match as "inside" it;
    only a markdown-items collection has item files that the item reader may keep for their owner.
    """
    return manifest.storage.source if manifest.storage.strategy == collections.MARKDOWN_ITEMS_STORAGE else None


def _within(relative: str, folder: str | None) -> bool:
    """Whether vault-relative `relative` lies inside vault-relative `folder`.

    A path that steps through `..` is outside: the text of `<folder>/../../Notes/X.md` starts in the folder,
    but the file it names does not, and a path the reader would never build gets the plain verdict. A path
    routed through a link is not resolved here: `content_permits` withholds it before the owner's keep.
    """
    if folder is None:
        return False
    path = PurePosixPath(relative)
    return ".." not in path.parts and path.is_relative_to(PurePosixPath(folder))


def released_collection(vault_root: Path, path: str) -> collections.CollectionManifest | None:
    """The manifest at ``path`` when the caller may read the collection, else None.

    It makes the two checks `query_collection` makes first, so a caller learns nothing from a collection's
    manifest (its title or its schema) beyond what its own query releases. A withheld collection, a missing one
    and a path that is no collection are the same None. Call it inside `authorization_pass`.
    """
    root = Path(vault_root)
    try:
        manifest = _resolve_released_collection(root, path, receipt=False)
    except collections.CollectionError as error:
        if error.code == "COLLECTION_NOT_FOUND":
            return None
        raise
    return manifest if _authorize(root, manifest.storage.source) else None


def path_released(vault_root: Path, relative: str) -> bool:
    """Whether the caller may read the file at ``relative``: the path-only check a query makes of each item file."""
    return _authorize(Path(vault_root), relative)


@dataclass(frozen=True, slots=True)
class LinkResolution:
    """What a link value names for one reader: `page` (with its path), `row` (with its label),
    `ambiguous` (with the visible candidate paths) or `none`."""

    kind: str
    path: str | None = None
    candidates: tuple[str, ...] = ()
    label: str | None = None


#: How a link projector that can borrow no published corpus gets its index. These are the
#: projector's own routes, each implemented below: walk the vault ("walk"), walk only when no corpus
#: is coming ("unless_corpus_coming", for a query, see `semantic_contract.link_corpus_coming`), or
#: never walk ("never").
ColdIndex = Literal["walk", "unless_corpus_coming", "never"]


@dataclass(slots=True)
class LinkText:
    """The stripped link values that a read showed as their saved text because they name no page the reader
    can open, and whether this reader may be shown such text at all.

    One read passes one to all its projectors, so related rows add to it and the reader is decided once.
    """

    root: Path
    shows: bool | None = None
    held: set[str] = dataclass_field(default_factory=set)

    def allowed(self) -> bool:
        """Whether nothing could be withheld from this reader, decided on the first value that names no page."""
        if self.shows is None:
            self.shows = not egress.caller_restricted(self.root, principal=effective_principal())
        return self.shows

    def shown_in(self, reply: Any) -> tuple[str, ...]:
        """The held texts that `reply` returns as a value at any depth, sorted: a row, a group, an aggregate
        or a related row. A query reads more rows than it returns, so the reply alone decides what it names."""
        found: set[str] = set()

        def walk(value: Any) -> None:
            if isinstance(value, str):
                if value.strip() in self.held:
                    found.add(value.strip())
            elif isinstance(value, Mapping):
                for item in value.values():
                    walk(item)
            elif isinstance(value, list | tuple):
                for item in value:
                    walk(item)

        if self.held:
            walk(reply)
        return tuple(sorted(found))


def marked_by_view(
    project: Callable[[Mapping[str, Any]], dict[str, Any]] | None, by_view: egress.StoredValuesByView,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """`project`, then each value of the row as a restricted caller reads it (`egress.stored_values_by_view`).

    Whatever the caller asks of the row is then a function of the marked text, never of the stored one.
    """
    return _MarkedRows(project, by_view)


class _MarkedRows:
    """The projector that `marked_by_view` gives, over one row or over many together."""

    def __init__(
        self, project: Callable[[Mapping[str, Any]], dict[str, Any]] | None, by_view: egress.StoredValuesByView,
    ) -> None:
        self._project, self._by_view = project, by_view
        if project is not None:
            self.__wrapped__ = project  # `query_data.prime_rows` finds the projector's `prime` behind it.

    def __call__(self, values: Mapping[str, Any]) -> dict[str, Any]:
        return self._by_view([values if self._project is None else self._project(values)])[0]

    def every(self, rows: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """This projector over each of `rows`, as `query_data.project_rows` asks it."""
        return self._by_view.each(rows if self._project is None else [self._project(row) for row in rows])


@dataclass(slots=True)
class _LinkProjector:
    root: Path
    # None for a projector that only resolves pages (`page_with_identity`) and projects no row.
    manifest: collections.CollectionManifest | None
    resolver: vault.WikilinkResolver
    memory_targets: Mapping[str, tuple[str, ...]]
    admitted: dict[str, bool]
    candidate_index_complete: bool | None
    verdicts: dict[str, bool]
    # Verdict per stripped raw value, so the many rows of one query that carry the same
    # link value resolve it once.
    by_value: dict[str, bool]
    policy: Any | None
    authorize_path: Callable[[str], bool] | None = None
    # Whether this reader may see a page, decided without a release receipt. It is the
    # visibility test for pages the projector only consults. `authorize_path` can carry
    # receipts, and a receipt claims a release, so it decides only a link's final target.
    visible_path: Callable[[str], bool] | None = None
    cold_index: ColdIndex = "walk"
    # Whether the published corpus was asked for yet, and whether this projector goes without the
    # index because a corpus is coming; both are settled once, on the first need.
    borrow_settled: bool = False
    corpus_coming: bool = False
    # Whether a walk for the index stopped at one of its caps, so links it did not index were withheld.
    walk_stopped_short: bool = False
    # The stripped link values withheld unchecked for want of the index, and what held each one that a
    # corpus coming or a walk that stopped short withheld: a top-level field by name, and a child column
    # by `id`, because two child tables may declare equal columns (`_link_fields` reads both).
    unchecked_values: set[str] = dataclass_field(default_factory=set)
    # Page references whose owners could not be read. A read shows such a value as saved text; an audit must not call it dead.
    unread_identities: set[str] = dataclass_field(default_factory=set)
    unchecked: set[str | int] = dataclass_field(default_factory=set)
    # The values shown as saved text because they name no page; `create` always sets it.
    link_text: LinkText | None = None
    # The published corpus generation lent for this projector's life, when the index came
    # from it instead of a walk, and its per-identity owner lookup.
    borrowed: Any | None = None
    owners_of: Callable[[str], tuple[str, ...] | None] | None = None
    # The retired item paths that this projector's links name, made on the first such link. It
    # reads each linked collection once for the whole query, however many of its rows are named.
    retired_links: Any | None = None
    # What `_decide` learned about each stripped value it let through or turned away, for `resolve`:
    # the visible page a value named, and the visible pages an ambiguous title matched.
    named_pages: dict[str, str] = dataclass_field(default_factory=dict)
    ambiguous_pages: dict[str, tuple[str, ...]] = dataclass_field(default_factory=dict)
    # The label of the row that a canonical row ref names for this reader, deferred until `resolve` shows it, or
    # None when the reader may not read the row: a read only decides whether a link names a readable row. Only a
    # creator that reads rows supplies it (`reference_resolution.row_labeller`, `row_labels.RowLabels`); without
    # one a row ref is withheld, as it was before rows resolved.
    row_label: Callable[[tuple[str, str, str]], Callable[[], str] | None] | None = None
    named_rows: dict[str, Callable[[], str]] = dataclass_field(default_factory=dict)
    # `authorize_path` for many paths at once, giving its answers (`OperationAuthorization.allows_files`). Only a
    # projector without `visible_path` takes one: `prime_links` then decides together the pages that links name.
    authorize_paths: Callable[[Iterable[str]], Mapping[str, bool]] | None = None
    # The link values `prime_links` has primed, so that projecting each row primes only what is new.
    primed: set[str] = dataclass_field(default_factory=set)
    # The fields that hold a reference to another item (`types.reference_fields`), which a row shows in the current
    # scheme as it shows a link's refs; `create` sets them from the manifest.
    references: frozenset[str] = frozenset()
    # What `_fields` worked out: a projector keeps its manifest for life.
    shapes: tuple[tuple[str, collections.FieldSpec, bool], ...] | None = None

    @classmethod
    def create(
        cls,
        root: Path,
        manifest: collections.CollectionManifest | None,
        *,
        policy: Any | None = None,
        cold_index: ColdIndex = "walk",
        authorize_path: Callable[[str], bool] | None = None,
        visible_path: Callable[[str], bool] | None = None,
        row_label: Callable[[tuple[str, str, str]], Callable[[], str] | None] | None = None,
        link_text: LinkText | None = None,
        authorize_paths: Callable[[Iterable[str]], Mapping[str, bool]] | None = None,
    ) -> _LinkProjector:
        # Keep the common numeric/event query path independent of vault-wide
        # link lookup. Even link-bearing collections defer that lookup until a
        # bare title or memory identity actually needs it.
        #
        # The lookup first borrows the published corpus generation, which costs no
        # walk. When none can be borrowed, `cold_index` decides whether it walks the
        # vault, within the caps below.
        #
        # A projector that does not walk starts in the existing "index incomplete"
        # state instead, so a bare title or memory reference resolves exactly as it
        # already does whenever a cold walk hits its cap mid-scan -- withheld -- and
        # `vault.walk_vault_md` is never called. A query names the fields it withheld
        # that way in `unresolved_links`, and refuses to select on them (`awaits_corpus`).
        # Path-shaped links never needed the index and keep resolving and being
        # authorized as today.
        empty = vault.WikilinkResolver.from_entries(root, ())
        return cls(root, manifest, empty, {}, {}, None, {}, {}, policy, authorize_path,
                   visible_path, cold_index, row_label=row_label,
                   link_text=LinkText(root) if link_text is None else link_text,
                   authorize_paths=authorize_paths if visible_path is None else None,
                   references=frozenset() if manifest is None else reference_fields(manifest))

    def _borrow_index(self) -> None:
        """Borrow the published generation, once. Without one, settle the index unless this projector walks for it."""
        if self.borrow_settled:
            return
        writer = bound_writer(self.root)
        if writer is not None and getattr(writer.handle, "query_snapshot", None) is not None:
            # Global link candidates can come from a later publication or a live disk walk.
            raise connection.RecordsSnapshotIneligible("link_index_borrow", beside=True)
        self.borrow_settled = True
        # Lazy: `semantic_contract` imports a module that imports this one.
        from . import semantic_contract

        with call_spans.span("records.link_index", {}) as measured:
            borrowed, reason = semantic_contract.borrow_link_snapshot(self.root, declined=measured)
            if borrowed is not None:
                self.borrowed = borrowed
                self.owners_of = memory_refs.reference_owner_lookup(
                    self.root, borrowed.reference_owners,
                    # A pending identity is only uncertain when its page is not proven hidden.
                    admit_pending_paths=lambda paths: [path for path in paths if self._visible(path)],
                )
                complete, route = True, "borrowed"
            elif self.cold_index == "never":
                complete, route = False, "incomplete"
            elif self.cold_index == "unless_corpus_coming" and semantic_contract.link_corpus_coming(
                self.root, reason
            ):
                self.corpus_coming = True
                complete, route = False, "awaited"
            else:
                return  # the walk settles it, on the first value that needs the index
            measured[route] = 1
        self.candidate_index_complete = complete

    def _candidate_index_available(self) -> bool:
        if self.candidate_index_complete is None:
            self._borrow_index()
        if self.candidate_index_complete is None:
            from .collection_store import connection

            with call_spans.span("records.link_walk", {}) as measured, connection.preparing_link_index():
                complete = self._walk_candidate_index()
                measured["walk" if complete else "incomplete"] = 1
            self.candidate_index_complete, self.walk_stopped_short = complete, not complete
            if not complete:
                # The walk's caps hold for every reader. What the walk could not cover, one shared build does.
                from . import semantic_contract

                self.corpus_coming = semantic_contract.request_link_corpus(self.root)
        return self.candidate_index_complete

    def index_available(self) -> bool:
        """Whether a bare title or a memory identity can resolve for this reader at all, without a cold walk
        when the projector was made without one."""
        return self._candidate_index_available()

    def awaits_corpus(self) -> bool:
        """Whether this projector goes without its index because a published corpus is coming.

        It borrows when nothing has asked yet, and never walks. It depends on no link value, so
        the answer tells a reader nothing about a link that was withheld.
        """
        self._borrow_index()
        return self.corpus_coming

    def holds_identity(self, identity: str, relative: str) -> bool:
        """Whether `identity` names the page `relative` for this reader.

        When a complete index can be had (a borrowed corpus, or a walk within this projector's bounds that finishes),
        exactly that page must hold the identity, so a duplicate identity names no page. When none can (the walk
        stopped short, or this projector may not walk) the page's own identity is accepted: a path names its page
        by itself, and the check that could not run is not a finding.
        """
        if self._candidate_index_available():
            return self._memory_target(identity) == relative
        return True

    def withheld_unchecked(self, value: str) -> bool:
        """Whether `value` was withheld for want of an index, so that "it names no page" was never found."""
        return value.strip() in self.unchecked_values

    def identity_unread(self, value: str) -> bool:
        """Whether `value` is a page reference whose owners could not be read, so it proves no missing page."""
        return value.strip() in self.unread_identities

    def page_with_identity(self, identity: str) -> str | None:
        """The one page this reader may see holding the memory identity, else None.

        A withheld page, a missing page and two visible pages holding it all answer None. Call
        `index_available` first: without the index every identity answers None.
        """
        return self._memory_target(identity) if self._candidate_index_available() else None

    def resolve(self, value: str, *, with_label: bool = True) -> LinkResolution:
        """What one link value names for this reader: one visible page or row, several pages, or none.

        It decides as a read does, through `_decide`, so a write and a later read cannot disagree. A
        value that names no row or page this reader may see answers `none`, whether it is withheld or missing.
        """
        raw = value.strip()
        if self._allowed(raw):
            if raw in self.named_rows:
                return LinkResolution("row", label=self.named_rows[raw]() if with_label else None)
            page = self.named_pages.get(raw)
            return LinkResolution("page", page) if page is not None else LinkResolution("none")
        candidates = self.ambiguous_pages.get(raw)
        return LinkResolution("ambiguous", candidates=candidates) if candidates else LinkResolution("none")

    def _visible(self, relative: str) -> bool:
        """Whether this reader may see `relative`, decided live and once per page."""
        seen = self.admitted.get(relative)
        if seen is None:
            check = self.visible_path or self.authorize_path
            with call_spans.span("records.link_visibility"):
                seen = self.admitted[relative] = (
                    check(relative) if check is not None
                    else _authorize(self.root, relative, policy=self.policy)
                )
        return seen

    def _retired_target(self, target: str) -> str | None:
        """The retired item path that the link path `target` names for this reader, or None (design §17)."""
        if self.retired_links is None:
            from .collection_store import aliases

            self.retired_links = aliases.LinkTargets(self.root)
        return self.retired_links(target)

    def _memory_target(self, identity: str, *, raw: str | None = None) -> str | None:
        """The one page this reader may see holding `identity`, else None."""
        if self.owners_of is None:
            matches = self.memory_targets.get(identity, ())
            return matches[0] if len(matches) == 1 else None
        owners = self.owners_of(identity)
        if owners is None:
            if raw is not None:
                self.unread_identities.add(raw)
            return None
        # Visibility is applied before uniqueness: a page the reader cannot see
        # neither makes a visible one ambiguous nor tells the reader it exists.
        visible = tuple(path for path in owners if self._visible(path))
        if visible and freshness.external_pending_for(self.root, [self.root / path for path in visible]):
            # The borrowed generation may predate an outside edit the watcher has seen
            # and not yet published. Every page re-read is one this reader may see.
            # A page that no longer holds the identity is dropped, never resolved around.
            with call_spans.span("records.link_stale_recheck", {}) as measured:
                measured["stale_rechecks"] = len(visible)
                visible = tuple(
                    path for path in visible
                    if memory_refs.read_reference_owner(self.root, self.root / path) == identity
                )
        return visible[0] if len(visible) == 1 else None

    def _walk_candidate_index(self) -> bool:
        # Lazy: `semantic_contract` imports a module that imports this one.
        from . import semantic_contract

        entries: list[tuple[str, str | None]] = []
        memory_targets: dict[str, list[str]] = {}
        admitted: dict[str, bool] = {}
        raw_limit, authorized_limit, byte_limit = _link_index_limits()
        raw_count = authorized_count = authorized_bytes = 0
        complete = True
        # The store's pages in a store-mode vault, which list with no stat of a projected file.
        for candidate in find_corpus.corpus_paths(
            self.root, "vault", lambda **walk: vault.walk_vault_md(self.root, **walk)
        ):
            raw_count += 1
            if raw_count > raw_limit:
                complete = False
                break
            try:
                relative = candidate.relative_to(self.root).as_posix()
                path, relative = cast(
                    tuple[Path, str],
                    vault.resolve_under_vault(
                        self.root, relative, must_exist=True, must_be_file=True
                    ),
                )
            except (ValueError, vault.VaultPathError):
                continue
            # The resolver's title and identity indexes must not learn from a
            # path that this principal cannot read. Otherwise a hidden name or
            # duplicate identity can change an otherwise public link result.
            # Only a link's final target takes a receipt, so the walk asks visibility.
            check = self.visible_path or self.authorize_path
            allowed = (check(relative) if check is not None
                       else _authorize(self.root, relative, policy=self.policy))
            admitted[relative] = allowed
            if not allowed:
                continue
            authorized_count += 1
            if authorized_count > authorized_limit or authorized_bytes >= byte_limit:
                complete = False
                break
            title: str | None = None
            identity: str | None = None
            try:
                data, _guard = vault.read_bounded_guarded_bytes(
                    self.root,
                    relative,
                    limit=min(_MAX_LINK_INDEX_ENTRY_BYTES, byte_limit - authorized_bytes),
                )
                authorized_bytes += len(data)
                text = data.decode("utf-8")
                frontmatter, body, _marker = vault.parse_frontmatter(text)
                display_title = vault.resolve_display_title(frontmatter, body, path)
                title = display_title.lower() if display_title else None
                if managed_split(relative) is not None:
                    identity = memory_refs.read_identity(frontmatter).id
            except (UnicodeDecodeError, vault.PathGuardError, vault.FrontmatterError):
                complete = False
                break
            # The published corpus gives a managed root `trash/` page no title or
            # stem but keeps its identity; the walk answers as the borrowed route does.
            # The census owns that rule, so the walk asks it rather than keep a copy.
            if not semantic_contract._is_reference_only_path(relative):
                entries.append((relative, title))
            if identity is not None:
                memory_targets.setdefault(identity, []).append(relative)
        if complete:
            self.resolver = vault.WikilinkResolver.from_entries(self.root, entries)
            self.memory_targets = {
                identity: tuple(sorted(paths)) for identity, paths in memory_targets.items()
            }
            self.admitted = admitted
        return complete

    def __call__(self, values: Mapping[str, Any]) -> dict[str, Any]:
        if self.manifest is None:
            raise TypeError("a page-only link projector projects no row")
        # A row that no page primed still resolves its own row refs together.
        self.prime((values,))
        projected = dict(values)
        for name, spec, links in self._fields():
            if name not in projected:
                continue
            value = projected[name]
            if links:
                value = self._project_value(value, spec, name)
            if name in self.references:
                value = context_refs.emitted_values(value)
            if value is None or (spec.type == "array" and not value):
                projected.pop(name)
            else:
                projected[name] = value
        return projected

    def _fields(self) -> tuple[tuple[str, collections.FieldSpec, bool], ...]:
        """Each field of the manifest and whether it can hold a link, worked out once for all the rows of a query."""
        if self.shapes is None:
            assert self.manifest is not None
            self.shapes = tuple(
                (name, spec, self.carries_links(spec)) for name, spec in self.manifest.schema.fields.items())
        return self.shapes

    def project_presentation_value(
        self, value: Any, column: collections.RecordPresentationColumn
    ) -> Any:
        """Project only declared nested links at the audience egress boundary."""
        if column.type != "link":
            return value
        return self._project_value(value, collections.FieldSpec("link", link_kind=column.link_kind), id(column))

    def prime(self, rows: Iterable[Mapping[str, Any]]) -> None:
        """Resolve together what the link values of `rows` name, before they are projected.

        A row labeller that resolves many refs at once (`row_labels.RowLabels`) reads their rows, and
        `prime_links` decides the pages they name; projecting a primed row then looks up no row and decides no
        page alone. Each site that projects many rows primes them first (`query_data.prime_rows`)."""
        prime = getattr(self.row_label, "prime", None)
        if self.manifest is None or (prime is None and self.authorize_paths is None):
            return
        fields = [(name, spec) for name, spec, links in self._fields() if links]
        if not fields and not self.manifest.child_tables:
            return
        values: dict[str, None] = {}
        for row in rows:
            for name, spec in fields:
                if name in row:
                    values.update((raw, None) for raw, _ in self._link_values(row[name], spec)
                                  if raw not in self.by_value)
            for table in self.manifest.child_tables:
                children = row.get(table.field)
                for child in children if isinstance(children, list) else ():
                    if isinstance(child, Mapping):
                        for column in table.columns:
                            values.update((raw, None) for raw, _ in self._link_values(
                                child.get(column.field), collections.FieldSpec(column.type)
                            ) if raw not in self.by_value)
        if prime is not None:
            refs = {ref for raw in values if (ref := collections.parse_row_ref(raw)) is not None
                    and self._names_row(raw, ref)}
            if refs:
                prime(refs)
        self.prime_links(values)

    @staticmethod
    def _names_row(raw: str, ref: tuple[str, str, str]) -> bool:
        canonical = collections._profile_item_ref(*ref)  # noqa: SLF001
        return context_refs.stored(raw) == context_refs.stored(canonical)

    @staticmethod
    def _link_values(value: Any, spec: collections.FieldSpec) -> Iterator[tuple[str, str | None]]:
        """Yield stripped link values and their declared kinds, including nested array and object members."""
        if spec.type == "array" and spec.items is not None and isinstance(value, list | tuple):
            for item in value:
                yield from _LinkProjector._link_values(item, spec.items)
        elif spec.type == "object" and isinstance(value, Mapping):
            for name, member in spec.properties.items():
                if name in value:
                    yield from _LinkProjector._link_values(value[name], member)
        elif spec.type == "link" and type(value) is str:
            yield value.strip(), spec.link_kind

    def prime_links(self, values: Iterable[str]) -> None:
        """Decide together whether this reader may see the pages that the stripped link `values` name.

        It asks `authorize_paths` about every page that holds a memory ref's identity in the borrowed index, and
        about the page that a path-shaped link names as written or under the managed root, when the store holds
        it. The answers are `authorize_path`'s, kept where `_visible` and `_decide` read them, so they decide
        exactly as before: a page the links do not name, or that resolves another way, is decided alone. Only a
        store-mode read primes; a bare title is decided alone.
        """
        if self.authorize_paths is None:
            return
        from .vault_store import read as store_read

        fresh = [raw for raw in values if raw not in self.primed and raw not in self.by_value]
        if not fresh or store_read.request_memo(self.root) is None:
            return
        self.primed.update(fresh)
        pages: dict[str, None] = {}
        for raw in fresh:
            if collections.parse_row_ref(raw) is not None:
                continue
            if memory_refs.has_ref_prefix(raw):
                identity = memory_refs.parse_memory_ref(raw)
                if identity is None or not self._lent_index():
                    continue
                pages.update(dict.fromkeys(self.borrowed.reference_owners.get(identity, ())))
            elif "/" in raw and not raw.startswith(("/", "\\")) and context_refs.parse_ref(raw) is None:
                key = vault.wikilink_page_key(vault.split_wikilink_target(raw)[0])
                if "/" in key:
                    pages.update(dict.fromkeys((f"{key}.md", f"{managed_join(key)}.md")))
        wanted = [path for path in pages if path not in self.admitted]
        if not wanted:
            return
        store_read.prime_page_metadata(self.root, wanted)
        held = []
        for path in wanted:
            try:
                if store_read.owned_meta(self.root, path) is not None:
                    held.append(path)
            except FileNotFoundError:
                continue
        if held:
            self.admitted.update(self.authorize_paths(held))

    def _lent_index(self) -> bool:
        """Whether this projector holds a borrowed link index, borrowing it now when no one has asked yet."""
        try:
            self._borrow_index()
        except connection.RecordsSnapshotIneligible:
            return False  # `_decide` meets the same refusal on the value
        return self.borrowed is not None

    @staticmethod
    def carries_links(spec: collections.FieldSpec) -> bool:
        """Whether projection can withhold this field's values: a link, or an array or object that holds one."""
        return spec.type == "link" or (
            spec.type == "array" and spec.items is not None and _LinkProjector.carries_links(spec.items)
        ) or (spec.type == "object" and any(_LinkProjector.carries_links(member)
                                             for member in spec.properties.values()))

    def _project_value(
        self, value: Any, spec: collections.FieldSpec, holder: str | int | None = None, *, in_object: bool = False
    ) -> Any:
        """`value` as this reader may see it; `holder`, the field or column that holds it, is noted when
        a value is withheld unchecked or shown as text that names no page.

        A reader that nothing could be withheld from gets a top-level value that names no page it can open
        back as saved, so a saved value never reads as lost. Every other reader, and every child-table
        column, gets nothing, so a withheld page reads exactly like a missing one. A value withheld for want
        of the index stays withheld for every reader.

        A ref comes back in the current scheme (`context_refs.emitted`), whichever scheme it was stored in, so
        rows, group keys and aggregates that name one page agree on its spelling.
        """
        if not self.carries_links(spec):
            return value
        if spec.type == "array" and spec.items is not None and isinstance(value, list | tuple):
            element = spec.items
            while element.type == "array" and element.items is not None:
                element = element.items
            # Projection through an object must preserve the stored null positions of its values.
            keep_nulls = in_object or element.type == "object"
            return [
                result
                for item in value
                if (result := self._project_value(item, spec.items, holder, in_object=in_object)) is not None
                or (item is None and keep_nulls)
            ]
        if spec.type == "object" and isinstance(value, Mapping):
            # A member that holds links is projected as a top-level field is: a withheld page leaves the
            # member out, so the object reads like one saved without it. Its other members stay as stored.
            projected = dict(value)
            for name, member in spec.properties.items():
                original = projected.get(name)
                if original is None or not self.carries_links(member):
                    continue
                result = self._project_value(original, member, holder, in_object=True)
                if result is None or (member.type == "array" and original and result == []):
                    projected.pop(name)
                else:
                    projected[name] = result
            return projected
        if spec.type != "link" or type(value) is not str:
            return value
        if self._allowed(value):
            return context_refs.emitted(value)
        if value.strip() in self.unchecked_values:
            if holder is not None and (self.corpus_coming or self.walk_stopped_short):
                self.unchecked.add(holder)
            return None
        # A child-table column (held by `id`) keeps its earlier projection: it shows no text. A row ref that a
        # projector with no row labeller cannot check is text like any other value that did not resolve.
        if type(holder) is int or self.link_text is None or not self.link_text.allowed():
            return None
        shown = context_refs.emitted(value)
        self.link_text.held.add(shown.strip())
        return shown

    def _allowed(self, value: str) -> bool:
        raw = value.strip()
        verdict = self.by_value.get(raw)
        if verdict is None:
            verdict = self.by_value[raw] = self._decide(raw)
        return verdict

    def _decide(self, raw: str) -> bool:
        try:
            if memory_refs.has_ref_prefix(raw):
                if not self._candidate_index_available():
                    return self._unchecked(raw)
                identity = memory_refs.canonical_id(raw)
                if identity is None:
                    return False
                target = self._memory_target(identity, raw=raw)
                if target is None:
                    return self._remember(f"memory:{identity}", False)
            elif (row := collections.parse_row_ref(raw)) is not None:
                # A canonical row ref names a row, not a page. It resolves under this reader's own visibility of
                # that row, and a withheld row, a missing row and an unreadable collection answer alike.
                if self.row_label is None or not self._names_row(raw, row):
                    return False
                label = self.row_label(row)
                if label is None:
                    return False
                self.named_rows[raw] = label
                return True
            elif context_refs.encoded_path(raw) is not None:
                target = memory_refs.resolve_identifier_read_only(self.root, raw)
                # A captured file's page holds the identity, as in `_attachment_path`.
                target = self._visible_file(f"{target}.md") or target
            elif (match := re.fullmatch(r"\[\[([^\[\]]+)\]\]", raw)) is not None:
                inner = match.group(1).strip()
                if not inner or inner.count("|") > 1:
                    return False
                target_text = inner.split("|", 1)[0].strip().split("#", 1)[0].strip()
                target = self._attachment_path(target_text)
                if target is None:
                    bare = "/" not in target_text
                    if bare and not self._candidate_index_available():
                        return self._unchecked(raw)
                    # A bare title resolves over the borrowed generation filtered to the pages
                    # this reader may see. A path-shaped link never reads the borrowed index, so
                    # its verdict does not depend on which value came first; the pages that claim
                    # its path through their lineage count only when this reader may see them.
                    lend = self.borrowed is not None and bare
                    resolver = self.borrowed.resolver if lend else self.resolver
                    visible = self._visible if lend or not bare else None
                    try:
                        canonical, _warning = vault.normalize_wikilink(
                            inner.split("|", 1)[0].strip(),
                            self.root,
                            resolver=resolver,
                            targeted_namespace_contains=self._names_file,
                            strict=True,
                            visible=visible,
                        )
                    except vault.UnresolvedWikilinkError:
                        canonical, _warning = vault.normalize_wikilink(
                            inner.split("|", 1)[0].strip(), self.root, resolver=resolver,
                            targeted_namespace_contains=self._names_file,
                            visible=visible, retired=self._retired_target,
                        )
                    except vault.AmbiguousWikilinkError as error:
                        self.ambiguous_pages[raw] = error.candidates
                        return False
                    except vault.WikilinkError:
                        return False
                    target = canonical.split("#", 1)[0] + ".md"
            elif "/" in raw and not raw.startswith(("/", "\\")):
                target = self._attachment_path(raw)
                if target is None:
                    canonical, _warning = vault.normalize_wikilink(
                        raw, self.root, resolver=self.resolver,
                        targeted_namespace_contains=self._names_file, visible=self._visible,
                        retired=self._retired_target,
                    )
                    if not canonical or "#" in canonical:
                        return False
                    target = canonical + ".md"
            else:
                return self._as_wikilink(raw)
            with call_spans.span("records.link_path_validation"):
                _path, relative = cast(
                    tuple[Path, str],
                    vault.resolve_under_vault(self.root, target, must_exist=True, must_be_file=True),
                )
                vault.PathGuard.capture(self.root, relative, leaf_policy="stable")
        except vault.VaultPathError as error:
            if error.code != "NOT_FOUND":
                return False
            try:
                with call_spans.span("records.link_path_validation"):
                    _path, relative = cast(
                        tuple[Path, str], vault.resolve_under_vault(self.root, target)
                    )
                    vault.PathGuard.capture(self.root, relative, leaf_policy="absent")
            except (vault.VaultPathError, vault.PathGuardError):
                return False
            # A converted collection's retired item path names its stored row, which the reader may
            # see as far as that collection's governed rows release it (design §17).
            # Only a path names a retired item, which sits under its collection's folder; a bare title never
            # does, so it costs no store lookup.
            retired = self._retired_target(vault.wikilink_page_key(relative)) if "/" in target else None
            allowed = self._remember(f"forward:{relative}", retired is not None)
            if allowed and retired is not None:
                self.named_rows[raw] = partial(str, retired)
            return allowed
        except (memory_refs.ReferenceError, vault.PathGuardError):
            return False
        if relative in self.verdicts:
            allowed = self.verdicts[relative]
        elif relative in self.admitted and not self.admitted[relative]:
            allowed = self._remember(relative, False)
        elif relative in self.admitted and self.visible_path is None and self.authorize_path is not None:
            # With no `visible_path`, `_visible` already asked `authorize_path` about this page.
            allowed = self._remember(relative, True)
        else:
            with call_spans.span("records.link_authorize"):
                allowed = self._remember(relative, (
                    self.authorize_path(relative) if self.authorize_path is not None
                    else _authorize(self.root, relative, receipt=True, policy=self.policy)))
        if allowed:
            # A cold resolver can cache candidate admission before we know which link it serves.
            # Bind the actual target to its store contributor at the egress cutoff.
            writer = bound_writer(self.root)
            if writer is not None and connection.tracks_release(conn := writer.connection):
                with writer.read_snapshot():
                    entry = writer._operation.projection_ownership().owner(self.root, relative)
                if entry is not None:
                    connection.track_release_held(conn, entry["collection_id"])
            self.named_pages[raw] = relative
        return allowed

    def _attachment_path(self, target: str) -> str | None:
        """An explicit file name can open an attachment without the Markdown index.

        A file that this reader may not see is passed over, so the link goes on to answer as one to no file does.
        A captured file has a page beside it (`scan.pdf.md`). That page holds an identity that survives a rename, so
        while this reader may see it the link names the page, by whichever spelling.
        """
        from .get_page import spellings

        suffix = Path(target).suffix
        if not suffix or suffix.lower() == ".md":
            return None
        paths = spellings(target)
        if any(self._visible_file(f"{path}.md") is not None for path in paths):
            return None
        return next((found for path in paths if (found := self._visible_file(path)) is not None), None)

    def _visible_file(self, path: str) -> str | None:
        """The vault path of the existing file at `path`, when this reader may see it."""
        try:
            _, relative = vault.resolve_under_vault(self.root, path, must_exist=True, must_be_file=True)
        except vault.VaultPathError:
            return None
        return relative if self._visible(relative) else None

    def _as_wikilink(self, raw: str) -> bool:
        """Decide a bare value as the wikilink `[[raw]]`, as a write does, so a title saved before its page
        existed, or while two pages shared it, links once exactly one page this reader may see matches it."""
        # These marks are wikilink and path syntax: inside `[[...]]` they would change what the value names
        # (`|` would turn the rest into an alias).
        if not raw or any(mark in raw for mark in "[]/\\|"):
            return False
        wikilink = f"[[{raw}]]"
        allowed = self._allowed(wikilink)
        for named in (self.named_pages, self.ambiguous_pages):
            if wikilink in named:
                named[raw] = named[wikilink]
        if wikilink in self.unchecked_values:
            self.unchecked_values.add(raw)
        return allowed

    def _unchecked(self, raw: str) -> bool:
        """Withhold `raw` for want of the index, noting it."""
        self.unchecked_values.add(raw)
        return False

    def _names_file(self, key: str) -> bool:
        """Whether the explicit link key `key` names a Markdown file, as the target check reads it."""
        return vault.names_markdown_file(self.root, key)

    def _remember(self, target: str, allowed: bool) -> bool:
        if target in self.verdicts:
            return self.verdicts[target]
        self.verdicts[target] = allowed
        return allowed


def _link_index_limits() -> tuple[int, int, int]:
    owner = effective_principal().audience_id == OWNER_AUDIENCE
    return (
        _INTERNAL_LINK_INDEX_RAW_CANDIDATES if owner else _PUBLIC_LINK_INDEX_RAW_CANDIDATES,
        _INTERNAL_LINK_INDEX_AUTHORIZED_CANDIDATES
        if owner
        else _PUBLIC_LINK_INDEX_AUTHORIZED_CANDIDATES,
        _INTERNAL_LINK_INDEX_AUTHORIZED_BYTES if owner else _PUBLIC_LINK_INDEX_AUTHORIZED_BYTES,
    )


def _project_links(
    root: Path, manifest: collections.CollectionManifest, values: Mapping[str, Any]
) -> dict[str, Any]:
    return _LinkProjector.create(root, manifest)(values)


def require_records_profile(
    manifest: collections.CollectionManifest, action: str, *, authoring: bool = False
) -> collections.CollectionManifest:
    """Keep the Records product surface from claiming Planning collections.

    `action` is the one attempted; `authoring` marks `manifest` as a draft that the action would create.
    """
    if manifest.semantic_profile != "records":
        raise collections.CollectionError(
            "RECORDS_PROFILE_REQUIRED",
            collections.profile_route_reason(manifest, "records", action, authoring=authoring),
        )
    return manifest


@canonical_read(receipt_boundary="record_resolve")
def resolve_collection(
    vault_root: Path, selector: str | Path | collections.CollectionManifest
) -> collections.CollectionManifest:
    """Resolve only a fully released manifest, treating every other case as absent."""
    root = Path(vault_root)
    manifest = _resolve_released_collection(root, selector, receipt=True)
    return manifest


def resolve_collection_for_mutation(
    vault_root: Path, selector: str | Path | collections.CollectionManifest
) -> collections.CollectionManifest:
    """Resolve a mutable collection without disclosing provisional decisions.

    Every file-mode writer resolves here, before its mutation boundary and again inside
    it, so a collection that the vault's marker routes to the store refuses both times.
    """
    root = Path(vault_root)
    # A preflight: its memo ends here, before the write's mutation boundary, which resolves again
    # inside; it holds only an ownership read guard, submits no write and starts no task.
    with state_paths.resolution_scope():
        require_file_collection(root, selector, authorize_path=lambda relative: _authorize(root, relative))
        return _resolve_released_collection(root, selector, receipt=False)


def resolve_collection_without_receipt(
    vault_root: Path, selector: str | Path | collections.CollectionManifest
) -> collections.CollectionManifest:
    """Resolve a collection as a read does, recording no release.

    For a caller that reads a declaration only to decide, and answers nothing from it that its own
    refusal does not already carry: it reads a store collection through the bound snapshot, so it
    runs under `read_served`, and it never touches a routed collection's projected view.
    """
    root = Path(vault_root)
    with state_paths.resolution_scope():
        return _resolve_released_collection(root, selector, receipt=False)


def _resolve_released_collection(
    root: Path,
    selector: str | Path | collections.CollectionManifest,
    *,
    receipt: bool,
    policy: Any | None = None,
) -> collections.CollectionManifest:
    path = selector.path if isinstance(selector, collections.CollectionManifest) else selector
    manifest = collections.resolve_collection(
        root,
        path,
        authorize_path=lambda relative: _authorize(root, relative, receipt=receipt, policy=policy),
    )
    if not _authorize(root, manifest.path, receipt=receipt, policy=policy):
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    return manifest


def query_collection(
    vault_root: Path,
    collection: str | Path | collections.CollectionManifest,
    *,
    semantic_profile: str = "records",
    late_link_projection: bool = False,
    **kwargs: Any,
) -> record_formats.RecordQueryResult:
    """Query released Records only; authorization happens before adapter parsing (`query_collection_and_links`)."""
    return query_collection_and_links(vault_root, collection, semantic_profile=semantic_profile,
                                      late_link_projection=late_link_projection, **kwargs)[0]


def project_keyed_row(writer, manifest, row, columns):
    """Apply the ordinary link, child, and column projection to one admitted store row."""
    from .collection_store.row_labels import RowLabels

    operation = writer._operation
    links = _LinkProjector.create(
        writer.root, manifest, policy=operation.policy, cold_index="unless_corpus_coming",
        authorize_path=operation.allows_file, authorize_paths=operation.allows_files,
        row_label=RowLabels(writer),
    )
    links.prime((row,))
    values = record_formats._safe_presentation_values(  # noqa: SLF001 - same child projection as the flat query
        row, manifest, links.project_presentation_value,
    )
    result = query_data.evaluate_rows(
        [values], path=manifest.storage.source, format=manifest.storage.strategy,
        columns=columns, limit=1, project_values=links,
    )
    if not result.rows:
        raise collections.CollectionError("RECORD_RESPONSE_TOO_LARGE", "first result row exceeds the response cap")
    return result.rows[0]


def query_collection_and_links(
    vault_root: Path,
    collection: str | Path | collections.CollectionManifest,
    *,
    semantic_profile: str = "records",
    late_link_projection: bool = False,
    **kwargs: Any,
) -> tuple[record_formats.RecordQueryResult, _LinkProjector]:
    """Query released Records only, with the link projector that decided the reply's links.

    A caller that adds more of the collection's values to the reply, such as a Planning hierarchy, projects
    them through that projector inside its own read scope, so they read as the rows do, and lists the texts
    they show through its `link_text`.

    `late_link_projection` is an internal opt-in, not a request parameter --
    no public tool surface declares it, so nothing in a caller's input can
    ever set it. It only ever comes from an internal caller such as the
    current-state lookup, and it asks `record_formats.query_collection` to
    defer link governance until after the row limit; see its docstring for the
    preconditions that must hold before that request is actually honoured.

    A query walks the vault for its link index only when no published one is coming
    (`semantic_contract.link_corpus_coming`). While one is coming, a link field's memory
    references and bare titles are left out, the result names each returned field that lost one
    in `unresolved_links`, and a query that filters, sorts or aggregates on a link field is refused
    with the retryable `LINK_INDEX_WARMING`. When the walk stops at its cap, the same fields are
    named and the published index is asked for: a selection on a field that lost a value is refused
    with `LINK_INDEX_WARMING` while it is built, and with `LINK_INDEX_INCOMPLETE` where none can be.
    This is the flat query grammar only: a version-1 query (`query_engine.route`) keeps building
    its index inside its own deadline.
    """
    root = Path(vault_root)
    writer = selected_writer(root, collection)
    if writer is not None and writer._operation is None:
        with writer.read_collection(collection, facade_profile=semantic_profile, action="query") as manifest:
            return query_collection_and_links(
                root, manifest, semantic_profile=semantic_profile,
                late_link_projection=late_link_projection, **kwargs,
            )
    with egress.disclosure_boundary(root, QUERY_RECEIPT_BOUNDARY, join_existing=True) as collector:
        # Verify the whole query before its receipt can claim release.
        with state_paths.resolution_scope(), ownership.read_scope(root, finalize=True):
            if writer is None:
                policy = egress.policy_module.load(root)
                manifest = _resolve_released_collection(root, collection, receipt=True, policy=policy)
                def authorize_path(path: str) -> bool:
                    return _authorize(root, path, receipt=True, policy=policy)

                def authorize_item(path: str) -> bool:
                    return _authorize(root, path, receipt=True, policy=policy, items_under=_items_under(manifest))

                def visible_path(path: str) -> bool:
                    # A page only consulted to resolve a link is not released by it.
                    return _authorize(root, path, policy=policy)
                authorize_paths = None  # a receipt claims each page's release alone
                row_label = None  # Without a store, no row ref names a row this read can find.
            else:
                if (getattr(writer.handle, "query_snapshot", None) is not None
                        and not writer._operation.permits_records_snapshot()):
                    # A release that differs by row reads by the ordinary path on this same commit.
                    raise connection.RecordsSnapshotIneligible("restricted_release", beside=True)
                manifest = writer._collection(collection, facade_profile=semantic_profile)[1]
                policy = writer._operation.policy
                authorize_path = writer._operation.allows_file
                authorize_paths = writer._operation.allows_files
                visible_path = None
                # Imported here: `row_labels` loads the query engine, whose route imports this module.
                from .collection_store.row_labels import RowLabels

                row_label = RowLabels(writer)
            if manifest.semantic_profile != semantic_profile:
                error_code = (
                    "RECORDS_PROFILE_REQUIRED"
                    if semantic_profile == "records"
                    else "PLANNING_PROFILE_REQUIRED"
                )
                raise collections.CollectionError(
                    error_code,
                    "collection profile is not available",
                )
            if writer is None and not authorize_path(manifest.storage.source):
                raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
            # A query walks the vault for its link index only when no published one is coming: a walk
            # inside the query deadline outran the Records budget on vaults the walk's cap admits.
            links = _LinkProjector.create(
                root, manifest, policy=policy,
                cold_index="never" if late_link_projection else "unless_corpus_coming",
                authorize_path=authorize_path, visible_path=visible_path, row_label=row_label,
                authorize_paths=authorize_paths,
            )
            # Without a store there is no field plan: a collection released to the caller is read whole.
            plan = None if writer is None else writer._operation.field_plan(manifest)
            readable = manifest if plan is None else plan.manifest
            view = kwargs.get("view")
            shaping = kwargs
            if view is not None:
                # A view that names a field the caller's plan withholds is unavailable to that caller.
                shaping = _authorize_saved_view(root, manifest, view, links, readable=(
                    None if plan is None or plan.holds_every_field(manifest) else readable)).definition["query"]
            # Without the index a link field's values are left out, so selecting on one would answer wrongly.
            if (selected := _selected_link_fields(readable, shaping)) and links.awaits_corpus():
                raise _link_index_warming(selected)
            # The reply lists link values shown as text only to a reader that nothing could be withheld from,
            # after the page is sized, so the page leaves room for the most that list can take.
            reserve = (LINKS_WITHOUT_PAGE_MAX_BYTES
                       if collections.declared_links(readable.schema) and links.link_text is not None
                       and links.link_text.allowed() else 0)

            def annotated(candidate: record_formats.RecordQueryResult) -> record_formats.RecordQueryResult:
                """`candidate` with the link notes that its own rows earn."""
                unchecked = _link_fields(readable, candidate.query, links.unchecked)
                if unresolved := tuple(name for name in _returned_link_fields(candidate, readable)
                                       if name in unchecked):
                    candidate = replace(candidate, unresolved_links=unresolved)
                if links.link_text is not None and (shown := links.link_text.shown_in(
                        (candidate.rows, candidate.aggregate))):
                    candidate = replace(candidate, links_without_page=shown)
                if measured := measurement_units.shown(root, _measured_names(candidate, readable)):
                    candidate = replace(candidate, units=measured.get("units", {}),
                                        unresolved_units=measured.get("unresolved_units", {}))
                return candidate

            if (page := kwargs.get("page")) is not None:
                # The reader sizes a flat page against the bytes of the reply released for it: the same
                # envelope, notes and scrubbing that the caller returns. The notes that rows earn are
                # counted by that check, and reserved from the estimate that picks the rows.
                kwargs["page"] = replace(
                    page, reserve=record_page.wrapper_reserve(),
                    rows_reserve=2 * reserve,
                    measure=lambda candidate: _released_page_bytes(manifest, annotated(candidate),
                                                                   stored=writer is not None),
                )
            # A restricted caller's filter, sort and aggregate read marked text, so each row is marked before them.
            by_view = egress.stored_values_by_view(root, policy=policy, rows=True)
            try:
                result = record_formats.query_collection(
                    root,
                    manifest,
                    readable=readable,
                    authorize_path=authorize_path if writer is not None else authorize_item,
                    project_values=links if by_view is None else marked_by_view(links, by_view),
                    project_child_value=links.project_presentation_value,
                    late_link_projection=late_link_projection and by_view is None,
                    stage_store_projection=writer is not None and not late_link_projection and by_view is None,
                    reserve=reserve,
                    **kwargs,
                )
            except collections.CollectionError as error:
                if error.code != "INVALID_RECORD_QUERY_FIELD":
                    raise
                raise _with_readable_columns(error, readable, kwargs) from error
            # Only a field that lost a value to a missing index can answer wrongly or be marked.
            unchecked = _link_fields(readable, result.query, links.unchecked)
            if lost := tuple(name for name in selected if name in unchecked):
                raise _link_index_refusal(links, lost)
            result = annotated(result)
        egress.emit_boundary_receipt(collector)
        return result, links


#: The bytes that the encoded values of one `links_without_page` note may take, quotes and escapes included.
_LISTED_TEXT_BYTES = 2048

_LINKS_WITHOUT_PAGE_NOTE = (
    "These saved link values did not resolve to a page or row in this read, so they show the text that was "
    "saved. A title or path among them links by itself once exactly one page you can open matches it; a ref "
    "to a deleted page stays text.")


def _encoded_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


#: The most bytes that a `links_without_page` note adds to a reply: its key, the note, a count and the
#: listed values with a comma between each two. A read that may add one sizes its page this much smaller.
LINKS_WITHOUT_PAGE_MAX_BYTES = (
    _encoded_bytes({"links_without_page": {"values": [], "count": 10 ** 18, "note": _LINKS_WITHOUT_PAGE_NOTE}})
    + _LISTED_TEXT_BYTES + record_formats._MAX_OBSERVED_VALUES - 1)


def _released_page_bytes(manifest: collections.CollectionManifest, candidate: record_formats.RecordQueryResult, *,
                         stored: bool = True) -> int:
    """The bytes of the MCP result that a flat page `candidate` releases, with the row ids that a reply adds.

    It runs the page through the release that the reply takes (the default-deny envelope and the terminal
    scrubber), so the reader's check and the caller's reply count the same bytes.
    """
    from . import collection_refs, record_currency

    reply = project_query_result(candidate, manifest, output_format=None)
    if not isinstance(reply.get("rows"), list):
        # A refusal has no row list. Halve the candidate when retrying its prefix.
        return 2 * record_page.BUDGET_BYTES
    marked = collection_refs.mark_rows(reply, profile="records")
    if not stored:
        marked = {**marked, "row_ages": record_currency.UNKNOWN}
    cleaned, _blocked = scrubber.scrub_value(marked)
    # A store row's age goes on after the page is read (`record_currency.mark`): count its widest.
    return record_page.mcp_bytes(cleaned) + (len(reply["rows"]) * _age_bytes(manifest) if stored else 0)


def _age_bytes(manifest: collections.CollectionManifest) -> int:
    """The most bytes that a row's age adds to one row of ``manifest``'s flat page, a comma per member included."""
    from . import record_currency

    added = record_currency.widest(manifest.schema.fields)
    return record_page.copy_cost(added) - record_page.copy_cost({}) + 2 * len(added)


def links_without_page(values: Sequence[str]) -> dict[str, Any]:
    """The reply note listing saved link values that the reply shows as text because they did not resolve.

    It lists as many values as the profile's observed values, each cut as they are and marked with "…", within
    `_LISTED_TEXT_BYTES`; `count` stays the true total."""
    listed: list[str] = []
    spent = 0
    for value in values[:record_formats._MAX_OBSERVED_VALUES]:
        if len(value) > record_formats._MAX_OBSERVED_VALUE_CHARS:
            value = value[:record_formats._MAX_OBSERVED_VALUE_CHARS] + "…"
        spent += _encoded_bytes(value)
        if spent > _LISTED_TEXT_BYTES:
            break
        listed.append(value)
    return {"values": listed, "count": len(values), "note": _LINKS_WITHOUT_PAGE_NOTE}


def _link_fields(
    manifest: collections.CollectionManifest, query: Any, held: Collection[str | int] | None = None
) -> tuple[str, ...]:
    """The fields of a reply to `query` whose link values projection can withhold, named as its columns name
    them, in manifest order: each top-level link field, the link columns of the child table it expands,
    and each other child table that carries links. With `held`, only those that a projector noted in it
    (`_LinkProjector.unchecked`).
    """
    expanded = _expanded_child(manifest, query)
    tables = {table.field: table for table in manifest.child_tables}
    names: list[str] = []
    for name, spec in manifest.schema.fields.items():
        if (table := tables.get(name)) is None:
            if _LinkProjector.carries_links(spec) and (held is None or name in held):
                names.append(name)
            continue
        columns = [column.field for column in table.columns if column.type == "link"
                   and (held is None or id(column) in held)]
        names.extend(columns if name == expanded else [name] if columns else [])
    return tuple(names)


def _expanded_child(manifest: collections.CollectionManifest, query: Any) -> str | None:
    """The child field whose rows `query` expands, else None, also for an expansion that validation refuses."""
    if not isinstance(query, Mapping):
        return None
    try:
        return record_formats.expanded_child(manifest, query)
    except collections.CollectionError:
        return None


def _selected_link_fields(manifest: collections.CollectionManifest, query: Mapping[str, Any]) -> tuple[str, ...]:
    """The link fields of `manifest` whose values decide which rows `query` returns or what its aggregate
    says, named as `_link_fields` names them."""
    links = _link_fields(manifest, query)
    roots = None if not links else record_formats.selection_columns(
        manifest, filters=query.get("filters"), sort_by=query.get("sort_by"),
        date_column=query.get("date_column"), date_from=query.get("date_from"),
        date_to=query.get("date_to"), aggregate=query.get("aggregate"),
    )
    if roots is None:
        # A profile reads every column; any other None is a shape that validation refuses, so let it answer.
        return links if record_formats.is_profile_aggregate(query.get("aggregate")) else ()
    return tuple(name for name in links if name in roots)


#: The wait a query that selects on a link field is told to take before it asks again for the link index.
_LINK_INDEX_RETRY_MS = 2000


def _link_index_warming(fields: Sequence[str]) -> collections.CollectionError:
    """The retryable refusal of a query that selects on link fields while the link index is coming."""
    return collections.CollectionError(
        "LINK_INDEX_WARMING",
        f"the link index is still being built, so this query cannot yet filter, sort or aggregate on "
        f"{collections.listed_within(fields)}",
        {
            "retry_after_ms": _LINK_INDEX_RETRY_MS,
            "remediation": "Retry the same query shortly, or query without selecting on those link fields.",
        },
    )


def _link_index_refusal(links: _LinkProjector, fields: Sequence[str]) -> collections.CollectionError:
    """The refusal of a query that selected on link fields after its walk for the link index stopped at a cap.

    A walk that stops short asks for the published index, so the query is told to retry when one is being
    built. Only a process that can publish none refuses for good.
    """
    if links.corpus_coming:
        return _link_index_warming(fields)
    return collections.CollectionError(
        "LINK_INDEX_INCOMPLETE",
        f"this query may read at most {_link_index_limits()[0]:,} pages to find what the links name, which does not "
        f"cover this vault, so it cannot filter, sort or aggregate on {collections.listed_within(fields)}",
        {"remediation": "Query without selecting on those link fields. An Evermatter service that runs on this vault "
                        "with its corpus cache on builds an index of every page, and then answers this same query."},
    )


def _returned_link_fields(
    result: record_formats.RecordQueryResult, manifest: collections.CollectionManifest
) -> tuple[str, ...]:
    """The link fields whose values `result` returns: its columns' own, every one for a whole row, else none."""
    links = _link_fields(manifest, result.query)
    if result.aggregate is not None:
        # Only a `latest` answer returns a row; the other aggregates return no field value.
        carries_row = isinstance(result.aggregate, Mapping) and result.aggregate.get("row") is not None
        return links if carries_row else ()
    if not result.rows:
        return ()
    columns = result.query.get("columns")
    if not columns:
        return links
    roots = {str(column).split(".", 1)[0] for column in columns}
    return tuple(name for name in links if name in roots)


def _measured_names(
    result: record_formats.RecordQueryResult, manifest: collections.CollectionManifest
) -> dict[str, str]:
    """The names `result` returns that hold a measured field's values, each with the unit key that field declares.

    Rows name their columns. A min, max, sum or average names its own output and keeps the column's unit; a
    `latest` answer names the fields of its row. A count, a distinct list and a group list name none.
    """
    declared = {name: spec.unit for name, spec in manifest.schema.fields.items() if getattr(spec, "unit", None)}
    if not declared:
        return {}
    if result.aggregate is None:
        return {name: declared[name] for name in result.columns if name in declared}
    function, _, column = str(result.query.get("aggregate") or "").partition(":")
    function, column = function.strip(), column.strip()
    # nosemgrep: ep-word-membership -- the typed grammar's aggregates whose result keeps its column's unit, a closed set.
    if function in {"min", "max", "sum", "avg"}:
        return {function: declared[column]} if column in declared else {}
    row = result.aggregate.get("row") if function == "latest" and isinstance(result.aggregate, Mapping) else None
    return {name: declared[name] for name in row if name in declared} if isinstance(row, Mapping) else {}


def _with_readable_columns(
    error: collections.CollectionError,
    readable: collections.CollectionManifest,
    query: Mapping[str, Any],
) -> collections.CollectionError:
    """The refused-field error plus the columns the caller can read, from the caller's own field plan.

    `readable` is the manifest after the caller's field plan, so a withheld field never
    appears in the list. The refusal's own details stay out: it carries only the reason.
    A child expansion changes which columns a query may name, so it gets no list. A path through a link names a
    readable column already, so its refusal gets none either.
    """
    if query.get("expand_children") or query.get("expand_child") is not None or "link" in error.details:
        return collections.CollectionError(error.code, error.reason)
    return _listing_columns(error, collections.listed_within(record_formats.query_columns(readable)))


def _listing_columns(error: collections.CollectionError, names: str) -> collections.CollectionError:
    return collections.CollectionError(error.code, f"{error.reason}; readable columns: {names}")


def _authorize_saved_view(
    root: Path,
    manifest: collections.CollectionManifest,
    name: object,
    links: _LinkProjector,
    *,
    readable: collections.CollectionManifest | None = None,
) -> collections.SavedView:
    """Refuse a saved view if link projection would change its query meaning.

    Every check reads the author's whole `manifest`. `readable` is given only when the caller's
    field plan withholds a field, and then hides a view as `collections.resolve_saved_view` describes.
    """
    if type(name) is not str:
        raise collections.CollectionError("INVALID_SAVED_VIEW", "saved view name is invalid")
    view = collections.resolve_saved_view(manifest, name, readable=readable)
    query = view.definition.get("query")
    if not isinstance(query, Mapping):
        raise collections.CollectionError("INVALID_SAVED_VIEW", "saved view definition is invalid")
    if "version" in query:
        raise collections.CollectionError(
            "SAVED_VIEW_UNAVAILABLE",
            "this saved view is a version-1 query; run it on a store-backed collection")
    child_requested = query.get("expand_children") is True or query.get("expand_child") is not None
    selected_child = _saved_view_child_selector(manifest, query)
    if child_requested and selected_child is None:
        raise collections.CollectionError("SAVED_VIEW_NOT_AVAILABLE", "saved view is not available")
    allowed_fields = collections._saved_view_selected_fields(
        collections._saved_view_fields(
            manifest.schema,
            manifest.storage,
            manifest.semantic_profile,
        ),
        collections._saved_view_child_shapes(manifest.storage, manifest.child_tables),
        selected_child,
    )
    if any(field not in allowed_fields for field in _saved_view_query_fields(query)):
        raise collections.CollectionError("SAVED_VIEW_NOT_AVAILABLE", "saved view is not available")
    filters = query.get("filters", ())
    if not isinstance(filters, list):
        raise collections.CollectionError("INVALID_SAVED_VIEW", "saved view filters are invalid")
    for raw in filters:
        if not isinstance(raw, Mapping) or "value" not in raw:
            continue
        column = raw.get("column")
        spec = _saved_view_field_spec(manifest, query, column) if type(column) is str else None
        if spec is None:
            continue
        if _LinkProjector.carries_links(spec) and links.awaits_corpus():
            # The value is checked once the link index is published, so a retry then can answer.
            raise _link_index_warming((column,))
        # A child column's spec is built afresh, so `id` holds it and it follows the child-column rule.
        holder = column if spec is manifest.schema.fields.get(column) else id(spec)
        if not _saved_view_filter_links_are_authorized(raw["value"], spec, links, holder):
            if holder in links.unchecked:
                # The value was left out for want of the index, not found unreadable.
                raise _link_index_refusal(links, (column,))
            raise collections.CollectionError(
                "SAVED_VIEW_NOT_AVAILABLE", "saved view is not available"
            )
    return view


def _saved_view_field_spec(
    manifest: collections.CollectionManifest,
    query: Mapping[str, Any],
    column: str,
) -> collections.FieldSpec | None:
    """Resolve a saved-view field in the row shape the view actually selects."""
    selected = _saved_view_child_selector(manifest, query)
    child_requested = query.get("expand_children") is True or query.get("expand_child") is not None
    if child_requested and selected is None:
        return None
    tables = manifest.child_tables
    if type(selected) is str and tables:
        table = next((item for item in tables if item.field == selected), None)
        if table is not None:
            child = next((item for item in table.columns if item.field == column), None)
            if child is not None:
                return collections.FieldSpec(child.type, link_kind=child.link_kind)
            if column in {
                candidate.field
                for candidate_table in tables
                for candidate in candidate_table.columns
            }:
                return None
            if column == selected:
                return None
    return manifest.schema.fields.get(column)


def _saved_view_child_selector(
    manifest: collections.CollectionManifest, query: Mapping[str, Any]
) -> str | None:
    explicit = query.get("expand_child")
    if type(explicit) is str:
        candidates = collections._saved_view_child_fields(manifest.storage, manifest.child_tables)
        return explicit if explicit in candidates else None
    if query.get("expand_children") is not True:
        return None
    candidates = collections._saved_view_child_fields(manifest.storage, manifest.child_tables)
    return next(iter(candidates)) if len(candidates) == 1 else None


def _saved_view_query_fields(query: Mapping[str, Any]) -> set[str]:
    fields: set[str] = set()
    filters = query.get("filters", ())
    if isinstance(filters, list):
        fields.update(
            raw["column"]
            for raw in filters
            if isinstance(raw, Mapping) and type(raw.get("column")) is str
        )
    columns = query.get("columns", ())
    if isinstance(columns, list):
        fields.update(column for column in columns if type(column) is str)
    for key in ("sort_by", "date_column"):
        if type(query.get(key)) is str:
            fields.add(query[key])
    aggregate = query.get("aggregate")
    if type(aggregate) is str and ":" in aggregate:
        fields.add(aggregate.split(":", 1)[1])
    return fields


def _saved_view_filter_links_are_authorized(
    value: Any, spec: collections.FieldSpec, links: _LinkProjector, holder: str | int
) -> bool:
    """Check every link-shaped filter value against the field's element type, as a read of `holder` projects it."""
    if isinstance(value, list | tuple):
        # A filter can compare a scalar or object against a list of alternatives.
        element = spec.items if spec.type == "array" and spec.items is not None else spec
        return all(_saved_view_filter_links_are_authorized(item, element, links, holder) for item in value)
    if spec.type == "link":
        # A filter value in either scheme is authorized as the value a read of it shows.
        return links._project_value(value, spec, holder) == context_refs.emitted(value)
    if spec.type == "array" and spec.items is not None:
        return _saved_view_filter_links_are_authorized(value, spec.items, links, holder)
    if spec.type == "object" and isinstance(value, Mapping):
        return all(_saved_view_filter_links_are_authorized(value[name], member, links, holder)
                   for name, member in spec.properties.items() if name in value)
    return True


@canonical_read(receipt_boundary="record_inspection")
def inspect_collection(
    vault_root: Path,
    collection: str | Path | collections.CollectionManifest,
    *,
    continuation: str | None = None,
) -> dict[str, Any]:
    """Return bounded, report-only evidence for one fully released collection.

    `continuation` is the one a truncated `presentation` part gave; the reply then lists the findings after it.
    """
    root = Path(vault_root)
    # `records` already imports this governance boundary for mutations.
    from . import records

    with authorization_pass(root):
        manifest = _resolve_released_collection(root, collection, receipt=True)
        if not _authorize(root, manifest.storage.source, receipt=True):
            raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
        links = _LinkProjector.create(root, manifest)
        # One read serves the inspection, the audit-gap pass and the guard: they read
        # through the same authorizer, and reading three times made a guard refresh
        # cost three passes over every item.
        refused = [False]

        def authorize_path(path: str) -> bool:
            allowed = _authorize(root, path, receipt=True, items_under=_items_under(manifest))
            if not allowed:
                refused[0] = True
            return allowed

        try:
            shared = record_formats.load_adapter(
                root, manifest, authorize_path=authorize_path
            ).read()
        except collections.CollectionError:
            shared = None
        # Only the read's own refusals decide the audit chain, as before.
        read_refused = refused[0]
        try:
            inspection = record_formats.inspect_collection(
                root,
                manifest,
                authorize_path=authorize_path,
                snapshot=shared,
                by_view=egress.stored_values_by_view(root, rows=True),
            )
        except collections.CollectionError as error:
            inspection = record_formats.CollectionInspection(
                collection_id=manifest.collection_id,
                snapshot=None,
                source_versions=(manifest.manifest_version,),
                source_hashes={manifest.path: manifest.manifest_version.hash},
                diagnostics=(collections.CollectionDiagnostic(error.code, error.reason),),
            )
        diagnostics = _inspection_diagnostics(inspection.diagnostics)
        _inspection_templates(root, manifest, diagnostics)
        saved_views = _inspection_saved_views(root, manifest, links, diagnostics)
        try:
            audit = records.inspect_audit_gap(
                root,
                manifest,
                authorize_path=lambda path: _authorize(root, path, receipt=True, items_under=_items_under(manifest)),
                snapshot=shared,
                snapshot_denied=read_refused,
            )
        except collections.CollectionError:
            audit = {"status": "history_incomplete", "gaps": []}
        guards = None
        if not diagnostics:
            try:
                snapshot = (
                    shared
                    if shared is not None
                    else record_formats.load_adapter(
                        root,
                        manifest,
                        authorize_path=lambda path: _authorize(
                            root, path, receipt=True, items_under=_items_under(manifest)
                        ),
                    ).read()
                )
                if not snapshot.diagnostics and all(
                    _authorize(root, version.path, receipt=True)
                    for version in snapshot.source_versions
                ):
                    guards = records.lifecycle_guards(manifest, snapshot)
            except collections.CollectionError:
                pass
        # After the guards: a method that does not resolve costs the collection nothing, so it never
        # suppresses them the way a template finding does.
        _inspection_capture(root, manifest, diagnostics)
        payload = _RecordEnvelope(
            {
                "kind": "collection",
                "report_only": True,
                "contract": {
                    **_inspection_contract(manifest),
                    "plans": [
                        projected
                        for plan in manifest.links.plans
                        if (projected := _project_plan_link(root, manifest, plan, links=links))
                        is not None
                    ],
                },
                **inspection_schema(manifest),
                "legacy": None,
                "snapshot": inspection.snapshot,
                "source_versions": [
                    {"path": version.path, "hash": version.hash}
                    for version in inspection.source_versions[:_MAX_ITEM_ENTRIES]
                ],
                "diagnostics": diagnostics,
                "audit": _inspection_audit(audit),
                "saved_views": saved_views,
                # Store inspection lists declared-reference state; the file mode has no
                # store database to report against, so it reports the empty list.
                "references": [], "inbound": {"declarations": [], "truncated": False, "total": 0},
                "lifecycle_guards": guards,
                "coverage": _collection_coverage(
                    root,
                    manifest,
                    committed=inspection.record_count,
                    authorize=lambda path: _authorize(root, path, receipt=True),
                    references=True,
                ),
                # Item-derived, so it rides the same authorized item pass the rest
                # of this payload does; nothing recomputes it from unfiltered bytes.
                **(
                    {"observed_values": dict(inspection.observed_values)}
                    if inspection.observed_values is not None
                    else {}
                ),
                **(
                    {"presentation": _presentation_inspection(
                        inspection.presentation, manifest, continuation=continuation)}
                    if (
                        continuation is not None
                        or
                        manifest.record_presentation is not None
                        or manifest.item_presentation is not None
                        or manifest.item_filename is not None
                        or inspection.presentation
                    )
                    else {}
                ),
            }
        )
        projected = egress.project(payload, egress.LEVEL_FULL, kind="record_inspection") or {}
    return projected


def observation_coverage(
    manifest: collections.CollectionManifest,
    observations: Mapping[str, Any],
    *,
    held: int,
    readable: bool = True,
) -> dict[str, Any]:
    """The coverage state, and the observations that still wait for a row.

    The one builder for a collection kept in files and for one kept in the
    store. No page is compared with a Records collection that declares no
    `claims.match`, and an incomplete projection or an unreadable item set may
    miss a page, so none of them has a count: each is null, also while held
    candidates block the collection. Planning is never compared with pages, so
    it needs no declaration and no page waits for it.
    """
    compared = manifest.semantic_profile == collection_profiles.RECORDS_PROFILE.name
    unknown = (
        "no_declaration"
        if compared and not manifest.claim_match
        else "not_measured"
        if compared and observations.get("measured") is False
        else None
        if readable and (not compared or observations["complete"] is True)
        else "incomplete"
    )
    unreflected, pending = list(observations["unreflected"]), list(observations["pending"])
    state = (
        "blocked"
        if held
        else "unknown" if unknown else "partial" if unreflected else "complete"
    )
    return {
        "unreflected": None if unknown else len(unreflected),
        "unreflected_refs": unreflected[:_OBSERVATION_REFERENCE_LIMIT],
        "pending": None if unknown else len(pending),
        "pending_refs": pending[:_OBSERVATION_REFERENCE_LIMIT],
        "state": state,
        **(_UNKNOWN_COVERAGE[unknown] if state == "unknown" else {}),
    }


def _collection_coverage(
    root: Path,
    manifest: collections.CollectionManifest,
    *,
    committed: int | None,
    authorize: Callable[[str], bool],
    references: bool,
    observations: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Committed and held counts for one collection, under the item release filter.

    Held candidates pass the same per-item filter the items do before they are
    counted or named, so a blocked ledger is visible to exactly the audiences
    allowed to see what is blocking it.
    """
    from . import due_state, records

    # A count-only surface opens nothing: it answers "how many", and a held
    # payload is the caller's own refused observation.
    census = records.held_census(root, manifest, authorize_path=authorize, load=references)
    if observations is None:
        observations = due_state.collection_observation_coverage(
            root, str(manifest.path), authorize_path=authorize
        )
    coverage: dict[str, Any] = {
        "committed": committed,
        "held": census.held,
        **observation_coverage(
            manifest, observations, held=census.held, readable=committed is not None
        ),
    }
    if references:
        coverage["unreadable"] = census.unreadable
        coverage["held_refs"] = [
            {
                "held_id": candidate.held_id,
                "held_at": candidate.held_at,
                "attempted_action": candidate.attempted_action,
                "diagnostics": _diagnostics_summary(candidate.diagnostics),
            }
            for candidate in census.candidates[:_HELD_REFERENCE_LIMIT]
        ]
    return coverage


def _diagnostics_summary(diagnostics: Sequence[Mapping[str, Any]]) -> str:
    """One line naming the first failing field and code, never a candidate value.

    An undeclared field name is caller-supplied text that may itself be a value
    in the wrong position, so those are counted rather than echoed.
    """
    if not diagnostics:
        return ""
    first = diagnostics[0]
    code = str(first.get("code", ""))
    if code == "SCHEMA_UNKNOWN_FIELD":
        undeclared = sum(1 for issue in diagnostics if issue.get("code") == code)
        return f"{code}: {undeclared} undeclared fields"
    summary = f"{code}: {first.get('field', '')}"
    remaining = len(diagnostics) - 1
    return f"{summary} (+{remaining} more)" if remaining > 0 else summary


def _storage_signature(root: Path, manifest: collections.CollectionManifest) -> tuple[tuple[str, int, int, int], ...]:
    """The inode, size and modification time of each file that a file collection's rows are read from."""
    storage = root / manifest.storage.source
    paths = [storage] if not storage.is_dir() else [
        Path(folder, name) for folder, _, names in os.walk(storage) for name in names]
    stats = []
    for path in paths:
        try:
            status = path.stat()
        except OSError:
            continue  # a missing file is absent from the signature, so it compares as changed
        stats.append((str(path), status.st_ino, status.st_size, status.st_mtime_ns))
    return tuple(sorted(stats))


def collection_signature(vault_root: Path, path: str) -> str:
    """What moves when any row of the collection whose manifest is `path` changes; empty when it cannot be told now.

    A reader that keeps text from a row compares it before it serves that text again.
    """
    root = Path(vault_root)
    try:
        writer = selected_writer(root, path)
        if writer is not None:
            with writer.read_snapshot():
                return writer._container(writer._collection_row(path))
        stored = _storage_signature(root, collections.load_manifest(root, path))
        return hashlib.sha256(repr(stored).encode("utf-8")).hexdigest()
    except Exception:  # noqa: BLE001 - an unreadable collection vouches for no text, so its reader reads it again
        return ""


def stored_manifest_hashes(vault_root: Path) -> Mapping[str, str]:
    """The hash of the manifest that each collection of the store has now, by the manifest's path.

    The file of a stored manifest is written after its commit, so a reader that compares only files would take an old
    title or status for the current one. It is read once at the request's own snapshot, as the pages are, so no request
    needs to be bound to the collection store. A path that a file answers for is absent.
    """
    from .vault_store import read

    root = Path(vault_root)
    if not find_corpus.store_serves(root):
        return {}
    with read.snapshot(root) as view:
        if "manifest_hashes" not in view.memo:
            view.memo["manifest_hashes"] = dict(view.connection.execute(
                "SELECT c.manifest_path, m.manifest_hash FROM collections c JOIN collection_manifests m "
                "ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version"
            ).fetchall())
        return view.memo["manifest_hashes"]


def manifests_that_wait(vault_root: Path, paths: Collection[str]) -> frozenset[str]:
    """Those of these manifests of the store whose file is not written yet.

    The release check gives no caller such a file, so its refusal does not say that the caller may not see the
    collection (`preview.waiting_manifest_is_released`).
    """
    from .vault_store import read

    root = Path(vault_root)
    if not paths or not find_corpus.store_serves(root):
        return frozenset()
    with read.snapshot(root) as view:
        return frozenset(path for (path,) in view.connection.execute(
            "SELECT path FROM projection_state WHERE state <> 'current' AND path IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(paths)),),
        ))


def stored_plan_heads(vault_root: Path) -> Mapping[str, str] | None:
    """The last history entry of each Planning collection of the store, by the manifest's path; None in file mode.

    A commit to a collection does not move the store revision that the freshness key is made of. At most, the watcher
    moves it later, when it reads the files that the commit led to. This is what tells a reader of the plan anchors at
    once that an item was added, changed or removed.
    """
    from .vault_store import read

    root = Path(vault_root)
    if not find_corpus.store_serves(root):
        return None
    with read.snapshot(root) as view:
        if "plan_heads" not in view.memo:
            view.memo["plan_heads"] = dict(view.connection.execute(
                "SELECT manifest_path, COALESCE(audit_head, '') FROM collections WHERE type_name = 'planning'"
            ).fetchall())
        return view.memo["plan_heads"]


#: How far back the history of a plan is read for what changed. All its items are looked at when more entries follow: that
#: finds the same changes, for more work.
_PLAN_ENTRIES_READ = 256


def stored_plans_with_items(vault_root: Path) -> frozenset[str]:
    """The manifests of the Planning collections of the store that hold any item."""
    from .vault_store import read

    with read.snapshot(Path(vault_root)) as view:
        return frozenset(path for (path,) in view.connection.execute(
            "SELECT c.manifest_path FROM collections c WHERE c.type_name = 'planning' "
            "AND EXISTS (SELECT 1 FROM items i WHERE i.collection_id = c.collection_id)"
        ))


def stored_plan_changes(
    vault_root: Path, path: str, since: str | None,
) -> tuple[str, Mapping[str, str | None]] | None:
    """The items of a stored Planning collection that can have changed after its history entry `since`: the collection's
    id, and by each item's key the path of the page that it has for its own, or None. None when the store has no such
    collection.

    They are all the items that it holds when `since` is None or none of its last entries. An entry that names no item
    changed none.
    """
    from .vault_store import read

    with read.snapshot(Path(vault_root)) as view:
        asked = ("plan_changes", path, since)
        if asked not in view.memo:
            view.memo[asked] = _plan_changes(view.connection, path, since)
        return view.memo[asked]


def _plan_changes(
    conn: sqlite3.Connection, path: str, since: str | None,
) -> tuple[str, Mapping[str, str | None]] | None:
    held = conn.execute("SELECT collection_id FROM collections WHERE manifest_path = ?", (path,)).fetchone()
    if held is None:
        return None
    entries = [] if since is None else conn.execute(
        "SELECT txn_id, event_hash FROM txns WHERE collection_id = ? ORDER BY txn_id DESC LIMIT ?",
        (*held, _PLAN_ENTRIES_READ),
    ).fetchall()
    later = [entry for entry, _head in itertools.takewhile(lambda entry: entry[1] != since, entries)]
    if len(later) == len(entries):
        return held[0], dict(conn.execute("SELECT item_key, view_path FROM items WHERE collection_id = ?", held).fetchall())
    return held[0], dict(conn.execute(
        "SELECT e.item_key, i.view_path FROM audit_effects e "
        "LEFT JOIN items i ON i.collection_id = ? AND i.item_key = e.item_key "
        "WHERE e.item_key IS NOT NULL AND e.txn_id IN (SELECT value FROM json_each(?))",
        (*held, json.dumps(later)),
    ).fetchall())


def stored_plan_items(
    vault_root: Path, path: str, held: Mapping[str, str],
) -> dict[str, tuple[str, Mapping[str, Any] | None]]:
    """The items of one stored Planning collection as they are now: `(item version, values)` by the name asked with.

    `held` gives the version that the caller knows, by the item's key or by the path of its own page. The values are
    None where that version still holds, so only a changed item is decoded. An item that is gone is absent.
    """
    from .collection_store import tokens, typed_storage
    from .vault_store import read

    names = json.dumps(list(held))
    fields = ("row_id", "collection_id", "encoding", "values_json", "item_key", "view_path", "row_version", "payload_hash")
    found: dict[str, tuple[str, Mapping[str, Any] | None]] = {}
    with read.snapshot(Path(vault_root)) as view:
        rows = [dict(zip(fields, row, strict=True)) for row in view.connection.execute(
            f"SELECT {', '.join(f'i.{name}' for name in fields)} FROM collections c "
            "JOIN items i ON i.collection_id = c.collection_id WHERE c.manifest_path = ? "
            "AND (i.item_key IN (SELECT value FROM json_each(?)) OR i.view_path IN (SELECT value FROM json_each(?)))",
            (path, names, names),
        )]
        changed = []
        for row in rows:
            name = row["item_key"] if row["item_key"] in held else row["view_path"]
            version = tokens.item_version(
                row["collection_id"], row["item_key"], row["row_version"], row["payload_hash"])
            found[name] = (version, None)
            if held[name] != version:
                changed.append((name, version, row))
        typed_storage.hydrate(view.connection, [row for _name, _version, row in changed])
    found.update((name, (version, json.loads(row["values_json"]))) for name, version, row in changed)
    return found


def manifest_now(vault_root: Path, path: str) -> tuple[collections.CollectionManifest, str | None]:
    """One collection's manifest as it is now, and its text where the store holds it, whose file may be older."""
    from .collection_store import runtime
    from .vault_store import read

    root = Path(vault_root)
    if not find_corpus.store_serves(root):
        return runtime.read_served(root, lambda: collections.load_manifest(root, path)), None
    with read.snapshot(root) as view:
        stored = view.connection.execute(
            "SELECT m.manifest_text FROM collections c JOIN collection_manifests m "
            "ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version WHERE c.manifest_path = ?",
            (path,),
        ).fetchone()
    if stored is None:
        return collections.load_manifest(root, path), None
    return collections.parse_manifest_bytes(root, path, stored[0].encode("utf-8")), stored[0]


def _file_collection_proof(
    root: Path, manifest: collections.CollectionManifest,
) -> Callable[[], bool]:
    """A check that the manifest the read loaded and the storage it reads are still the same.

    The manifest compares by hash. The storage compares by the inode, size and modification time
    of each file in it, so the check costs one stat per file, as the read costs one read per file.
    """
    before = _storage_signature(root, manifest)

    def unchanged() -> bool:
        try:
            current = collections.source_version(root / manifest.path)
        except collections.CollectionError:
            return False
        return current.hash == manifest.manifest_version.hash and _storage_signature(root, manifest) == before

    return unchanged


@call_spans.timed("records.inventory_coverage")
def _inventory_coverage(
    root: Path,
    manifest: collections.CollectionManifest,
    authorize: Callable[[str], bool],
    *,
    observations: Mapping[str, Any] | None = None,
    writer: Any,
) -> tuple[dict[str, Any], Any, frozenset[str]]:
    """Inventory-grade coverage: counts only, and `None` for a count nothing can prove.

    A collection this sweep cannot read has no honest committed count, and
    `observation_coverage` says when the unreflected one is unknown; zero would
    claim either. Absent is not an option here because every row carries the
    same keys, so the hole is named rather than filled.

    ``writer`` is the collection's selected store writer, already resolved by the caller; `None` means a file collection.
    The third value is the vault-relative files that the markdown-items adapter accepted as
    items in this read. It is empty for every other strategy and for a read that failed.
    """
    from . import due_state
    if writer is not None:
        # One snapshot and the caller's authorization for this collection's counts.
        with writer.read_snapshot():
            (committed, held), selection = writer._operation.inventory_selection(manifest.collection_id)
        if observations is None:
            observations = due_state.collection_observation_coverage(
                root, str(manifest.path), authorize_path=authorize
            )
        waiting = observation_coverage(manifest, observations, held=held)
        return {"committed": committed, "held": held,
                "unreflected": waiting["unreflected"]}, selection, frozenset()
    snapshot = None
    try:
        snapshot = record_formats.load_adapter(root, manifest, authorize_path=authorize).read()
        committed: int | None = len(snapshot.records)
    except collections.CollectionError:
        committed = None
    coverage = _collection_coverage(
        root, manifest, committed=committed, authorize=authorize, references=False,
        observations=observations,
    )
    # "markdown-items" is a storage strategy the adapters implement, not a vocabulary entry:
    # only there is one record one file, so only there do the item paths name files the legacy
    # sweep need not open again.
    accounted = (
        frozenset(record.source.path for record in snapshot.records)
        if snapshot is not None and manifest.storage.strategy == collections.MARKDOWN_ITEMS_STORAGE
        else frozenset()
    )
    return {
        key: coverage[key] for key in ("committed", "held", "unreflected")
    }, None, accounted


#: What a presentation part adds while findings are left: their number, and the call that lists the next ones.
_PRESENTATION_REST = ("omitted", "next")


def valid_presentation_shape(part: Mapping[str, Any]) -> bool:
    """Whether a presentation part carries its closed keys: the rest and its call exactly when it is truncated."""
    expected = {"items", "counts", "truncated"}
    if part.get("truncated") is not True:
        return set(part) == expected
    following = part.get("next")
    return (
        set(part) == expected | set(_PRESENTATION_REST)
        and type(part["omitted"]) is int
        and part["omitted"] > 0
        and valid_call_route(following)
    )


def _finding_place(finding: Mapping[str, Any]) -> tuple[str, str]:
    """The sort key of one finding, the one `record_formats` orders them by."""
    return str(finding["item_key"]), str(finding["state"])


def _findings_after(findings: Sequence[dict[str, Any]], continuation: str) -> list[dict[str, Any]]:
    """The findings that follow the one a continuation names.

    It names a place in the order and not an offset, so a page repaired between two calls moves nothing
    that was not listed yet. One item can hold two findings of one state, so it also counts those listed.
    """
    parts = continuation.split(":", 3) if isinstance(continuation, str) else []
    if len(parts) != 4 or parts[0] != "drift" or not parts[1].isascii() or not parts[1].isdecimal():
        raise collections.CollectionError(
            "INVALID_RECORD_CONTINUATION",
            "inspect takes only the continuation from the `next` call of its own `presentation` part; "
            "inspect the collection without one to start again",
        )
    place, listed = (parts[3], parts[2]), int(parts[1])
    return [
        *[finding for finding in findings if _finding_place(finding) == place][listed:],
        *[finding for finding in findings if _finding_place(finding) > place],
    ]


def _presentation_rest(
    findings: Sequence[dict[str, Any]], last: Mapping[str, Any], omitted: int,
    manifest: collections.CollectionManifest,
) -> dict[str, Any]:
    """How many findings a cut list left out, and the call that lists the next ones after `last`."""
    place = _finding_place(last)
    same = [finding for finding in findings if _finding_place(finding) == place]
    listed = next(index for index, finding in enumerate(same, 1) if finding is last)
    tool = "plan_memory" if manifest.semantic_profile == "planning" else "record_memory"
    return {
        "omitted": omitted,
        "next": capabilities.active_call_route(tool, {
            "action": "inspect", "collection": manifest.path,
            "continuation": f"drift:{listed}:{place[1]}:{place[0]}",
        }),
    }


def _presentation_inspection(
    findings: tuple[dict[str, Any], ...],
    manifest: collections.CollectionManifest,
    *,
    continuation: str | None = None,
) -> dict[str, Any]:
    """The state counts of every finding, and one bounded list of them with the way to the rest."""
    states = (
        ("missing", "stale", "malformed", "unrenderable")
        if manifest.record_presentation is not None
        else (
            "missing",
            "stale_recipe",
            "stale_item",
            "authored_presentation",
            "malformed",
            "unrenderable",
            "unresolved_relationship",
            "filename_drift",
            "filename_collision",
            "orphan_presentation",
        )
    )
    counts = {state: sum(item.get("state") == state for item in findings) for state in states}
    left = list(findings) if continuation is None else _findings_after(findings, continuation)
    listed = left[:_PRESENTATION_FINDING_LIMIT]
    omitted = len(left) - len(listed)
    return {
        "items": listed,
        "counts": counts,
        "truncated": omitted > 0,
        **(_presentation_rest(findings, listed[-1], omitted, manifest) if omitted else {}),
    }


@canonical_read
def visible_collection_titles(
    vault_root: Path, *, semantic_profile: str, title: str | None = None
) -> tuple[tuple[tuple[str, str], ...], int, frozenset[str]]:
    """The `(title, manifest_path)` of each collection of this profile whose manifest the caller may see,
    how many more such collections live in a store this thread does not serve, so their titles are unknown,
    and which of the listed paths name a collection whose create or import has not finished.

    A title lives only in its manifest (a file's front matter, a store collection's manifest text), so
    the lookup reads the manifests that discovery already reads, one sweep and no census. It asks
    `_authorize` of each manifest path, as the manifest-path route does, so a collection that route
    withholds is neither listed nor counted. It decides visibility only and emits no release receipt,
    as a link projector's `visible_path` does; `released_manifest_paths` records what a reply lists.

    A caller that looks for one ``title`` may pass it: where the store's title index can say which store
    collections carry it, the others are left out unread. The listed titles then include every visible
    collection that carries ``title``, one whose create or import has not finished too, which the inventory
    leaves out. Only such a lookup lists those.
    """
    root = Path(vault_root)
    writer = None if title is None else bound_writer(root)
    proof, unfinished = None, ()
    with authorization_pass(root):
        if writer is not None:
            # Only a bound store holds a create or an import; discovery takes the same proof instead of a second.
            proof = ownership.current(root, conn=writer.connection, private=not production_bound(root))
            unfinished = writer.discover_unfinished_titled(title, proof, semantic_profile=semantic_profile)
        # A duplicated identity is the refusal of the collection that carries it, not of every title.
        manifests, unreadable = collections.discover_collections_with_errors(
            root, authorize_path=lambda path: _authorize(root, path), ownership_proof=proof,
            reject_duplicates=False, semantic_profile=semantic_profile, title=title,
            # The create of a collection from its first row looks its title up here on the store thread.
            listing=collections.handed_declarations(root),
        )
    titles = tuple((manifest.title, manifest.path) for manifest in (*unfinished, *manifests)
                   if manifest.semantic_profile == semantic_profile)
    being_made = frozenset(manifest.path for manifest in unfinished)
    # Discovery lists an unserved store collection with one of the notices it names this state by, and only
    # where the caller may learn of it (`store_notice`); a file it could not parse is no store collection.
    unserved = sum(1 for row in unreadable
                   if is_unserved_notice(row.message) and row.semantic_profile in (None, semantic_profile)
                   and row.path not in being_made)
    return titles, unserved, being_made


def visible_file_collections(vault_root: Path, proof, *, semantic_profile: str) -> tuple[tuple[str, str, str], ...]:
    """The `(title, manifest_path, collection_id)` of each visible file collection of this profile.

    It is the file half of `visible_collection_titles`, for a caller that already holds the ownership
    proof and has read the store's own collections: no store collection is read again.
    """
    root = Path(vault_root)
    with authorization_pass(root):
        manifests = collections.discover_file_manifests(root, proof, lambda path: _authorize(root, path), [])
    return tuple((manifest.title, manifest.path, manifest.collection_id) for manifest in manifests
                 if manifest.semantic_profile == semantic_profile)


@canonical_read(receipt_boundary="record_inspection")
def released_manifest_paths(
    vault_root: Path, paths: Iterable[str], *, unfinished: Iterable[str] = (),
) -> tuple[str, ...]:
    """Those of `paths` whose manifest the caller may see, each recorded as the inventory records the manifests it lists.

    `unfinished` names collections whose create or import has not finished. Path authorization refuses their files,
    so discovery's own decision is made again for them, and each one released is recorded too.
    """
    root = Path(vault_root)
    with authorization_pass(root):
        released = [path for path in paths if _authorize(root, path, receipt=True)]
        writer = bound_writer(root)
        if writer is not None:
            with writer.read_snapshot():
                released.extend(path for path in unfinished if _released_unfinished(root, writer, path) is not None)
    return tuple(released)


def _released_unfinished(root: Path, writer, path: str) -> collections.CollectionManifest | None:
    """The manifest of the unfinished collection at `path` when the caller may see it, its release recorded; else None."""
    proof = writer.collection_proof()
    entry = None if proof is None else proof.selected(root, path)
    if entry is None or entry["collection_id"] in proof.admitted:
        return None
    manifest = writer.released_unfinished(entry)
    if manifest is not None:
        _record_candidate(root, writer, entry["collection_id"], manifest)
    return manifest


def _record_candidate(root: Path, writer, cid: str, manifest: collections.CollectionManifest) -> None:
    """Record that a refusal names this collection. The refusal's text filter takes its path as released."""
    operation = writer._operation
    egress._outcome_for_decision(
        root, manifest.path, decision=operation.decision(operation.manifest_subject(cid)),
        policy=operation.policy, audience=operation.who.audience_id, principal=operation.who, outcome="released",
        purpose=operation.purpose, purpose_is_bound=True, content_hash=manifest.manifest_version.hash,
    )


@canonical_read
def require_current_title_candidates(
    vault_root: Path, paths: Sequence[str], *, selector: str, profile: str,
) -> tuple[tuple[str, str | None, str], ...]:
    """Record visible title candidates and name the exact manifests the receipt covers."""
    root = Path(vault_root)
    key = vault.title_key(selector)
    bound = bound_writer(root)
    candidates = []
    with authorization_pass(root), bound.read_snapshot() if bound is not None else nullcontext():
        try:
            for path in paths:
                request_budget.checkpoint()
                if not _authorize(root, path, receipt=True):
                    # Path authorization refuses an unfinished collection's files, and `selected_writer` answers it
                    # with its refusal, so such a candidate is decided here as discovery decided it.
                    writer, manifest = bound, None if bound is None else _released_unfinished(root, bound, path)
                    if manifest is None:
                        break
                elif (writer := selected_writer(root, path)) is None:
                    manifest = collections.load_manifest(root, path)
                    if bound is not None:
                        # A bound store decides a file without a receipt row, and this refusal owes one for each name.
                        egress.release_level_for_file(root, path, receipt_decision="released")
                else:
                    cid = ownership.current(root).selected(root, path)["collection_id"]
                    if not writer._shown(cid, path, None):
                        break
                    manifest = writer._operation.field_manifest(cid)
                    _record_candidate(root, writer, cid, manifest)
                if manifest.path != path or manifest.semantic_profile != profile or vault.title_key(manifest.title) != key:
                    break
                candidates.append((path, None if writer is None else manifest.collection_id,
                                   manifest.manifest_version.hash))
            else:
                if len(paths) > 1:
                    return tuple(candidates)
        except collections.CollectionError:
            pass
    raise connection.release_changed("the collection title candidates changed before the read could be released")


def title_candidate_manifests_current(root: Path, conn, candidates: Sequence[tuple[str, str | None, str]]) -> bool:
    """Check only the prepared manifest images, without reopening policy under the receipt transaction."""
    stored = {path: (cid, digest) for path, cid, digest in candidates if cid is not None}
    rows = conn.execute(
        "SELECT c.manifest_path, c.collection_id, m.manifest_hash FROM collections AS c "
        "JOIN collection_manifests AS m ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version "
        "WHERE c.manifest_path IN (SELECT value FROM json_each(?))", (json.dumps([path for path, _cid, _ in candidates]),),
    )
    if stored != {path: (cid, digest) for path, cid, digest in rows}:
        return False
    try:
        for path, cid, digest in candidates:
            if cid is None:
                vault.read_bounded_guarded_bytes(root, path, limit=collections._MAX_MANIFEST_BYTES, expected_hash=digest)
    except (OSError, vault.PathGuardError):
        return False
    return True


@canonical_read(receipt_boundary="record_inspection")
def inventory_collections(vault_root: Path, *, semantic_profile: str = "records") -> dict[str, Any]:
    """Return a bounded authorized inventory with a per-collection census.

    It returns no item contents and parses no legacy item grammar, but the
    committed count is a real census: each releasable first-class collection's
    adapter snapshot is read to count its items, and a collection that cannot be
    read reports `committed: None` rather than a zero it did not measure. The
    held count is taken from a directory listing and opens no candidate payload.

    Both profiles answer "what is here?" the same way and under the same
    disclosure filtering; only the profile selected and the legacy-tracker sweep
    (a Records-layer artifact) differ.
    """
    root = Path(vault_root)
    with authorization_pass(root):
        return _inventory_collections(root, semantic_profile=semantic_profile)


def _observation_allowance() -> Callable[[], bool] | None:
    """When the inventory's page comparison must stop, or None for a read with no deadline.

    The comparison is the one step of an inventory whose cost grows with the observations, and
    the listing still has every collection's counts to read after it. So it may spend half of
    what the read has left when it starts; a step that ran to the deadline itself would leave
    the listing nothing to answer with.
    """
    check = request_budget.nearest_checkpoint()
    if check is None:
        return None
    stop_at = time.monotonic() + check.remaining() / 2
    return lambda: time.monotonic() >= stop_at


def _inventory_collections(root: Path, *, semantic_profile: str) -> dict[str, Any]:
    """Read every inventory path under the caller's single authorization pass."""
    from .governance import artifact_census

    def authorize(path: str) -> bool:
        return _authorize(root, path, receipt=True)

    with call_spans.span("records.inventory_discovery"):
        # One fresh proposal set per inventory; both sweeps still guard and authorize the disk paths.
        listing = artifact_census.vault_listing(root)
        discovered, unreadable = collections.discover_collections_with_errors(
            root, authorize_path=authorize, semantic_profile=semantic_profile, listing=listing
        )
    # Each manifest keeps the writer that selected it, so coverage does not resolve ownership again.
    # `selected_writer` raises for an unadmitted collection, so it runs before any authorization.
    released: list[tuple[collections.CollectionManifest, Any]] = []
    for manifest in discovered:
        if manifest.semantic_profile != semantic_profile:
            continue
        store_writer = selected_writer(root, manifest)
        if store_writer is not None or authorize(manifest.storage.source):
            released.append((manifest, store_writer))
    unreadable = tuple(row for row in unreadable if row.semantic_profile in (None, semantic_profile))
    if production_bound(root) and not capability.records_summary_enabled(root):
        # A summary collection is records-summary-v1: while the release keeps it off,
        # the inventory names it as unavailable rather than reading its counts.
        dark = [m for m, store_writer in released if m.view_mode == "summary" and store_writer is not None]
        released = [(m, store_writer) for m, store_writer in released if m not in dark]
        unreadable = (*unreadable, *(
            collections.UnreadableManifest(m.path, capability.UNAVAILABLE,
                                           f"this release has not enabled {capability.RECORDS_SUMMARY_V1}",
                                           m.semantic_profile)
            for m in dark))
    from . import due_state

    with call_spans.span("records.inventory_observations"):
        # Discovery loaded these manifests under this same read, so observations compare their
        # version hashes instead of loading each manifest again.
        observations = due_state._collection_observation_coverages(
            root, (str(manifest.path) for manifest, _ in released), authorize_path=authorize,
            manifests={str(manifest.path): manifest for manifest, _ in released},
            out_of_time=_observation_allowance(),
        )
    inventory, selections = [], []
    accounted: set[str] = set()
    # One read of the activity log answers for every file collection, and one read of the store's create records
    # answers for every store collection: the inventory grows with the collections, and these reads do not.
    file_automatic = (
        automatic_collection.file_created_ids(root)
        if semantic_profile == "records" and any(store_writer is None for _, store_writer in released)
        else (frozenset(), True)
    )
    store_automatic: dict[int, frozenset[str]] = {}
    if semantic_profile == "records":
        for _, store_writer in released:
            if store_writer is not None and id(store_writer) not in store_automatic:
                store_automatic[id(store_writer)] = store_writer.automatic_collection_ids()

    def created_automatically(manifest: Any, store_writer: Any) -> bool | None:
        """True or False when the create record answers; None when the log could not be read in full."""
        if store_writer is not None:
            return manifest.collection_id in store_automatic[id(store_writer)]
        if file_automatic is None:
            return None
        ids, complete = file_automatic
        return True if manifest.collection_id in ids else (False if complete else None)

    for manifest, store_writer in released:
        if store_writer is None:
            from .collection_store import connection as store_connection

            # A snapshot read releases later than it reads, and a file collection's writer does
            # not wait for it; taken before the read, the proof sees a change during it too.
            store_connection.track_release_files(_file_collection_proof(root, manifest))
        coverage, selection, items = _inventory_coverage(
            root, manifest, authorize, observations=observations[str(manifest.path)],
            writer=store_writer)
        accounted |= items
        inventory.append({
            "collection_id": manifest.collection_id,
            "title": manifest.title,
            "manifest_path": manifest.path,
            "semantic_profile": manifest.semantic_profile,
            "lifecycle": manifest.lifecycle,
            "storage_strategy": manifest.storage.strategy,
            "natural_key": list(manifest.schema.natural_key),
            # Planning has no automatic create. None is unknown, never False.
            **({"created_automatically": created_automatically(manifest, store_writer)} if semantic_profile == "records" else {}),
            **coverage,
        })
        if selection is not None:
            selections.append(selection)
    legacy: tuple[collections.LegacyCollection, ...] = ()
    legacy_truncated = False
    if semantic_profile == "records":
        from .collection_store.views import owned_view_paths

        writer = bound_writer(root)

        def find_owned_paths(candidates: tuple[str, ...]) -> frozenset[str]:
            with writer.read_snapshot():
                conn = writer.connection
                owned = owned_view_paths(conn, candidates)
                connection.track_inventory_views(conn, candidates, owned)
                return owned

        with call_spans.span("records.inventory_legacy"):
            # The sweep runs after coverage so it can skip the files a collection's adapter
            # already read as items in this call; a non-item page beside them is still inspected.
            legacy, legacy_truncated = collections.discover_legacy_trackers(
                root, authorize_path=authorize, accounted_paths=accounted, listing=listing,
                owned_paths=find_owned_paths if writer is not None else None,
            )
    describe_route = capabilities.active_call_route("record_memory", {"action": "describe"})
    payload = {
        "kind": f"{semantic_profile}_inventory",
        "report_only": True,
        "collections": inventory,
        # A manifest this sweep could not read is listed under every profile
        # unless the store's marker records its profile: whichever inventory
        # was asked for, an unread file of unknown profile is a hole in the
        # answer. An empty list here is the honest "swept, everything read";
        # omitting the key would make an unread file indistinguishable from no file.
        "unreadable_manifests": [
            {"path": row.path, "error_code": row.code, "message": row.message}
            for row in unreadable
        ],
        # Records-layer only. Planning has no legacy trackers to sweep, and an
        # empty list there reads as "swept, found none" -- a claim about a
        # sweep that never ran. Absent is the honest shape.
        **(
            {
                "legacy_trackers": [
                    {"path": tracker.path, "inspect_only": tracker.inspect_only}
                    for tracker in legacy
                ]
            }
            if semantic_profile == "records"
            else {}
        ),
        "truncated": {
            # Both are False on the same basis: discovery raises
            # COLLECTION_DISCOVERY_LIMIT rather than dropping a candidate,
            # so a returned sweep is a complete one.
            "collections": False,
            "unreadable_manifests": False,
            **({"legacy_trackers": legacy_truncated} if semantic_profile == "records" else {}),
        },
        # A list of tools that leaves the contract out has no call to name.
        **({"contract_route": {"tool": describe_route["tool"], "arguments": describe_route["args"]}}
           if "tool" in describe_route else {}),
    }
    unmeasured = [
        manifest.collection_id for manifest, _ in released
        if observations[str(manifest.path)].get("measured") is False
        and manifest.semantic_profile == collection_profiles.RECORDS_PROFILE.name
        and manifest.claim_match  # Without one no page is compared, so no time was needed (`observation_coverage`).
    ]
    if unmeasured:
        # Their `unreflected` is null like any unknown count; this names why, and the read that measures them.
        payload["coverage_not_measured"] = {
            "collection_ids": unmeasured, "next_action": _UNKNOWN_COVERAGE["not_measured"]["next_action"],
        }
    if semantic_profile == "planning" and not inventory and not unreadable:
        payload["next_action"] = _first_planning_collection_route()
    if selections:
        writer = bound_writer(root)
        with call_spans.span("records.inventory_evidence"), writer.read_snapshot():
            return writer._operation.inventory_evidence(payload, writer.handle, selections)
    return payload


@canonical_read(receipt_boundary="record_inspection")
def inspect_legacy_tracker(vault_root: Path, path: str | Path) -> dict[str, Any]:
    """Inspect a manifest-less tracker at collection granularity without parsing items."""
    root = Path(vault_root)
    legacy = collections.inspect_legacy_tracker(
        root, path, authorize_path=lambda relative: _authorize(root, relative, receipt=True)
    )
    payload = _RecordEnvelope(
        {
            "kind": "legacy_tracker",
            "report_only": True,
            "contract": None,
            "legacy": {
                "collection_id": legacy.collection_id,
                "path": legacy.path,
                "inspect_only": legacy.inspect_only,
            },
            "snapshot": None,
            "source_versions": [],
            "diagnostics": [],
            "audit": {"status": "not_applicable", "gaps": []},
            "saved_views": [],
        }
    )
    projected = egress.project(payload, egress.LEVEL_FULL, kind="record_inspection") or {}
    return projected


def _inspection_contract(manifest: collections.CollectionManifest) -> dict[str, Any]:
    return {
        "collection_id": manifest.collection_id,
        "path": manifest.path,
        "title": manifest.title,
        "semantic_profile": manifest.semantic_profile,
        "schema_version": manifest.schema.version,
        "storage": {
            "strategy": manifest.storage.strategy,
            "source": manifest.storage.source,
            "format_version": manifest.storage.format_version,
        },
        "plans": [],
        **(
            {"claims": {name: list(values) for name, values in manifest.claims.items()}}
            if manifest.claims is not None
            else {}
        ),
        # The reference as the author wrote it: manifest text the caller already reads, resolved only on delivery.
        **({"capture": {"method": manifest.capture_method}} if manifest.capture_method is not None else {}),
    }


def inspection_schema(manifest: collections.CollectionManifest, *, key_withheld: bool = False) -> dict[str, Any]:
    """The natural key and the fields of a Records collection, for its inspection.

    ``manifest`` is the one that the caller reads, so a withheld field is absent. A key that is partly withheld is left
    out whole, because the rest of it would read as the full key.
    """
    if manifest.semantic_profile != "records":
        return {}
    schema = manifest.schema
    return {
        **({"natural_key": list(schema.natural_key)} if schema.natural_key and not key_withheld else {}),
        "fields": {name: {"type": spec.type, **({"unit": spec.unit} if spec.unit is not None else {}),
                          **({"required": True} if spec.required else {})}
                   for name, spec in schema.fields.items()},
    }


def _inspection_diagnostics(
    diagnostics: Iterable[collections.CollectionDiagnostic],
) -> list[dict[str, str]]:
    projected: list[dict[str, str]] = []
    for diagnostic in diagnostics:
        if len(projected) >= 64:
            break
        if (
            not isinstance(diagnostic, collections.CollectionDiagnostic)
            or type(diagnostic.code) is not str
            or type(diagnostic.reason) is not str
            or not diagnostic.code
            or len(diagnostic.code) > 128
            or len(diagnostic.reason.encode("utf-8")) > 512
        ):
            continue
        projected.append({"code": diagnostic.code, "reason": diagnostic.reason})
    return projected


def _inspection_saved_views(
    root: Path,
    manifest: collections.CollectionManifest,
    links: _LinkProjector,
    diagnostics: list[dict[str, str]],
) -> list[dict[str, Any]]:
    saved_views: list[dict[str, Any]] = []
    for name in list(manifest.views)[:32]:
        try:
            view = _authorize_saved_view(root, manifest, name, links)
        except collections.CollectionError as error:
            if len(diagnostics) < 64:
                diagnostics.append({"code": error.code, "reason": error.reason})
            continue
        saved_views.append(
            {"name": view.name, "definition": dict(view.definition), "identity": view.identity}
        )
    return saved_views


def _inspection_templates(
    root: Path, manifest: collections.CollectionManifest, diagnostics: list[dict[str, str]],
    *, policy: Any | None = None, authorize_path: Callable[[str], bool] | None = None,
) -> None:
    """Check declared template availability only after its own L6 decision."""
    for template in manifest.templates[:32]:
        unavailable = not (authorize_path(template.path) if authorize_path is not None
                           else _authorize(root, template.path, receipt=True, policy=policy))
        if not unavailable:
            try:
                vault.PathGuard.capture(root, template.path, leaf_policy="stable")
            except vault.PathGuardError:
                unavailable = True
        if unavailable and len(diagnostics) < 64:
            diagnostics.append(
                {"code": "TEMPLATE_UNAVAILABLE", "reason": "declared template is unavailable"}
            )


_CAPTURE_SWITCHED_OFF = (
    "declared capture method is a skill that is switched off; give its page a status whose class is live, "
    "or run pack.enable when a pack installed it"
)


def _inspection_capture(
    root: Path, manifest: collections.CollectionManifest, diagnostics: list[dict[str, str]],
    *, policy: Any | None = None, authorize_path: Callable[[str], bool] | None = None,
) -> None:
    """Report a declared capture method that this caller cannot be pointed to.

    One reason covers an unresolved reference and a page the caller may not read, so the finding never
    shows that a withheld page exists.
    """
    if manifest.capture_method is None or len(diagnostics) >= 64:
        return
    from . import capture_method

    readable = authorize_path or (lambda path: _authorize(root, path, policy=policy))
    resolved = capture_method.resolution(root, manifest.capture_method, readable=readable)
    if resolved.method is None:
        # Only a page this caller may read reaches `switched_off`, so the finding adds nothing about a withheld one.
        reason = _CAPTURE_SWITCHED_OFF if resolved.switched_off else "declared capture method is unavailable"
        diagnostics.append({"code": "CAPTURE_METHOD_UNAVAILABLE", "reason": reason})


def _inspection_audit(audit: Any) -> dict[str, Any]:
    if not isinstance(audit, Mapping):
        return {"status": "history_incomplete", "gaps": []}
    status = audit.get("status")
    gaps = audit.get("gaps")
    if status not in {
        "baseline",
        "ok",
        "gap",
        "acknowledged_gap",
        "history_incomplete",
    } or not isinstance(gaps, list):
        return {"status": "history_incomplete", "gaps": []}
    result: dict[str, Any] = {
        "status": status,
        "gaps": [gap for gap in gaps[:32] if type(gap) is str and len(gap) <= 256],
    }
    if status == "acknowledged_gap" and isinstance(audit.get("discontinuity"), Mapping):
        result["discontinuity"] = dict(audit["discontinuity"])
        if isinstance(audit.get("discontinuities"), list):
            result["discontinuities"] = [
                dict(item) for item in audit["discontinuities"] if isinstance(item, Mapping)
            ]
    return result


_QUERY_KEYS = frozenset(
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
    }
)
_SYSTEM_FIELDS = frozenset(
    {
        "collection_id",
        "record_id",
        "item_version",
        "inferred",
        "ambiguous",
        "parent_record_id",
        "child_field",
        "child_index",
    }
)
# The query grammar's closed operator set.
_QUERY_OPS = query_compat.OPS
_MAX_QUERY_DEPTH = 8
_MAX_QUERY_NODES = 4_096


def _withheld_query() -> dict[str, Any]:
    return {
        "withheld": True,
        "reason": "invalid_record_query",
        "message": "This query could not be run as written. Call this tool again with no collection to list the collections and their fields.",
    }


def _json_value(
    value: Any, *, depth: int = 0, nodes: list[int] | None = None, max_string: int = query_data.MAX_RESPONSE_BYTES,
) -> bool:
    """Accept only bounded JSON values; rendering must never coerce arbitrary objects.

    A string keeps the legacy response cap unless the caller releases a stored row, which `max_string` bounds.
    """
    nodes = [0] if nodes is None else nodes
    nodes[0] += 1
    if nodes[0] > _MAX_QUERY_NODES or depth > _MAX_QUERY_DEPTH:
        return False
    if value is None or type(value) in {bool, int}:
        return True
    if type(value) is float:
        return value == value and value not in {float("inf"), float("-inf")}
    if type(value) is str:
        return len(value.encode("utf-8")) <= max_string
    if isinstance(value, list):
        return all(_json_value(item, depth=depth + 1, nodes=nodes, max_string=max_string) for item in value)
    if isinstance(value, Mapping):
        return all(
            type(key) is str
            and len(key.encode("utf-8")) <= 512
            and _json_value(item, depth=depth + 1, nodes=nodes, max_string=max_string)
            for key, item in value.items()
        )
    return False


def _query_value_fields(manifest: collections.CollectionManifest) -> set[str]:
    """Return schema fields plus the manifest-declared markdown-log projections."""
    fields = set(manifest.schema.fields)
    for table in manifest.child_tables:
        fields.update(column.field for column in table.columns)
    if manifest.storage.strategy != "markdown-log":
        return fields
    descriptor = manifest.storage.descriptor
    heading = descriptor.get("item_heading")
    if isinstance(heading, Mapping):
        note = heading.get("note")
        if isinstance(note, Mapping) and type(note.get("field")) is str:
            fields.add(note["field"])
    children = descriptor.get("child_rows")
    if isinstance(children, Mapping) and isinstance(children.get("fields"), (list, tuple)):
        fields.update(field for field in children["fields"] if type(field) is str)
    return fields


def _valid_query_descriptor(
    query: Mapping[str, Any], manifest: collections.CollectionManifest
) -> bool:
    if set(query) not in {_QUERY_KEYS, _QUERY_KEYS - {"expand_child"}}:
        return False
    columns = _query_value_fields(manifest) | _SYSTEM_FIELDS
    filters = query["filters"]
    if not isinstance(filters, list) or len(filters) > 128:
        return False
    for raw in filters:
        if not isinstance(raw, Mapping) or set(raw) - {"column", "op", "value"}:
            return False
        if type(raw.get("column")) is not str or raw["column"] not in columns:
            return False
        if "op" in raw and raw["op"] not in _QUERY_OPS:
            return False
        if "value" in raw and not _json_value(raw["value"]):
            return False
    requested = query["columns"]
    if requested is not None and (
        not isinstance(requested, list)
        or len(requested) > len(columns)
        or any(type(column) is not str or column not in columns for column in requested)
    ):
        return False
    for key in ("sort_by", "date_column"):
        if query[key] is not None and (type(query[key]) is not str or query[key] not in columns):
            return False
    if type(query["descending"]) is not bool or type(query["expand_children"]) is not bool:
        return False
    if query.get("expand_child") is not None and (
        type(query.get("expand_child")) is not str or query["expand_children"]
    ):
        return False
    if any(
        query[key] is not None and type(query[key]) is not str for key in ("date_from", "date_to")
    ):
        return False
    aggregate = query["aggregate"]
    if aggregate is None:
        return True
    if type(aggregate) is not str:
        return False
    aggregate = aggregate.strip()
    if aggregate in {"count", "profile"}:
        return True
    if ":" not in aggregate:
        return False
    function, column = (piece.strip() for piece in aggregate.split(":", 1))
    return (
        function in {"min", "max", "sum", "avg", "latest", "distinct", "group"}
        and column in columns
    )


def _valid_row(
    row: Any,
    manifest: collections.CollectionManifest,
    query: Mapping[str, Any],
    *,
    require_item_version: bool,
    max_string: int = query_data.MAX_RESPONSE_BYTES,
) -> dict[str, Any] | None:
    query_fields = _query_value_fields(manifest)
    if not isinstance(row, dict) or set(row) - query_fields - _SYSTEM_FIELDS:
        return None
    required = {"collection_id", "record_id", "inferred", "ambiguous"}
    if require_item_version:
        required.add("item_version")
    if not required <= set(row) or (not require_item_version and "item_version" in row):
        return None
    if row["collection_id"] != manifest.collection_id or type(row["record_id"]) is not str:
        return None
    try:
        if manifest.storage.strategy == "dataset":
            collections._validate_item_key(row["record_id"])
        elif memory_refs.normalize_id(row["record_id"]) is None:
            return None
    except ValueError:
        return None
    if type(row["inferred"]) is not bool or type(row["ambiguous"]) is not bool:
        return None
    if require_item_version and (
        type(row["item_version"]) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", row["item_version"])
    ):
        return None
    if "parent_record_id" in row and (
        query["expand_children"] is not True
        and query.get("expand_child") is None
        or type(row["parent_record_id"]) is not str
        or row["parent_record_id"] != row["record_id"]
    ):
        return None
    if "child_field" in row and (
        type(row["child_field"]) is not str
        or type(row.get("child_index")) is not int
        or row["child_index"] < 0
    ):
        return None
    values = {name: value for name, value in row.items() if name in manifest.schema.fields}
    try:
        for name, value in values.items():
            collections._validate_field_value(name, value, manifest.schema.fields[name])
    except (collections.CollectionError, TypeError, ValueError):
        return None
    if any(
        name not in manifest.schema.fields and not _json_value(value, max_string=max_string)
        for name, value in row.items()
        if name not in _SYSTEM_FIELDS
    ) or not _json_value(row, max_string=max_string):
        return None
    return dict(row)


def _valid_aggregate(
    aggregate: Any,
    query: Mapping[str, Any],
    manifest: collections.CollectionManifest,
    total_matched: int,
    *,
    require_item_version: bool,
) -> bool:
    specification = query["aggregate"]
    if specification is None:
        return aggregate is None
    if not isinstance(aggregate, Mapping) or not _json_value(aggregate):
        return False
    specification = specification.strip()
    if specification == "count":
        return (
            set(aggregate) == {"count"}
            and type(aggregate["count"]) is int
            and aggregate["count"] == total_matched
        )
    if specification == "profile":
        profile = aggregate.get("profile")
        return (
            set(aggregate) == {"profile", "dataset_card"}
            and type(aggregate["dataset_card"]) is str
            and isinstance(profile, Mapping)
            and set(profile) == {"path", "format", "total_rows", "columns"}
            and profile["path"] == manifest.storage.source
            and profile["format"] == manifest.storage.strategy
            and type(profile["total_rows"]) is int
            and profile["total_rows"] == total_matched
            and isinstance(profile["columns"], list)
        )
    function, column = (piece.strip() for piece in specification.split(":", 1))
    if function in {"min", "max", "sum", "avg"}:
        names = {function, "n", "note"}
        # No number needs its note. A sum or an average may carry one that counts the values it did not read whole.
        noted = "note" in aggregate and function in ("sum", "avg")
        return (
            set(aggregate) == (names if noted or not aggregate.get("n") else names - {"note"})
            and type(aggregate.get("n")) is int
            and 0 <= aggregate["n"] <= total_matched
            and (aggregate[function] is None or type(aggregate[function]) in {int, float})
            and ("note" not in aggregate or type(aggregate["note"]) is str)
        )
    if function == "distinct":
        return (
            set(aggregate) == {"distinct", "n", "truncated"}
            and isinstance(aggregate["distinct"], list)
            and type(aggregate["n"]) is int
            and aggregate["n"] >= len(aggregate["distinct"])
            and type(aggregate["truncated"]) is bool
        )
    if function == "group":
        return (
            set(aggregate) == {"groups", "n", "truncated"}
            and isinstance(aggregate["groups"], list)
            and all(
                isinstance(group, Mapping)
                and set(group) == {"value", "count"}
                and type(group["count"]) is int
                and group["count"] >= 0
                for group in aggregate["groups"]
            )
            and type(aggregate["n"]) is int
            and aggregate["n"] >= len(aggregate["groups"])
            and type(aggregate["truncated"]) is bool
        )
    if function == "latest":
        # A query that names no date column orders by the default one where the rows hold it.
        expected_columns = {query["date_column"]} if query["date_column"] else {column, DEFAULT_DATE_COLUMN}
        latest = aggregate.get("row")
        return (
            set(aggregate) == {"latest_by", "row"}
            and aggregate["latest_by"] in expected_columns
            and (
                latest is None
                or _valid_row(latest, manifest, query, require_item_version=require_item_version)
                is not None
            )
        )
    return False


def _valid_source_versions(
    versions: tuple[collections.SourceVersion, ...], manifest: collections.CollectionManifest
) -> tuple[collections.SourceVersion, ...] | None:
    source_prefix = manifest.storage.source.rstrip("/") + "/"
    seen: set[str] = set()
    projected: list[collections.SourceVersion] = []
    found_manifest = False
    for version in versions:
        if (
            not isinstance(version, collections.SourceVersion)
            or type(version.path) is not str
            or version.path in seen
            or version.path.startswith("/")
            or ".." in version.path.split("/")
            or not re.fullmatch(r"[0-9a-f]{64}", version.hash)
        ):
            return None
        if version.path == manifest.manifest_version.path:
            if version.hash != manifest.manifest_version.hash:
                return None
            found_manifest = True
        elif (
            manifest.storage.strategy != collections.MARKDOWN_ITEMS_STORAGE
            and version.path != manifest.storage.source
        ):
            return None
        elif manifest.storage.strategy == collections.MARKDOWN_ITEMS_STORAGE and not version.path.startswith(
            source_prefix
        ):
            return None
        seen.add(version.path)
        projected.append(collections.SourceVersion(version.path, version.hash))
    return tuple(projected) if found_manifest else None


#: The renderings a query reply can carry: a closed protocol value of the query tools, not vocabulary.
QueryOutputFormat = Literal["json", "markdown", "csv"]


def project_query_result(
    result: record_formats.RecordQueryResult,
    manifest: collections.CollectionManifest,
    *,
    output_format: str | None = "json",
    agent_history: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Default-deny wire envelope reconstructed from a typed query contract."""
    if (
        result.collection_id != manifest.collection_id
        or type(result.snapshot) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", result.snapshot)
        or not isinstance(result.rows, list)
        or not isinstance(result.source_versions, tuple)
        or not isinstance(result.columns, tuple)
        or type(result.returned) is not int
        or type(result.total_matched) is not int
        or type(result.truncated) is not bool
        or result.returned != len(result.rows)
        or result.returned < 0
        or result.total_matched < result.returned
        or (output_format is not None and output_format not in get_args(QueryOutputFormat))
        or (result.page is not None and (
            # A flat page serves no rendering, and its fingerprint names exactly this query and projection.
            output_format is not None
            or not isinstance(result.query, Mapping)
            or result.page.fingerprint != record_page.fingerprint(
                result.collection_id, result.query, result.page.mode)))
        or not isinstance(result.query, Mapping)
        or not _valid_query_descriptor(result.query, manifest)
        or result.derived is not True
        or not _valid_saved_view(result.view, manifest)
        or not _valid_agent_history(agent_history)
        or (result.continuation is not None and type(result.continuation) is not str)
        or not isinstance(result.unresolved_links, tuple)
        or not set(result.unresolved_links) <= set(_link_fields(manifest, result.query))
        or not isinstance(result.links_without_page, tuple)
        or not all(type(text) is str for text in result.links_without_page)
        or not all(_is_name_map(names) for names in (result.units, result.unresolved_units))
        or (
            isinstance(result.continuation, str)
            and not record_formats.validate_continuation(
            result.continuation,
            collection_id=result.collection_id,
            snapshot=result.snapshot,
            query=_cursor_query(result, manifest),
            )
        )
    ):
        return _withheld_query()
    columns = tuple(result.columns)
    allowed_columns = _query_value_fields(manifest) | _SYSTEM_FIELDS
    if (
        # A collection with no rows yet has no row to infer columns from; it answers with none.
        (not columns and (result.rows or result.total_matched or result.continuation is not None))
        or len(columns) != len(set(columns))
        or any(type(column) is not str or column not in allowed_columns for column in columns)
    ):
        return _withheld_query()
    require_item_version = manifest.storage.strategy != "dataset"
    # A flat page releases a stored row up to the importer's row bound; its bytes are the page's, not the cap's.
    max_string = query_data.MAX_RESPONSE_BYTES if result.page is None else record_page.max_row_bytes()
    rows = [
        _valid_row(row, manifest, result.query, require_item_version=require_item_version, max_string=max_string)
        for row in result.rows
    ]
    if any(row is None or set(row) - set(columns) for row in rows):
        return _withheld_query()
    source_versions = _valid_source_versions(result.source_versions, manifest)
    if source_versions is None or not _valid_aggregate(
        result.aggregate,
        result.query,
        manifest,
        result.total_matched,
        require_item_version=require_item_version,
    ):
        return _withheld_query()
    typed = record_formats.RecordQueryResult(
        collection_id=result.collection_id,
        snapshot=result.snapshot,
        rows=[row for row in rows if row is not None],
        returned=result.returned,
        total_matched=result.total_matched,
        truncated=result.truncated,
        continuation=result.continuation,
        derived=True,
        rendered="",
        aggregate=dict(result.aggregate)
        if isinstance(result.aggregate, Mapping)
        else result.aggregate,
        query=dict(result.query),
        source_versions=source_versions,
        columns=columns,
        view=dict(result.view) if isinstance(result.view, Mapping) else None,
        unresolved_links=result.unresolved_links,
        links_without_page=result.links_without_page,
        units=dict(result.units),
        unresolved_units=dict(result.unresolved_units),
        page=result.page,
    )
    rendered = None
    if output_format is not None:
        # An explicit export keeps its rendering; the default reply carries one copy of its rows.
        try:
            rendered = record_formats.render_query_result(typed, output_format=output_format)
        except (collections.CollectionError, TypeError, ValueError):
            return _withheld_query()
        # Rebuilt output shares the producer's response bound, including valid long fields.
        if len(rendered.encode("utf-8")) > query_data.MAX_RESPONSE_BYTES:
            return _withheld_query()
    payload = _RecordEnvelope(
        {
            "collection_id": typed.collection_id,
            "snapshot": typed.snapshot,
            "rows": typed.rows,
            "returned": typed.returned,
            "total_matched": typed.total_matched,
            "truncated": typed.truncated,
            "continuation": typed.continuation,
            "derived": typed.derived,
            "aggregate": typed.aggregate,
            # A flat page names its query by fingerprint: the raw query can outgrow the page it bounds.
            "query": typed.query if typed.page is None else _page_query(typed.page),
            "source_versions": [
                {"path": version.path, "hash": version.hash} for version in typed.source_versions
            ],
            "view": typed.view,
            **({"agent_history": dict(agent_history)} if agent_history is not None else {}),
            **({"unresolved_links": list(typed.unresolved_links)} if typed.unresolved_links else {}),
            **({"links_without_page": links_without_page(typed.links_without_page)}
               if typed.links_without_page else {}),
            **({"units": dict(typed.units)} if typed.units else {}),
            **({"unresolved_units": dict(typed.unresolved_units)} if typed.unresolved_units else {}),
            **({"rendered": rendered} if rendered is not None else {}),
            **({} if typed.page is None else {"projection": _page_projection(typed.page)}),
        }
    )
    released = egress.project(payload, egress.LEVEL_FULL, kind="record_query") or {}
    invocation = invocation_served()
    if typed.page is not None and typed.page.fragment is not None:
        if invocation is None:
            return _withheld_query()
        invocation[_PENDING_FRAGMENT] = (typed.collection_id, typed.snapshot, typed.page)
    elif invocation is not None:
        invocation.pop(_PENDING_FRAGMENT, None)
    return released


def _is_name_map(value: Any) -> bool:
    """Whether `value` maps returned names to text, as the unit notes of a reply do."""
    return isinstance(value, Mapping) and all(type(key) is str and type(text) is str for key, text in value.items())


def _cursor_query(
    result: record_formats.RecordQueryResult, manifest: collections.CollectionManifest
) -> Mapping[str, Any]:
    if result.page is not None:
        return record_formats.flat_cursor_query(result.page.fingerprint)
    if result.view is None:
        return result.query
    view = collections.resolve_saved_view(manifest, result.view["name"])
    query = view.definition["query"]
    assert isinstance(query, Mapping)
    return {
        **result.query,
        "limit": query.get("limit", query_data.DEFAULT_LIMIT),
        "view": dict(result.view),
    }


#: What a browse tells the caller about the columns it left out. It names the options of `query_records`.
_BROWSE_HINT = ('A browse leaves out the collection\'s long-text columns. Pass options.detail="full" to read every '
                "column, or name the columns you want in columns.")


#: What a fragment tells the caller about reassembling its row.
_FRAGMENT_HINT = ("One row arrives in fragments. Resend the same query with more until continuation ends, join the "
                  "text of the fragments in order of start, and parse the JSON; the row is its row member.")

_PENDING_FRAGMENT = object()


def _page_query(page: record_page.PageInfo) -> dict[str, Any]:
    """How a flat reply names its query, and the column that its date bounds read when the caller named none."""
    return {"fingerprint": page.fingerprint} | ({} if page.date_column is None else {"date_column": page.date_column})


def _page_projection(page: record_page.PageInfo) -> dict[str, Any]:
    """What a flat reply states about its projection: the mode, and the released columns it omitted."""
    projection: dict[str, Any] = {"mode": page.mode, "omitted_columns": len(page.omitted_columns)}
    if page.omitted_columns:
        projection |= {"omitted": list(page.omitted_columns), "hint": _BROWSE_HINT}
    return projection


def finish_query_fragment(released: Any) -> Any:
    """Frame the pending fragment after the dispatcher has released and scrubbed the whole row."""
    invocation = invocation_served()
    pending = invocation.pop(_PENDING_FRAGMENT, None) if invocation is not None else None
    if pending is None or not isinstance(released, dict) or released.get("withheld"):
        return released
    from .cli_ops import OpError

    collection_id, snapshot, page = pending
    assert page.fragment is not None
    rows = released.get("rows")
    if (released.get("collection_id") != collection_id or released.get("snapshot") != snapshot
            or released.get("query") != _page_query(page)
            or not isinstance(rows, list) or len(rows) != 1 or "source_versions" not in released):
        return _withheld_query()
    row = rows[0]
    # Keep value context until the terminal scrub. Scrubbing JSON slices as prose can change a released ID
    # or path and invalidate the digest. Every slice is cut from exactly these already released bytes.
    text = record_page.serialize_released({
        "row": row,
        "source_versions": released["source_versions"],
        **{name: released[name] for name in ("unresolved_links", "links_without_page") if name in released},
    })
    digest = record_page.digest(text)
    start = page.fragment.start
    if (page.fragment.digest is not None and page.fragment.digest != digest) or start >= len(text):
        raise OpError(
            "INVALID_RECORD_CONTINUATION",
            "the row is released differently than when this continuation was issued; query again from the start")
    offset = page.offset
    around = {name: value for name, value in released.items()
              if name not in {"rows", "source_versions", "unresolved_links", "links_without_page"}}

    def frame(end: int) -> dict[str, Any]:
        if end < len(text):
            token = record_formats.mint_flat_continuation(
                collection_id, snapshot, page.fingerprint, offset, (end, digest))
        elif offset + 1 < released["total_matched"]:
            token = record_formats.mint_flat_continuation(
                collection_id, snapshot, page.fingerprint, offset + 1)
        else:
            token = None
        return {
            **around, "rows": [], "returned": 0, "truncated": token is not None, "continuation": token,
            "fragment": {"record_id": row["record_id"], "row_index": offset, "start": start, "end": end,
                         "total": len(text), "sha256": digest, "join": _FRAGMENT_HINT, "text": text[start:end]},
        }

    budget = record_page.BUDGET_BYTES - record_page.wrapper_reserve()
    length = record_page.longest_fit(
        text, start,
        lambda piece: record_page.mcp_bytes(frame(start + len(piece))) <= budget)
    if length == 0:
        raise OpError(
            "RECORD_RESPONSE_TOO_LARGE", "the reply around one fragment exceeds the response budget")
    return frame(start + length)


def _valid_saved_view(value: Any, manifest: collections.CollectionManifest) -> bool:
    if value is None:
        return True
    if not isinstance(value, Mapping) or set(value) != {"name", "definition", "identity"}:
        return False
    name = value.get("name")
    definition = value.get("definition")
    identity = value.get("identity")
    if type(name) is not str or not isinstance(definition, Mapping) or type(identity) is not str:
        return False
    try:
        expected = collections.resolve_saved_view(manifest, name)
    except collections.CollectionError:
        return False
    return dict(definition) == dict(expected.definition) and identity == expected.identity


def _valid_agent_history(value: Mapping[str, Any] | None, *, semantic_profile="records") -> bool:
    if value is None:
        return True
    if not isinstance(value, Mapping):
        return False
    # These are the implemented Records/Planning audit wire operations, not collection vocabulary.
    if semantic_profile == "records":
        operations = ("create", "append", "update", "retract", "revise", "rebaseline", "bulk_upsert", "view_move")
    elif semantic_profile == "planning":
        operations = ("plan_create", "plan_add", "plan_update", "plan_triage", "plan_revise", "plan_rebaseline")
    else:
        return False
    if set(value) - {
        "status",
        "complete",
        "truncated",
        "events",
        "discontinuity",
        "discontinuities",
    }:
        return False
    if value["status"] not in ("baseline", "ok", "gap", "acknowledged_gap", "history_incomplete"):
        return False
    if type(value["complete"]) is not bool or type(value["truncated"]) is not bool:
        return False
    events = value["events"]
    if not isinstance(events, list) or len(events) > 50:
        return False
    allowed = {
        "transition_id",
        "parent_id",
        "operation",
        "item_key",
        "canonical_path",
        "before_manifest_hash",
        "after_manifest_hash",
        "before_item_hash",
        "after_item_hash",
        "before_container_hash",
        "after_container_hash",
        "rationale",
    }
    lifecycle = allowed | {
        "continuity",
        "acknowledged_gap_codes",
        "gap_fingerprint",
        "checkpoint_snapshot_hash",
        "minimum_reader_version",
    }
    for event in events:
        if not isinstance(event, Mapping) or (set(event) != allowed and set(event) != lifecycle):
            return False
        # mutation_terminal owns the implemented control protocol; frame edits have no profile operation.
        if (event["operation"] not in operations and event["operation"] != "view_frame_edit"
                and event["operation"] not in mutation_terminal.CONTROL_OPERATIONS):
            return False
        if type(event["transition_id"]) is not str or not re.fullmatch(
            r"[0-9a-f]{24}", event["transition_id"]
        ):
            return False
        parent = event["parent_id"]
        if parent not in ("baseline", "absent") and (
            type(parent) is not str or re.fullmatch(r"[0-9a-f]{24}", parent) is None
        ):
            return False
        if event["item_key"] is not None and memory_refs.normalize_id(event["item_key"]) is None:
            return False
        if (
            type(event["canonical_path"]) is not str
            or event["canonical_path"].startswith("/")
            or ".." in event["canonical_path"].split("/")
        ):
            return False
        for field in (
            "before_manifest_hash",
            "after_manifest_hash",
            "before_item_hash",
            "after_item_hash",
            "before_manifest_hash",
            "after_manifest_hash",
            "before_container_hash",
            "after_container_hash",
        ):
            if event[field] is not None and (
                type(event[field]) is not str or re.fullmatch(r"[0-9a-f]{64}", event[field]) is None
            ):
                return False
        if type(event["rationale"]) is not str or len(event["rationale"].encode("utf-8")) > 512:
            return False

    def valid_discontinuity(item: Any) -> bool:
        return (
            isinstance(item, Mapping)
            and set(item)
            == {
                "provenance_continuity",
                "prior_head",
                "acknowledged_gap_codes",
                "rationale",
                "checkpoint_transition",
                "gap_fingerprint",
                "checkpoint_snapshot_hash",
            }
            and item["provenance_continuity"] is False
            and type(item["prior_head"]) is str
            and (
                item["prior_head"] == "baseline"
                or re.fullmatch(r"[0-9a-f]{24}", item["prior_head"]) is not None
            )
            and isinstance(item["acknowledged_gap_codes"], list)
            and item["acknowledged_gap_codes"] == sorted(set(item["acknowledged_gap_codes"]))
            and all(
                type(code) is str and 0 < len(code.encode("utf-8")) <= 256
                for code in item["acknowledged_gap_codes"]
            )
            and type(item["rationale"]) is str
            and 0 < len(item["rationale"].encode("utf-8")) <= 512
            and type(item["checkpoint_transition"]) is str
            and re.fullmatch(r"[0-9a-f]{24}", item["checkpoint_transition"]) is not None
            and all(
                type(item[name]) is str and re.fullmatch(r"[0-9a-f]{64}", item[name]) is not None
                for name in ("gap_fingerprint", "checkpoint_snapshot_hash")
        )
        )

    discontinuity = value.get("discontinuity")
    discontinuities = value.get("discontinuities")
    if discontinuity is not None and not valid_discontinuity(discontinuity):
        return False
    if discontinuities is not None and (
        not isinstance(discontinuities, list)
        or len(discontinuities) > 16
        or not all(valid_discontinuity(item) for item in discontinuities)
        or (
            discontinuity is not None
            and (not discontinuities or discontinuity != discontinuities[0])
        )
    ):
        return False
    return True


def project_mutation_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Default-deny terminal mutation receipt without arbitrary nested payloads."""
    if not mutation_terminal.valid_record_receipt(receipt):
        return {"withheld": True, "reason": "invalid_record_receipt"}
    allowed = {
        key: receipt[key]
        for key in (
            "operation",
            "collection_id",
            "item_key",
            "held_id",
            "before_item_hash",
            "after_item_hash",
            "before_manifest_hash",
            "after_manifest_hash",
            "before_container_hash",
            "after_container_hash",
            "affected_paths",
            "outcome",
            "audit_correlation",
            "continuity",
            "acknowledged_gap_codes",
            "gap_fingerprint",
            "checkpoint_snapshot_hash",
            "minimum_reader_version",
        )
        if key in receipt
    }
    if receipt.get("receipt_version") == 2:
        allowed["payload_hash"] = receipt["payload_hash"]
    return egress.project(_RecordEnvelope(allowed), egress.LEVEL_FULL, kind="record_mutation") or {}


_MAX_MANIFEST_VALUE_DEPTH = 8
_MAX_MANIFEST_VALUE_NODES = 256
_MAX_MANIFEST_VALUE_BYTES = 16 * 1024
_TEMPLATE_METADATA = frozenset({"type", "collection_id", "schema_version", "record_id"})


def _normalize_manifest_value(
    value: Any,
    *,
    depth: int = 0,
    nodes: list[int] | None = None,
    active: set[int] | None = None,
) -> tuple[bool, Any]:
    """Return a bounded plain JSON value without coercing arbitrary objects."""
    nodes = [0] if nodes is None else nodes
    active = set() if active is None else active
    nodes[0] += 1
    if nodes[0] > _MAX_MANIFEST_VALUE_NODES or depth > _MAX_MANIFEST_VALUE_DEPTH:
        return False, None
    if value is None or type(value) in {bool, int}:
        return True, value
    if type(value) is float:
        return (True, value) if isfinite(value) else (False, None)
    if type(value) is str:
        return (
            (True, value)
            if len(value.encode("utf-8")) <= _MAX_MANIFEST_VALUE_BYTES
            else (False, None)
        )
    if isinstance(value, Mapping):
        if id(value) in active:
            return False, None
        active.add(id(value))
        try:
            normalized: dict[str, Any] = {}
            for key, item in value.items():
                if type(key) is not str or len(key.encode("utf-8")) > 512:
                    return False, None
                valid, projected = _normalize_manifest_value(
                    item, depth=depth + 1, nodes=nodes, active=active
                )
                if not valid:
                    return False, None
                normalized[key] = projected
            return True, normalized
        finally:
            active.remove(id(value))
    if isinstance(value, (list, tuple)):
        if id(value) in active:
            return False, None
        active.add(id(value))
        try:
            normalized_items: list[Any] = []
            for item in value:
                valid, projected = _normalize_manifest_value(
                    item, depth=depth + 1, nodes=nodes, active=active
                )
                if not valid:
                    return False, None
                normalized_items.append(projected)
            return True, normalized_items
        finally:
            active.remove(id(value))
    return False, None


def _project_schema_values(
    root: Path,
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
    *,
    template_metadata: bool = False,
    links: _LinkProjector | None = None,
) -> dict[str, Any] | None:
    valid, normalized = _normalize_manifest_value(values)
    if not valid or not isinstance(normalized, dict):
        return None
    projected: dict[str, Any] = {}
    for name, value in normalized.items():
        spec = manifest.schema.fields.get(name)
        if spec is not None:
            try:
                collections._validate_field_value(name, value, spec)
            except collections.CollectionError:
                return None
            projected[name] = value
            continue
        if template_metadata and name in _TEMPLATE_METADATA:
            if (
                (name == "type" and value == manifest.semantic_profile.removesuffix("s"))
                or (name == "collection_id" and value == manifest.collection_id)
                or (name == "schema_version" and value == manifest.schema.version)
                or (name == "record_id" and type(value) is str and memory_refs.normalize_id(value))
            ):
                projected[name] = value
    return (links or _LinkProjector.create(root, manifest))(projected)


def _project_manifest_query(
    root: Path,
    manifest: collections.CollectionManifest,
    query: Mapping[str, Any],
    *,
    links: _LinkProjector | None = None,
) -> dict[str, Any] | None:
    valid, normalized = _normalize_manifest_value(query)
    if not valid or not isinstance(normalized, dict) or set(normalized) - {"filters", "limit"}:
        return None
    limit = normalized.get("limit")
    if type(limit) is not int or not 1 <= limit <= query_data.HARD_ROW_CAP:
        return None
    filters = normalized.get("filters", {})
    if not isinstance(filters, dict) or len(filters) > len(manifest.schema.fields):
        return None
    if any(name not in manifest.schema.fields for name in filters):
        return None
    projected_filters = _project_schema_values(root, manifest, filters, links=links)
    if projected_filters is None:
        return None
    result: dict[str, Any] = {"limit": limit}
    if projected_filters:
        result = {"filters": projected_filters, **result}
    return result


def _opaque_plan_reference(reference: object) -> str | None:
    """Validate a manifest-authored Planning descriptor without resolving it."""
    if type(reference) is not str or not 1 <= len(reference.encode("utf-8")) <= 2_048:
        return None
    if memory_refs.has_ref_prefix(reference):
        return reference if memory_refs.is_canonical_ref(reference) else None
    if (encoded := context_refs.encoded_path(reference)) is not None:
        decoded = unquote(encoded)
        if (
            not encoded
            or quote(decoded, safe="/") != encoded
            or decoded.startswith("/")
            or re.match(r"^[A-Za-z]:", decoded) is not None
            or "\\" in decoded
            or "\0" in decoded
            or any(part in {"", ".", ".."} for part in decoded.split("/"))
        ):
            return None
        return reference
    return None


def _project_plan_link(
    root: Path,
    manifest: collections.CollectionManifest,
    plan: collections.PlanLink,
    *,
    links: _LinkProjector | None = None,
) -> dict[str, Any] | None:
    reference = _opaque_plan_reference(plan.reference)
    if reference is None:
        return None
    query = _project_manifest_query(root, manifest, plan.query, links=links)
    if query is None:
        return None
    projected = {"reference": reference, "query": query}
    if plan.join:
        projected["join"] = dict(plan.join)
    return projected


def _project_views(
    root: Path, manifest: collections.CollectionManifest, *, links: _LinkProjector | None = None
) -> dict[str, Any]:
    projected: dict[str, Any] = {}
    if len(manifest.views) > 32:
        return projected
    for name, view in manifest.views.items():
        if type(name) is not str or not name or len(name.encode("utf-8")) > 128:
            continue
        valid, normalized = _normalize_manifest_value(view)
        if not valid or not isinstance(normalized, dict):
            continue
        if set(normalized) == {"query"} and isinstance(normalized["query"], dict):
            query = _project_manifest_query(root, manifest, normalized["query"], links=links)
            if query is not None:
                projected[name] = {"query": query}
        elif set(normalized) == {"sort"} and isinstance(normalized["sort"], list):
            sort = normalized["sort"]
            if (
                len(sort) == 2
                and type(sort[0]) is str
                and sort[0] in manifest.schema.fields
                and sort[1] in {"asc", "desc"}
            ):
                projected[name] = {"sort": sort}
    return projected


def _project_governance(value: Mapping[str, Any]) -> dict[str, Any]:
    valid, normalized = _normalize_manifest_value(value)
    if not valid or not isinstance(normalized, dict):
        return {}
    projected: dict[str, Any] = {}
    classification = normalized.get("classification")
    if type(classification) in {str, int, bool} and (
        type(classification) is not str or 1 <= len(classification.encode("utf-8")) <= 128
    ):
        projected["classification"] = classification
    release = normalized.get("release")
    if (
        isinstance(release, dict)
        and set(release) == {"tiers"}
        and isinstance(release["tiers"], list)
        and len(release["tiers"]) <= 16
        and all(
            type(tier) is str and 1 <= len(tier.encode("utf-8")) <= 128 for tier in release["tiers"]
        )
    ):
        projected["release"] = {"tiers": release["tiers"]}
    return projected


@canonical_read(receipt_boundary="record_manifest")
def project_manifest(
    vault_root: Path, collection: str | Path | collections.CollectionManifest
) -> dict[str, Any]:
    """Project a manifest only after every returned template target is released."""
    root = Path(vault_root)
    manifest = _resolve_released_collection(root, collection, receipt=True)
    if not _authorize(root, manifest.storage.source, receipt=True) or any(
        not _authorize(root, template.path, receipt=True) for template in manifest.templates
    ):
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    templates: list[dict[str, Any]] = []
    links = _LinkProjector.create(root, manifest)
    for template in manifest.templates:
        defaults = _project_schema_values(
            root, manifest, template.default_properties, template_metadata=True, links=links
        )
        if defaults is None:
            continue
        templates.append({"path": template.path, "default_properties": defaults})
    payload = _RecordEnvelope(
        {
            "collection_id": manifest.collection_id,
            "path": manifest.path,
            "title": manifest.title,
            "storage": {
                "strategy": manifest.storage.strategy,
                "source": manifest.storage.source,
                "format_version": manifest.storage.format_version,
            },
            "templates": templates,
            "plans": [
                projected
                for plan in manifest.links.plans
                if (projected := _project_plan_link(root, manifest, plan, links=links))
                is not None
            ],
            "views": _project_views(root, manifest, links=links),
            "governance": _project_governance(manifest.governance),
        }
    )
    projected = egress.project(payload, egress.LEVEL_FULL, kind="record_manifest") or {}
    return projected


@canonical_read(receipt_boundary="record_template")
def read_template(
    vault_root: Path,
    collection: str | Path | collections.CollectionManifest,
    template_path: str,
) -> bytes:
    """Return an explicitly declared template only after its L6 path decision."""
    root = Path(vault_root)
    manifest = _resolve_released_collection(root, collection, receipt=True)
    declared = {template.path for template in manifest.templates}
    if (
        not _authorize(root, manifest.path, receipt=True)
        or template_path not in declared
        or not _authorize(root, template_path, receipt=True)
    ):
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    try:
        data, _guard = vault.read_bounded_guarded_bytes(root, template_path, limit=512 * 1024)
    except vault.PathGuardError as error:
        raise collections.CollectionError(
            "COLLECTION_NOT_FOUND", "collection was not found"
        ) from error
    return data


def precommit_authorize_mutation(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    snapshot: record_formats.AdapterSnapshot | None,
    *,
    planned_paths: Iterable[str] = (),
) -> None:
    """Record a pre-publication authorization decision for the complete CAS set.

    A subset snapshot is never sufficient for a Records mutation. The receipt
    is intentionally emitted before publication and describes authorization,
    not a committed write.
    """
    root = Path(vault_root)
    paths = {manifest.path, manifest.storage.source, *planned_paths}
    require_mutation_visibility(
        root,
        manifest,
        planned_paths=paths,
        census=None if snapshot is None else snapshot.directory_guards,
    )
    if snapshot is not None:
        paths.update(version.path for version in snapshot.source_versions)
        paths.update(path for path, kind, _digest in snapshot.source_inventory if kind == "file")
    # Precommit owns its receipt so an ambient boundary cannot defer the publication gate.
    with egress.disclosure_boundary(root, "record_mutation_precommit") as collector:
        with authorization_pass(root):
            for path in sorted(paths):
                if not _authorize(root, path, receipt=True):
                    raise collections.CollectionError(
                        "COLLECTION_NOT_FOUND", "collection was not found"
                    )
        egress.emit_boundary_receipt(collector)


def require_mutation_visibility(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    *,
    planned_paths: Iterable[str] = (),
    census: Sequence[vault.DirectoryCensusGuard] | None = None,
) -> None:
    """Refuse before parsing when a mutation cannot see the entire CAS set.

    `census` is the directory censuses a snapshot already captured and proved; a
    caller that holds one walks those entries instead of scanning the tree again.
    """
    root = Path(vault_root)
    with authorization_pass(root):
        _require_mutation_visibility(root, manifest, planned_paths, census)


def _require_mutation_visibility(
    root: Path,
    manifest: collections.CollectionManifest,
    planned_paths: Iterable[str],
    census: Sequence[vault.DirectoryCensusGuard] | None,
) -> None:
    allowed = full_release_filter(root)
    item_allowed = full_release_filter(root, items_under=_items_under(manifest))
    if not all(allowed(path) for path in (manifest.path, manifest.storage.source, *planned_paths)):
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    if manifest.storage.strategy != collections.MARKDOWN_ITEMS_STORAGE:
        return
    check = request_budget.current_checkpoint()
    if census is not None and _census_covers_collection(census, manifest.storage.source):
        candidates = 0
        for directory in census:
            for entry in directory.entries:
                if check is not None:
                    check()
                candidates += 1
                if candidates > _MAX_ITEM_ENTRIES:
                    raise record_formats.item_limit_refusal(root)
                if not item_allowed(entry.relative_path):
                    raise collections.CollectionError(
                        "COLLECTION_NOT_FOUND", "collection was not found"
                    )
        return
    pending = [_item_census(root, manifest.storage.source)]
    candidates = 0
    while pending:
        directory = pending.pop()
        for entry in directory.entries:
            if check is not None:
                check()
            candidates += 1
            if candidates > _MAX_ITEM_ENTRIES:
                raise record_formats.item_limit_refusal(root)
            if not item_allowed(entry.relative_path):
                raise collections.CollectionError(
                    "COLLECTION_NOT_FOUND", "collection was not found"
                )
            if stat.S_ISDIR(entry.mode):
                pending.append(_item_census(root, entry.relative_path))


def _item_census(root: Path, relative: str) -> vault.DirectoryCensusGuard:
    """One folder of a file collection's items; a folder over the bound refuses with the code its reader gives."""
    try:
        return vault.DirectoryCensusGuard.capture(root, relative, max_entries=_MAX_ITEM_ENTRIES)
    except vault.PathGuardError as error:
        if error.code == vault.PATH_GUARD_LIMIT:
            raise record_formats.item_limit_refusal(root) from error
        raise


def _census_covers_collection(census: Sequence[vault.DirectoryCensusGuard], source: str) -> bool:
    """Whether a census is this collection's own and names every directory beneath it.

    It must hold exactly one census of the storage source, so an empty census or one
    of an unrelated directory proves nothing. A snapshot read through an authorizing
    adapter also omits the censuses of directories it could not see; walking that
    partial set would skip entries a mutation must refuse on. Either way the caller
    falls back to a fresh scan.
    """
    captured = {directory.target for directory in census}
    if sum(directory.target == source for directory in census) != 1:
        return False
    return all(
        entry.relative_path in captured
        for directory in census
        for entry in directory.entries
        if stat.S_ISDIR(entry.mode)
    )


def require_candidate_manifest_visibility(vault_root: Path, manifest_path: str) -> None:
    """Gate create preflight before caller-controlled manifest bytes are parsed.

    A refused path in another spelling than the stored one gets the error for its spelling, whatever is at that place.
    """
    if not full_release_filter(Path(vault_root))(manifest_path):
        if not egress.stored_spelling(manifest_path):
            raise collections.CollectionError(
                "INVALID_COLLECTION_PATH",
                "write the collection path from the vault's top folder, with no '..', '.', double slash or backslash",
            )
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")


def require_proposed_manifest_visibility(
    vault_root: Path, manifest: collections.CollectionManifest
) -> None:
    """Admit every path directly declared by a revised manifest before publication."""
    allowed = full_release_filter(Path(vault_root))
    paths = [
        manifest.path,
        manifest.storage.source,
        *(template.path for template in manifest.templates),
    ]
    if not all(allowed(path) for path in paths):
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
    links = _LinkProjector.create(Path(vault_root), manifest)
    for view_name in manifest.views:
        _authorize_saved_view(Path(vault_root), manifest, view_name, links)
    if any(
        (reference := _opaque_plan_reference(plan.reference)) is None
        or (
            context_refs.encoded_path(reference) is not None
            and not links._allowed(reference)
        )
        for plan in manifest.links.plans
    ):
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
