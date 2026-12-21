"""The earlier standing choices that a new one may replace, named in the save's reply.

A save of a standing choice (a decision, a rule) and its `preview` list up to three rules still in force on pages that
share its domain, project or topic. The agent decides whether the new choice replaces one, and writes the replacement as
`edit_note`'s `supersede_observation` on the earlier rule's page, the same-page edge that recall already reads. Nothing
here writes, and nothing is chosen by similarity alone: two choices on one subject can both hold.

A save is standing when a category it carries has the registry trait `standing`; no category is named here. The pages and
the rules come from the same readings recall uses for its turn (`context_catalogue` memberships, `standing_rules`), for
the caller's own view, so a page the caller may not read is never named. The list is computed before the save runs, so it
cannot list the save itself and a queued save carries it too.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    context_catalogue,
    context_views,
    find,
    memory_refs,
    page_names,
    project_keys,
    request_budget,
    semantic_language_registry,
    semantic_units,
    source_taxonomy,
    standing_rules,
    vocabulary_resolution,
)

log = logging.getLogger(__name__)

#: The reply key, and the most candidates one reply names. A list longer than this is no help to an agent that must
#: judge each against its new rule.
KEY = "possible_supersedes"
#: The grouped commands whose saves can carry a standing choice: `create_note` and `add_observation`.
REMEMBER, OBSERVE = "remember", "observe_memory"
MAX_CANDIDATES = 3
#: Resource bounds, not vault vocabulary: the pages of one subject that a save reads for rules, and the seconds the
#: reading may take before the reply says the list was not checked. A subject beyond the page bound is read through its
#: most recently active pages.
MAX_SUBJECT_PAGES = 200
MAX_SECONDS = 1.5
STAGE = "write.possible_supersedes"
#: Unit lines in a reply are one line each; a longer rule is cut here, with its ref left whole.
MAX_LINE_CHARS = 240

UNCHECKED_WARNING = (
    "Earlier standing choices on this subject were not checked, so none is listed. Search the subject before you save "
    "another standing choice on it."
)


@dataclass(frozen=True, slots=True)
class Save:
    """What a standing save says and where it sits: the text that ranks the candidates, and its subject."""

    text: str
    topics: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    #: The vault path of the page the save lands on, when it lands on an existing one.
    page: str | None = None


#: Set while any command is being served, so a command that a save runs inside itself reads nothing for a reply nobody sees.
_SERVING: contextvars.ContextVar[bool] = contextvars.ContextVar("possible_supersedes_serving", default=False)


@contextmanager
def serving(command: Any, injected: tuple[Any, ...], arguments: Mapping[str, Any]) -> Iterator[Callable[[], dict[str, Any] | None]]:
    """Read a call's additions before it runs; yields the function that returns them, for the reply the call ends in.

    Only the outermost call of a request reads, and never the intake's own replay of a queued save, whose caller was
    answered when the save queued.
    """
    from . import write_intake
    from .governance.egress import is_vault_root

    extra = None
    if (
        not _SERVING.get() and injected and command.name in (REMEMBER, OBSERVE)
        and is_vault_root(injected[0]) and not write_intake.intake_replay_running()
    ):
        extra = additions(Path(injected[0]), command.name, arguments)
    token = _SERVING.set(True)
    try:
        yield lambda: extra
    finally:
        _SERVING.reset(token)


def additions(root: Path, command: str, arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    """The reply keys that a save of a standing choice gets, or None when the call is not one.

    It never raises: a save runs whether or not its list could be read. A list that could not be read is a warning
    on the reply, never an empty list, because an unread subject is not a subject with no earlier choice.
    """
    try:
        registry = semantic_language_registry.load_admitted(root) or semantic_language_registry.core_registry()
        save = _standing_save(root, registry, command, arguments)
        if save is None:
            return None
        found = _candidates(root, save)
    except Exception:  # noqa: BLE001 - an aid on a save must not fail the save it rides on
        log.warning("possible supersessions unavailable", exc_info=True)
        return {"warnings": [UNCHECKED_WARNING]}
    if found is None:
        return {"warnings": [UNCHECKED_WARNING]}
    return {KEY: found} if found else None


def merge(result: Any, extra: Mapping[str, Any] | None) -> Any:
    """The reply with its additions; a reply that is not a mapping is returned as it is."""
    if not extra or not isinstance(result, dict):
        return result
    merged = dict(result)
    for key, value in extra.items():
        if key == "warnings":
            merged["warnings"] = [*(merged.get("warnings") or ()), *value]
        elif key not in merged:
            merged[key] = value
    return merged


def _standing_save(
    root: Path, registry: Any, command: str, arguments: Mapping[str, Any],
) -> Save | None:
    """The save these arguments make when one of its units carries the `standing` trait, else None."""
    if command == REMEMBER:
        content, title = arguments.get("content"), arguments.get("title")
        if not isinstance(content, str) or not isinstance(title, str):
            return None
        units = semantic_units.parse_semantic_units(
            content, language_registry=registry, validate=False, page_type=arguments.get("note_type"),
        ).units
        rules = [unit.content for unit in units if standing_rules.is_rule(registry, unit)]
        if not rules:
            return None
        topics = [*_listed(arguments.get("topics")), *_listed(arguments.get("domain"))]
        projects = [*_listed(arguments.get("project")), *_listed(arguments.get("projects"))]
        return Save("\n".join([title, *rules]), tuple(topics), tuple(projects))
    if command == OBSERVE:
        operation = arguments.get("operation", "add")
        content, category, path = arguments.get("content"), arguments.get("category"), arguments.get("path")
        names_unit = any(arguments.get(key) for key in ("unit", "unit_ref", "span", "transition_token"))
        if operation not in ("add", "insert", "validate") or not isinstance(content, str) or not category:
            return None
        if operation == "validate" and names_unit or not isinstance(path, str):
            return None
        labels = [category] if isinstance(category, str) else list(category)
        line = f"- [{semantic_units.render_categories(labels)}] {content}"
        units = semantic_units.parse_semantic_units(
            f"## Observations\n\n{line}\n", language_registry=registry, validate=False,
        ).units
        if not any(standing_rules.is_rule(registry, unit) for unit in units):
            return None
        return Save(content, page=_page_path(root, path))
    return None


def _listed(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [item for item in value if isinstance(item, str)] if isinstance(value, (list, tuple)) else []


def _page_path(root: Path, raw: str) -> str:
    """The vault path an observation's `path` names, found the way `observe_memory` finds it, without a lock."""
    named = raw.strip()
    if not memory_refs.names_reference(named):
        named = page_names.resolve_page(root, named, prefer=page_names.prefer_editable, field="path", by_stem=True)
    return memory_refs.resolve_identifier_read_only(root, named)


def _candidates(root: Path, save: Save) -> list[dict[str, Any]] | None:
    """Up to `MAX_CANDIDATES` rules in force on the save's subject, most relevant first; None when it could not be read."""
    caller = context_views.CallerView.current(root)
    with request_budget.capped(MAX_SECONDS), request_budget.optional_read(STAGE) as run:
        if not run:
            return None
        leads = _subject_pages(root, caller, save)
        if not leads:
            return []
        block = standing_rules.in_force(
            root, caller, {path: ref for path, ref, _activity in leads}, query=save.text,
            snapshot=find.FreshnessSnapshot(root),
        )
    if block.get("state") == "unavailable":
        return None
    return [_candidate(item) for item in block.get("items", ())[:MAX_CANDIDATES]]


def _subject_pages(root: Path, caller: Any, save: Save) -> list[tuple[str, str, str]]:
    """(path, ref, activity) of the pages this caller sees that share the save's domain, project or topic."""
    taxonomy = source_taxonomy.load_taxonomy(root)
    with closing(context_catalogue.ContextCatalogue(root)) as catalogue:
        pending = set(catalogue.pending())
        seen = [
            entry for entry in catalogue.entries()
            if entry.path and entry.path not in pending and caller.sees(entry.path)
        ]
        memberships = catalogue.memberships(
            seen, projects=caller.projects_admitted, carriers=caller.carriers_admitted, homes=caller.homes_admitted,
        )
    own = next((entry for entry in seen if entry.path == save.page), None)
    projects = set(save.projects) | (set(own.projects) if own is not None else set())
    topics = set(vocabulary_resolution.resolve_topics(taxonomy, save.topics).resolved)
    if own is not None:
        topics.update(memberships.topics.get(own.entry_id, ()))
    if caller.projects_admitted and projects:
        registry = project_keys.load_project_registry(root)
        for key in save.projects:
            topics.update(vocabulary_resolution.resolve_topics(taxonomy, registry.domains_for(key)).resolved)
    if not topics and not projects:
        return []
    shared = [
        (entry.path, entry.ref or entry.path, entry.activity)
        for entry in seen
        if projects.intersection(entry.projects) or topics.intersection(memberships.topics.get(entry.entry_id, ()))
    ]
    shared.sort(key=lambda page: page[2], reverse=True)
    return shared[:MAX_SUBJECT_PAGES]


def _candidate(item: Mapping[str, Any]) -> dict[str, Any]:
    line = " ".join(str(item.get("text") or "").split())
    if len(line) > MAX_LINE_CHARS:
        line = line[: MAX_LINE_CHARS - 1].rstrip() + "…"
    out: dict[str, Any] = {"ref": item["ref"], "line": line, "page": item.get("page_ref")}
    if item.get("date"):
        out["date"] = item["date"]
    return out
