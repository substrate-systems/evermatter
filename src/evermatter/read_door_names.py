"""Which files the reply to a lookup names (design D10 of ``move-the-evermatter-core-to-rust``).

The engine sends a record for each file that its reply came from, and the door decides on each whether it may leave now. So
a file that the reply names without a record would leave undecided. ``FORMS`` says of each field of a reply what its text
names. A text in a field that no form has could name a file too. So the reply goes to the worker until the field is added here.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

from . import held_operation, read_engine_queue_state


@dataclass(frozen=True)
class _Names:
    """What the text in a field of a reply names, and the folder that it leaves out (``under``)."""

    what: str
    under: str = ""


#: A file by its path, and a page as a link spells it.
_FILE, _LINKED = _Names("file"), _Names("link")
#: What a finding of an audit is about: a file by its path, or no page. The engine sends no record for an empty path, for a
#: folder, which ends in ``/``, and for the place of a receipt on the machine, which starts with it.
_AUDITED = _Names("audited")
#: A file by its place below the folder of an overview.
BELOW = _Names("below")
#: The page that the caller asked for, by the caller's own word or by its path.
_ASKED = _Names("asked")
#: A place in a graph, by its key. The key of a page is its path after ``_PAGE``. That of a part of a page is a hash.
_PLACE, _PAGE = _Names("place"), "file:"
#: How a relation to suggest names a page that is not saved yet.
_DRAFT = "draft:"
#: No file: the field holds texts and numbers. They are a folder, a word of Evermatter's own or of the caller's, or words of
#: the page that is named beside it, which leave with that page.
_PLAIN = _Names("none")
#: The same for a part whose fields are the owner's own, or that the worker itself sent with the request.
_WHOLE = _Names("whole")


@dataclass(frozen=True)
class _ByFile:
    """A part whose keys are files, and the form of what stands under each."""

    form: Any


def _plain(fields: str) -> dict[str, Any]:
    return dict.fromkeys(fields.split(), _PLAIN)


def _entry(entry: Any) -> dict[str, Any]:
    """An entry of a listing. A folder has no record, and its entry says that it is one."""
    folder = isinstance(entry, Mapping) and entry.get("type") == "directory"
    return {**_plain("name type size_bytes updated frontmatter_type"), "path": _PLAIN if folder else _FILE}


def _folder(entry: Any) -> dict[str, Any]:
    """A folder of an overview, whose samples are named without it."""
    path = entry.get("path") if isinstance(entry, Mapping) else None
    return {**_plain("path depth files_direct files_recursive markdown binary frontmatter_pct wikilinks md_links"
                     " children_omitted"),
            # A pattern stands for two files or more, so it is a count over the folder.
            "name_patterns": [_plain("pattern count")], "sample_names": [_Names(BELOW.what, f"{path}/" if path else "")]}


def _absent(node: Any) -> bool:
    """Whether this is the place in a graph of a page that a link names and the vault lacks."""
    told = node.get("metadata") if isinstance(node, Mapping) else None
    return isinstance(told, Mapping) and told.get("placeholder") is True


def _told(metadata: Any) -> Any:
    """What a graph tells of a place. A block of a page brings the fields that its author wrote."""
    authored = isinstance(metadata, Mapping) and metadata.get("origin") == "semantic_block"
    return _WHOLE if authored else _plain(
        "origin page_type status scope entity_type entity_type_raw entity_family record_type unit_ref form category_raw"
        " category_key category categories kind tags context parent_generation parent_source_hash parser_version placeholder"
        " resolution")


def _node(node: Any) -> dict[str, Any]:
    """A place in a graph. That of a page which the vault lacks is no file."""
    return {**_plain("kind anchor title text source_hash line_start line_end"), "node_key": _PLACE,
            "path": _PLAIN if _absent(node) else _FILE, "metadata": _told}


def _related(candidate: Any) -> dict[str, Any]:
    """A relation to suggest."""
    start = candidate.get("from") if isinstance(candidate, Mapping) else None
    return {
        "from": _PLAIN if isinstance(start, str) and start.startswith(_DRAFT) else _FILE, "to": _FILE,
        # The relations to choose from are the registry's, as the worker sent them.
        **_plain("relation_type method relation_label bullet when_none_is_stated"), "options": _WHOLE,
        "evidence": {
            "shared_source": _FILE, "source_path": _FILE,
            # The target of a link, as the page beside it spells it. That of a match is a page.
            **_plain("target field cosine relation_family authoring_units shared_questions shared_targets"),
            "units": [_plain("unit_ref anchor raw_relation relation_type")],
            "matches": [{
                "target": _FILE,
                **_plain("question unit_ref anchor relation other_unit_ref other_anchor other_relation")}],
        },
    }


def _thrown(entry: Any) -> dict[str, Any]:
    """What the trash says of one thing in it. A folder in it is of no single page, as in a listing."""
    held = _PLAIN if isinstance(entry, Mapping) and entry.get("kind") == "directory" else _FILE
    return {"trash_path": held, "original_path": held, "meta_path": _FILE, **_plain(
        "trashed_at kind file_count inbound_link_count_at_trash force_orphan_used force_superseded_used allow_curated_used")}


def _arguments(arguments: Any) -> dict[str, Any]:
    """The arguments of a call that an upkeep item proposes. A tool that calls another holds that one's arguments in its own."""
    return {"path": _FILE, "paths": [_FILE], "identifier": _FILE, "arguments": _arguments,
            # Of an edit, only its kind and field.
            "operation": _WHOLE,
            **_plain("mode curation_action ref expected_fingerprint requested_relation item_id action review_item decision"
                     " relation")}


#: A folder, with or without its first page alone.
_LISTING = {
    # The cursor repeats the last entry, encoded.
    **_plain("outcome path truncated next_cursor"),
    "entries": [_entry],
    # Names that Evermatter opens no file by.
    "diagnostics": {"skipped_entries": [_plain("name path code")]},
}
#: The graph around a page. The words of a relation are those of the page at ``source_path``.
_GRAPH = {
    **_plain("available reason truncation included_relation_families unit_status unit_filter_status"),
    "seeds": [_node],
    "nodes": [_node],
    "edges": [{
        "src_key": _PLACE, "dst_key": _PLACE, "source_path": _FILE,
        **_plain("edge_key relation_type raw_relation parent_relation registry_status registry_version registry_hash origin"
                 " source_anchor resolver_source_kind relation_label matched_via requested_relation resolved_relation"),
        "metadata": _plain(
            "occurrence_key parent_generation parent_source_hash parser_version source_hash line raw raw_target canonical"
            " has_colon name count target_kind target_resolution target_fragment fragment_resolution relation_family"
            " replacement registry_findings registry_instance record_type unit_ref form kind category block_kind"
            " as_of as_of_precision until until_precision history"),
    }],
    "warnings": [{**_plain("code count reasons"), "examples": [{"source_path": _FILE, **_plain("raw_relation source_anchor")}]}],
    # A profile of the vault, as the worker sent it.
    "profile": _WHOLE,
    "registry": {
        **_plain("core_version extension_hash profile_hash entity_type_fingerprint requested_relations resolved_relations"),
        "relation_findings": [_plain("code relation replaced_by terminal_replacement")]},
    "excluded": _plain("profile scope_violation unregistered"),
}
#: What stands around a page. The pages that its header names are words of its own.
_CONTEXT = {
    # A cut names the page that the context is of.
    **_plain("available truncation"),
    "seed": {"path": _FILE, **_plain("query ref unit_ref categories kinds")},
    "documents": [{"path": _FILE, **_plain("title type status body ref body_truncated")}],
    "claims": _ByFile(_plain("title type lede sections outline")),
    "semantic_blocks": _ByFile([{
        **_plain("type title level line end_line body id"), "metadata": _WHOLE, "relations": [_plain("kind target raw line")]}]),
    "graph": _GRAPH,
    "provenance": [{"path": _FILE, **_plain("sources evidence")}],
    "supersession": [{"path": _FILE, **_plain("status supersedes superseded_by")}],
    "history": _ByFile([_plain("date op summary")]),
    "neighborhood": [{"path": _FILE, "referenced_by": [_FILE], **_plain("title type direction lede")}],
}


def _evidence(page: _Names) -> dict[str, Any]:
    """What tells of a name that no page has: where it stands, which entities it could be, and what else the pages say. Each
    text is a hash, a word of Evermatter, or of a page that is named beside it. An origin is that page by its own path or by
    a word of its header, or a hash."""
    entity = {"path": page, **_plain("title entity_type entity_family matched_by")}
    frame = {"resolved_entity_ref": page, **_plain("facet_hash frame_type predicate_id cue clause_skeleton")}
    cues = _plain("type_cues active_type_cues family_cues entity_families")
    versions = _plain("grammar_version predicate_table_digest registry_fingerprint")
    context = {"path": page, **frame, **cues, **versions, **_plain("identity display origin context_hash excerpt")}
    return {
        **cues, **versions,
        **_plain("identity candidate candidate_state origins role_or_membership_language batch_fingerprint evidence_fingerprint"),
        "contexts": [context], "disconnected_contexts": [context], "material_facets": [frame],
        "near_matches": [{"path": page, **_plain("title shared_tokens")}],
        "resolution_candidates": [entity], "resolved_entity": entity, "co_occurring_resolved_entities": [page],
        "incompatible_components": [{
            "pages": [page], "resolved_entity_refs": [page], **cues, **_plain("origins facet_hashes component_fingerprint")}],
    }


def _signal(page: _Names) -> Callable[[Any], dict[str, Any]]:
    """What a check tells beside its finding (``meta``), where a path is what ``page`` says. All other texts are hashes, days
    and words of Evermatter, or the words of a page that the finding names: of the one in its ``path``, or of the collection
    in the field beside it."""

    def member(told: Any) -> Any:
        """One of several pages: its path, or what a check of copies tells of it. The header of that page wrote the last two."""
        if not isinstance(told, Mapping):
            return page
        return {"path": page, "mappings": _WHOLE, "families": _WHOLE, **_plain("ref lane captured")}

    def told(meta: Any) -> dict[str, Any]:
        # The pointer of a chain that leads nowhere has the word that the page wrote. A link in a skill leads to a file.
        written = isinstance(meta, Mapping) and "pointer" in meta
        return {
            **dict.fromkeys(("path", "original_path", "candidate_path", "recorded_path", "suggested_canonical",
                             "shared_ancestor", "proposal_carrier", "group_path", "records_collection", "plan_collection",
                             "collection"), page),
            **dict.fromkeys(("cycle", "via_sources", "heads", "claimants", "examples", "pages"), [page]),
            "target": _PLAIN if written else _LINKED,
            "members": [member],
            # The cursor repeats the last path of the list.
            "referring_pages": {"paths": [page], "items": [{"path": page, **_plain("occurrence line")}],
                                **_plain("total continuation")},
            "route": [{"path": page, **_plain("source object version refused note")}],
            # A part of a registry to save, the fields of a collection, and a count over the log of the writes.
            **dict.fromkeys(("proposal", "proposed_entry", "proposed", "binding", "measurement"), _WHOLE),
            **_plain(
                "signal_version review_partition due_since code reason kind state class cause limit name field problem defect"
                " pointer reasons truncated_reasons component provenance relation relation_type span severity detail"
                " unit_ref unit_id unit_fragment anchor check_by authored captured started status episode live_ref page_ref"
                " source_ref referrer_kind block_name value term advice_kind suggested_spelling project home_folder"
                " unresolved_sources finding_id declared_dois claimed_dois printed_dois expected_hash expected_sha256"
                " payload_sha256 lane canonical_because no_fold canonical_url pack part pack_version base_version note"
                " blocking collection_id held_id observation_ref refs matched_terms matched_predicates plan_item plan_title"
                " joined_records group group_title first_open last_open open_rows latest_open_rows latest_settled"
                " scanned_at review_ref call"
                # Of a subject without a collection, and of a trial whose method or result has no home.
                " domain_terms evidence_units strength role evidence_refs action_hints"),
            **_evidence(page),
            # Of a Source that waits, and of a page that links too little.
            "semantic_compilation": _GUIDANCE,
            "derivatives": [{"path": page, **_plain("reference reason")}],
            **_plain("title excerpt excerpt_scope source_kind domain import_collection collection_folder age_bucket"
                     " access_observations"),
            "unregistered": [_plain("label anchor")],
            "next_actions": [{"tool": _PLAIN, "args": {"path": page, "identifier": page, **_plain("operation subject")}}],
        }

    return told


#: How to read Sources whole and how to go on (``source_coverage.compilation_guidance``).
_GUIDANCE = {
    **_plain("state truncated"),
    "full_source_reads": [{"tool": _PLAIN, "args": {"path": _FILE, "include_raw": _PLAIN}}],
    "preparation_route": {"tool": _PLAIN, "args": {"sources": [_FILE]}},
}
#: How much of a long list is shown.
_EXTENT = _plain("total returned omitted truncated continuation")
#: A finding of an audit.
_FINDING = {"path": _AUDITED, "paths": [_AUDITED], "meta": _signal(_AUDITED),
            **_plain("category severity detail proposed_fix raw_severity presentation")}
#: An item of a review, in a list or alone. The words of its reasons are those of the pages that it names.
_ITEM = {
    "path": _FILE,
    **_plain("severity categories proposed_fix disposition first_surfaced_at item_id ref target_ref related_refs fingerprint"
             " state id"),
    # A contradiction also has the reference of its pair and the stance that the owner took on it.
    "reasons": [{"related_paths": [_FILE], "meta": _signal(_FILE), **_plain("category detail decision pair_ref stance")}],
    "state_detail": _plain("action until why updated_at"),
}
#: An item that the background worker proposes. Its text names pages by their titles and references.
_PROPOSED = {
    **_plain("ref id family fingerprint kind label evidence_count why permission"),
    "subject": _plain("ref title"), "evidence": [_plain("ref title spelling")],
    "disposition": _plain("state delivered_before family"),
    # The relations to choose from are the registry's, and the two other calls name the item alone.
    "route": {"tool": _PLAIN, "args": _arguments, "choose": _WHOLE},
    "context_route": _WHOLE, "dispose": _WHOLE}
#: One version of a page in its history.
_VERSION = {"path": _FILE, **_plain("title status date"), "claims": _plain("title type lede sections outline"),
            "transition": _plain("reason date")}


def _history_of(version: dict[str, Any]) -> list[dict[str, Any]]:
    """How a page changed, with this form for each of its versions."""
    return [{"chain_id": _FILE, "topic_anchor": _FILE, "span": _plain("from to n_versions"), "versions": [version]}]


#: A page beside an item of the background worker, with the start of its text. One that is gone is only named.
_SIDE = {"path": _FILE, **_plain("ref title content_hash excerpt truncated missing")}
#: What a finding rests on (``review_context.assemble``). A reference is an id, or the path of the page beside it.
_FOUND = {
    "item": _ITEM,
    "target": {
        "path": _FILE, **_plain("ref title type status body body_truncated body_chars content_hash mtime readings_note"),
        # The few fields of the page's header that the reply shows. What they name is the word of this page, and each page
        # that the vault has for it stands in ``provenance`` or ``evolution``.
        "frontmatter": _plain("type status created updated tags project projects sources evidence evidences evidence_paths"
                              " evidence_file supersedes superseded_by exomem_id evermatter_id")},
    "related": {"items": [{"path": _FILE, **_plain("ref title type status excerpt")}], **_EXTENT, **_plain("available shown")},
    # What the header names, by the path that it stands for. One that the vault has not is named by its path too.
    "provenance": {**_plain("available"), **dict.fromkeys(("sources", "evidence"), [{"path": _FILE, **_plain("ref exists")}])},
    "graph": {
        # A cut says a number and no page.
        **_plain("available reason shown_nodes shown_edges truncated_nodes truncated_edges truncation"),
        "nodes": [{"node_key": _PLACE, "path": _FILE, **_plain("kind anchor title line_start line_end ref")}],
        # The words of a relation are those of the page at ``source_path``.
        "edges": [{"src_key": _PLACE, "dst_key": _PLACE, "source_path": _FILE, **_plain(
            "edge_key relation_type relation_label raw_relation origin source_anchor source_ref")}]},
    # The lines of the log about the page of the item.
    "history": {"items": [_plain("date op summary")], **_plain("available shown total truncated")},
    "evolution": {
        "target_path": _FILE, "timelines": _history_of({**_VERSION, **_plain("ref")}),
        # A cut of a timeline names it by its ``chain_id``.
        **_plain("available reason query truncation")},
    "availability": _plain("target related provenance graph history evolution"),
    # The cuts of all the parts.
    "truncation": _PLAIN,
}
#: The two sides of what the background worker proposes (``upkeep.context``).
_PROPOSAL = {
    **_plain("mode mutated ref fingerprint expected_fingerprint permission"), "item": _PROPOSED, "subject": _SIDE,
    "evidence": [{**_SIDE, **_plain("role")}], "route": _PROPOSED["route"]}


def _opened(reply: Any) -> dict[str, Any]:
    """What an item rests on. Only the reply about a proposal says its mode."""
    return _PROPOSAL if isinstance(reply, Mapping) and reply.get("mode") == _UPKEEP else _FOUND


#: The commands whose replies differ by their operation, with the operation of a call that names none.
_OPERATIONS = {  # nosemgrep: ep-word-dict -- the tools' own names and defaults
    "connect_memory": "suggest-links", "manage_memory_file": "list", "schema_memory": None}
#: The mode of ``review_memory`` that lists what the background worker proposes.
_UPKEEP = "upkeep"
#: The name that ``_MODES`` gives to the form of each list of findings that wait for a review.
_RANKED = "ranked"
#: The modes of ``review_memory`` whose reply has a form of its own, and which one.
_MODES = {  # nosemgrep: ep-word-dict -- this tool's own mode names
    held_operation.LIST_MODE: held_operation.LIST_MODE, _UPKEEP: _UPKEEP, "compilation": "compile_source",
    "audit": "audit", "stale": _RANKED, "unprocessed-sources": _RANKED, "activation": _RANKED,
    **dict.fromkeys(read_engine_queue_state.AUDITED, _RANKED),
    "dispositions": "dispositions", "item": "item"}
#: The fields of each reply, by its command, or by the operation or the mode of the call (``_form``), with what each can name. A
#: field in brackets holds a list of such. A field that is missing here passes only without a text (``named``), so a new
#: field of the engine's goes to the worker until it is added.
FORMS: dict[str, Any] = {  # nosemgrep: ep-word-set, ep-word-dict -- the replies' own closed field names
    "browse_memory": {
        **_LISTING,
        # An overview. What it skipped are folders.
        **_plain("scope_note root totals warnings"),
        "kb": _plain("present path files"),
        "skipped": _plain("dirs oversized_files"),
        "tree": [_folder],
        "junk": {"zero_byte": [BELOW], "sync_conflicts": [BELOW], "counts": _PLAIN},
        "largest": [{"path": BELOW, "bytes": _PLAIN}],
        "oldest_unmodified": [{"path": BELOW, "modified": _PLAIN}],
    },
    "query_dataset": {
        # Every row leaves with the one file.
        "path": _FILE,
        **_plain("format total_rows total_matched returned columns truncated warnings dataset_card"),
        "rows": _WHOLE,
        "aggregate": _WHOLE,
        "provenance": _plain("sha256 size record_kind record_path row_indices"),
        "profile": {"path": _FILE, "columns": _WHOLE, **_plain("format total_rows")},
    },
    "inbound-links": {
        "target": _ASKED,
        "inbound": [{"path": _FILE, **_plain("line_number context raw_target origin")}],
        "count": _PLAIN,
        "derived_mentions": {
            "mentions": [{"path": _FILE, **_plain("body_line origin")}],
            "continuation": _FILE,
            **_plain("status outcome"),
        },
    },
    "resolve-entity": {
        "candidates": [{"path": _FILE, **_plain("title entity_type entity_family matched_by ref")}],
        **_plain("status omitted_candidate_count scope"),
    },
    "resolve-relation": {
        # The registry of relations, as the worker sent it.
        **dict.fromkeys(("core_vocabulary", "exact_matches", "candidates", "registry", "honest_outcomes"), _WHOLE),
        **_plain("selected_relation proposed_relation recurrence_available"),
        "extensions": _EXTENT,
        "observations": _EXTENT,
        "unregistered_pressure": [{
            **_plain("raw_relation registry_status count"), "examples": [{"path": _FILE, "anchor": _PLAIN}]}],
        "context": {"path": _ASKED, "target": _ASKED},
    },
    "suggest-links": [{"path": _FILE, **_plain("title type why excerpt")}],
    "inspect_source_url": {
        **_plain("user_summary state url count max_upload_bytes"),
        "discussion": _WHOLE,
        "sources": [{"path": _FILE, **_plain("ref title captured raw_protected keeps_original holds_content")}],
        "same_bytes": {"path": _FILE, **_plain("state ref")},
    },
    "review_memory": {
        # The tags of pages.
        "summary": _WHOLE,
        "findings": [{"path": _FILE, "tags": _WHOLE, **_plain("line_number row_text")}],
        # A history.
        "target_path": _FILE,
        "timelines": _history_of(_VERSION),
        # A cut of a timeline names it by its ``chain_id``.
        **_plain("query truncation"),
    },
    "review_item_context": _opened,
    "compile_source": {
        **_plain("suggested_note_type suggested_title outline_scope candidate_status outline_markdown warnings"),
        "suggested_sources": [_LINKED],
        "suggested_connections": [_FILE],
        "semantic_compilation": _GUIDANCE,
        "source_excerpts": [{
            "path": _LINKED, "semantic_compilation": _GUIDANCE,
            **_plain("title excerpt excerpt_scope import_collection collection_folder source_kind domain")}],
    },
    # Python gives both operations one reply.
    "context": _CONTEXT,
    "graph-context": _CONTEXT,
    "suggest-relations": {"candidates": [_related], **_plain("warnings model_suggestions_available mutated")},
    "list": _LISTING,
    "trash-list": {"entries": [_thrown], "count": _PLAIN, "orphan_sidecars": [_FILE], "orphan_files": [_FILE]},
    # The files that wait for a decision.
    held_operation.LIST_MODE: {
        **_plain("kind outcome returned total truncated resolve_with"),
        "items": [{
            "path": _FILE,
            **_plain("kind detected_at resolvable not_resolvable_because keep_mine_possible choices item_version"),
            "file": _plain("exists sha256 size"), "store": _plain("revision sha256"),
            "diagnostics": _plain("held_store_revision held_sha256")}],
    },
    _UPKEEP: {
        **_plain("mode mutated setting status reason truncated families evidence_complete integrity"),
        "waiting": _plain("reason since source recorded_at"),
        "items": [_PROPOSED],
    },
    "audit": {
        **_plain("detail"),
        "findings": [_FINDING],
        "legacy_backlog": {"samples": [_FINDING], **_plain("code severity kind")},
        # How far each check came, by the names of the checks.
        "meta": {"coverage": _WHOLE},
        "metadata": {
            "coverage": _WHOLE,
            "duplicates": {"index": _PLAIN, "content": {"spanning": _plain("verified")}, "source_url": _plain("verified")},
            "entities_with_only_name_mentions": _plain("status"),
            "skill_scan_estimate": _PLAIN,
            "switched_off_skills": {"paths": [_AUDITED], "detail": _PLAIN},
            # The fields and values that a collection's own page gives, and references to its rows.
            **dict.fromkeys(("recurring_outcomes", "unreflected_outcomes"), {
                "unevaluated": [{"collection": _AUDITED, "value": _WHOLE, **_plain("field fields reference reason")}],
                "unlinked": [{"collection": _AUDITED, **_plain("latest")}]}),
        },
    },
    _RANKED: {"items": [_ITEM], **_plain("note")},
    # A finding on a page, or what the background worker proposes.
    "item": {**_ITEM, "item": _PROPOSED, **_plain("mode mutated upkeep_ref")},
    # What the owner decided of each family of findings, and counts by family. No field of it names a page.
    "dispositions": dict.fromkeys(("dispositions", "effect", "registered_families", "reason_codes", "note", "envelope"), _WHOLE),
    "inspect": {
        **_plain("subject content_hash effective_digest total returned counts continuation count_source reason"),
        # The entries of a registry have the fields that their vocabulary gives them.
        **dict.fromkeys(("entries", "findings", "save"), _WHOLE),
    },
    "history": {
        **_plain("subject content_hash"),
        "versions": [{
            "path": _FILE, "added": _WHOLE,
            **_plain("version at operation why before_hash after_hash principal_kind principal")}],
    },
    "viewer_map": {
        # What the map was drawn from, by names and hashes that the worker sent.
        "snapshot": _WHOLE,
        **_plain("state available reason observed_at counts ranking_complete"),
        "nodes": [{
            "node_key": _PLACE, "path": _FILE,
            **_plain("kind title source_hash incoming_edges memory_ref page_type origin_date updated_date")}],
        "edges": [{
            "src_key": _PLACE, "dst_key": _PLACE, "source_path": _FILE, **_plain("edge_key relation_type"),
            "relation_identity": _plain("instance definition_key")}],
        "vocabulary": [_plain("instance definition_key description family direction presentation_role")],
        "truncation": [_plain("stage reason limit")],
    },
}


def _cited(value: Any) -> Any:
    """What an argument of a step names in a field that can cite pages. A path is a file. A link, a title and a reference are
    words of the plan, as they are in a page."""
    if isinstance(value, list):
        return [_cited]
    return _FILE if isinstance(value, str) and value.lower().endswith(".md") else _PLAIN


def _fields(values: Any) -> dict[str, Any]:
    """The fields that a move writes into the header of its page, by the names that the owner gave them."""
    return dict.fromkeys(values, _cited) if isinstance(values, Mapping) else {}


def _folders(values: Any) -> dict[str, Any]:
    """The folder of each project that a move registers. A folder is of no single page."""
    return dict.fromkeys(values, _PLAIN) if isinstance(values, Mapping) else {}


def _renamed(part: Any) -> Any:
    """An old path, a new one, and what else in the old folder begins with the old name. The last names files beside the page
    and has no record, so a reply with one is the worker's."""
    return None if isinstance(part, list) else _FILE


#: A page that a step finds or leaves, or that is not there.
_BOUND = {"path": _FILE, **_plain("content_hash absent exists")}
#: The arguments of a step (``curation._ARG_FIELDS``), of the kinds that the engine reads. The text for a page is of the page
#: that the step names.
_STEP = {
    **dict.fromkeys(("path", "old_path", "new_path"), _FILE), "referrers": [_FILE],
    **_plain("title name summary slug content why reason tags status project projects project_category domain note_type"
             " severity pattern_type started duration hypothesis n concluded medium recorded published host editor bridge_scope"
             " bridge_review relation_disposition relation_review_reason vocabulary_decision identity_decision allow_curated"
             " promotion_reason entity_type registry_scope facets affiliation aliases decided decision_status language license"
             " relationship repo why_in_kb ref expected_hash expected_fingerprint"),
    **dict.fromkeys(("sources", "bridge_of", "connections", "used_in"), _cited),
    "operation": {
        **_plain("kind field validate_only transition_token relation_disposition relation_review_hash relation_review_reason"
                 " expected_hash new_body tags old_string new_string replace_all heading section_position create_missing"
                 " allow_curated row_key take overwrite revision"),
        "value": _cited, "edits": [_plain("old_string new_string replace_all")]},
    "fields": _fields, "project_folders": _folders,
}
#: What a step was prepared to do. Its texts are of the page at its ``path``.
_PREPARED = {
    "destination": _FILE, "candidate": _related, "rename_after": [_BOUND], "moves": [[_FILE]], "renames": [[_renamed]],
    "pages": [{"path": _FILE, **_plain("before_hash after_hash append_only restore")}],
    "referrers": [{"path": _FILE, **_plain("outcome code")}],
    **_plain("draft_id draft_hash draft_token relation_disposition relation_review_reason relation_review_hash transition_token"
             " pointer restore store_rows preview_digest mentions_unchecked"),
}


def _sampled(row: Any) -> dict[str, Any]:
    """A group in the summary of a plan that Evermatter derived: how many rows it has, and the first of them."""
    return {**_plain("count truncated"), "shown": [row]}


#: What a read of a curation gives (``curation.work_item``, ``status`` and ``preview``), by its action.
#:
#: A plan names pages that it will make. The engine sends a record for each path of a page that the reply shows, and one whose
#: page is not there says revision 0 (``curation::plan::shown``). So a page to come is one with such a record, whose place the
#: rules of its folder decide, and a page that is only named has none, for which the reply never leaves.
_CURATED = {
    "work-item": {
        **_plain("action mutated"),
        "pages": [{"path": _FILE, **_plain("content content_hash chars truncated")}],
        "truncation": {"pages": [_FILE], **_plain("disclosed")},
        # The registries by their names, each with a hash, and what each kind of step takes. The worker sent both.
        "registry_ids": _WHOLE, "step_schemas": _WHOLE},
    "status": {
        **_plain("action mutated run_id plan_id plan_fingerprint phase committed_steps failed_step retryable next_action recovery"
                 " active_step error_code"),
        "receipts": [{
            **_plain("version attempt ordinal step_id operation_id outcome result_digest error_code retryable"),
            "effect": {**dict.fromkeys(("path", "old_path", "new_path"), _FILE), **_plain("kind ref")}}]},
    "preview": {
        **_plain("action mutated run_id plan_id plan_fingerprint title binding_health warnings compensation_classes blocker_count"),
        "actions": [{**_plain("step_id kind"), "args": _STEP}],
        "binding_manifest": [{
            # The old text of the page is at ``preimage``.
            "path": _FILE, **_plain("ordinal step_id kind before_hash expected_absent preimage"), "prepared": _PREPARED,
            "postcondition": _BOUND, "effect_before": [_BOUND], "effect_after": [_BOUND], "chained": _ByFile(_PLAIN)}],
        "blockers": [{"path": _FILE, **_plain("code reason registry")}],
        "ownership_question": {**_plain("kind question"), "steps": [_plain("step_id project")]},
        # What the owner approved of a plan that Evermatter derived.
        "summary": {
            **_plain("steps referrers_rewritten warnings"),
            # How many steps there are of each kind.
            "by_kind": _WHOLE, "moves": _sampled({"from": _FILE, "to": _FILE}),
            **dict.fromkeys(("corrected_in_place", "sources_gaining_key", "unchanged", "deferred_to_next_batch"), _sampled(_FILE)),
            "sources_losing_key": _sampled({"path": _FILE, **_plain("key")}),
            "sources_keeping_old_key": _sampled({"path": _FILE, **_plain("keeps other_citers")}),
            "refused": _sampled({"page": _FILE, **_plain("code reason")}),
            "sources_unchecked": _sampled({"page": _FILE, **_plain("reason")}),
            "registers_project": _plain("key note")}},
}


def _form(command: str, arguments: Mapping[str, Any]) -> Any:
    """What the fields of the reply to this call name, or None for a reply that nobody declared yet."""
    if command == "review_memory" and arguments.get("mode") in _MODES:
        return FORMS[_MODES[arguments["mode"]]]
    if command == "maintain_memory":
        # An audit is what the command does where nobody names a mode, and no other of its modes than these two is asked.
        return _CURATED.get(arguments.get("curation_action")) if arguments.get("mode") == "curation" else FORMS["audit"]
    return FORMS.get(arguments.get("operation", _OPERATIONS[command]) if command in _OPERATIONS else command)


def unrecorded(command: str, arguments: Mapping[str, Any], reply: Any, records: list[dict[str, Any]]) -> bool:
    """Whether this reply names a file without a record, or holds a text that no form knows. A reply without a form holds
    nothing else."""
    held = {record["path"] for record in records}
    linked = set(map(_linked, held))
    # A page that is not there is named by the caller's word alone.
    said = {value for value in arguments.values() if isinstance(value, str)}
    # The fragment of an overview's record says where the file lies below the folder.
    below = cache(lambda: {json.loads(record["fragment"]) for record in records})
    # A graph shows a page that the vault lacks as a place of its own.
    absent = cache(lambda: {node["node_key"] for node in reply.get("graph", {}).get("nodes", ()) if _absent(node)})
    decided: dict[str, Callable[[str], bool]] = {
        _FILE.what: lambda name: name in held,
        _LINKED.what: lambda name: _linked(name) in linked,
        _AUDITED.what: lambda name: name in held or name.startswith("/") or name.endswith("/"),
        BELOW.what: lambda name: name in below(),
        _ASKED.what: lambda name: name in said or _linked(name) in linked,
        _PLACE.what: lambda key: not key.startswith(_PAGE) or key.removeprefix(_PAGE) in held or key in absent(),
    }
    return not all(names is not None and decided[names.what](names.under + text)
                   for names, text in named(reply, _form(command, arguments)))


def named(part: Any, form: Any) -> Iterator[tuple[_Names | None, str]]:
    """Each file that this ``part`` of a reply names, and how. None stands for a text where ``form`` has no such field, or
    where it has a list or an entry: nobody knows what that text names."""
    if callable(form):
        form = form(part)
    if form == _WHOLE or part is None or isinstance(part, (bool, int, float)):
        return
    if isinstance(part, Mapping) and isinstance(form, _ByFile):
        for file, value in part.items():
            yield _FILE, file
            yield from named(value, form.form)
    elif isinstance(part, Mapping):
        fields = form if isinstance(form, Mapping) else {}
        for field, value in part.items():
            yield from named(value, fields.get(field))
    elif isinstance(part, list):
        for value in part:
            yield from named(value, form[0] if isinstance(form, list) else form if form == _PLAIN else None)
    elif form != _PLAIN and part:
        yield form if isinstance(form, _Names) else None, part


def _linked(path: str) -> str:
    """The path as a link spells it."""
    return path.removesuffix(".md")
