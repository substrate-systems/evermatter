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
from .reply_volatile import Window, align_warnings, normalise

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
# that hold a web address, what a review finds, what one of its items rests on, a note prepared from its Sources, the trash
# and the held files, a vocabulary registry, what a plan of a curation holds, and the map.
_LOOKUP_FIELDS = frozenset({  # nosemgrep: ep-word-set -- Evermatter's own closed reply schema
    "binding_health", "blockers", "phase",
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
    "availability", "body_chars", "evolution", "expected_fingerprint", "mtime", "readings_note", "related", "shown_edges",
    "shown_nodes", "truncated_edges", "truncated_nodes",
    "key", "max_comments", "omitted_candidate_count", "reporting_detail", "vault_id",
    "arguments", "authored", "canonical", "category_key", "category_raw", "form", "immediate_replacement", "inverse", "match",
    "object", "occurrence_key", "parent_generation", "predecessors", "requested_relation", "terms",
    "generation", "schema_version", "no_edge", "prose_link", "op", "resolver_source_kind", "generic", "frontmatter_fields",
    "evidences", "evidence_paths",
    "action", "actions", "choose", "context_route", "delivered_before", "dispose", "disposition", "evidence_complete",
    "evidence_count", "families", "fingerprint", "integrity", "item_id", "items", "kind", "mode", "paths", "permission",
    "review_item", "route", "setting", "spelling",
    # A report of an audit, a list of findings that wait for a review, one item of it and the settings.
    "access_count", "access_observations", "acted", "actionable_count", "admitted_endpoint_edges", "advice_kind",
    "age_bucket", "age_days", "all_total", "assertion_blocks", "base_version", "batch_pages", "binding", "block_name",
    "blocking", "body_wikilinks", "bytes_freed", "call", "candidate_path", "canonical_because", "canonical_url",
    "cause", "ceiling", "chars", "claimants", "claimed_dois", "classes", "classified_edges", "cleared", "clock",
    "cohort_edges", "collection", "competing", "complete", "completed_categories", "component", "confirm_required",
    "connected_pages", "copies", "corpus_complete", "cycle", "days", "decided", "declared_dois", "defect",
    "definitions_unavailable_pages", "denominator", "derivative_count", "derivatives", "detail", "disclosure",
    "disconnected_pages", "dismissed", "dispositions", "dormancy", "dreamer_sidecar", "drifted", "due_since",
    "duplicates", "duration_days", "effect", "elapsed_days", "eligible_pages", "entities_with_only_name_mentions",
    "envelope", "episode", "expected_hash", "expected_sha256", "files_read", "files_unreadable", "finding_id",
    "first_open", "first_surfaced_at", "founder_gate", "frontmatter_links", "gap", "generic_only_pages", "group",
    "group_path", "group_title", "grouped_legacy_backlog", "groups", "heads", "held_id", "home_folder",
    "hygiene_writes", "identifier", "identity_limitation", "identity_unavailable_facts", "immutable", "inbound_count",
    "index", "item", "joined_records", "joined_total", "lane", "last_open", "latest_open_rows", "latest_settled",
    "legacy_backlog", "legacy_backlog_complete", "limitation", "link_acceptance", "live_log_present", "live_ref",
    "manual_dismissals", "mappings", "matched_predicates", "matched_terms", "measurement", "meta", "new_queries",
    "next_actions", "next_step_units", "no_fold", "note", "numerator", "observation_complete", "observation_ref", "observed_count",
    "occurrence", "open", "open_count", "open_rows", "open_total", "overdue_days", "pack_version", "page_count",
    "page_ref", "pages", "pair_ref", "pairs_in_window", "part", "payload_sha256", "plan_collection", "plan_item", "plan_title",
    "pointer", "presentation", "printed_dois", "problem", "project", "proposal", "proposal_carrier", "proposed",
    "proposed_entry", "proposed_fix", "protected", "protocol", "provenance_candidate_pages",
    "provenance_linked_pages", "provenance_relations", "rank", "raw_severity", "reason_codes", "recorded_edges",
    "recorded_path", "records_collection", "reference", "referrer_kind", "referring_links", "referring_pages", "refs",
    "refused", "refused_codes", "registered_families", "regressed", "related_paths", "related_refs",
    "remaining_at_least", "requested_categories", "restructure_execution", "review_partition", "review_ref",
    "same_family", "samples", "scanned_at", "score", "settled_count", "severity", "share", "shared_ancestor", "shown",
    "signal_version", "since", "skill_scan_estimate", "snoozed", "source_ref", "source_url", "spanning",
    "stale_index_groups", "stance", "started", "state_detail", "state_summary", "step_units", "steps", "structural_suggestions",
    "suggested_canonical", "suggested_spelling", "surfaced", "switched_off_skills", "target_ref", "term",
    "threshold_days", "through", "truncated_reasons", "typed_relation_pages", "typed_relations", "unattributed",
    "unevaluated", "uninstrumented_entries", "unit", "unit_fragment", "unit_id", "unknown_reason",
    "unknown_server_time_entries", "unlinked", "unlogged_operations", "unregistered_relation_observations",
    "unresolved_source_count", "unresolved_sources", "unresolved_sources_truncated", "until", "unverifiable_groups",
    "updated_at", "upkeep_ref", "upstream_findings_complete", "upstream_omitted_count", "upstream_truncated",
    "verified", "via_sources", "window", "window_complete",
    # A name that no page has, a subject without a collection and a trial with a method or a result to move.
    "action_hints", "active_type_cue_count", "active_type_cues", "batch_fingerprint", "candidate", "candidate_state",
    "clause_skeleton", "co_occurring_resolved_entities", "component_fingerprint", "context_count", "context_hash",
    "contexts", "contexts_truncated", "cue", "disconnected_context_count", "disconnected_contexts", "display",
    "domain_terms", "entity_families", "entity_family_count", "evidence_fingerprint", "evidence_refs", "evidence_units",
    "facet_count", "facet_hash", "facet_hashes", "facets_truncated", "family_cue_count", "family_cues",
    "family_cues_truncated", "frame_type", "grammar_version", "incompatible_component_count", "incompatible_components",
    "incompatible_components_truncated", "material_facets", "near_match_count", "near_matches",
    "near_matches_truncated", "omitted_active_type_cue_count", "omitted_entity_family_count",
    "omitted_family_cue_count", "omitted_resolution_candidate_count", "omitted_type_cue_count", "origin_count",
    "origins", "origins_truncated", "pages_truncated", "predicate_id", "predicate_table_digest", "registry_fingerprint",
    "remaining_disconnected_count", "resolution_candidates", "resolved_entity", "resolved_entity_ref",
    "resolved_entity_ref_count", "resolved_entity_refs", "resolved_entity_refs_truncated",
    "returned_active_type_cue_count", "returned_entity_family_count", "returned_facet_count",
    "returned_family_cue_count", "returned_incompatible_component_count", "returned_origin_count",
    "returned_page_count", "returned_resolved_entity_ref_count", "returned_type_cue_count", "role",
    "role_or_membership_language", "shared_tokens", "strength", "type_cue_count", "type_cues", "unresolved_type_cues",
    # What a page's header can hold, the pages for a plan, a run, and a plan with the arguments of its steps.
    "absent", "active_step", "affiliation", "allow_curated", "allowed", "append_only", "attempt", "binding_manifest",
    "blocker_count", "bridge_of", "bridge_scope", "by_kind", "chained", "committed_steps", "compensation_classes",
    "concluded", "connections", "corrected_in_place", "create_missing", "created", "decision_status",
    "deferred_to_next_batch", "destination", "disclosed", "draft_hash", "draft_id", "draft_token", "duration", "editor",
    "edits", "effect_after", "effect_before", "entities", "error_code", "evermatter_id", "evidence_file", "exomem_id",
    "expected_absent", "facets", "failed_step", "heading", "host", "hypothesis", "identity_decision", "keeps",
    "language", "license", "medium", "mentions_unchecked", "moves", "n", "new_body", "new_path", "new_string",
    "note_type", "old_path", "old_string", "operation_id", "ordinal", "other_citers", "overwrite", "ownership_question",
    "pattern_type", "plan_fingerprint", "plan_id", "postcondition", "preimage", "prepared", "preview_digest",
    "project_category", "project_folders", "promotion_reason", "published", "receipts", "recorded", "recovery",
    "referrers", "referrers_rewritten", "registers_project", "registry_ids", "registry_scope", "relation_disposition",
    "relation_review_hash", "relation_review_reason", "relationship", "rename_after", "renames", "replace_all", "repo",
    "required", "restore", "result_digest", "retryable", "row_key", "run_id", "schemas", "section_position", "slug",
    "sources_gaining_key", "sources_keeping_old_key", "sources_losing_key", "sources_unchecked", "step_id",
    "step_schemas", "store_rows", "take", "transition_token", "unchanged", "used_in", "validate_only",
    "vocabulary_decision", "why_in_kb",
})


@functools.cache
def _names() -> frozenset[str]:
    """The names of a reply's fields, from the types that make one. A name that is missing here costs a path its last
    part, and never shows a key of the owner's."""
    from . import (
        activation,
        commands,
        curation,
        find_types,
        list_directory,
        query_data,
        read_engine_audit_state,
        recall_summary,
        record_formats,
        record_page,
        retrieval_models,
        review_state,
        traversal_profiles,
    )
    from .vocabulary import registry_specs

    declared = (commands.GetResponse, retrieval_models.FindEnvelope, retrieval_models.PageHit)
    # A packet has no type; its projection keeps these.
    packet = (recall_summary.TOP_LEVEL_KEEP, recall_summary.BLOCK_KEEP, *recall_summary.BLOCK_KEEP.values(),
              recall_summary.ITEM_KEEP)
    made = (record_formats.RecordQueryResult, record_page.PageInfo, find_types.Hit, list_directory.ListDirectoryResult,
            list_directory.DirectoryEntry, list_directory.SkippedEntry, query_data.QueryDataResult,
            query_data.ColumnProfile, traversal_profiles.TraversalProfile)
    # A report of an audit has a field for each of its checks, a review one for each family of findings, and a curation one for
    # each kind of step.
    own = set(curation.STEP_KINDS) | read_engine_audit_state.served_categories() | review_state.registered_families() | set(activation.ACTIVATION_CATEGORIES)
    return (TRUTH_FIELDS | _FIELDS | _LOOKUP_FIELDS | own).union(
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
    collection says under that key which kind it is. The key of the vault's state is none, and moves with each save."""
    from .context_refs import parse_ref
    from .governance import egress  # the one definition of a path-bearing key

    return (key == "ref" or key != "freshness_key" and egress._is_identifier_key(key)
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


def classify(python: dict[str, Any], engine: dict[str, Any], name: Callable[[Any], str] = str, *,
             observed: tuple[Window, Window] | None = None) -> list[Diff]:
    """The diffs between Python's case result and the engine's: the blocking classes first, then by class. ``name`` says
    how a class shows a key; only a class is safe to keep then, and never an example.

    ``python["released"]`` is the packet of a recall before the connector cut it to its caller's size. The engine names
    the pages of the whole packet, so those are judged against it. What the engine's own reply names is judged against
    the reply that Python's caller got."""
    windows = observed or (python.get("observed"), engine.get("observed"))
    python_view, engine_view = (normalise({"reply": side["reply"], "intents": side["intents"]}, observed=window)
                                for side, window in zip((python, engine), windows, strict=True))
    align_warnings(python_view["reply"], engine_view["reply"], windows)
    paths = list(_compare(python_view, engine_view, "$", name))
    found = governance(python["reply"], engine["reply"], [])
    found += governance(
        python.get("released") or python["reply"], None, engine.get("records") or [], engine.get("refs"))
    found += truth(python_view["reply"], engine_view["reply"])
    found += [Diff(TRUTH, f"{diff.cls}: {diff.example}") for diff in paths
              if diff.cls.startswith("$.reply") and diff.cls.endswith(_LISTS)]
    order = {cls: rank for rank, cls in enumerate(BLOCKING)}
    return sorted(found + paths, key=lambda diff: (order.get(diff.cls, len(order)), diff.cls))
