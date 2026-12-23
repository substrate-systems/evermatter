"""The lines a profile already holds in the categories of a line that is about to be saved.

A preview of a profile page names them, so the agent changes the line that already says it instead of adding a
second one in other words. The agent judges the meaning: this module scores nothing, compares no meaning and
refuses nothing.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    context_catalogue,
    context_refs,
    context_views,
    domain_profiles,
    observe_memory,
    request_budget,
    semantic_contract,
    semantic_index,
    semantic_units,
    session_units,
    source_taxonomy,
    vocabulary_resolution,
    working_set,
)

log = logging.getLogger(__name__)

#: The list is advice, so a failed or stopped read says so and never refuses the preview.
_READ_FAILED = (Exception, request_budget.ReadBudgetExhausted)

#: What one preview lists. A profile is one short page, so an ordinary profile fits whole: the characters are twice
#: the shipped budget of one served profile (`budgets.domain_profile_max_chars`). A line is listed whole or counted as
#: left out.
MAX_LINES = 20
MAX_CHARS = 2400

CHANGE_INSTEAD = "If one of them already says this, change that line instead of adding another."


@dataclass(frozen=True, slots=True)
class Existing:
    """What a preview says about the lines that are already there; `say` leads its `next_action`."""

    say: str
    lines: tuple[Mapping[str, Any], ...] = ()


def _key(unit: semantic_units.SemanticUnit) -> tuple[tuple[str, ...], str]:
    return session_units.served_categories(unit), working_set.bounded_text(unit.content)


def beside_change(
    root: Path, before: semantic_contract.SemanticPageState, after: semantic_contract.SemanticPageState,
) -> Existing | None:
    """The lines that a change to one profile page keeps, in the categories of the lines whose words are new on it.

    A line that the change rewords or deletes is not kept, so an update never lists the line it updates.
    """
    kept = Counter(map(_key, after.document.units))
    categories = _categories(kept - Counter(map(_key, before.document.units)))
    if not categories:
        return None
    try:
        lines, omitted = _listed(root, [before.path], categories, lambda key: key in kept)
    except _READ_FAILED:
        log.warning("could not list the profile lines beside a change", exc_info=True)
        return Existing("Evermatter could not list the lines this page already has. Read the page before you add a line.")
    if not lines and not omitted:
        return None
    return Existing(f"This page already has lines of the same category{_told(lines, omitted)}", lines)


def of_domain(root: Path, draft: semantic_contract.SemanticPageState) -> Existing | None:
    """The profile page that a new profile's domain already has, with its lines in the draft's categories."""
    try:
        caller = context_views.CallerView.current(root)
        if not caller.domains_admitted:
            return None
        taxonomy = source_taxonomy.load_taxonomy(root)
        scope = vocabulary_resolution.profile_scope(taxonomy, draft.frontmatter.get("topics"))
        if scope.kind != vocabulary_resolution.SCOPE_DOMAIN:
            return None
        # The catalogue finds the page by one keyed read, so a preview never walks the vault.
        catalogue = context_catalogue.ContextCatalogue(root)
        try:
            pages = [
                page.path for page in domain_profiles.profile_pages(root, caller, catalogue, taxonomy)
                if page.domain == scope.domain and page.path != draft.path
            ]
        finally:
            catalogue.close()
        if not pages:
            return None
        lines, omitted = _listed(root, pages, _categories(map(_key, draft.document.units)), named=True)
    except _READ_FAILED:
        log.warning("could not look up the profile a domain already has", exc_info=True)
        return Existing(
            "Evermatter could not check whether this domain already has a profile page. Look for one before you save this."
        )
    names = ", ".join(f'"{Path(path).stem}"' for path in pages)
    say = f"This domain already has a profile page: {names}. Add or change the line there instead of saving a second page."
    if lines or omitted:
        say += f" It has lines of the same category{_told(lines, omitted)}"
    return Existing(say, lines)


def _categories(keys: Iterable[tuple[tuple[str, ...], str]]) -> frozenset[str]:
    return frozenset(category for categories, _text in keys for category in categories)


def _told(lines: tuple[Mapping[str, Any], ...], omitted: int) -> str:
    """The end of the sentence that says a page has such lines: where they are, what to do, and how many are left out."""
    where = ", in `existing_lines`" if lines else ""
    cut = f" Left out of this list: {omitted}. Read the page for the rest." if omitted else ""
    return f"{where}. {CHANGE_INSTEAD}{cut}"


def _listed(
    root: Path, paths: Iterable[str], categories: frozenset[str],
    kept: Callable[[tuple[tuple[str, ...], str]], bool] = lambda key: True, *, named: bool = False,
) -> tuple[tuple[dict[str, Any], ...], int]:
    """The live lines of these pages in these categories that the caller may read, and how many did not fit.

    A line that the caller may not read is neither listed nor counted.
    """
    caller = context_views.CallerView.current(root)
    admitted = session_units.admit(
        root, caller, paths, lambda page: True,
        lambda unit: not categories.isdisjoint(session_units.served_categories(unit)), keep_unproven=True,
    )
    items = [
        item for item, _review_due in session_units.current(admitted.items, admitted.basis, today=date.today()).items
        if kept((item.categories, item.text))
    ]
    # A reader of a released view is never given unit ids (`observe_memory.page_units`), so it gets the reference.
    ids = {} if caller.restricted else {
        context_refs.stored(unit.unit_ref): observe_memory.unit_id(unit)
        for path in {item.path for item in items}
        for unit in semantic_index.selected_parent_index_state(root, path).document.units if unit.unit_ref
    }
    lines: list[dict[str, Any]] = []
    used = 0
    for item in items:
        if len(lines) == MAX_LINES or used + len(item.text) > MAX_CHARS:
            continue
        used += len(item.text)
        unit = ids.get(context_refs.stored(item.ref))
        lines.append({
            **({"id": unit} if unit else {"ref": context_refs.emitted(item.ref)}),
            **({"page": item.path} if named else {}), "categories": list(item.categories), "text": item.text,
        })
    return tuple(lines), len(items) - len(lines)
