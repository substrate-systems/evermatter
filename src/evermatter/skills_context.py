"""The vault's skills and Records collections as turn-independent session context.

The block is the template stance set: compiled from the catalogue's narrowed read, admitted
before it is served, pinned for the invocation and decided again at terminal egress on the
same unit shape. It is sent once per conversation and again only when it changes. A catalogue that
fits lists every visible item whatever the turn is; an overflowing one keeps the same listing and names the turn's
unlisted items beside it, outside the generation.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    activation_conventions,
    capabilities,
    context_catalogue,
    request_budget,
    source_taxonomy,
    vault_skills,
    vocabulary_resolution,
    working_set,
    working_set_index,
)
from .governance import egress, principal

#: The block's state when its rows may not show a skill write yet: the listing is served, with `note` saying so.
BEHIND = "behind"


def _empty(state: str = "empty") -> dict[str, Any]:
    unknown = state == "unavailable"
    return {"state": state, "generation": None if unknown else "", "items": [], "omitted": None if unknown else 0}


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def _advice() -> str:
    """How to use the catalogue, naming the read tool as the serving surface spells it."""
    read = capabilities.active_call_text("read_memory", {"path": "<ref>"})
    return (
        "These are the owner's own skills and collections; "
        f"when one covers this turn, open it with {read} (a skill's result says how to follow it) "
        "and follow it within existing authority."
    )


def _behind_note() -> str:
    """Why a listing may miss a skill write, and how to read a skill's current text, as the serving surface spells it."""
    read = capabilities.active_call_text("read_memory", {"path": "<ref>"})
    return (
        "This list may be behind: a skill added, changed, moved or removed a moment ago may be missing or out of date "
        f"here. Open a skill with {read} to read its current text before following it."
    )


def _cut_note() -> str:
    """Why a listing that the deadline cut may miss items. It gives no count: one could name what a caller may not see."""
    search = capabilities.active_call_text("search_memory", {"query": "<name>"})
    return f"Time ran out while this list was read, so items may be missing here. Find one with {search}."


def behind_block() -> dict[str, Any]:
    """The block for a recall that can list no skills yet, such as on a cold start: no items, and the note."""
    block = _empty(BEHIND)
    block["note"] = _behind_note()
    return block


def _names_advice() -> str:
    """How to open an item that the catalogue names without a line, as the serving surface spells each call."""
    query = capabilities.active_call_text("record_memory", {"action": "query", "collection": "<name>"})
    find = capabilities.active_call_text("search_memory", {"query": "<name>"})
    return (
        "More of the owner's skills and collections, by name only; when one fits this turn, "
        f"open a collection with {query} and find a skill with {find}."
    )


def _fit_names(candidates: list[_Candidate], max_chars: int | None) -> tuple[dict[str, list[str]], list[_Candidate]]:
    """The names of `candidates` that fit `max_chars` as `vault_skills.names_text` writes them, by kind, in order.

    The length is kept running, so fitting is linear in the candidates: each kind's label, colon, space and closing
    full stop are paid once when its group opens, a space joins the groups, and each name pays its length plus the
    `; ` that joins it to the one before. A name that does not fit is skipped, and a shorter later one may still fit.
    """
    labels = dict(vault_skills.NAMES_GROUPS)
    names: dict[str, list[str]] = {}
    named: list[_Candidate] = []
    used = 0
    for candidate in candidates if max_chars else ():
        kind, name = candidate.item["kind"], " ".join(str(candidate.item["name"]).split())
        group = names.get(kind)
        cost = len(name) + (2 if group else len(labels[kind]) + 3 + (1 if names else 0))
        if used + cost > max_chars:
            continue
        names.setdefault(kind, []).append(name)
        named.append(candidate)
        used += cost
    return {kind: names[kind] for kind, _ in vault_skills.NAMES_GROUPS if kind in names}, named


def served_unit(item: Mapping[str, Any], path: str) -> dict[str, Any]:
    """The unit shape admission decides for one catalogue line, with its page path.

    A release-gated vault withholds a unit that names a page only by a bare memory ref, so
    compile and terminal egress both decide this exact shape.
    """
    line = working_set.LaneItem(
        role="", level="page", ref=item["ref"], path=path, title=item["name"],
        text=f"{item['name']}: {item['summary']}" if item.get("summary") else item["name"],
        lifecycle="", updated="", anchor=path,
    )
    return working_set._served_unit(line)  # noqa: SLF001 - exactly the existing unit admission shape


#: Units the owner's held verdicts keep: one entry per listed skill, a few hundred bytes each, so a few megabytes at most. A
#: vault with more skills than this decides the surplus live on each request, and the least recently used are dropped first.
_HELD_MAX = 4096
_HELD = egress.HeldVerdicts(_HELD_MAX, span="recall.working_set.skills")


@dataclass(frozen=True, slots=True)
class _Candidate:
    """One visible catalogue item: what is served, and the page it is read from."""

    item: dict[str, Any]
    path: str
    topics: tuple[str, ...]
    #: The catalogue's signature of the page the entry was read from: one input of a held release verdict.
    signature: str = ""
    #: The authored description that the summary was cut from. Egress reads it for a released bridge's page.
    uncut: str = ""
    #: The item with the longer summary that a skill of every recall has; None for every other item.
    always: dict[str, Any] | None = None

    def unit(self) -> dict[str, Any]:
        """The unit shape that admission and terminal egress decide for this item."""
        return {**served_unit(self.item, self.path), "uncut": self.uncut}


def _records_manifest_paths(root: Path) -> list[str]:
    """The manifest path of each Records collection, from the activation index's anchors.

    The index holds each Records manifest as an anchor of kind `collection`, cached on the sidecar's token, so this reads
    no directory. The catalogue also holds the vault's other collections, such as Planning, which this leaves out.
    """
    index = working_set_index.WorkingSetIndex(root)
    try:
        return [row.path for row in index.anchors() if row.kind == "collection" and row.path]
    finally:
        index.close()


def _visible(caller: Any, entries: Collection[Any], pending: Collection[str]) -> list[Any]:
    """The entries whose page is current in the catalogue and visible to the caller."""
    return [entry for entry in entries if entry.path and entry.path not in pending and caller.sees(entry.path)]


def _standing(catalogue: Any, entries: Sequence[Any]) -> tuple[list[Any], int]:
    """The collections as their manifests read now, and how many changed ones were not read again.

    The stored entries trail the vault until the background fold. A collection whose manifest is gone is in neither.
    """
    held = {entry.path: entry.source_signature for entry in entries}
    behind = context_catalogue.pages_behind(catalogue.vault_root, held)
    changed = [path for path, still in behind.items() if still]
    current, dropped = catalogue.read_again(changed[: working_set_index.READ_AGAIN_MAX]) if changed else ({}, frozenset())
    standing = [current.get(entry.path, entry) for entry in entries if entry.path not in behind or entry.path in current]
    return standing, len(set(changed) - current.keys() - dropped)


def live_skills(
    caller: Any, catalogue: Any, pending: Collection[str] | None = None, *,
    offer: Callable[[str], bool] = vault_skills.offered_to_model,
) -> list[Any]:
    """The catalogue's skill entries that are current, visible to the caller and offered, by name then path.

    `offer` decides by the skill's invocation mode (`vault_skills.mode`). The catalogue's own list offers what the model
    may invoke on its own; the MCP skills extension passes `vault_skills.served_to_client`, which also keeps an
    explicit-only skill, because the client enforces its keys itself. A disabled skill, by its keys or by a status
    class that is not live, is offered by neither. `pending` is the catalogue's pending paths when the caller already
    read them.
    """
    pending = set(catalogue.pending()) if pending is None else pending
    skills = [
        entry for entry in _visible(caller, catalogue.entries_by_id(catalogue.skill_ids()), pending)
        if offer(vault_skills.mode(entry.skill_mode, entry.lifecycle_class))
    ]
    return sorted(skills, key=lambda entry: (entry.skill, entry.path))


def skill_names(root: Path, caller: Any = None, catalogue: Any = None) -> frozenset[str] | None:
    """The names of the live skills `caller` can see (default: the bound request's view), or None when the catalogue
    cannot say yet.

    A category definition serves its `skill` only when the name is among these, so a name that no visible skill carries
    is never served as if it existed.
    """
    if not vault_skills.enabled():
        return frozenset()
    if caller is None:
        from .context_views import CallerView  # context_views imports this module

        caller = CallerView.current(root)
    own_catalogue = catalogue is None
    if own_catalogue:
        from .working_set_runtime import READY

        state, catalogue, _stale = context_catalogue.ensure(root)
        if catalogue is None:
            return None
        if state != READY:
            catalogue.close()
            return None
    try:
        return frozenset(entry.skill for entry in live_skills(caller, catalogue))
    finally:
        if own_catalogue:
            catalogue.close()


def _skill_item(entry: Any, summary_chars: int) -> dict[str, Any]:
    """A skill's listing item. Its `when_to_use` rides as `when`, cut to the summary's bound, because the summary is
    only the description's first sentence."""
    item = {
        "kind": vault_skills.KIND_SKILL, "name": entry.skill,
        "summary": vault_skills.summary(entry.description, summary_chars), "ref": entry.ref or entry.path,
    }
    if entry.skill_when:
        item["when"] = vault_skills.clip(entry.skill_when, summary_chars)
    return item


def _always_item(entry: Any) -> dict[str, Any]:
    """A marked skill's item of every recall, whose two texts share one bound."""
    left = ALWAYS_TEXT_CHARS - min(len(entry.skill_when), ALWAYS_TEXT_CHARS)
    item = _skill_item(entry, ALWAYS_TEXT_CHARS)
    return item | {"summary": vault_skills.summary(entry.description, max(left, ALWAYS_SUMMARY_CHARS))}


def _of_the_turn(root: Path, candidates: list[_Candidate], domains: Collection[str], reached: Collection[str]) -> list[_Candidate]:
    """The candidates of the touched domains, then those the turn reached; each tier keeps its order, and the rest are left out.

    An item's domains are what its own `topics` resolve to in the domain registry, as a profile page's are.
    """
    domains, reached = set(domains), set(reached)
    if not domains and not reached:
        return []
    taxonomy = source_taxonomy.load_taxonomy(root) if domains else None

    def tier(candidate: _Candidate) -> int:
        if taxonomy is not None:
            resolved = vocabulary_resolution.resolve_topics(taxonomy, vocabulary_resolution.declared_topics(candidate.topics)).resolved
            if domains.intersection(resolved):
                return 0
        return 1 if candidate.path in reached else 2

    tiers = [tier(candidate) for candidate in candidates]
    return [candidates[at] for at in sorted(range(len(candidates)), key=tiers.__getitem__) if tiers[at] < 2]


#: The room of the skills that the owner wants in every recall, and of the text of one among them: when to use it, then
#: its summary in what is left, `ALWAYS_SUMMARY_CHARS` at least. They take the room from what a turn found, so it holds two
#: or three skills. Further ones stand first in the listing.
ALWAYS_MAX_CHARS = 1200
ALWAYS_TEXT_CHARS = 400
ALWAYS_SUMMARY_CHARS = 80


def _always_advice() -> str:
    read = capabilities.active_call_text("read_memory", {"path": "<ref>"})
    return (
        "These skills are marked for use in every turn where one applies, without being asked. "
        f"Open it with {read} and follow it in that same turn, within existing authority."
    )


def _always_more() -> str:
    whole = capabilities.active_call_text("activate_context", {"turn": "<turn>", "response_detail": "full"})
    return f"More skills are marked than are shown here: {whole} lists the others first."


class Listing(NamedTuple):
    """A compiled listing that `finish` has not yet completed with the turn's items and recorded."""

    root: Path
    caller: Any
    block: dict[str, Any]
    served: list[dict[str, Any]]
    offered: list[str]
    unlisted: list[_Candidate]
    turn_chars: int


def compile_block(
    root: Path, caller: Any, *, native: Collection[str] = (), known_generation: str | None = None,
    catalogue: Any = None, domains: Collection[str] = (), reached: Collection[str] = (), behind: bool = False,
) -> dict[str, Any]:
    """The skills block in one call: `compile_listing`, then `finish` with the turn's domains and reached pages."""
    listing = compile_listing(
        root, caller, native=native, known_generation=known_generation, catalogue=catalogue, behind=behind,
    )
    return finish(listing, domains=domains, reached=reached)


def compile_listing(
    root: Path, caller: Any, *, native: Collection[str] = (), known_generation: str | None = None,
    catalogue: Any = None, behind: bool = False,
) -> Listing:
    """The visible skills and Records collections as session context. A page the caller cannot see changes no item, count or generation.

    The block's size and each summary's length are the vault's `budgets` in its activation conventions. Skills come
    first, then collections, each by name; whole items fit in that order, and `omitted` counts the visible items left out.
    The listing and its generation never read the turn, so a held catalogue stays `unchanged` on every later turn.
    When the catalogue overflows, `finish` adds `turn_items`, the unlisted items of the turn within
    `skills_turn_max_chars`: first those whose topics resolve to one of `domains` (the registered domains the turn touches, with their
    ancestors), then those on a page of `reached` (the paths the turn's task context reached). They sit outside the
    generation and are sent on every turn that has them, held catalogue or not.
    The skills that the owner marked with `always-show` come in `always` on every turn, held catalogue or not.
    With `behind`, the caller cannot confirm that the stored rows show every committed skill write: the block lists
    what they hold in state `behind`, with a `note` saying so, and is never `unchanged`, so a caller holds none of it.
    A listing that the request's deadline cut takes the same state.
    """
    conventions = activation_conventions.load_conventions(root).conventions
    max_chars = conventions.budget("skills_max_chars")
    summary_chars = conventions.budget("skill_summary_max_chars")
    turn_chars = conventions.budget("skills_turn_max_chars")
    names_chars = conventions.budget("skills_names_max_chars")
    own_catalogue = catalogue is None
    catalogue = catalogue or context_catalogue.ContextCatalogue(root)
    try:
        pending = set(catalogue.pending())
        # A skill page still owed to the catalogue (an upgrade's re-fold, a deferred or interrupted fold) is not in
        # the rows: listing the rest as `ready` would say that skill does not exist. A caller that may not see the page
        # is not told that one waits.
        behind = behind or any(vault_skills.names_skill_file(path) and caller.sees(path) for path in pending)
        skills = live_skills(caller, catalogue, pending)
        collections, unread = _standing(
            catalogue, _visible(caller, catalogue.entries_by_id(_records_manifest_paths(root)), pending)
        )
    finally:
        if own_catalogue:
            catalogue.close()

    def candidate_of(item: dict[str, Any], entry: Any, always: dict[str, Any] | None = None) -> _Candidate:
        # Egress reads the whole authored text that any served field is cut from, `when` included.
        authored = f"{entry.description} {entry.skill_when}" if item.get("when") else entry.description
        return _Candidate(item, entry.path, entry.topics, entry.source_signature, " ".join(authored.split()), always)

    # Marked skills first: those without room in `always` then keep a line in the list.
    skills.sort(key=lambda entry: entry.skill_mode != vault_skills.MODE_ALWAYS)
    # Native omission is the caller's own listing, so it follows the visibility test and counts nowhere.
    candidates = [
        candidate_of(_skill_item(entry, summary_chars), entry, _always_item(entry)
                     if entry.skill_mode == vault_skills.MODE_ALWAYS else None)
        for entry in skills if entry.skill not in native
    ] + [
        candidate_of(
            {
                "kind": vault_skills.KIND_COLLECTION, "name": entry.title,
                "summary": vault_skills.summary(entry.description, summary_chars), "ref": entry.ref or entry.path,
            },
            entry,
        )
        for entry in sorted(collections, key=lambda entry: (entry.title, entry.path))
    ]
    # The listing reads no turn data, so an owner's kept verdicts hold from one request to the next while every input
    # of them does (`egress.HeldVerdicts`). A restricted caller decides each unit live. Terminal egress (`guard_block`)
    # never opts in: the guard decides the served units afresh, and a Records manifest or a unit that links another
    # page is never held, because its verdict reads more than its own page.
    held = None if caller.restricted else egress.HeldUnits(_HELD, [c.signature for c in candidates])
    verdicts = egress.classify_units(root, [candidate.unit() for candidate in candidates], purpose=caller.purpose, held=held)
    # An undecided unit reads as refused, so a pass that the deadline cut may miss items. The clock alone says so, never
    # which units were refused: that would tell a restricted caller of a skill that it may not see.
    cut = request_budget.cut_at_deadline("working_set.skills")
    admitted = [candidate for candidate, verdict in zip(candidates, verdicts, strict=True) if verdict == egress.UNIT_KEPT]
    block = _empty()
    block["omitted"] = unread
    served: list[dict[str, Any]] = []
    listed: list[_Candidate] = []
    unlisted: list[_Candidate] = []
    used = always_used = 0
    always: list[_Candidate] = []
    more = False
    for candidate in admitted:
        if candidate.always is not None:
            cost = len(vault_skills.item_line(candidate.always)) + 1
            if always_used + cost <= ALWAYS_MAX_CHARS:
                always.append(replace(candidate, item=candidate.always))
                always_used += cost
                continue
            more = True
        cost = len(vault_skills.item_line(candidate.item)) + 1
        if used + cost > max_chars:
            block["omitted"] += 1
            unlisted.append(candidate)
            continue
        block["items"].append(candidate.item)
        listed.append(candidate)
        served.append(candidate.unit())
        used += cost
    # Each item left without a line is still named while its name fits, so the agent sees every collection and
    # skill it may choose from and decides itself; `omitted` then counts only the items not even named.
    names, named = _fit_names(unlisted, names_chars)
    block["omitted"] -= len(named)
    if named:
        block["names"] = names
    block["state"] = "ready" if block["items"] or named or always else "empty"
    # A change to a marked skill changes it too: the hook shows these with the list and not again while the client holds it.
    marked = {"always": [candidate.item for candidate in always]} if always else {}
    block["generation"] = _digest({"items": block["items"], "names": names, "omitted": block["omitted"], **marked})
    # What this generation offers, held before an unchanged block empties its items: the served-context record keeps
    # it once per generation, and an unchanged response is the first to see a generation that a release left unrecorded.
    offered = [c.item["ref"] for c in (*always, *listed, *named) if c.item["kind"] == vault_skills.KIND_SKILL]
    if behind or cut:
        block["state"] = BEHIND
        block["note"] = " ".join(note() for note, said in ((_behind_note, behind), (_cut_note, cut)) if said)
    if block["state"] == "ready" and known_generation == block["generation"]:
        # The caller holds exactly these items: repeat none of them, and keep the count they were chosen with.
        block.update(state="unchanged", items=[])
        block.pop("names", None)
        served = []
    elif block["items"] or named:
        block["advice"] = _advice()
        if named:
            block["names_advice"] = _names_advice()
        # Terminal egress decides the whole unit each name comes from, so a name never outlives its page's release.
        served.extend(candidate.unit() for candidate in named)
    if always:
        # On every turn, also for a caller that holds the list: the turn that needs such a
        # skill is often a late one.
        block["always"] = [candidate.item for candidate in always]
        block["always_advice"] = f"{_always_advice()} {_always_more()}" if more else _always_advice()
        served.extend(candidate.unit() for candidate in always)
    return Listing(root, caller, block, served, offered, unlisted, turn_chars)


def overflows(listing: Listing) -> bool:
    """Whether some visible item has no line, so the turn's domains and reached pages can name it in `turn_items`."""
    return bool(listing.unlisted and listing.turn_chars)


def finish(listing: Listing, *, domains: Collection[str] = (), reached: Collection[str] = ()) -> dict[str, Any]:
    """Complete `listing` with the turn's unlisted items and record what it serves. Call it once per listing."""
    block, served = listing.block, listing.served
    turn_items, turn_used = [], 0
    for candidate in _of_the_turn(listing.root, listing.unlisted, domains, reached) if overflows(listing) else ():
        cost = len(vault_skills.item_line(candidate.item)) + 1
        if turn_used + cost > listing.turn_chars:
            continue
        turn_items.append(candidate.item)
        served.append(candidate.unit())
        turn_used += cost
    if turn_items:
        block["turn_items"] = turn_items
    _pin(listing.root, listing.caller, block, served, listing.offered)
    return block


class _Pinned(NamedTuple):
    """What one invocation's compile served: the block, the units it delivered, and the skills it offered by reference."""

    block: dict[str, Any]
    served: list[dict[str, Any]]
    offered: list[str]


def _pin_key(root: Path, caller: Any, generation: Any, state: Any) -> tuple[Any, ...]:
    return ("skills", str(root), caller.binding, generation, state)


def _pin(root: Path, caller: Any, block: dict[str, Any], served: list[dict[str, Any]], offered: list[str]) -> None:
    held = principal.invocation_served()
    if held is not None:
        held[_pin_key(root, caller, block["generation"], block["state"])] = _Pinned(
            copy.deepcopy(block), copy.deepcopy(served), list(offered),
        )


def offered_refs(root: Path, caller: Any, block: Mapping[str, Any]) -> list[str] | None:
    """The references of the skills that `block`'s generation offered, listed or named; None without this invocation's pin."""
    held = principal.invocation_served()
    pinned = None if held is None else held.get(_pin_key(root, caller, block.get("generation"), block.get("state")))
    return None if pinned is None else list(pinned.offered)


def guard_block(root: Path, caller: Any, block: dict[str, Any]) -> dict[str, Any]:
    """Restore this invocation's block and decide its complete unit prose again at terminal egress."""
    held = principal.invocation_served()
    pinned = None if held is None else held.get(_pin_key(root, caller, block.get("generation"), block.get("state")))
    if pinned is None:
        return _empty("unavailable")
    block, served, _offered = pinned
    # The units carry the page path a release-gated vault needs for an identified page's memory ref.
    with egress.one_guard_pass(root):
        verdicts = egress.classify_units(root, copy.deepcopy(served), purpose=caller.purpose)
    if any(verdict != egress.UNIT_KEPT for verdict in verdicts):
        return _empty("unavailable")
    return copy.deepcopy(block)
