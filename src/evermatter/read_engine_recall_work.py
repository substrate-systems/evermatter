"""The rules of the recall parts that serve the work at hand.

``native/read-engine/src/recall/work/mod.rs`` lists the parts. Each function takes the vault's root and the
request's arguments, and returns the vocabulary and the constants that Python's own block reads, never a result of
that block. It runs within the caller's surface, so that a text spells its calls as Python's does.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .read_engine_recall_steady import kept


@kept
def claim_words() -> dict[str, list[str]]:
    """The words that the routing of a turn to a collection treats apart (``collection_claims.route_turn``)."""
    from . import record_governance, structure_promotion, vocabulary_fold

    return {
        "stopwords": sorted(structure_promotion._STOPWORDS),
        "whole": sorted(vocabulary_fold.EXCEPTIONS),
        "broad": sorted(structure_promotion.BREADTH_TAGS | record_governance._GENERIC_CLAIM_TERMS),
    }


def _compiled(root: Path) -> dict[str, Any]:
    """What orders a compiled note before its Sources (``working_set._compiled_first``)."""
    from . import note_types, source_corrections

    basis = note_types.Basis(root)
    extension = basis._extension()
    names = {*note_types.shipped_registry().types, *(extension.types if extension else ())}
    return {
        "compiled": sorted(name for name in names if basis.selects(name, note_types.compiled)),
        "most_corrections": source_corrections.MAX_HOPS,
    }


def _recordings(root: Path) -> dict[str, list[str]]:
    """Which pages are recordings, which pages may carry a line of one, and which fields cite one (``recall_recording``)."""
    from . import epistemic_graph, media_engines, note_types

    return {
        "speech": sorted(media_engines.SPEECH_KINDS),
        "carriers": sorted(note_types.Basis(root).keys(note_types.ranks_as_compiled)),
        "sources": list(epistemic_graph.source_fields()),
    }


def _links(root: Path) -> dict[str, Any]:
    """How a lead ranks its connections and tells why it has them (``working_set.read_connections``)."""
    from . import (
        epistemic_graph,
        planning_values,
        relation_registry,
        working_set,
        working_set_index,
    )

    registry = relation_registry.load_registry(root)

    def rank(relation: str, *, typed: bool) -> dict[str, list[int]]:
        return {
            direction: [
                working_set._connection_tier(
                    registry, relation, generic=registry.is_generic(relation), typed=typed, direction=direction,
                    collection=collection,
                )
                for collection in (False, True)
            ]
            for direction in ("outbound", "inbound")
        }

    plans = planning_values.PlanningValues(root)
    overlay = plans._overlay()
    registered = {*planning_values._pack(), *(overlay.entries if overlay else ())}
    states = {key.removeprefix("status.") for key in registered if key.startswith("status.")}
    return {
        "per_lead": working_set.TASK_LINKS_PER_CANDIDATE,
        "by_name": working_set.TASK_LINKS_PER_CANDIDATE * epistemic_graph.EDGE_INSPECTION_MULTIPLIER,
        "ranks": {key: rank(key, typed=not registry.has(key, "plain_link")) for key in sorted(registry.keys)},
        "unknown": rank("", typed=True),
        "unnamed": rank("", typed=False),
        "ended": working_set._connection_tier(
            registry, "", generic=False, typed=False, direction="outbound", history=True,
        ),
        "open": sorted(state for state in states if plans.planning_class(state) == "open"),
        "most": working_set.CONNECTION_WHY_MAX_CHARS,
        "separator": working_set._CONNECTION_WHY_SEPARATOR,
        "lede": working_set_index.LEDE_MAX_CHARS,
    }


def _methods(root: Path) -> dict[str, Any] | None:
    """Which units say how something is done (``working_set.search_method_units``).

    None where a page's own instance or a registry that cannot be read decides it: the engine then refuses.
    """
    from . import semantic_index, semantic_language_registry, semantic_units, working_set

    try:
        private = (semantic_index.Interpretations(root).selection.configuration() or {}).get("private")
    except (ValueError, OSError):
        return None
    language = semantic_language_registry.load_registry(root)
    if private or language._has_error_findings():
        return None
    wanted = {
        found.resolved or found.key
        for found in map(language.resolve_category, working_set.method_unit_categories(root))
    }
    registered = {
        *language.core_categories, *language.core_category_aliases, *language.categories, *language.category_aliases,
    }
    labels, scoped = set(), set()
    for label in {*registered, *wanted}:
        found = language.resolve_category(label)
        canonical = language.category_aliases.get(found.key, found.key)
        definition = language.categories.get(canonical)
        # Outside of its projects and page types a label stands for itself.
        bounded = found.key not in {*language.core_categories, *language.core_category_aliases} and definition is not None \
            and (definition.projects or definition.page_types)
        meant = {canonical, found.key} if bounded else {found.resolved or found.key}
        if meant <= wanted:
            labels.add(label)
        elif meant & wanted:
            scoped.add(label)
    return {
        "categories": sorted(wanted),
        "known": sorted(label for label in registered if language.resolve_category(label).status != "unregistered"),
        "labels": sorted(labels),
        "scoped": sorted(scoped),
        "most": semantic_units.MAX_CATEGORIES,
        "parser_version": semantic_index.PARSER_VERSION,
    }


@kept
def _leads(root: Path) -> dict[str, Any]:
    """What finds, names and shows the pages that lead a turn (``context_task.compile_context``)."""
    from . import context_task, vault_skills, working_set_runtime

    budget = working_set_runtime.material_term_budget()
    return {
        "most": context_task.MAX_CANDIDATES,
        "advice": context_task.READ_ADVICE,
        "links_advice": context_task.LINKS_ADVICE,
        "replaced_advice": context_task.REPLACED_ADVICE,
        "replaced_by_advice": context_task.REPLACED_BY_ADVICE,
        "most_successors": context_task.SUCCESSOR_HOPS,
        "most_units": budget.max_units,
        "most_stems": budget.max_stems,
        "notes": _compiled(root),
        "recordings": _recordings(root),
        "links": _links(root),
        "methods": _methods(root),
        "skills": {"kind": vault_skills.KIND_SKILL, "modes": _skill_modes()},
    }


def _task_context(root: Path, _args: Mapping[str, Any]) -> dict[str, Any]:
    from . import procedure_approval

    return {**_leads(root), "decided": sorted(ref.rsplit("/", 1)[-1] for ref in procedure_approval.listed_refs(root))}


def _skill_modes() -> dict[str, list[str]]:
    """The modes that keep a skill from being offered, and the lifecycle classes that switch it off."""
    from . import lifecycle_statuses, vault_skills

    return {
        "withheld": sorted(mode for mode in vault_skills.MODES if not vault_skills.offered_to_model(mode)),
        "off": sorted(name for name in lifecycle_statuses.CLASSES if vault_skills.switched_off(name)),
    }


@kept
def _listing(root: Path) -> dict[str, Any] | None:
    """The room and the texts of the skills listing (``skills_context``), or None where the owner switched it off."""
    from . import activation_conventions, skills_context, vault_skills

    if not vault_skills.enabled():
        return None
    budget = activation_conventions.load_conventions(root).conventions.budget
    return {
        "lines": budget("skills_max_chars"),
        "summary": budget("skill_summary_max_chars"),
        "turn": budget("skills_turn_max_chars"),
        "names": budget("skills_names_max_chars"),
        "kinds": vault_skills.NAMES_GROUPS,
        "advice": skills_context._advice(),
        "names_advice": skills_context._names_advice(),
        "always": {
            "mode": vault_skills.MODE_ALWAYS, "lines": skills_context.ALWAYS_MAX_CHARS,
            "text": skills_context.ALWAYS_TEXT_CHARS, "summary": skills_context.ALWAYS_SUMMARY_CHARS, "advice": skills_context._always_advice(),
            "more": skills_context._always_more(),
        },
        "modes": _skill_modes(),
    }


def _skills(root: Path, _args: Mapping[str, Any]) -> dict[str, Any] | None:
    from . import context_views

    listing = _listing(root)
    return listing and {**listing, "behind": context_views._skill_rows_behind(root)}


def _recurrence(root: Path, _args: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What the due state holds of outcomes that keep going wrong, in the order in which a recall tells of them.

    The due state belongs to this process, which may not have written it to its file yet: no table of the store has it.
    """
    from . import due_state, read_door_state, recurrence

    return [
        {
            "path": group["path"], "ref": group["ref"], "collection": group["collection"],
            "by_project": bool(group["match_project"]),
            "pointer": json.dumps({
                "line": recurrence.pointer_line(group), "title": group["title"], "ref": group["ref"],
                "open_count": group["open_count"], "first_open": group["first_open"], "last_open": group["last_open"],
                **({"regressed": True} if group.get("regressed") else {}), "rows": group["latest_rows"],
            }, ensure_ascii=False, separators=(",", ":")),
        }
        for group in sorted(due_state.recurrence_view(root, payload=read_door_state.recurring()), key=recurrence.group_order)
    ]


@kept
def registry_digests(root: Path) -> dict[str, str]:
    """The digests of the registries that a continuity token is minted under."""
    from . import activation_conventions, context_roles

    generation = {
        **context_roles.load_roles(root).generation_block(),
        **activation_conventions.load_conventions(root).generation_block(),
    }
    return {name: generation[name] for name in ("roles_hash", "conventions_hash")}


def _citations(root: Path, _args: Mapping[str, Any]) -> dict[str, bool]:
    """Whether the worker holds the corpus that says which page an identity names. Without one Python says
    ``unavailable`` for each lead (`page_citations._visible_targets`), so it serves the recall."""
    from . import read_door_state

    return {"corpus": read_door_state.fact("corpus", root)}


#: The rules of each part, by the part's name in the engine: the frame's ``state.recall.parts``.
PARTS: dict[str, Callable[[Path, Mapping[str, Any]], Any]] = {
    "citations": _citations,
    "task_context": _task_context,
    "recurrence": _recurrence,
    "skills": _skills,
    "continuity": lambda root, _args: registry_digests(root),
}
