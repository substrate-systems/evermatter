"""The ``state.recall`` part of the read engine's frame: what a recall reads of the worker's vocabularies.

As with ``read_engine_search_state``, each value comes from the function or constant that the worker's own recall
uses; ``native/read-engine/src/recall/mod.rs`` names what it does with each.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .read_engine_recall_steady import basis, kept

#: The word classes of ``working_set_anaphora`` that the engine's port of its clause grammar reads, by their names there.
_GRAMMAR = (
    "PERSONAL_ANAPHORS", "DEMONSTRATIVES", "ORDINALS", "ORDINAL_HEADS", "BARE_POINTERS", "DETERMINERS",
    "_ELLIPTICAL_OPENERS", "_FUNCTION_WORDS", "_TIME_WORDS", "TASK_VOCABULARY", "_TIME_GOVERNORS", "_TIME_ADVERBS",
    "_POINTERS", "_CLITIC_VERBS", "_NEGATED", "_COPULAS", "_CLOCK_NUMBERS", "_INTRODUCERS", "_NOVEL", "_POSSESSION",
    "_LOCAL_SUBJECTS", "_NEUTRAL_HEADS", "_AUXILIARIES", "_PREPOSITIONS", "_POSSESSIVES", "_NOMINAL_MODIFIERS",
    "_DISCOURSE", "_WH_WORDS", "_SELECTORS", "_SUBORDINATORS", "_ADJUNCT_PREPOSITIONS", "_COMPLEMENT_MODIFIERS",
    "_WEATHER_HEADS", "_DISTANCE_HEADS", "_DATE_CLOCK_HEADS", "_CLOSING_IDIOMS", "_ACKNOWLEDGEMENT_WORDS",
    "_RELATIVE_MARKERS", "_COORDINATORS", "_CLAUSE_RESTARTS", "_HISTORICAL_PREPOSITIONS", "_ARTICLES",
    "_SPEECH_PARTICIPANTS", "_NEGATIONS", "_ELLIPTICAL_CLAUSES", "_INVERTED_STARTS", "_PERFECT_AUXILIARIES",
    "_IRREGULAR_PARTICIPLES", "_PRESENTATION_STARTS", "_MANNER_HEADS", "_NON_REQUEST_OPENERS", "_PLACE_COMPLEMENTS",
    "_ALTERNATIVE_SEPARATORS", "_ALTERNATIVE_COORDINATORS", "_DUMMY_AUXILIARIES", "_FRONTED_TIME_CLAUSES",
    "_FRONTED_ADJUNCT_HEADS",
)

#: Whether the engine answers a recall from an index or a catalogue that is behind the store, when no page that changed
#: since can touch the recall. Off, it leaves each such recall to the worker.
SERVES_BEHIND = True


@kept
def _behind(root: Path) -> dict[str, Any]:
    """How the engine tells whether a changed page can touch a recall (``native/read-engine/src/recall/trail.rs``)."""
    from . import note_types, page_fields, vault_skills, working_set_index

    return {
        "serves": SERVES_BEHIND,
        "marks": sorted({"stance", *page_fields.identity_fields(root)}),
        "profiles": sorted(note_types.Basis(root).keys(note_types.profile)),
        "skill": vault_skills.SKILL_FILE,
        "names": ["title", "aliases", working_set_index.LEARNED_ALIASES_FIELD],
        "relation": "relationship",
    }


@kept
def _placement(root: Path) -> dict[str, Any]:
    """The vocabulary that gives a catalogue entry its topics (``ContextCatalogue.memberships``)."""
    from . import (
        context_catalogue,
        context_views,
        homes,
        lifecycle_statuses,
        note_types,
        project_keys,
        source_taxonomy,
        topic_carriers,
        vocabulary_resolution,
    )
    from .kbdir import managed_join

    taxonomy = source_taxonomy.load_taxonomy(root)
    registries = context_views._Registries(root)
    carriers = topic_carriers.load(root)

    def resolved(values: Any) -> list[str]:
        return list(vocabulary_resolution.resolve_topics(taxonomy, values).resolved)

    names = {*taxonomy.domains, *taxonomy.domain_aliases}
    topics = {name: found[0] for name in sorted(names) if (found := resolved((name,)))}
    projects = {
        key: found
        for key, domains in project_keys.load_project_registry(root).project_to_domains.items()
        if (found := resolved(domains))
    }
    carried = {
        kind: [(carrier, resolved(carrier.topics)) for carrier in carriers.of_kind(kind)]
        for kind in (topic_carriers.KIND_PROJECT, topic_carriers.KIND_FOLDER, topic_carriers.KIND_TAG)
    }
    placed = [(home, resolved(home.topics)) for home in homes.load(root).homes if home.active]
    joined = {*topics.values()}.union(
        *projects.values(), *(found for rows in carried.values() for _, found in rows), *(found for _, found in placed)
    )
    return {
        "topics": topics,
        "topic_rows": {
            key: [row.title, row.description, row.description_origin]
            for key in sorted(joined)
            for row in (context_views._topic_row(key, registries, ""),)
        },
        "projects": projects,
        "carried_projects": {carrier.match: found for carrier, found in carried[topic_carriers.KIND_PROJECT]},
        "carried_folders": [
            [list(carrier.folder_parts), found] for carrier, found in carried[topic_carriers.KIND_FOLDER]
        ],
        "carried_tags": {carrier.match: found for carrier, found in carried[topic_carriers.KIND_TAG]},
        "homes": [[[part.casefold() for part in home.parts], found] for home, found in placed],
        "home_parent": [part.casefold() for part in note_types.compiled_parent()],
        "carryable": sorted(
            name for name in lifecycle_statuses.CLASSES if lifecycle_statuses.Classification(name).carryable
        ),
        "root_prefix": managed_join(""),
        "schema": context_catalogue.SCHEMA_VERSION,
        "built": context_catalogue._built_basis(),
    }


@kept
def _map() -> dict[str, Any]:
    """How the map spells and shares its lines (``context_views.map_within``)."""
    from . import context_catalogue, context_views

    planning = context_views.Row("", context_catalogue.KIND_COLLECTION, "", "", "", "", "", "", (), None, "", "planning")
    return {
        "ref": context_views.MAP_REF,
        "description": context_views._map_description(),
        "unchanged": context_views.UNCHANGED_DESCRIPTION,
        "shares": list(context_views.MAP_KIND_SHARES.items()),
        "planning_tool": planning.item().get("collection_read_tool"),
        "topic_prefix": context_views.TOPIC_REF_PREFIX,
        "unfiled_ref": context_views.UNFILED_REF,
        "profile_prefix": context_views.ANCHOR_PROFILE_PREFIX,
    }


@kept
def _anchors() -> dict[str, Any]:
    """How the activation index is read (``working_set_index.WorkingSetIndex.anchors``)."""
    from . import working_set_index

    return {
        "schema": working_set_index.SCHEMA_VERSION,
        "not_neighbours": sorted(working_set_index._NON_NEIGHBOUR_RELATIONS),
    }


@kept
def _states(root: Path) -> dict[str, Any]:
    """What gives an anchor its current state (``working_set_state.current_state_for``)."""
    from . import activation_conventions, lifecycle_statuses, working_set_state
    from .vocabulary import registry

    pack = registry.load(lifecycle_statuses.SPEC, None).entries
    spellings = {
        name: {registry.token(text) for text in (name, entry.label, *entry.aliases)} for name, entry in pack.items()
    }
    live = {name for name, entry in pack.items() if entry.attributes["class"] == "live"}
    return {
        "canonical_kinds": sorted(working_set_state.CANONICAL_KINDS),
        "canonical_field": working_set_state.CURRENT_PAGE_FIELD,
        "stateful_kinds": sorted(working_set_state.STATEFUL_KINDS),
        "fields": list(activation_conventions.load_conventions(root).conventions.state_fields),
        "live": sorted(set().union(*(spellings[name] for name in live))),
        "statuses": sorted(set().union(*spellings.values())),
        "statement_chars": working_set_state.STATEMENT_MAX_CHARS,
        "profile": working_set_state.PROFILE,
        "note": working_set_state.NOTE,
    }


def _grammar() -> dict[str, Any]:
    from . import working_set_anaphora

    def sent(value: Any) -> Any:
        if isinstance(value, Mapping):
            return dict(value)
        return sorted(value) if isinstance(value, frozenset) else [list(words) for words in value]

    return {name.strip("_").lower(): sent(getattr(working_set_anaphora, name)) for name in _GRAMMAR}


@kept
def _language_basis(root: Path) -> dict[str, Any]:
    """The referential conventions and token rules of the vault."""
    from . import activation_conventions, working_set_index, working_set_resolve
    from .kbdir import managed_root_parts

    vocabulary = activation_conventions.load_conventions(root).conventions.referential
    return {
        "phrases": list(vocabulary.phrases),
        "filler": sorted(vocabulary.filler),
        "particles": working_set_resolve._PARTICLES_LONGEST_FIRST,
        "stopwords": sorted(working_set_resolve._STOPWORDS),
        "hosts": working_set_index._HOST_TLDS,
        "roots": list(managed_root_parts()),
        "follow_up_markers": sorted(working_set_resolve.FOLLOW_UP_MARKERS),
    }


#: The objects that ``_language`` wrote its last text from, which nobody changes in place, and that text.
_written: tuple[tuple[Any, ...], str] = ((), "")


def _language(root: Path) -> str:
    """The turn grammar and the cue that makes an authored day a deadline, written anew when one of them is another."""
    from . import working_set_anaphora, working_set_currency

    global _written
    conventions, deadline = _language_basis(root), working_set_currency._DEADLINE_CUE
    now = (conventions, deadline, *(getattr(working_set_anaphora, name) for name in _GRAMMAR))
    held, text = _written
    if len(held) != len(now) or any(one is not other for one, other in zip(held, now, strict=True)):
        text = json.dumps({
            **conventions,
            "grammar": _grammar(),
            "deadline": deadline.pattern if deadline.flags == (re.IGNORECASE | re.UNICODE) else None,
        }, separators=(",", ":"), sort_keys=True)
        _written = now, text
    return text


@kept
def _resolution(root: Path) -> dict[str, Any]:
    """What makes a turn name an anchor (``working_set_resolve.candidates_for`` and ``resolve``)."""
    from . import (
        activation_conventions,
        context_roles,
        entity_types,
        relationship_roles,
        working_set_resolve,
    )
    from .ranking_config import DEFAULT_RANKING

    conventions = activation_conventions.load_conventions(root).conventions
    roles = relationship_roles.load(root)
    types = entity_types.load_entity_types(root)
    return {
        "stopwords": sorted(conventions.stopwords),
        "least_words": working_set_resolve._min_lexical_terms(DEFAULT_RANKING),
        "most_sharing": conventions.rare_term_max_anchors,
        "most_anchors": working_set_resolve.MAX_ANCHORS,
        "most_explicit": working_set_resolve.MAX_EXPLICIT_ANCHORS,
        "most_choices": working_set_resolve.MAX_AMBIGUITY_CHOICES,
        "cues": [
            [list(role.evidence_cues), list(role.evidence_categories)]
            for role in context_roles.load_roles(root).roles.values()
            if role.evidence_cues and role.evidence_categories
        ],
        "kin": {
            phrase: [named.role, list(named.tokens)]
            for phrase, named in relationship_roles.phrase_table(roles, conventions.owner_markers).items()
        },
        "roles": dict(roles.by_value),
        "persons": sorted(
            entity_types.normalize_entity_token(name)
            for name in {*types.by_id, *types.by_alias, *types.by_folder}
            if types.has_trait(name, entity_types.TRAIT_PERSON)
        ),
        "bare_name_kinds": sorted(working_set_resolve.BARE_NAME_KINDS),
    }


@kept
def _reach(root: Path) -> dict[str, Any]:
    """How far a turn's own words reach pages (``working_set_runtime.carry_named_groups`` and ``title_listing``)."""
    from . import (
        commands,
        find_corpus,
        lifecycle_statuses,
        working_set,
        working_set_index,
        working_set_resolve,
        working_set_runtime,
    )
    from .kbdir import managed_join
    from .vocabulary import registry

    budget = working_set_runtime.lexical_term_budget()
    basis = lifecycle_statuses.Basis(root)
    spellings = {
        text
        for entry in registry.load(lifecycle_statuses.SPEC, root).entries.values()
        for text in (entry.key, entry.label, *entry.aliases)
    }
    return {
        "most_units": budget.max_units,
        "most_stems": budget.max_stems,
        "common_fraction": budget.common_fraction,
        "common_least_pages": budget.common_min_pages,
        "evidence": commands.ACTIVATE_RETRIEVAL_LIMIT,
        "fetch": working_set.RETRIEVAL_CARRY_FETCH,
        "least_score": working_set.RETRIEVAL_CARRY_MIN_SCORE,
        "rare_least": working_set.RETRIEVAL_CARRY_RARE_MIN_DOCS,
        "least_rare": working_set.RETRIEVAL_CARRY_MIN_RARE_TERMS,
        "window": working_set.RETRIEVAL_CARRY_RARE_WINDOW,
        "most_phrases": working_set.RETRIEVAL_CARRY_MAX_PHRASES,
        "most_pages": working_set.RETRIEVAL_CARRY_MAX_DOMAINS,
        "least_pages": working_set.RETRIEVAL_CARRY_MIN_PAGES,
        "most_anchors": working_set_resolve.MAX_ANCHORS,
        "raw": sorted(managed_join(f"{folder}/") for folder in working_set_index._RAW_MATERIAL_FOLDERS),
        "navigation": sorted(find_corpus.NAVIGATION_BASENAMES),
        "not_carried": sorted(registry.token(text) for text in spellings if not basis.classify(text).carryable),
    }


@kept
def _band() -> dict[str, Any]:
    """The level of likeness that chance alone reaches (``working_set_resolve.matrix_bands``)."""
    from . import embeddings, working_set_resolve
    from .ranking_config import DEFAULT_RANKING

    return {
        "alpha": float(DEFAULT_RANKING.working_set_semantic_alpha),
        "least_rows": int(DEFAULT_RANKING.working_set_semantic_min_population),
        "most_anchors": working_set_resolve.RARE_TERM_MAX_ANCHORS,
        "turn_tokens": embeddings.ACTIVATION_TURN_MAX_TOKENS,
    }


@kept
def _room() -> dict[str, int]:
    """The characters that a packet may take (``working_set.clamp_budget``) and what its next action holds back."""
    from . import read_next_action, working_set

    return {
        "least": working_set.MIN_BUDGET_CHARS,
        "most": working_set.MAX_BUDGET_CHARS,
        "default": working_set.DEFAULT_BUDGET_CHARS,
        "next_action": read_next_action.MAX_CHARS,
    }


def _host() -> dict[str, bool]:
    """Where a recall is served: whether a model judges a task there."""
    from . import context_fit

    return {"judged": any(os.environ.get(name, "").strip() for name in context_fit.JUDGMENT_ENVS)}


@kept
def _slice() -> dict[str, Any]:
    """How the turn slice spells and shares its lines (``context_views._turn_slice``)."""
    from . import context_views

    return {
        "share": context_views.TURN_SLICE_SHARE,
        "description": context_views.SLICE_DESCRIPTION,
        "empty": context_views._slice_empty_description(),
    }


@kept
def _projects(root: Path) -> str:
    """The hash of the project registry, which the activation index is built from and records."""
    from . import project_keys

    return project_keys.load_project_registry(root).content_hash


@kept
def _rules(root: Path) -> dict[str, Any]:
    """What a whole fold of the catalogue records of the rules that it read each page by (``context_catalogue._Fold``)."""
    from . import activation_conventions, lifecycle_statuses

    read = lifecycle_statuses.Basis(root)
    # No registry holds this label, and only the vault's own registry can say so.
    read.classify("\ufffd")
    form, of = read.dependency
    [vault] = json.loads(of) if form == "instances:v1" else [None]
    return {
        "conventions": activation_conventions.load_conventions(root).conventions_hash,
        "statuses": lifecycle_statuses.Basis(None).dependency[1],
        "vault_statuses": vault,
    }


def _stamp(root: Path) -> dict[str, Any]:
    """What names the state of the recall corpus besides the store's own rows (``freshness.FreshnessSnapshot``)."""
    from . import recall_policy, semantic_index

    policy, access = recall_policy.recall_policy_identity(root)
    return {"parser": str(semantic_index.PARSER_VERSION), "policy": policy, "access": access, "projects": _projects(root),
            "rules": _rules(root)}


def _conversation(args: Mapping[str, Any]) -> dict[str, Any]:
    """The request's conversation as the worker reads it: within its bounds, and without the credentials that
    ``working_set_conversation.bound`` takes out before anything reads it. Only this form is ranked by."""
    from . import working_set_conversation

    bounded = working_set_conversation.bound(args.get("conversation"))
    return {
        "focus": bounded.focus,
        "entries": [[entry.role == "user", entry.text] for entry in bounded.read_entries()],
        "refs": list(bounded.refs),
        "state": bounded.state,
    }


def _token(root: Path, args: Mapping[str, Any]) -> dict[str, Any]:
    """What the caller's continuity token says that it holds, as ``op_activate_context`` reads it."""
    from . import read_engine_recall_work, working_set_runtime

    token = args.get("continuity")
    held = working_set_runtime.decode_continuity(token) or {}
    return {
        "state": working_set_runtime.maps_continuity_state(token, **read_engine_recall_work.registry_digests(root)),
        "map": held.get("map_generation"),
        "stance": held.get("stance_generation"),
        "skills": held.get("skills_generation"),
        "profiles": list(held.get("profile_generations", {}).items()),
        "registers": list(held.get("register_generations", {}).items()),
        "methods": bool(held.get("method_versions")),
    }


def _on(day: str, part: Any) -> Any:
    """A part's rules, with the day on which its units start and end. A builder may keep its value, so this is a copy."""
    if not isinstance(part, dict) or "session" not in part:
        return part
    return {**part, "session": {**part["session"], "today": day}}


def recall_frame_state(root: Path, args: Mapping[str, Any]) -> dict[str, Any]:
    """The frame's ``state.recall`` for a recall with these arguments, built within the surface that serves it.

    The frame carries ``state.search`` too, which holds the vector space.
    """
    from . import (
        context_catalogue,
        embeddings,
        prominence,
        read_door_recall,
        read_door_state,
        read_engine_client,
        read_engine_recall_day,
        read_engine_recall_units,
        read_engine_recall_work,
        read_engine_settings,
        row_name_index,
        row_name_recall,
        working_set_currency,
        working_set_index,
    )
    from .governance import egress
    from .kbdir import managed_join
    from .vault_store import read

    parts = {**read_engine_recall_units.PARTS, **read_engine_recall_work.PARTS, **read_engine_recall_day.PARTS}
    # One view of the store for every builder: a view of its own costs each read a connection. The caller's saved level
    # decides what the capture policy, the later turns and the hook's cadence say.
    with read.request_snapshot(root), prominence.request_scope(root), basis(root) as schema:
        conversation = _conversation(args)
        names = row_name_recall.applies(root) and bool(args.get("turn") or conversation["focus"])
        day = working_set_currency.owner_day(root).isoformat()
        files = {"activation": working_set_index.SIDECAR_NAME, "catalogue": context_catalogue.SIDECAR_NAME}
        if names:
            files["names"] = row_name_index.SIDECAR_NAME
        return {
            "schema": schema,
            # A long message is read in pieces, which the engine does not do yet; the door refuses it with the same test.
            "left_by": read_engine_settings.leaves_recall()
            or ("turn_pieces" if read_door_recall.read_in_pieces(str(args.get("turn") or "")) else None),
            "files": files,
            "row_names": read_engine_client.name_rules(root) if names else None,
            "stamp": _stamp(root),
            "language": _language(root),
            "placement": _placement(root),
            "map": _map(),
            "slice": _slice(),
            "anchors": _anchors(),
            "states": _states(root),
            "leads": {
                "resolution": _resolution(root),
                "reach": _reach(root),
                "ranks_admitted": egress.release_walk_filter(root) is not None,
                "band": _band(),
                "claims": read_engine_recall_work.claim_words(),
                "used": read_door_state.fact("used", root),
                "root_prefix": managed_join(""),
            },
            "room": _room(),
            "behind": _behind(root),
            "conversation": conversation,
            "token": _token(root, args),
            "host": _host(),
            "parts": {name: _on(day, rules(root, args)) for name, rules in parts.items()},
            # A second encoder makes vectors that the engine has no copy of.
            "shares_encoder": embeddings.activation_encoder_is_shared(),
        }
