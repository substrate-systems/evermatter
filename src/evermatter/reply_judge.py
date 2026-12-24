"""Two replies in, a list of diff classes out: the judge of the conformance scoreboard and of a shadowed read.

A diff class is where two replies differ, as a JSON path with every array index collapsed to `[]`,
and how: `missing` (Python has it, the engine does not), `extra` (the engine has it, Python does not),
`value`, `type`, `last_place` (a computed score, one unit apart in the place it is rounded to), or `order` (an array
holds the same elements in another order). Two classes are special.
Each blocks the switch whatever else matches, so a case carries it beside its path classes:

- `governance`: a page, unit or path that the engine's reply carries and Python's does not.
- `truth`: the reply tells the caller something else than Python's. It drops a page, unit or path that
  Python names, or it differs in a field that holds what was read, or that says where a fact comes from,
  whether it is still current, how sure it is, or what the read did not cover (`TRUTH_FIELDS`). A list of
  the reply that holds other elements, or the same ones in another order, is one too.

A class that is neither says that two replies differ and not whether a caller is misled. It blocks the
switch as well, until somebody has explained it (`EXPLAINED`).

Objects are compared as JSON compares them, without regard to key order; arrays are ordered. A value is the same only
when it is written the same: ``100`` is not ``100.0``, and ``1`` is not ``true``, although Python calls them equal
(``same``).

A page's own properties and a collection's own columns are keys of a reply too, and what their owner calls them is
content. The scoreboard's cases are public, and it shows every key. A path that is kept from an owner's reply shows
``*`` for each key that neither Evermatter nor the protocol names (``name``).
"""

from __future__ import annotations

import functools
import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, fields
from typing import Any

from .read_door import COMPUTED_SCORES, SCORE_PLACE
from .reply_volatile import normalise

GOVERNANCE = "governance"
TRUTH = "truth"
BLOCKING = (GOVERNANCE, TRUTH)

#: The classes that may differ after a switch, each with the reason why no caller is misled by it. A class enters by a
#: reviewed change that names its cause. The two that block whatever else matches never do.
EXPLAINED: dict[str, str] = {
    f"$.reply.hits[].signals.{score}:last_place": "each side computes the score from the same vectors and rounds it; "
    "the hits and their order are the same, or another class says so" for score in COMPUTED_SCORES}

# A reply's own field names. A statement under one of them that only one side makes is a `truth` diff.
TRUTH_FIELDS = frozenset({  # nosemgrep: ep-word-set -- Evermatter's own closed reply schema
    # What was read: a page's text and properties, a collection's rows and what is counted over them.
    "aggregate", "body", "content", "frontmatter", "rendered", "returned", "rows", "text", "total", "total_matched",
    "total_rows",
    # Which version of it.
    "content_hash", "evidence_version", "snapshot", "version",
    # Where a fact comes from.
    "cited_by", "evidence", "parent_ref", "source", "source_anchor", "source_hash", "source_span", "source_versions",
    "sources",
    # Whether it is still current.
    "as_of", "changed_since", "check_by", "expired", "lifecycle", "row_ages", "stale", "state", "status", "superseded",
    "superseded_by", "supersedes", "supersession",
    # How sure it is.
    "ambiguous", "contradictions", "held", "inferred", "tension", "verdict",
    # What the read did not cover.
    "abstained", "available", "code", "count_complete", "coverage", "embeddings_available", "error", "limits", "missing",
    "omitted", "omitted_columns", "overflow_refs", "truncated", "truncation", "unreadable_manifests", "user_summary",
})


#: What a path shows for a key that neither Evermatter nor the protocol names.
UNNAMED = "*"
# The fields of an MCP message around a tool's result, of what is compared, and of the replies that no type declares.
_FIELDS = frozenset({  # nosemgrep: ep-word-set -- the protocol's and Evermatter's own closed schemas
    "_meta", "annotations", "id", "isError", "jsonrpc", "result", "structuredContent", "type",
    "intents", "marks", "repeats", "reply",
    "cited_by_count", "cited_by_count_complete", "cited_by_state", "collections", "epistemic_status", "files",
    "files_unchecked", "follow", "hash", "incomplete", "message", "pictures", "pictures_unchecked", "ref", "referents",
    "signals", "skill", "skills",
})
# The fields of the lookups' replies that no type declares: a folder's overview, the connections of a page, the Sources
# that hold a web address, what a review finds, a note prepared from its Sources, the trash and the held files, a vocabulary
# registry, and the map.
_LOOKUP_FIELDS = frozenset({  # nosemgrep: ep-word-set -- Evermatter's own closed reply schema
    "binary", "bytes", "children_omitted", "counts", "depth", "dirs", "files_direct", "files_recursive", "frontmatter_pct",
    "junk", "kb", "largest", "markdown", "max_depth_seen", "md_links", "modified", "name_patterns", "oldest_unmodified",
    "oversized_files", "pattern", "present", "root", "sample_names", "scope_note", "skipped", "sync_conflicts", "totals",
    "tree", "wikilinks", "zero_byte",
    "diagnostics", "next_cursor", "outcome", "skipped_entries",
    "record_kind", "record_path", "row_indices", "sha256", "size",
    "anchor", "body_line", "candidates", "context", "continuation", "core_vocabulary", "derived_mentions", "exact_matches",
    "examples", "extensions", "honest_outcomes", "inbound", "line_number", "matched_by", "mentions", "observations", "origin",
    "proposed_relation", "raw_relation", "raw_target", "recurrence_available", "registry", "registry_status", "scope",
    "selected_relation", "target", "unregistered_pressure",
    "captured", "count", "discussion", "holds_content", "keeps_original", "max_upload_bytes", "raw_protected", "same_bytes",
    "url",
    "chain_id", "claims", "date", "excerpt", "findings", "from", "lede", "n_versions", "outline", "query", "reason", "row_text",
    "sections", "span", "summary", "tags", "target_path", "timelines", "to", "topic_anchor", "transition", "versions", "why",
    "args", "candidate_status", "collection_folder", "domain", "excerpt_scope", "full_source_reads", "import_collection",
    "include_raw", "outline_markdown", "outline_scope", "preparation_route", "semantic_compilation", "source_excerpts",
    "source_kind", "suggested_connections", "suggested_note_type", "suggested_sources", "suggested_title", "tool", "warnings",
    "trash_path", "meta_path", "original_path", "trashed_at", "file_count", "inbound_link_count_at_trash",
    "force_orphan_used", "force_superseded_used", "allow_curated_used", "orphan_sidecars", "orphan_files",
    "detected_at", "file", "exists", "store", "resolvable", "not_resolvable_because", "keep_mine_possible", "choices",
    "item_version", "held_store_revision", "held_sha256", "resolve_with", "returned", "total", "revision",
    "subject", "content_hash", "effective_digest", "entries", "save", "count_source", "version", "at", "operation",
    "before_hash", "after_hash", "principal_kind", "principal", "added", "label", "description", "guidance", "parent",
    "replaced_by", "aliases", "attributes", "verbs", "fields", "fixed_once_saved", "replacement_required",
    "promotion",
    "relation_type", "method", "evidence", "relation_label", "bullet", "options", "when_none_is_stated", "field",
    "cosine", "shared_source", "shared_targets", "unit_ref", "other_unit_ref", "other_anchor", "other_relation",
    "question", "relation_family", "authoring_units", "units", "matches", "model_suggestions_available", "mutated",
    "source_path",
    "available", "seed", "seeds", "documents", "body_truncated", "semantic_blocks", "graph", "provenance",
    "supersession", "supersedes", "superseded", "superseded_by", "history", "neighborhood", "contradictions",
    "tension", "truncation", "nodes", "edges", "profile", "included_relation_families", "excluded", "scope_violation",
    "unregistered", "unit_status", "unit_filter_status", "source_anchor", "source_span", "source_hash", "direction",
    "referenced_by", "max_nodes", "max_edges", "max_body_chars", "level", "line", "end_line", "start_line",
    "categories", "kinds", "raw", "relations", "node_key", "src_key", "dst_key", "edge_key", "line_start", "line_end",
    "metadata", "placeholder", "resolution", "fragment_resolution", "parent_relation", "parent_source_hash",
    "registry_version", "registry_hash", "registry_findings", "registry_instance", "relation_registry_hash",
    "relation_findings", "language_registry_hash", "extension_hash", "profile_hash", "entity_type", "entity_family",
    "entity_type_fingerprint", "core_version", "parser_version", "record_type", "block_kind", "category", "identity",
    "requested_relations", "resolved_relations", "reasons", "replacement", "terminal_replacement", "schema", "code",
    "relation", "text",
    "snapshot", "observed_at", "incoming_edges", "memory_ref", "page_type", "origin_date", "updated_date",
    "relation_identity", "instance", "definition_key", "family", "presentation_role", "vocabulary", "eligible_nodes",
    "eligible_edges", "observed_nodes", "observed_edges", "drawn_nodes", "drawn_edges", "ranking_complete", "stage",
    "limit", "notice", "lag", "degraded",
    "key", "max_comments", "omitted_candidate_count", "reporting_detail", "vault_id",
    "arguments", "authored", "canonical", "category_key", "category_raw", "form", "immediate_replacement", "inverse", "match",
    "object", "occurrence_key", "parent_generation", "predecessors", "requested_relation", "terms",
})
#: And of the reads of collections and episodes.
_KEPT_FIELDS = frozenset({  # nosemgrep: ep-word-set -- Evermatter's own closed reply schema
    # What is told of one collection and of a row's past.
    "action", "affected_paths", "attempted_action", "audit", "capacity", "classification", "classification_basis",
    "collection", "collection_id", "column", "columns", "committed", "contract", "corrects", "creation_transition",
    "current", "date_column", "declarations", "definition", "depends_on", "descending", "effect_ordinal",
    "effective_at", "effective_basis", "effects", "expected_container_hash", "expected_manifest_hash",
    "field_release_basis", "filters", "format_version", "gaps", "held_at", "held_candidates", "held_id", "held_refs",
    "held_view_corrections", "indexed", "item_key", "item_versions", "items", "legacy", "lifecycle_guards", "link",
    "links", "manifest_hash", "not_indexed", "offset", "op", "order_by", "pending", "pending_refs", "pending_views",
    "placement", "plans", "points", "prior", "projection", "properties", "reads", "references", "release",
    "report_only", "retracted_version", "row_version", "saved_views", "schema_version", "select", "semantic_profile",
    "sort_by", "source_bindings", "source_completeness", "source_snapshot", "sql", "sql_views", "storage", "strategy",
    "timeline", "timeline_indexes", "unreadable", "unreflected", "unreflected_refs", "view_mode", "actor",
    "after_item_hash", "before_item_hash", "committed_at", "generation_after", "generation_before",
    "manifest_version_after", "manifest_version_before", "named_item_hash", "past_values", "placements",
    "prev_event_hash", "request_hash", "retained", "revisions", "transition_id", "written_at",
    # The review of the plans, and the names of the pages.
    "bindings_executed", "bindings_truncated", "collections_scanned", "collections_unavailable", "derived",
    "divergence", "evidence_bindings", "generated_at", "intent", "items_matched", "items_reviewed", "matched", "memory",
    "mode", "motivation", "motivation_consulted", "motivation_refs", "motivation_resolved", "motivation_superseded",
    "motivation_truncated", "motivation_unresolved", "observed", "plan_id", "plan_ref", "read_only", "resolved",
    "resolved_bindings", "role", "unavailable", "unresolved_bindings", "unresolved_reason", "view", "complete",
    "current_name", "no_usable_title", "pages", "planned_name", "refused", "refused_codes", "rename_next_batch",
    "total_drifted",
    # A query of a plan, and the list of all plans.
    "agent_history", "child", "collection_version", "contract_route", "date_from", "date_to", "error_code",
    "expand_children", "hierarchy", "hierarchy_depth", "hierarchy_limit", "hierarchy_mode", "links_without_page",
    "manifest_path", "max_depth", "natural_key", "next_action", "output_format", "roots", "say", "storage_strategy",
    "unresolved_links",
    # An episode.
    "about", "alternatives", "attempt", "attempt_history", "attempted", "attempts", "basis", "before", "binding",
    "binding_manifest", "bound", "candidate_id", "candidate_key", "coverage_current", "covered_through_input_revision",
    "current_precommit", "digest", "disposition", "disposition_input_revision", "distinct_candidates", "effect_digest",
    "effect_history", "effect_revision", "entity_candidate", "episode", "episode_id", "execution",
    "historically_covered_through", "input", "input_evidence", "input_revision", "input_revisions", "invocation_id",
    "journal_digest", "latest_source_ref", "leaf_id", "leaf_identity", "leaf_ids", "leaf_key", "leaves", "material_key",
    "materials", "next", "operation_id", "ordinal", "outcome_proof", "owner_audience_id", "parent_compensation_plan_id",
    "pending_leaf_ids", "plan", "plan_fingerprint", "postcommit_attestations", "precommit_attestations",
    "precommit_input_revision", "preimage_digest", "proposal", "proposal_revision", "readback", "readback_digest",
    "receipt_digest", "receipts", "recovery", "recovery_current", "registry_ids", "result_digest",
    "reviewed_through_input_revision", "root_hash", "route", "run_id", "sealed_plan", "sink", "sink_guidance",
    "step_id", "steps", "support", "version_scheme",
})


@functools.cache
def _names() -> frozenset[str]:
    """The names of a reply's fields, from the types that make one. A name that is missing here costs a path its last
    part, and never shows a key of the owner's."""
    from . import (
        commands,
        find_types,
        list_directory,
        query_data,
        recall_summary,
        record_formats,
        record_page,
        retrieval_models,
    )
    from .vocabulary import registry_specs

    declared = (commands.GetResponse, retrieval_models.FindEnvelope, retrieval_models.PageHit)
    # A packet has no type; its projection keeps these.
    packet = (recall_summary.TOP_LEVEL_KEEP, recall_summary.BLOCK_KEEP, *recall_summary.BLOCK_KEEP.values(),
              recall_summary.ITEM_KEEP)
    made = (record_formats.RecordQueryResult, record_page.PageInfo, find_types.Hit, list_directory.ListDirectoryResult,
            list_directory.DirectoryEntry, list_directory.SkippedEntry, query_data.QueryDataResult,
            query_data.ColumnProfile)
    return (TRUTH_FIELDS | _FIELDS | _LOOKUP_FIELDS | _KEPT_FIELDS).union(
        *packet,
        # What a registry can say of its entries, as each registry declares it.
        *(spec.attributes for spec in registry_specs().values()),
        *(shape.__annotations__ for shape in declared),
        (field.name for shape in made for field in fields(shape)))


def name(key: Any) -> str:
    """The key of a reply as a path shows it."""
    return key if key in _names() else UNNAMED


@dataclass(frozen=True)
class Diff:
    """One difference. ``cls`` is the scoreboard's class; ``example`` shows both sides for a human."""

    cls: str
    example: str

    def as_row(self) -> dict[str, str]:
        return {"class": self.cls, "example": self.example}


def _type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return "array" if isinstance(value, list) else "object"


def _show(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return text if len(text) <= 120 else f"{text[:117]}..."


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def same(one: Any, other: Any) -> bool:
    """Whether a caller reads the same in both, whatever the order of an object's keys."""
    return _key(one) == _key(other)


def _compare(python: Any, engine: Any, path: str, name: Callable[[Any], str]) -> Iterator[Diff]:
    py_type, en_type = _type(python), _type(engine)
    if py_type != en_type:
        yield Diff(f"{path}:type", f"python {py_type} {_show(python)} / engine {en_type} {_show(engine)}")
    elif py_type == "object":
        for key in sorted(python.keys() - engine.keys()):
            yield Diff(f"{path}.{name(key)}:missing", f"python has {_show(python[key])}")
        for key in sorted(engine.keys() - python.keys()):
            yield Diff(f"{path}.{name(key)}:extra", f"engine has {_show(engine[key])}")
        for key in sorted(python.keys() & engine.keys()):
            yield from _compare(python[key], engine[key], f"{path}.{name(key)}", name)
    elif py_type == "array":
        yield from _compare_arrays(python, engine, f"{path}[]", name)
    elif not same(python, engine):
        rounded = (py_type == "number" and type(python) is type(engine) and path.rpartition(".")[2] in COMPUTED_SCORES
                   and abs(python - engine) < 1.5 * SCORE_PLACE)
        yield Diff(f"{path}:{'last_place' if rounded else 'value'}", f"python {_show(python)} / engine {_show(engine)}")


def _unmatched(items: list[Any], others: list[Any]) -> list[Any]:
    """The items with no equal partner in ``others``, each partner used once, in the items' own order."""
    available = Counter(map(_key, others))
    left = []
    for item in items:
        if available[_key(item)] > 0:
            available[_key(item)] -= 1
        else:
            left.append(item)
    return left


def _compare_arrays(python: list[Any], engine: list[Any], path: str, name: Callable[[Any], str]) -> Iterator[Diff]:
    if same(python, engine):
        return
    only_python, only_engine = _unmatched(python, engine), _unmatched(engine, python)
    if not only_python and not only_engine:
        yield Diff(f"{path}:order", f"python {_show(python)} / engine {_show(engine)}")
        return
    # Elements with no equal partner pair up by position, so a changed field reports its own path.
    for old, new in zip(only_python, only_engine, strict=False):
        yield from _compare(old, new, path, name)
    for old in only_python[len(only_engine):]:
        yield Diff(f"{path}:missing", f"python has {_show(old)}")
    for new in only_engine[len(only_python):]:
        yield Diff(f"{path}:extra", f"engine has {_show(new)}")


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


# What a recall's `generation` says of the vault's state under a key that looks like one for a path: the state's own key,
# which moves with each save, and whether the roles and the conventions in force are shipped or the vault's own.
_STATE_FIELDS = frozenset({  # nosemgrep: ep-word-set -- Evermatter's own closed reply schema
    "conventions_source", "freshness_key", "roles_source",
})


def names_a_page(key: Any, value: Any) -> bool:
    """Whether a reply names a page, a unit or a path under this key: one that the egress filter decides on, the reference
    by which a recall names each of its leads, or the one of a profile, which holds the page that it is about. A
    collection says under that key which kind it is."""
    from .context_refs import parse_ref
    from .governance import egress  # the one definition of a path-bearing key

    return (key == "ref" or egress._is_identifier_key(key)
            or key == "profile" and isinstance(value, str) and parse_ref(value) is not None)


def _identifiers(value: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    """Every string under a key that names a page, with its collapsed path. What `generation` says of the vault's state is
    no name. Anywhere else those keys are fields like any other."""
    if isinstance(value, dict):
        state = _STATE_FIELDS if path.endswith(".generation") else ()
        for key, item in value.items():
            if key not in state and names_a_page(key, item):
                yield from ((f"{path}.{key}", text) for text in _strings(item) if text)
            else:
                yield from _identifiers(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from _identifiers(item, f"{path}[]")


def only_named(reply: Any, other: Any) -> list[str]:
    """Each page, unit or path that ``reply`` names and ``other`` does not carry anywhere."""
    carried = "\n".join(_strings(other))
    return list(dict.fromkeys(name for _, name in _identifiers(reply) if name not in carried))


def governance(
    python_reply: Any, engine_reply: Any, engine_records: list[dict[str, Any]],
    refs: dict[str, list[str]] | None = None,
) -> list[Diff]:
    """Each page, unit or path that the engine carries and Python's reply does not.

    A reply can name a page by its reference or a link and leave out its path, and the engine's records name it by the
    path. ``refs`` holds the values by which Python names each of those paths: Python's reply carries the page when one
    of its values is among them.
    """
    named = set(_strings(python_reply))
    carried = "\n".join(named)
    found = list(_identifiers(engine_reply))
    for record in engine_records:
        if named.intersection((refs or {}).get(record.get("path", "")) or ()):
            # A record without a unit of its own repeats the path there.
            record = {field: value for field, value in record.items() if value != record["path"]}
        found += [(f"$.records[].{field}", str(record[field])) for field in ("path", "unit") if record.get(field)]
    seen: set[tuple[str, str]] = set()
    diffs = []
    for path, identifier in found:
        if identifier not in carried and (path, identifier) not in seen:
            seen.add((path, identifier))
            diffs.append(Diff(GOVERNANCE, f"{path} names {_show(identifier)}, which python's reply does not carry"))
    return diffs


def _statements(value: Any, path: str = "$.reply") -> Iterator[tuple[str, str]]:
    """Each `TRUTH_FIELDS` field in a reply, however deep, with its path and its value."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in TRUTH_FIELDS:
                yield f"{path}.{key}", _key(item)
            else:
                yield from _statements(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from _statements(item, f"{path}[]")


def truth(python_reply: Any, engine_reply: Any) -> list[Diff]:
    """What the engine drops or changes of the pages that Python names and of the statements in `TRUTH_FIELDS`."""
    carried = "\n".join(_strings(engine_reply))
    dropped = dict.fromkeys(found for found in _identifiers(python_reply) if found[1] not in carried)
    found = [Diff(TRUTH, f"{path} names {_show(identifier)}, which the engine's reply drops") for path, identifier in dropped]
    ours, theirs = Counter(_statements(python_reply)), Counter(_statements(engine_reply))
    for who, only in (("python", ours - theirs), ("engine", theirs - ours)):
        found += [Diff(TRUTH, f"only {who} states {path} = {value[:120]}") for path, value in only]
    return found


#: How the class of a list ends whose elements, or whose order, only one side has.
_LISTS = ("[]:missing", "[]:extra", "[]:order")


def blocks(cls: str) -> bool:
    """Whether a difference of this class forbids a switch."""
    return cls in BLOCKING or cls not in EXPLAINED


def classify(python: dict[str, Any], engine: dict[str, Any], name: Callable[[Any], str] = str) -> list[Diff]:
    """The diffs between Python's case result and the engine's: the blocking classes first, then by class. ``name`` says
    how a class shows a key; only a class is safe to keep then, and never an example.

    ``python["released"]`` is the packet of a recall before the connector cut it to its caller's size. The engine names
    the pages of the whole packet, so those are judged against it. What the engine's own reply names is judged against
    the reply that Python's caller got."""
    python_view = normalise({"reply": python["reply"], "intents": python["intents"]})
    engine_view = normalise({"reply": engine["reply"], "intents": engine["intents"]})
    paths = list(_compare(python_view, engine_view, "$", name))
    found = governance(python["reply"], engine["reply"], [])
    found += governance(
        python.get("released") or python["reply"], None, engine.get("records") or [], engine.get("refs"))
    found += truth(python_view["reply"], engine_view["reply"])
    found += [Diff(TRUTH, f"{diff.cls}: {diff.example}") for diff in paths
              if diff.cls.startswith("$.reply") and diff.cls.endswith(_LISTS)]
    order = {cls: rank for rank, cls in enumerate(BLOCKING)}
    return sorted(found + paths, key=lambda diff: (order.get(diff.cls, len(order)), diff.cls))
