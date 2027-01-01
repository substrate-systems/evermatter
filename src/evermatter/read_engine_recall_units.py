"""The rules of the recall parts that serve single units of a page, and that open and close the packet.

``native/read-engine/src/recall/units/mod.rs`` lists the parts. Each function takes the vault's root and the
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
def _session(root: Path) -> dict[str, Any]:
    """What `session_units.admit` asks of a page and of each of its units. The day on which it reads their dates is
    the frame's to add (``read_engine_recall_state.recall_frame_state``): a kept value outlives a day."""
    from . import (
        access,
        epistemic_graph,
        layout,
        note_types,
        read_engine_search_state,
        relation_registry,
        semantic_language_registry,
        semantic_units,
        structure_promotion,
    )

    types = note_types.Basis(root)
    relations = relation_registry.load_registry(root)
    language = semantic_language_registry.load_registry(root)
    known = {
        *language.core_categories, *language.core_category_aliases, *language.categories, *language.category_aliases,
    }
    resolved = {key: language.resolve_category(key) for key in sorted(known)}
    replacing = relations.keys_with("replaces")
    _fingerprint, tiers, unreadable = access._policy_state(root)  # noqa: SLF001
    statuses = read_engine_search_state._statuses(root)  # noqa: SLF001
    return {
        "compiled": sorted(types.keys(note_types.compiled)),
        "profiles": sorted(types.keys(note_types.profile)),
        "lists": ["index.md", "log.md"],
        "broad_endings": list(structure_promotion.BREADTH_SLUG_SUFFIXES),
        "broad_tags": sorted(structure_promotion.BREADTH_TAGS),
        "append_only": sorted(area.casefold() for area in access.append_only_areas()),
        # The folders whose pages nobody may write (`access.tier_in`). An unread policy or a hidden folder: Python serves.
        "closed_folders": None if unreadable or tiers["excluded"] else [
            folder for written in layout.tier_selectors(tuple(tiers["readonly"]))
            if (folder := written.replace("\\", "/").strip("/"))
        ],
        # A page without a status is in force (`lifecycle_statuses.canonical_class`).
        "live": {"": True, **{token: status.live for token, status in statuses.items()}},
        "replaces": {
            key: relations.resolve(key).canonical in replacing
            for key in (*relations.core, *relations.extensions, *relations.aliases)
        },
        "categories": {
            key: found.resolved for key, found in resolved.items()
            if found.status not in {"registry_invalid", "scope_violation"}
        },
        "scoped": [key for key, found in resolved.items() if found.status == "scope_violation"],
        "governed": sorted({"verdict", *semantic_units.UNIT_ROW_KEYS}),
        "graph": epistemic_graph.graph_enabled(),
    }


def _budget(root: Path, name: str) -> int:
    """One budget of the vault's conventions, or the top of its range when a broken install has none."""
    from . import activation_conventions

    configured = activation_conventions.load_conventions(root).conventions.budget(name)
    return int(activation_conventions.BUDGET_BOUNDS[name][1] if configured is None else configured)


def _stance(root: Path, _args: Mapping[str, Any]) -> dict[str, Any]:
    from . import session_units, stance

    return {"enabled": stance.enabled(), "room": max(0, _budget(root, "stance_max_chars")),
            "unchecked": session_units.UNCHECKED_LINES, "session": _session(root)}


@kept
def _marked(root: Path, trait: str) -> dict[str, Any]:
    """The units that carry ``trait``, and the labels under which a page may write one (`_SelectedUnits.plans`)."""
    from . import semantic_index, semantic_kinds, semantic_language_registry

    language = semantic_language_registry.load_admitted(root) or semantic_language_registry.core_registry()
    categories, kinds = language.categories_with(trait), language.kinds_with(trait)
    held = semantic_index.Interpretations(root)
    selected = held.snapshots(None)
    plans = [] if selected is None else [
        semantic_language_registry.unit_query_plan(
            selected["snapshots"]["categories"].typed, admitted=tuple(
                snapshots["categories"].typed for _instance, snapshots in held.admitted_instances()
            ), **axis,
        )
        for axis in ({"categories": sorted(categories)}, {"kinds": sorted(kinds)})
    ]
    labels = {
        label for plan in plans for label in (*plan.category_labels, *plan.category_kind_labels, *plan.kind_labels)
    }
    return {
        "categories": sorted(categories),
        "kinds": sorted(kinds),
        "compact": semantic_kinds.compact_kind() in kinds,
        "labels": json.dumps(sorted(labels), ensure_ascii=False),
    }


def _standing_rules(root: Path, args: Mapping[str, Any]) -> dict[str, Any]:
    from . import positions, session_units, standing_rules

    return {
        # The rules' framing goes with a turn that they may bind.
        "about": standing_rules.ABOUT if str(args.get("turn") or "").strip() else None,
        "room": standing_rules._limit(root),  # noqa: SLF001
        "standing": _marked(root, standing_rules.TRAIT),
        "position": _marked(root, positions.TRAIT),
        "checked": session_units.REPLACEMENTS_CHECKED,
        "unchecked": session_units.REPLACEMENTS_UNCHECKED,
        "session": _session(root),
    }


def _positions(root: Path, _args: Mapping[str, Any]) -> dict[str, Any]:
    from . import positions

    return {
        "about": positions.ABOUT,
        "room": max(0, _budget(root, "positions_max_chars")),
        "position": _marked(root, positions.TRAIT),
        "session": _session(root),
    }


def _subjects(root: Path, taxonomy: Any, args: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The projects that the request works on, each with its domains (``vocabulary_topics.working_subjects``)."""
    from . import project_binding, repository_identity, vocabulary_resolution, vocabulary_topics

    workspace, repository = args.get("workspace"), args.get("repository")
    # A folder stands for the key that its binding holds, as in `op_activate_context`.
    if workspace and (folder := project_binding.recall_folder(workspace)):
        workspace, found = folder
        repository = repository or found
    subjects = vocabulary_topics.working_subjects(
        root, repository=repository, workspace=workspace,
        repositories=repository_identity.touched_repositories(args.get("repositories")),
    )
    return [
        {
            "label": subject.label, "how": subject.how, "project": subject.project,
            "domains": list(vocabulary_resolution.resolve_topics(taxonomy, subject.topics).resolved),
        }
        for subject in subjects
    ]


@kept
def _domains(root: Path) -> dict[str, Any]:
    from . import (
        activation_conventions,
        domain_profile_selection,
        domain_profiles,
        project_keys,
        semantic_language_registry,
        source_taxonomy,
    )

    conventions = activation_conventions.load_conventions(root).conventions
    budget = conventions.budget
    semantic_floor, semantic_margin = domain_profiles.semantic_limits(conventions)
    most_domains = budget("profile_domains_max")
    taxonomy = source_taxonomy.load_taxonomy(root)
    language = semantic_language_registry.load_registry(root)
    projects = project_keys.load_project_registry(root)
    clients = domain_profiles.client_domains(root, taxonomy, projects) if projects.tenant_scoped else {}
    definitions = {
        key: found.definition
        for key in {
            *language.core_categories, *language.core_category_aliases, *language.categories, *language.category_aliases,
        }
        if (found := language.resolve_category(key)).definition is not None
    }
    return {
        "enabled": domain_profiles.enabled(),
        "semantic_floor": semantic_floor,
        "semantic_margin": semantic_margin,
        "least_pages": domain_profile_selection.STANDOUT_MIN_PAGES,
        "lexical_floor": budget("profile_lexical_floor"),
        "most_domains": None if most_domains is None else int(most_domains),
        "most_subjects": max(0, int(budget("profile_subject_domains_max") or 0)),
        "each": max(0, budget("domain_profile_max_chars") or 0),
        "total": max(0, budget("profiles_max_chars") or 0),
        "scoped": sorted(projects.tenant_scoped),
        "domains": {
            key: {
                "label": definition.label, "above": list(taxonomy.domain_ancestors(key)), "clients": clients.get(key, []),
            }
            for key, definition in taxonomy.domains.items()
        },
        "meanings": {key: definition.teach or definition.description for key, definition in definitions.items()},
        "by_page": sorted(
            key for key, definition in definitions.items()
            if definition.skill or definition.projects or definition.page_types
        ),
        "shared": sorted(semantic_language_registry.core_registry().core_categories),
        "session": _session(root),
    }


def _domain_profiles(root: Path, args: Mapping[str, Any]) -> dict[str, Any]:
    from . import (
        context_views,
        domain_profiles,
        session_units,
        source_taxonomy,
        working_set_runtime,
    )

    return {
        **_domains(root),
        "about": domain_profiles._about(root, context_views.CallerView.current(root)),  # noqa: SLF001
        "note_cut": domain_profiles.NOTE_CUT,
        "note_omitted": domain_profiles.NOTE_OMITTED,
        "others": domain_profiles.OTHERS,
        "others_most": domain_profiles.OTHERS_MAX_CHARS,
        "others_more": domain_profiles.OTHERS_MORE,
        "omitted_most": domain_profiles.OMITTED_MAX,
        "note_unlisted": domain_profiles.NOTE_UNLISTED,
        "names_held": working_set_runtime.NAMES_HELD,
        "unchecked": session_units.UNCHECKED_LINES,
        "subjects": _subjects(root, source_taxonomy.load_taxonomy(root), args),
    }


@kept
def _registers(root: Path) -> dict[str, Any]:
    from . import activation_conventions, domain_registers, source_taxonomy, vocabulary_topics

    name = "domain_registers_max_chars"
    framing = len(domain_registers.DISPLAY_HEADER + domain_registers.STALE_NOTICE)
    room = min(
        activation_conventions.load_conventions(root).conventions.budget(name) or 0,
        activation_conventions.BUDGET_BOUNDS[name][1] - framing,
    )
    found = vocabulary_topics.registers(root, sorted(source_taxonomy.load_taxonomy(root).domains))
    most = domain_registers.MAX_KEYS
    return {
        "room": room,
        "ties": {
            domain: {
                "keys": [[tie.registry, tie.key] for tie in register.ties[:most]],
                "omitted": max(0, len(register.ties) - most),
            }
            for domain, register in found.items() if register.ties
        } if all(register.available for register in found.values()) else None,
    }


@kept
def _next_action() -> dict[str, Any]:
    """What each state that a served map reaches says, and the tool that it names (``read_next_action._move_for``)."""
    from . import context_task, read_next_action

    found = {
        state: read_next_action._move_for(state, {}, "")  # noqa: SLF001
        for state in ("method_reset", "review_due", "method_selected", "skill_check", "task_read", "slice_empty")
    }
    return {
        "most": read_next_action.MAX_CHARS,
        "fits": context_task.METHOD_FIT,
        "moves": {state: move and [move["say"], move.get("tool")] for state, move in found.items()},
    }


@kept
def _next_action_settled() -> dict[str, Any]:
    """What the move says that reads a collection's rows, around the collection's title."""
    from . import read_next_action

    # Every query of a collection has the same action, and with it the same tool.
    offered = read_next_action._offered("record_memory", {"action": "query", "collection": "x"})  # noqa: SLF001
    records = None
    if offered is not None:
        title = "x"
        before, after = read_next_action._records_say(title, offered[0]).split(json.dumps(title))  # noqa: SLF001
        # A title of control characters is longer as JSON than any room.
        untitled = read_next_action._records_say("\x01" * read_next_action.MAX_CHARS, offered[0])  # noqa: SLF001
        records = {"tool": offered[0], "say": [before, after], "untitled": untitled}
    return {"most": read_next_action.MAX_CHARS, "records": records}


def _initiator(_root: Path, args: Mapping[str, Any]) -> str:
    from . import working_set_heat

    return working_set_heat.client_label(args.get("initiator"))


@kept
def _user_summary() -> dict[str, Any]:
    """The reply's own copy, and what decides which of its sentences hold (``recall_summary.attach``)."""
    from . import read_next_action, recall_summary

    unfinished = read_next_action._move_for("unfinished", {}, "")  # noqa: SLF001
    return {
        "say": {
            name: recall_summary.spelled(text) for name, text in vars(recall_summary).items()
            if name.startswith(("_SUMMARY_", "_LIMIT_")) and isinstance(text, str)
        },
        "blocks": [list(named) for named in recall_summary._BLOCK_NAMES.items()],  # noqa: SLF001
        "no_room": sorted(recall_summary._FIT_REASONS),  # noqa: SLF001
        "rules_off": sorted(recall_summary._RULES_OFF),  # noqa: SLF001
        "served": sorted(recall_summary._SERVED_STATES),  # noqa: SLF001
        "most": recall_summary._LIMIT_CAP,  # noqa: SLF001
        "unfinished": unfinished and [unfinished["say"], unfinished.get("tool")],
        "kept": sorted(read_next_action._KEPT_WHEN_UNFINISHED),  # noqa: SLF001
    }


def _summary(_root: Path, _args: Mapping[str, Any]) -> dict[str, Any]:
    from . import serving_vault

    return {**_user_summary(), "vault": serving_vault.summary_suffix(mark_read_only=True)}


@kept
def _packet(root: Path) -> dict[str, Any]:
    """Which roles and conventions are in force, as the packet's ``generation`` says it."""
    from . import activation_conventions, context_roles

    generation = {
        **context_roles.load_roles(root).generation_block(),
        **activation_conventions.load_conventions(root).generation_block(),
    }
    return {"generation": json.dumps(generation, ensure_ascii=False, separators=(",", ":"))}


#: The rules of each part, by the part's name in the engine: the frame's ``state.recall.parts``.
PARTS: dict[str, Callable[[Path, Mapping[str, Any]], Any]] = {
    "stance": _stance, "standing_rules": _standing_rules, "positions": _positions,
    "domain_profiles": _domain_profiles, "domain_registers": lambda root, _args: _registers(root),
    "next_action": lambda _root, _args: _next_action(),
    "next_action_settled": lambda _root, _args: _next_action_settled(), "initiator": _initiator,
    "user_summary": _summary, "packet": lambda root, _args: _packet(root), "log": lambda _root, _args: None,
}
