"""The rules in force that the pages of a turn's slice record, each attributed to its page and dated.

A unit is a rule in force only when a category or its kind carries the registry trait `standing`. The block reads
the pages the turn slice listed, so it is served even when the request deadline cuts task discovery. One batched unit
query, capped in rows, finds the slice's pages that hold a standing unit; `session_units` then admits those pages'
units from the pages' own bytes, under the rules the recorded positions follow. A unit that is also a position is
left to the positions block, and a page that supplies the stance or a domain profile is never read here.

A rule that replaced an earlier unit on its own page carries that predecessor, from the same-page pairs that currency
resolves. The block has its own bound, the vault's `budgets.standing_rules_max_chars`, beside the turn allowance. The
terminal guard is the positions guard, under this block's name. Every outcome is pinned, so each state reaches the wire
with its own reason.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    activation_conventions,
    lexstore,
    note_types,
    positions,
    request_budget,
    semantic_language_registry,
    session_units,
    working_set,
    working_set_currency,
    working_set_runtime,
)
from .governance import egress

log = logging.getLogger(__name__)

#: The framing passage. It attributes each rule to its page, never to the person: a vault cannot take the trait off
#: the shipped `decision` category, so a rule here may be anyone's. It never asks the agent to apply a rule that does
#: not settle the question, and it keeps what the block could not check visible.
ABOUT = (
    "Rules in force recorded on the pages this turn reached, each with its date when it has one and its page; the "
    "page says whose rule it is. Where a rule settles the question, apply it, name it by its title and date, and do "
    "not ask the person to decide it again. When the person says they are revisiting a rule, or no rule here settles "
    "the question, ask them; never apply a rule that does not settle the question. `replaced` is the "
    "earlier entry it replaced on the same page, which need not have been a rule. When `supersession` is unchecked, say that a later change to a rule may not be "
    "shown. When this block is partial or unavailable, say that rules may exist that are not shown."
)
TRAIT = "standing"
NAME = "standing_rules"
STAGE = "working_set.standing_rules"
#: A resource bound, not vault vocabulary: the most standing-unit rows one recall reads to find the slice's pages
#: that hold one. Compiled notes hold many decision lines; beyond this the block says `partial`.
STANDING_RULES_ROWS = 512
CHECKED = session_units.REPLACEMENTS_CHECKED
UNCHECKED = session_units.REPLACEMENTS_UNCHECKED


@dataclass(frozen=True, slots=True)
class Shortlist:
    """How much of a large subject one reading opens: the pages it parses, and the rules it needs from them."""

    pages: int
    rules: int


def item_line(item: Mapping[str, Any]) -> str:
    """One rule as the block's bound counts it, with the rule it replaced on a second line."""
    dated = f"{item['date']}, " if item.get("date") else ""
    line = f"- rule ({dated}{item['title']}): {item['text']} [{item['ref']}]"
    replaced = item.get("replaced")
    if replaced:
        was = f" ({replaced['date']})" if replaced.get("date") else ""
        more = f" (+{replaced['more']} more)" if replaced.get("more") else ""
        line += f"\n  replaced{was}: {replaced['text']} [{replaced['ref']}]{more}"
    return line


def overflow_line(refs: Sequence[str], omitted: int = 0) -> str:
    """The line for the rules the bound left out: their refs, then a count of those it could not name."""
    if not refs:
        return f"- rules not shown: {omitted} more"
    more = f" (+{omitted} more)" if omitted else ""
    return f"- rules not shown, read by ref: {', '.join(f'[{ref}]' for ref in refs)}{more}"


def chars(block: Mapping[str, Any]) -> int:
    """What the bound counts: the rule lines, their predecessors and the refs of those left out."""
    lines = [item_line(item) for item in block.get("items", ())]
    if block.get("overflow_refs"):
        lines.append(overflow_line(block["overflow_refs"]))
    return len("\n".join(lines)) + (1 if lines else 0)


def _block(state: str, reason: str | None = None, *, supersession: str = UNCHECKED, about: bool = True) -> dict[str, Any]:
    block: dict[str, Any] = {"about": ABOUT} if about else {}
    block.update(state=state, supersession=supersession)
    if reason:
        block["reason"] = reason
    block.update(items=[], overflow_refs=[], omitted=0)
    return block


def _limit(root: Path) -> int:
    from . import working_set

    chars = activation_conventions.load_conventions(root).conventions.block_chars(
        "standing_rules_max_chars", cut_later=working_set.cut_later()
    )
    # The shipped conventions file always sets the budget; the range's top only caps a broken install.
    return int(activation_conventions.BUDGET_BOUNDS["standing_rules_max_chars"][1]) if chars is None else chars


def compile_block(
    root: Path, caller: Any, *, slice_block: Mapping[str, Any], turn: str, focus: str, snapshot: Any,
    today: date | None = None,
) -> dict[str, Any]:
    """The current standing units on the slice's lead pages that this caller may see, ranked for the turn.

    It never raises: unreadable currency is `unavailable` with reason `currency`, and any other fault is
    `unavailable` with reason `failed`, so the slice and the recall stay as they are. It runs on its own time cap,
    a share of the request's budget, inside whatever hold the caller entered.
    """
    about = bool(turn.strip())
    block, served, counted = _block("unavailable", "budget", about=about), [], []
    try:
        if not working_set.budget_exhausted(STAGE):
            # The optional read is inside the cap, so a wait for the store also ends at the block's own share.
            with request_budget.capped(request_budget.standing_rules_seconds()), request_budget.optional_read(STAGE) as run:
                if run:
                    block, served, counted = _compile(
                        root, caller, slice_block=slice_block, query=f"{turn}\n{focus}", snapshot=snapshot,
                        today=today or working_set_currency.owner_day(root), about=about,
                    )
    except working_set_currency.CurrencyUnavailable:
        # A page resolution changed while the units were read; the turn may retry, so say so rather than empty.
        block, served, counted = _block("unavailable", "currency", about=about), [], []
    except Exception:  # noqa: BLE001 - an optional block must leave the slice and the recall as they are
        log.warning("standing rules unavailable", exc_info=True)
        block, served, counted = _block("unavailable", "failed", about=about), [], []
    positions.pin(root, caller, block, served, counted, name=NAME)
    return block


def unavailable(root: Path, caller: Any, reason: str, *, turn: str) -> dict[str, Any]:
    """The block for a turn that could not compile it, such as one whose turn slice is turned off, pinned as such."""
    block = _block("unavailable", reason, about=bool(turn.strip()))
    positions.pin(root, caller, block, [], [], name=NAME)
    return block


def is_rule(registry: semantic_language_registry.SemanticLanguageRegistry, unit: semantic_language_registry.TypedUnit) -> bool:
    # A unit that is also a position is framed once, by the positions block.
    return registry.unit_has(unit, TRAIT) and not registry.unit_has(unit, positions.TRAIT)


def _compile(
    root: Path, caller: Any, *, slice_block: Mapping[str, Any], query: str, snapshot: Any, today: date, about: bool,
    shortlist: Shortlist | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """The block, the units it serves (each line's unit and predecessor, then the refs) and the units only counted."""
    if _limit(root) == 0:
        # A budget of 0 turns the block off, as it does `positions`: unknown, not "no rule".
        return _block("unavailable", "disabled", about=about), [], []
    state = slice_block.get("state")
    if state == "empty":
        return _block("empty", about=about), [], []
    if state != "ready":
        # A skipped or unavailable slice listed nothing to read: unknown, not "no rule".
        return _block("unavailable", "slice_unavailable", about=about), [], []
    # The slice item's `ref` is its page ref; its `path` names the page whose bytes hold the units.
    leads: dict[str, str] = {}
    for item in slice_block.get("items", ()):
        path = item.get("path") if isinstance(item, Mapping) else None
        if isinstance(path, str) and path and caller.sees(path):
            leads.setdefault(path, str(item.get("ref") or path))
    if not leads:
        return _block("empty", about=about), [], []
    registry = semantic_language_registry.load_admitted(root) or semantic_language_registry.core_registry()
    categories, kinds = registry.categories_with(TRAIT), registry.kinds_with(TRAIT)
    if not categories and not kinds:
        return _block("empty", about=about), [], []
    from . import context_task
    from .structured_filters import IndexCandidateClause

    clauses = tuple(
        clause for clause in (
            IndexCandidateClause(frozenset(categories), None) if categories else None,
            IndexCandidateClause(None, frozenset(kinds)) if kinds else None,
        ) if clause is not None
    )
    parents = set(leads)
    full_access = context_task.full_source_access(root, caller)
    with lexstore.stopping_at_budget():
        result = lexstore.get_store(root).search_semantic_units_result(
            [], STANDING_RULES_ROWS + 1, (), (), "kb", snapshot.for_scope("kb"),
            clauses=clauses,
            allowed_parent_paths=parents, admitted_parent_paths=parents,
            released_parent_paths=parents if full_access else None,
            recall_checkpoint=snapshot.lexical_checkpoint("kb"), allow_delta=False, parents_first=True,
        )
    if result.readiness.status == lexstore.DEADLINE_STATUS:
        working_set.note_stopped(STAGE)
        return _block("unavailable", "budget", about=about), [], []
    if not result.readiness.complete:
        return _block("unavailable", "failed", about=about), [], []
    hits = list(result.value or ())
    page_dates = {hit.parent_path: hit.parent_updated for hit in hits}
    cut = shortlist is not None and len(page_dates) > shortlist.pages
    if shortlist is not None and cut:
        page_dates = _best_pages(hits, query, shortlist.pages)
    types = note_types.Basis(root)
    admission = session_units.admit(
        root, caller, set(page_dates), lambda page: not positions.framed_elsewhere(page, types),
        units=lambda unit: is_rule(registry, unit),
        keep_unproven=True, with_pairs=True, today=today,
    )
    supersession = CHECKED if admission.replacements == CHECKED else UNCHECKED
    order = {item.ref: index for index, item in enumerate(admission.items)}
    current = session_units.current(admission.items, admission.basis, today=today)
    # A predecessor may be of any category. When a rule replaced several, the earlier rule comes first.
    predecessors: dict[tuple[str, str], list[working_set.LaneItem]] = {}
    for path, successor, predecessor in sorted(admission.pairs, key=lambda pair: pair[2].ref not in order):
        predecessors.setdefault((path, successor), []).append(predecessor)
    # No rule, no read: a turn whose leads hold none costs the policy store nothing.
    page_bounds = {} if full_access or not current.items else egress.page_text_bounds(
        root, {item.path for item, _review_due in current.items}, purpose=caller.purpose,
    )
    wanted = set(working_set_runtime.content_stems(query))

    def line(item: working_set.LaneItem, _review_due: str | None, room: int | None) -> list[tuple[dict[str, Any], list, list]]:
        entry: dict[str, Any] = {"text": item.text}
        if item.updated:
            entry["date"] = item.updated
        entry.update(
            ref=item.ref, title=item.title, page_ref=leads[item.path],
            # The unit's own sentence only: every unit of a page would share its title's terms, and the tags and the
            # context after the sentence are served with it without being what the rule says.
            shares_turn_terms=bool(wanted & set(working_set_runtime.content_stems(item.sentence))),
        )
        bare = {**entry, "replaced": None}
        earlier, *others = predecessors.get((item.path, item.ref)) or (None,)
        if earlier is None or (room is not None and len(earlier.text) > room):
            return [(bare, [item], [])]
        replaced: dict[str, Any] = {"text": earlier.text}
        if earlier.updated:
            replaced["date"] = earlier.updated
        replaced["ref"] = earlier.ref
        if others:
            replaced["more"] = len(others)
        return [({**entry, "replaced": replaced}, [item, earlier], others), (bare, [item], [])]

    filled = positions.fill(
        positions.ranked(current.items, query, page_dates, order, with_title=False), line,
        limit=_limit(root), page_bounds=page_bounds, chars=chars,
    )
    served = bool(filled.items or filled.overflow_refs or filled.omitted)
    unproven = admission.replacements == session_units.REPLACEMENTS_UNPROVEN
    block = _block(
        "ready" if served else "empty", "replacement_unproven" if served and unproven else None,
        supersession=supersession, about=about,
    )
    block.update(items=filled.items, overflow_refs=filled.overflow_refs, omitted=filled.omitted)
    if len(hits) > STANDING_RULES_ROWS:
        block.update(state="partial", reason="truncated")
    elif shortlist is not None and cut and len(filled.items) + len(filled.overflow_refs) + filled.omitted < shortlist.rules:
        # Too few of the best pages' rules are in force, and a page left unread may hold one.
        block.update(state="partial", reason="shortlisted")
    return block, filled.served, filled.counted


def _best_pages(hits: Sequence[Any], query: str, most: int) -> dict[str, str]:
    """The dates of the `most` pages whose indexed units rank first for `query`, in the order that `positions.ranked` uses."""
    wanted = set(working_set_runtime.content_stems(query))
    ranked = sorted(hits, key=lambda hit: (
        -len(wanted & set(working_set_runtime.content_stems(hit.content))),
        positions.newest_first(working_set_currency.own_time(hit.context) or hit.parent_updated),
    ))
    best: dict[str, str] = {}
    for hit in ranked:
        if len(best) == most:
            break
        best.setdefault(hit.parent_path, hit.parent_updated)
    return best


def in_force(
    root: Path, caller: Any, leads: Mapping[str, str], *, query: str, snapshot: Any, today: date | None = None,
    shortlist: Shortlist | None = None,
) -> dict[str, Any]:
    """The rules in force on the pages `leads` maps (vault path to ref) that this caller may see, ranked for `query`.

    The block a recall serves for its turn, read for pages a save chose instead. It is pinned as `compile_block` pins its
    block, and the caller serves it only through `guard_block`, as terminal egress does a recall's. It raises what
    `_compile` raises; the recall's own entry (`compile_block`) is the one that turns a fault into a state. A `shortlist`
    opens only the pages whose rules rank first, for a caller that shows a few rules and cannot wait for every page. Only
    a reader from whom nothing is withheld may pass one: the cut ranks rules before each is decided.
    """
    slice_block: dict[str, Any] = (
        {"state": "ready", "items": [{"path": path, "ref": ref} for path, ref in leads.items()]}
        if leads else {"state": "empty"}
    )
    block, served, counted = _compile(
        root, caller, slice_block=slice_block, query=query, snapshot=snapshot, today=today or working_set_currency.owner_day(root), about=False,
        shortlist=shortlist,
    )
    positions.pin(root, caller, block, served, counted, name=NAME)
    return block


def _prose(block: Mapping[str, Any]) -> int:
    """The entries of `served` that are prose: each item and each predecessor it carries."""
    items = block.get("items", ())
    return len(items) + sum(1 for item in items if item.get("replaced"))


def _failed(pinned: Mapping[str, Any] | None) -> dict[str, Any]:
    """The block a guard failure serves: its framing about unknowns, and how far replacement was checked."""
    supersession = UNCHECKED if pinned is None else str(pinned.get("supersession") or UNCHECKED)
    return _block("unavailable", "guard", supersession=supersession, about=pinned is None or "about" in pinned)


def guard_block(root: Path, caller: Any, block: dict[str, Any]) -> dict[str, Any]:
    """Restore this invocation's block and decide its units, predecessors, refs and counts at terminal egress."""
    return positions.guard_block(root, caller, block, name=NAME, prose=_prose, empty=_failed)
