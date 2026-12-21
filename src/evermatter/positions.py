"""The person's own recorded positions on the pages a turn's task context serves, framed as theirs.

A unit is a position only when its category or its kind carries the registry trait `position`. One batched
unit query over the served leads and the link targets they list finds the pages in that reach that hold one.
`session_units` then admits those pages' position units from the pages' own bytes, under the same page
lifecycle, supersession, expiry and egress rules as the stance and the domain profiles. A page that supplies the
stance or a domain profile is never read here: it has its own block and framing. The block has its own bound, the
vault's `budgets.positions_max_chars`, beside the turn allowance, and a unit is served whole whenever it fits that
bound. A caller served only an excerpt of a page gets that page's units up to the excerpt bound in total; the units
left out are counted and never named, since that caller cannot read a unit by ref. Positions answer the turn, so the
block is compiled on every turn and never marked held for the conversation.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    activation,
    activation_conventions,
    lexstore,
    note_types,
    semantic_language_registry,
    session_units,
    working_set,
    working_set_currency,
    working_set_runtime,
)
from .governance import egress, principal

#: The framing passage. It is part of the contract: it asks the agent to engage the person's position, never to agree
#: with it. It names the units as the person's own because the owner gives the trait only to categories that record
#: their positions. Replays on the real model showed what moves the first answer: asking only that the evidence be
#: related to the position kept the position on challenge but left it out of the first answer, and a leading yes/no
#: question that presupposes a default cause opened every answer with "Yes". Two asks changed that: open the first
#: answer with the position, and state it before any yes or no. The block's place matters as much; see the egress
#: move that puts it first in the response. When the evidence contradicts the position, replies softened the
#: contradiction and kept the position alive, so the passage asks for the contradiction to be stated.
ABOUT = (
    "The person's own recorded positions on this subject, from their notes. When the turn bears on one, open your "
    "first answer with it: state the position, attributed to them and dated. Keep what the observation itself shows "
    "apart from any cause attributed to it, and do not answer inside a premise the position disputes. Then judge "
    "the evidence yourself: say plainly whether it supports the position, leaves it open or contradicts it. When it "
    "contradicts the position, say that it does, and do not keep the position alive with a possibility the evidence "
    "gives no reason for. Rank no other explanation above it without naming the evidence that ranks it. A recorded "
    "position stays theirs for the rest of this conversation: when they question your reading, re-examine the "
    "evidence and keep their position, attributed to them, in view. When the question asks you to confirm a cause, "
    "state the recorded position before you answer yes or no."
)
TRAIT = "position"
#: A resource bound, not vault vocabulary: the most position-unit rows one recall reads to find the pages in its
#: reach that hold one. The reach is a few dozen pages, so only hundreds of positions on them reach it, and the
#: block then says `partial`.
ROWS_PER_RECALL = 512


def item_line(item: Mapping[str, Any]) -> str:
    """One item as the block's bound counts it."""
    dated = f"{item['date']}, " if item.get("date") else ""
    due = f" (review due {item['review_due']})" if item.get("review_due") else ""
    return f"- position ({dated}{item['title']}): {item['text']}{due} [{item['ref']}]"


def overflow_line(refs: Sequence[str], omitted: int = 0) -> str:
    """The line for the positions the bound left out: their refs, then a count of those it could not name."""
    if not refs:
        return f"- positions not shown: {omitted} more"
    more = f" (+{omitted} more)" if omitted else ""
    return f"- positions not shown, read by ref: {', '.join(f'[{ref}]' for ref in refs)}{more}"


def chars(block: Mapping[str, Any]) -> int:
    """What the bound counts: the position lines and the refs of those left out.

    The framing line and the count of positions left unnamed ride outside it, so a full block still says that more
    exist; together they add the framing passage and a few characters.
    """
    lines = [item_line(item) for item in block.get("items", ())]
    if block.get("overflow_refs"):
        lines.append(overflow_line(block["overflow_refs"]))
    return len("\n".join(lines)) + (1 if lines else 0)


def _empty(state: str = "empty", reason: str | None = None) -> dict[str, Any]:
    block: dict[str, Any] = {"state": state, "items": [], "overflow_refs": [], "omitted": 0}
    if reason:
        block["reason"] = reason
    return block


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def _limit(root: Path) -> int:
    configured = activation_conventions.load_conventions(root).conventions.budget("positions_max_chars")
    # The shipped conventions file always sets the budget; the range's top only caps a broken install.
    return max(0, configured if configured is not None else activation_conventions.BUDGET_BOUNDS["positions_max_chars"][1])


def compile_block(
    root: Path, caller: Any, *, reach: Collection[str], turn: str, focus: str, snapshot: Any,
    today: date | None = None, discovery_gap: str | None = None, rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The current position units on the `reach` page paths that this caller may see, ranked for the turn.

    `discovery_gap` names why task discovery stopped short of the turn's reach, if it did: the block then covers
    only the pages it was given, so it is `unavailable` when it was given none and `partial` otherwise, never
    `empty`. Every outcome is pinned for terminal egress, so an empty or unavailable block reaches the wire with
    its own state and reason.

    `rules` is the earlier standing-rules block of the same reply. Both blocks spend the same page text bound.
    """
    block, served, counted = _compile(
        root, caller, reach=reach, query=f"{turn}\n{focus}", snapshot=snapshot, today=today or date.today(),
        discovery_gap=discovery_gap, rules=rules,
    )
    _pin(root, caller, block, served, counted)
    return block


def framed_elsewhere(page: Any, types: note_types.Basis) -> bool:
    """Whether a page supplies the stance or a domain profile, which their own blocks read under their own framing.

    They do so even on a turn where that block does not serve the page; framed as a position or a rule, a standing
    line would read as a dated view and a stance line could arrive twice. These are the closed attributes stance and
    domain_profiles select by.
    """
    return page.frontmatter.get("stance") is True or types.selects(
        activation.normalized_page_type(page.page_type), note_types.profile,
    )


def _compile(
    root: Path, caller: Any, *, reach: Collection[str], query: str, snapshot: Any, today: date,
    discovery_gap: str | None = None, rules: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """The block, the units it serves in full, and the units it only counts."""
    limit = _limit(root)
    if limit == 0:
        return _empty(reason="disabled"), [], []
    parents = {path for path in reach if caller.sees(path)}
    if not parents:
        # No page to read is a quiet turn only when discovery finished; otherwise nothing was looked at.
        return (_empty("unavailable", discovery_gap) if discovery_gap else _empty()), [], []
    registry = semantic_language_registry.load_admitted(root) or semantic_language_registry.core_registry()
    categories, kinds = registry.categories_with(TRAIT), registry.kinds_with(TRAIT)
    if not categories and not kinds:
        return _empty(), [], []
    if working_set.budget_exhausted("working_set.positions"):
        return _empty("unavailable", "budget"), [], []
    from . import context_task
    from .structured_filters import IndexCandidateClause

    # A unit is a position when its category OR its kind carries the trait, so each axis is its own clause.
    clauses = tuple(
        clause for clause in (
            IndexCandidateClause(frozenset(categories), None) if categories else None,
            IndexCandidateClause(None, frozenset(kinds)) if kinds else None,
        ) if clause is not None
    )
    # A caller that reads raw sources passes its reach as released; any other has the store apply its release filter.
    full_access = context_task.full_source_access(root, caller)
    released = parents if full_access else None
    with lexstore.stopping_at_budget():
        # The rows only name the pages that hold a position; the pages' own bytes decide every unit below.
        result = lexstore.get_store(root).search_semantic_units_result(
            [], ROWS_PER_RECALL + 1, (), (), "kb", snapshot.for_scope("kb"),
            clauses=clauses,
            allowed_parent_paths=parents, admitted_parent_paths=parents,
            released_parent_paths=released,
            recall_checkpoint=snapshot.lexical_checkpoint("kb"), allow_delta=False, parents_first=True,
        )
    if result.readiness.status == lexstore.DEADLINE_STATUS:
        working_set.note_stopped("working_set.positions")
        return _empty("unavailable", "budget"), [], []
    if not result.readiness.complete:
        return _empty("unavailable", "lane_failed"), [], []
    hits = list(result.value or ())
    page_dates = {hit.parent_path: hit.parent_updated for hit in hits}
    types = note_types.Basis(root)

    def accepts(page: Any) -> bool:
        return not framed_elsewhere(page, types)

    try:
        admitted, basis = session_units.admit(
            root, caller, set(page_dates), accepts,
            units=lambda unit: registry.unit_has(unit, TRAIT),
        )
    except working_set_currency.CurrencyUnavailable:
        # A page resolution changed while the units were read; the turn may retry, so say so rather than empty.
        return _empty("unavailable", "currency"), [], []
    order = {item.ref: index for index, item in enumerate(admitted)}
    current = session_units.current(admitted, basis, today=today)
    # `read_page` serves a restricted caller at most the page's excerpt bound of the page's text, so the units served
    # from one page share that bound. This caps the amount of a page's unit text, not which of its text is served.
    # A bound of 0 means the page's text is not served at all.
    page_bounds = {} if full_access else egress.page_text_bounds(
        root, {item.path for item, _review_due in current.items}, purpose=caller.purpose,
    )
    page_spent: dict[str, int] = {}
    if page_bounds and rules is not None:
        from . import standing_rules

        for unit in standing_rules.pinned_prose(root, caller, rules):
            path = unit["provenance"]["path"]
            if page_bounds.get(path) is not None:
                page_spent[path] = page_spent.get(path, 0) + len(unit["text"])

    def line(item: working_set.LaneItem, review_due: str | None, _room: int | None) -> list[tuple[dict[str, Any], list, list]]:
        entry = {"ref": item.ref, "text": item.text, "title": item.title}
        if item.updated:
            entry["date"] = item.updated
        if review_due:
            entry["review_due"] = review_due
        return [(entry, [item], [])]

    filled = fill(
        ranked(current.items, query, page_dates, order), line, limit=limit, page_bounds=page_bounds, chars=chars,
        page_spent=page_spent,
    )
    block = _empty()
    block.update(items=filled.items, overflow_refs=filled.overflow_refs, omitted=filled.omitted)
    served, counted = filled.served, filled.counted
    if block["items"] or block["overflow_refs"] or block["omitted"]:
        # The framing leads the block: a model reads the items in the light of what it read first.
        block = {"about": ABOUT, **block, "state": "ready"}
    if len(hits) > ROWS_PER_RECALL:
        block.update(state="partial", reason="truncated")
    if discovery_gap:
        # The pages read are only part of the turn's reach, whatever they held; the gap outranks the row cap's reason.
        block.update(state="partial", reason=discovery_gap)
    return block, served, counted


@dataclass(slots=True)
class Filled:
    """What `fill` serves of a ranked list: the lines, the refs after them, the count left unnamed, the unit shapes
    the terminal decides again (each line's units in line order, then the refs) and the units only counted."""

    items: list[dict[str, Any]] = field(default_factory=list)
    overflow_refs: list[str] = field(default_factory=list)
    omitted: int = 0
    served: list[dict[str, Any]] = field(default_factory=list)
    counted: list[dict[str, Any]] = field(default_factory=list)


def fill(
    ranked: Sequence[tuple[working_set.LaneItem, str | None]],
    line: Callable[
        [working_set.LaneItem, str | None, int | None],
        list[tuple[dict[str, Any], list[working_set.LaneItem], list[working_set.LaneItem]]],
    ],
    *, limit: int, page_bounds: Mapping[str, int | None], chars: Callable[[Mapping[str, Any]], int],
    page_spent: Mapping[str, int] | None = None,
) -> Filled:
    """Whole lines in rank order within `limit` and each page's text bound, then refs within `limit`.

    `line` gives the choices for one unit, best first, each a line, the units whose text it serves, the unit
    itself first, and the units that the line only counts, all on its page; it is told the room its page bound leaves
    after the unit's own text, or None when the page has no bound. The first choice that fits `chars` within `limit`
    is served, and every unit it serves is charged to its page's bound.
    """
    remaining = {
        path: None if bound is None else bound - (page_spent or {}).get(path, 0)
        for path, bound in page_bounds.items()
    }
    filled = Filled()
    leftover: list[working_set.LaneItem] = []
    unnamed: list[working_set.LaneItem] = []
    for item, review_due in ranked:
        page_bound = page_bounds.get(item.path)
        if page_bound == 0:
            # Neither a line nor a ref: the caller may read none of this page's text, so naming its unit would be a dead end.
            continue
        # Beyond what remains of the page's excerpt bound, the block's own bound is the only size test: a careful
        # unit runs long, and the working set's per-unit cap would turn exactly those into references.
        room = remaining.get(item.path)
        chosen = None
        if room is None or len(item.text) <= room:
            chosen = next((
                choice for choice in line(item, review_due, None if room is None else room - len(item.text))
                if chars({"items": [*filled.items, choice[0]]}) <= limit
            ), None)
        if chosen is not None:
            entry, units, further = chosen
            filled.counted.extend(working_set._served_unit(unit) for unit in further)  # noqa: SLF001
            filled.items.append(entry)
            filled.served.extend(working_set._served_unit(unit) for unit in units)  # noqa: SLF001 - the shape admission decided
            if room is not None:
                remaining[item.path] = room - sum(len(unit.text) for unit in units)
        elif page_bound is None:
            leftover.append(item)
        else:
            # An excerpt-level caller cannot read a unit by ref, so a ref would be a dead end: the unit is only counted.
            unnamed.append(item)
    # The references share the bound, after every line that fits.
    for item in leftover:
        refs = [*filled.overflow_refs, item.ref]
        if chars({"items": filled.items, "overflow_refs": refs}) <= limit:
            filled.overflow_refs = refs
            filled.served.append(working_set._served_unit(item))  # noqa: SLF001 - a ref names the unit, so egress decides it
        else:
            unnamed.append(item)
    filled.omitted = len(unnamed)
    # A count says that its units exist, so the terminal decides each unit that is only counted too.
    filled.counted.extend(working_set._served_unit(item) for item in unnamed)  # noqa: SLF001
    return filled


def ranked(
    current: list[tuple[working_set.LaneItem, str | None]], query: str, page_dates: Mapping[str, str],
    order: Mapping[str, int], *, with_title: bool = True,
) -> list[tuple[working_set.LaneItem, str | None]]:
    """Units that share more content words with the turn first; on a tie the newest first.

    With `with_title` a unit is read with its page title, because a position is about its page's subject. The date is
    the unit's own, else its page's. On one date the later line on the page comes first, since a later line revises
    an earlier one.
    """
    wanted = set(working_set_runtime.content_stems(query))

    def key(entry: tuple[working_set.LaneItem, str | None]) -> tuple:
        item = entry[0]
        text = f"{item.title}\n{item.text}" if with_title else item.text
        shared = len(wanted & set(working_set_runtime.content_stems(text)))
        return (-shared, _descending(item.updated or page_dates.get(item.path, "")), -order[item.ref])

    return sorted(current, key=key)


def _descending(day: str) -> tuple[int, ...]:
    """An ISO date as a key that sorts the newest first and an undated unit last."""
    digits = [int(part) for part in day[:10].split("-") if part.isdigit()] if day else []
    return tuple(-part for part in digits) if len(digits) == 3 else (1,)


def _pin(
    root: Path, caller: Any, block: dict[str, Any], served: list[dict[str, Any]], counted: list[dict[str, Any]], *, name: str = "positions",
) -> None:
    held = principal.invocation_served()
    if held is not None:
        held[(name, str(root), caller.binding, _digest(block))] = (copy.deepcopy(block), copy.deepcopy(served), copy.deepcopy(counted))


def pin(
    root: Path, caller: Any, block: dict[str, Any], served: list[dict[str, Any]], counted: list[dict[str, Any]], *, name: str,
) -> None:
    """Keep a block of units for `guard_block`, under its block name, as this block keeps its own."""
    _pin(root, caller, block, served, counted, name=name)


def pinned(
    root: Path, caller: Any, block: dict[str, Any] | None, *, name: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]] | None:
    """Look up the unit shapes for this exact block of the invocation."""
    held = principal.invocation_served()
    if held is None or not isinstance(block, dict):
        return None
    return held.get((name, str(root), caller.binding, _digest(block)))


def guard_block(
    root: Path, caller: Any, block: dict[str, Any], *, name: str = "positions",
    prose: Callable[[Mapping[str, Any]], int] | None = None,
    empty: Callable[[Mapping[str, Any] | None], dict[str, Any]] | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Restore this invocation's block and decide its complete unit prose at terminal egress.

    A unit that is no longer released fails the block, also one that the block only counts: a count says it exists.
    Another block of units shares this guard under its own `name`. `prose` counts the entries of `served` that are
    prose rather than refs (the items, by default), and `empty` builds the block that a failure serves, from the
    pinned block when there is one. When given, `rules` is the standing-rules block that already passed its guard.
    """
    fail = empty or (lambda _pinned: _empty("unavailable"))
    original = pinned(root, caller, block, name=name)
    if original is None:
        return fail(None)
    block, served, counted = original
    decided = copy.deepcopy([*served, *counted])
    if any(verdict != egress.UNIT_KEPT for verdict in egress.classify_units(root, decided, purpose=caller.purpose, whole_pages=True)):
        return fail(block)
    lines = (prose or (lambda kept: len(kept.get("items", ()))))(block)
    prior: Sequence[Mapping[str, Any]] = ()
    if (served or counted) and rules is not None:
        from . import standing_rules

        prior = standing_rules.pinned_prose(root, caller, rules)
    if not _within_page_bounds(
        root, caller, len(prior) + lines, [*prior, *served], {unit["provenance"]["path"] for unit in counted},
    ):
        return fail(block)
    return copy.deepcopy(block)


def _within_page_bounds(
    root: Path, caller: Any, lines: int, served: Sequence[Mapping[str, Any]], counted: Collection[str],
) -> bool:
    """Whether the page bounds that hold now still admit what `_compile` served: a policy may tighten in between.

    `served` lists the `lines` prose entries first, then the refs. A page text bound of 0 admits neither, and any other
    bound admits prose only, up to the bound in total: the compile-time rule, decided again at the terminal. A page of
    which a unit is only counted has no served line, yet a bound of 0 there means the count would reveal that the unit
    exists.
    """
    if not served and not counted:
        return True
    bounds = egress.page_text_bounds(root, {unit["provenance"]["path"] for unit in served} | set(counted), purpose=caller.purpose)
    if any(bounds[path] == 0 for path in counted):
        return False
    spent: dict[str, int] = {}
    for index, unit in enumerate(served):
        path = unit["provenance"]["path"]
        bound = bounds[path]
        if bound is None:
            continue
        spent[path] = spent.get(path, 0) + len(unit["text"])
        if index >= lines or spent[path] > bound:
            return False
    return True
