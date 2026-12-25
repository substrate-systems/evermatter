"""The lines a profile already holds in the categories of a line that is about to be saved.

A preview of a profile page names them, so the agent changes the line that already says it instead of adding a
second one in other words. The agent judges the meaning: this module scores nothing, compares no meaning and
refuses nothing.

Every further line or sentence makes the agent less likely to act on the first one. So the preview is silent about the
lines of other categories, although one of them may say the same.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    context_catalogue,
    context_refs,
    context_views,
    domain_profiles,
    epistemic_graph,
    observe_memory,
    request_budget,
    semantic_contract,
    semantic_index,
    semantic_units,
    session_units,
    source_taxonomy,
    unit_corrections,
    vocabulary_resolution,
    working_set,
)
from .governance import egress

log = logging.getLogger(__name__)

#: The list is advice, so a failed or stopped read says so and never refuses the preview.
_READ_FAILED = (Exception, request_budget.ReadBudgetExhausted)

#: What one preview lists. A profile is one short page, so an ordinary profile fits whole: the characters are twice
#: the shipped budget of one served profile (`budgets.domain_profile_max_chars`). A line is listed whole or counted as
#: left out.
MAX_LINES = 20
MAX_CHARS = 2400

#: How long one preview may look for the lines that another page replaced. A person reads the preview before the save, so
#: it may take longer than a recall's own lookup (`unit_corrections.REPLACEMENT_SECONDS`).
REPLACEMENT_SECONDS = 1.0

NOT_LISTED = "Evermatter could not list the lines of this page. Read it first."
NOT_ACTIVE = "This page is not active, so its lines are not listed. Read it first."
NOT_LOOKED_UP = "Evermatter could not check whether this domain already has a profile page. Look for one first."
CHANGE_INSTEAD = "If one of them already says this, change that line instead of adding another."

_Key = tuple[tuple[str, ...], str]


@dataclass(frozen=True, slots=True)
class Existing:
    """What a preview says about the lines that are already there; `say` leads its `next_action`."""

    say: str
    lines: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class _Found:
    #: The pages that recall serves, of the ones that were asked for.
    live: tuple[str, ...]
    lines: tuple[Mapping[str, Any], ...]
    omitted: int
    #: The listed lines that another page may have replaced, and the lines with a parse error, which are not listed.
    unchecked: int

    def told(self, page: str, ask: str = "") -> list[str]:
        """The sentences that say what `page` has, what the agent does about it, and what the list does not show."""
        say = []
        if self.lines or self.omitted:
            say.append(f"{page} lines of the same category{', in `existing_lines`' if self.lines else ''}.")
            say += [ask] if ask else []
        if self.omitted:
            say.append(f"Left out of this list: {self.omitted}.")
        if self.unchecked:
            say.append(
                f"Lines not checked: {self.unchecked} (another page may have replaced them, or their text has an error)."
            )
        return say


def _key(unit: semantic_units.SemanticUnit) -> _Key:
    return session_units.served_categories(unit), working_set.bounded_text(unit.content)


def _categories(keys: Iterable[_Key]) -> frozenset[str]:
    return frozenset(category for categories, _text in keys for category in categories)


def beside_change(
    root: Path, before: semantic_contract.SemanticPageState, after: semantic_contract.SemanticPageState,
    about: semantic_units.SemanticUnit | None = None,
) -> Existing | None:
    """The lines that a change to one profile page keeps, in the categories of the lines that are new on it.

    A line that the change rewords or deletes is not kept, so an update never lists the line it updates. A
    correction leaves the line it replaces on the page, so it names that line in `about`, and it is not listed either.
    """
    kept = Counter(map(_key, after.document.units))
    standing = Counter(map(_key, before.document.units))
    added = kept - standing
    categories = _categories(added)
    beside = any(not categories.isdisjoint(names) for names, _text in kept.keys() & standing.keys())
    if not added or not (beside or after.document.errors):
        return None
    try:
        found = _listed(root, [before.path], categories, after.document, about)
    except _READ_FAILED:
        log.warning("could not list the profile lines beside a change", exc_info=True)
        return Existing(NOT_LISTED)
    if not found.live:
        return Existing(NOT_ACTIVE)
    say = found.told("This page already has", CHANGE_INSTEAD)
    return Existing(" ".join(say), found.lines) if say else None


def of_domain(root: Path, draft: semantic_contract.SemanticPageState) -> Existing | None:
    """The live profile page that a new profile's domain already has, with its lines in the draft's categories."""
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
            if not catalogue.built():
                return Existing(NOT_LOOKED_UP)
            pages = [
                page.path for page in domain_profiles.profile_pages(root, caller, catalogue, taxonomy)
                if page.domain == scope.domain and page.path != draft.path
            ]
            pending = any(caller.sees(path) for path in catalogue.pending())
        finally:
            catalogue.close()
        found = _listed(root, pages, _categories(map(_key, draft.document.units)), named=True) if pages else None
    except _READ_FAILED:
        log.warning("could not look up the profile a domain already has", exc_info=True)
        return Existing(NOT_LOOKED_UP)
    if found is None or not found.live:
        # The catalogue does not know yet what a pending page says, so it may be the domain's profile.
        return Existing(NOT_LOOKED_UP) if pending else None
    names = ", ".join(f'"{Path(path).stem}"' for path in found.live)
    say = f"This domain already has a profile page: {names}. Add or change the line there instead of saving a second page."
    return Existing(" ".join([say, *found.told("It has")]), found.lines)


def _listed(
    root: Path, paths: Iterable[str], categories: frozenset[str],
    after: semantic_units.SemanticUnitDocument | None = None, about: semantic_units.SemanticUnit | None = None,
    *, named: bool = False,
) -> _Found:
    """The live lines in these categories that the caller may read on the live pages among these.

    `after` is the text that a change leaves on its one page, so a line that is not in it is not listed, and `about` is
    the line that the change is about. A line that the caller may not read is neither listed nor counted.
    """
    live: list[str] = []

    def serves(page: semantic_contract.SemanticPageState) -> bool:
        # `admit` asks this of an active compiled page only, and drops one that another page replaced.
        if not page.frontmatter.get("superseded_by"):
            live.append(page.path)
        return True

    admitted = session_units.admit(
        root, context_views.CallerView.current(root), paths, serves,
        lambda unit: not categories.isdisjoint(session_units.served_categories(unit)), keep_unproven=True,
    )
    kept = None if after is None else set(map(_key, after.units)) - ({_key(about)} if about else set())
    items = [
        item for item, _review_due in session_units.current(admitted.items, admitted.basis, today=date.today()).items
        if kept is None or (item.categories, item.text) in kept
    ]
    checked = admitted.replacements == session_units.REPLACEMENTS_CHECKED
    ids: dict[str, str] = {}
    nodes: dict[str, tuple[str, tuple[str, str]]] = {}
    errors = 0
    # As in `observe_memory.page_units`, a reader of a released view gets no unit id, only the reference. Nor does it
    # learn that a line it was not given has an error, or that a page it may not see replaced one.
    if not egress.caller_restricted(root):
        for path in live:
            state = semantic_index.selected_parent_index_state(root, path)
            if state.definitions_unavailable:
                raise ValueError(f"the definitions that list every unit of {path} are unavailable")
            for unit in state.document.units:
                if unit.unit_ref:
                    ref = context_refs.stored(unit.unit_ref)
                    ids[ref] = observe_memory.unit_id(unit)
                    occurrence = semantic_units.occurrence_key(unit.form, unit.span, unit.source_hash)
                    nodes[ref] = (
                        epistemic_graph.unit_node_key(path, occurrence, unit.form), (path, state.parent_source_hash),
                    )
            errors += _with_errors(after or state.document, categories)
        # `admit` leaves this lookup out for every caller of a bound store, and gives it a recall's short time.
        if items and not checked and (replaced := unit_corrections.discover(
            root, (), replacement_nodes=dict(nodes[context_refs.stored(item.ref)] for item in items),
            deadline=time.monotonic() + REPLACEMENT_SECONDS,
        ).get("replaced")) is not None:
            items = [item for item in items if nodes[context_refs.stored(item.ref)][0] not in replaced]
            checked = True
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
    return _Found(tuple(live), tuple(lines), len(items) - len(lines), errors + (0 if checked else len(items)))


def _with_errors(document: semantic_units.SemanticUnitDocument, categories: frozenset[str]) -> int:
    """The lines that a parse error keeps out of recall and that can be in these categories.

    They are the units of these categories, or of no readable one, that an error lands in, and the lines that made no
    unit.
    """
    within = {line for unit in document.units for line in range(unit.line, unit.end_line + 1)}
    possible = (
        unit for unit in document.units
        if not (named := session_units.served_categories(unit)) or not categories.isdisjoint(named)
    )
    return sum(map(document.has_errors_in, possible)) + len(
        {error.line for error in document.errors if error.line is not None} - within
    )
