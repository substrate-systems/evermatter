"""The lines a profile already holds in the categories of a line that is about to be saved.

A preview of a profile page names them, so the agent changes the line that already says it instead of adding a
second one in other words. The agent judges the meaning: this module scores nothing, compares no meaning and
refuses nothing.

Every further line or sentence makes the agent less likely to act on the first one. So the preview only counts the lines
of other categories while the page has one of the same category. When it has none for one of the new lines, one of the
others may still say the same, and the preview lists those.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    context_catalogue,
    context_refs,
    context_views,
    domain_profiles,
    epistemic_graph,
    note_types,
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
    working_set_currency,
)
from .governance import egress

log = logging.getLogger(__name__)

#: The list is advice, so a failed or stopped read says so and never refuses the preview.
_READ_FAILED = (Exception, request_budget.ReadBudgetExhausted)

#: What one preview lists. A long profile fits whole, because the line that already says it can stand anywhere on the
#: page and in other words, so no order puts it first. A line is listed whole or counted as left out.
MAX_LINES = 80
MAX_CHARS = 8000

#: How many pages that the catalogue has not read yet one preview reads itself, such as a profile saved a moment ago.
MAX_UNFOLDED_PAGES = 32

#: How long one preview may look for the lines that another page replaced. A person reads the preview before the save, so
#: it may take longer than a recall's own lookup (`unit_corrections.REPLACEMENT_SECONDS`).
REPLACEMENT_SECONDS = 1.0

NOT_LISTED = "Evermatter could not list the lines of this page. Read it first."
NOT_ACTIVE = "This page is not active, so its lines are not listed. Read it first."
NOT_LOOKED_UP = "Evermatter could not check whether this domain already has a profile page. Look for one first."
SAME_CATEGORY = "This page already has lines of the same category"
OTHER_CATEGORIES = "No line of this category was found on this page, but it has lines of other categories"
MIXED_CATEGORIES = "For one of the new lines, no line of its category was found on this page, so lines of all categories are listed"
CHANGE_INSTEAD = "If one of them already says this, change that line instead of adding another."

_Key = tuple[tuple[str, ...], str]


@dataclass(frozen=True, slots=True)
class Existing:
    """What a preview says about the lines that are already there; `say` leads its `next_action`."""

    say: str
    lines: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class _Read:
    """What one read of the pages found. A preview asks it for the lines of some categories, and then perhaps for all."""

    live: tuple[str, ...]
    items: tuple[working_set.LaneItem, ...]
    #: The id of a line by its stored reference, for a caller that gets one.
    ids: Mapping[str, str]
    #: Whether a look for the lines that another page replaced ended.
    checked: bool
    #: The texts whose parse errors this caller may hear of.
    texts: tuple[semantic_units.SemanticUnitDocument, ...]


@dataclass(frozen=True, slots=True)
class _Found:
    #: The pages that recall serves, of the ones that were asked for.
    live: tuple[str, ...]
    lines: tuple[Mapping[str, Any], ...]
    omitted: int
    #: The live lines that are in none of the asked categories.
    others: int
    #: The listed lines that another page may have replaced, and the lines with a parse error, which are not listed.
    unchecked: int
    #: The categories of the listed lines and of the ones that the bound leaves out.
    categories: frozenset[str]

    @property
    def total(self) -> int:
        return len(self.lines) + self.omitted

    def told(self, lead: str, ask: str = "") -> list[str]:
        """The sentences that say which lines stand there, what the agent does about it, and what the list does not show."""
        say = []
        if self.total:
            say.append(f"{lead}{', in `existing_lines`' if self.lines else ''}.")
            say += [ask] if ask else []
            if ask and self.others:
                say.append(f"Lines of other categories, not listed: {self.others}.")
        if self.omitted:
            say.append(f"Left out of this list: {self.omitted}.")
        if self.unchecked:
            say.append(
                f"Lines not checked: {self.unchecked} (another page may have replaced them, or their text has an error)."
            )
        return say


def _key(unit: semantic_units.SemanticUnit) -> _Key:
    return session_units.served_categories(unit), working_set.bounded_text(session_units.authored_text(unit))


def _categories(keys: Iterable[_Key]) -> frozenset[str]:
    return frozenset(category for categories, _text in keys for category in categories)


def _by_categories(keys: Counter[_Key]) -> Counter[tuple[str, ...]]:
    counted: Counter[tuple[str, ...]] = Counter()
    for (categories, _text), number in keys.items():
        counted[categories] += number
    return counted


def beside_change(
    root: Path, before: semantic_contract.SemanticPageState, after: semantic_contract.SemanticPageState,
    about: semantic_units.SemanticUnit | None = None,
) -> Existing | None:
    """The lines that a change to one profile page keeps, in the categories of the lines that are new on it.

    When a category gains a line and has no other one for the caller, the lines of all categories are listed: also when
    the change only gives a line another category, or replaces a line of another category. Each new line is judged by
    its own category, because one edit can add several.
    A line that the change rewords or deletes is not kept, so an update never lists the line it updates. A
    correction leaves the line it replaces on the page, so it names that line in `about`. It is not listed either, but
    its category has a line.
    """
    kept = Counter(map(_key, after.document.units))
    standing = Counter(map(_key, before.document.units))
    added = kept - standing
    categories = _categories(added)
    # Nothing about the other lines may end this here, or decide what a page that is not active gets: a caller who may
    # not read every line would learn from the difference that one is hidden.
    if not added:
        return None
    # More lines of a category than before: a line that the change only rewords is no new one.
    grown = _by_categories(added) - _by_categories(standing - kept)
    lead = SAME_CATEGORY
    try:
        read = _read(root, [before.path], after.document, about)
        found = _listed(read, categories)
        there = found.categories.union(session_units.served_categories(about) if about else ())
        if found.live and any(there.isdisjoint(names) for names in grown):
            every = _listed(read, None)
            if every.total > found.total or every.unchecked > found.unchecked:
                lead = MIXED_CATEGORIES if found.total else OTHER_CATEGORIES
                found = every
    except _READ_FAILED:
        log.warning("could not list the profile lines beside a change", exc_info=True)
        return Existing(NOT_LISTED)
    if not found.live:
        return Existing(NOT_ACTIVE) if grown else None
    say = found.told(lead, CHANGE_INSTEAD)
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

        def is_the_domains(topics: Any) -> bool:
            other = vocabulary_resolution.profile_scope(taxonomy, topics)
            return other.kind == vocabulary_resolution.SCOPE_DOMAIN and other.domain == scope.domain

        catalogue = context_catalogue.ContextCatalogue(root)
        try:
            built = catalogue.built()  # a preview never builds a catalogue: that walks the whole vault
        finally:
            catalogue.close()
        state, catalogue, unlisted = context_catalogue.ensure_unlisted(
            root, visible=None if caller.visible is None else egress.page_filter_over(root, caller.visible),
            registry_visible=caller.projects_admitted, fold=context_catalogue.FOLD_DEFER,
        ) if built else (context_catalogue.WARMING, None, True)
        if catalogue is None:
            return Existing(NOT_LOOKED_UP)
        try:
            if state != context_catalogue.READY or not catalogue.readable():
                return Existing(NOT_LOOKED_UP)
            # `pending` does not name what moved since the last fold, such as a page that was saved a moment ago.
            named = context_catalogue.unfolded(root, catalogue) if unlisted else catalogue.pending().keys()
            behind = catalogue.pending().keys() if named is None else named
            shown = domain_profiles.session_pages(root, caller)
            pages = [
                page.path for page in domain_profiles.profile_pages(root, caller, catalogue, taxonomy)
                if page.domain == scope.domain and page.path not in behind and shown(page.path)
            ]
        finally:
            catalogue.close()
        # What the catalogue holds of these pages may be old, or nothing, so each is read itself.
        moved = sorted(filter(shown, behind))
        for path in moved[:MAX_UNFOLDED_PAGES]:
            declared = context_catalogue.declared(root, path)
            if declared is not None and is_the_domains(declared.topics):
                pages.append(path)
        unknown = named is None or len(moved) > MAX_UNFOLDED_PAGES
        types = note_types.Basis(root).reading()
        found = _listed(_read(
            root, [path for path in pages if path != draft.path],
            serves=lambda page: types.selects(
                semantic_contract.normalized_compiled_type(page.frontmatter.get("type")), note_types.profile,
            ),
        ), _categories(map(_key, draft.document.units)), named=True) if pages else None
    except _READ_FAILED:
        log.warning("could not look up the profile a domain already has", exc_info=True)
        return Existing(NOT_LOOKED_UP)
    if found is None or not found.live:
        return Existing(NOT_LOOKED_UP) if unknown else None
    names = ", ".join(f'"{Path(path).stem}"' for path in found.live)
    say = f"This domain already has a profile page: {names}. Add or change the line there instead of saving a second page."
    return Existing(" ".join([say, *found.told("It has lines of the same category")]), found.lines)


def _read(
    root: Path, paths: Iterable[str],
    after: semantic_units.SemanticUnitDocument | None = None, about: semantic_units.SemanticUnit | None = None,
    *, serves: Callable[[semantic_contract.SemanticPageState], bool] = lambda _page: True,
) -> _Read:
    """The live lines, of any category, that the caller may read on the live pages among these.

    `after` is the text that a change leaves on its one page, so a line that is not in it is not listed, and `about` is
    the line that the change is about. A line that the caller may not read is neither listed nor counted.
    """
    live: list[str] = []

    def accepts(page: semantic_contract.SemanticPageState) -> bool:
        if not serves(page):
            return False
        # `admit` asks this of an active compiled page only, and drops one that another page replaced.
        if not page.frontmatter.get("superseded_by"):
            live.append(page.path)
        return True

    today = working_set_currency.owner_day(root)
    # The caller compares each line with the text of a page, so no line carries a mark of its dates.
    admitted = session_units.admit(
        root, context_views.CallerView.current(root), paths, accepts, lambda _unit: True, keep_unproven=True,
        text_of=session_units.authored_text, today=today, marked=False,
    )
    kept = None if after is None else set(map(_key, after.units)) - ({_key(about)} if about else set())
    items = [
        item for item, _review_due in session_units.current(admitted.items, admitted.basis, today=today).items
        if kept is None or (item.categories, item.text) in kept
    ]
    checked = admitted.replacements == session_units.REPLACEMENTS_CHECKED
    ids: dict[str, str] = {}
    nodes: dict[str, tuple[str, tuple[str, str]]] = {}
    texts: list[semantic_units.SemanticUnitDocument] = []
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
            texts.append(after or state.document)
        # `admit` leaves this lookup out for every caller of a bound store, and gives it a recall's short time.
        if items and not checked and (replaced := unit_corrections.discover(
            root, (), replacement_nodes=dict(nodes[context_refs.stored(item.ref)] for item in items),
            deadline=time.monotonic() + REPLACEMENT_SECONDS,
        ).get("replaced")) is not None:
            items = [item for item in items if nodes[context_refs.stored(item.ref)][0] not in replaced]
            checked = True
    return _Read(tuple(live), tuple(items), ids, checked, tuple(texts))


def _listed(read: _Read, categories: frozenset[str] | None, *, named: bool = False) -> _Found:
    """What the reply shows of these lines: the ones in these categories, or all for None. `named` adds each line's page."""
    items = [item for item in read.items if categories is None or not categories.isdisjoint(item.categories)]
    errors = sum(_with_errors(text, categories) for text in read.texts)
    lines: list[dict[str, Any]] = []
    used = 0
    for item in items:
        if len(lines) == MAX_LINES or used + len(item.text) > MAX_CHARS:
            continue
        used += len(item.text)
        unit = read.ids.get(context_refs.stored(item.ref))
        lines.append({
            **({"id": unit} if unit else {"ref": context_refs.emitted(item.ref)}),
            **({"page": item.path} if named else {}), "categories": list(item.categories), "text": item.text,
        })
    return _Found(
        read.live, tuple(lines), len(items) - len(lines), len(read.items) - len(items),
        errors + (0 if read.checked else len(items)),
        frozenset(category for item in items for category in item.categories),
    )


def _with_errors(document: semantic_units.SemanticUnitDocument, categories: frozenset[str] | None) -> int:
    """The lines that a parse error keeps out of recall and that can be in these categories.

    They are the units of these categories, or of no readable one, that an error lands in, and the lines that made no
    unit.
    """
    within = {line for unit in document.units for line in range(unit.line, unit.end_line + 1)}
    possible = (
        unit for unit in document.units
        if categories is None
        or not (named := session_units.served_categories(unit)) or not categories.isdisjoint(named)
    )
    return sum(map(document.has_errors_in, possible)) + len(
        {error.line for error in document.errors if error.line is not None} - within
    )
