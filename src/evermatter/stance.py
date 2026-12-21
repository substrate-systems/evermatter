"""Bounded global units from live compiled pages, admitted before caching."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    activation,
    activation_conventions,
    context_catalogue,
    context_refs,
    note_types,
    session_units,
    vocabulary_resolution,
    working_set,
)
from .governance import egress, principal

# A resource bound, not vault vocabulary. The stance character cap is the vault's `budgets.stance_max_chars`.
CACHE_SIZE = 128
_CACHE: OrderedDict[tuple, tuple[date | None, _Compiled]] = OrderedDict()
_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class _Compiled:
    block: dict[str, Any]
    units: list[dict[str, Any]]
    omitted_refs: frozenset[str]
    prose_refs: frozenset[str]


def enabled() -> bool:
    return os.environ.get("EVERMATTER_ACTIVATION_STANCE", "on").strip().casefold() != "off"


def item_line(item: dict[str, Any]) -> str:
    marker = f" (review due {item['review_due']})" if item.get("review_due") else ""
    return f"- stance: {item['text']}{marker} [{item['ref']}]"


def overflow_line(item: dict[str, Any]) -> str:
    return f"- stance (more): {item['title']} [{item['ref']}]"


def chars(block: dict[str, Any]) -> int:
    lines = [item_line(item) for item in block.get("items", ())]
    lines.extend(overflow_line(item) for item in block.get("overflow_refs", ()))
    return len("\n".join(lines)) + (1 if lines else 0)


def _empty(state: str = "empty", *, reason: str | None = None) -> dict[str, Any]:
    unknown = state == "unavailable"
    block = {
        "state": state, "generation": None if unknown else "", "items": [], "overflow_refs": [],
        "omitted": None if unknown else 0, "expired": None if unknown else 0,
    }
    if reason:
        block["reason"] = reason
    return block


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def is_global_profile(page: Any, types: note_types.Basis) -> bool:
    """A page of a profile type that declares no topics: the global profile, which supplies stance as a marked page does."""
    return types.selects(activation.normalized_page_type(page.page_type), note_types.profile) and not (
        vocabulary_resolution.declared_topics(page.frontmatter.get("topics"))
    )


def takes_page(page: Any, types: note_types.Basis) -> bool:
    return page.frontmatter.get("stance") is True or is_global_profile(page, types)


def _catalogue_paths(root: Path, caller: Any, catalogue: Any) -> set[str]:
    own_catalogue = catalogue is None
    catalogue = catalogue or context_catalogue.ContextCatalogue(root)
    try:
        # The catalogue marks both kinds of page; a profile that names a topic is a domain's, not the stance's.
        paths = {
            entry.path for entry in catalogue.entries_by_id([*catalogue.stance_ids(), *catalogue.profile_ids()])
            if (entry.stance or not entry.topics) and entry.path
        }
        paths.difference_update(catalogue.pending(paths))
        return {path for path in paths if caller.sees(path)}
    finally:
        if own_catalogue:
            catalogue.close()


def compile_block(
    root: Path, caller: Any, max_chars: int | None = None, *, today: date | None = None, catalogue: Any = None,
    known_generation: str | None = None,
) -> dict[str, Any]:
    """Compile only admitted inputs; a hidden line changes no generation, count or expiry.

    The block's own bound is the vault's `budgets.stance_max_chars`; `max_chars` only tightens it.
    `known_generation` is the stance generation the caller holds: a block still at it repeats no line.
    A page marked `stance: true` and a profile page with no topics both supply it, under the same rules.
    """
    paths = _catalogue_paths(root, caller, catalogue)
    compiled = _compile(root, caller, max_chars, today=today or date.today(), paths=paths)
    block = copy.deepcopy(compiled.block)
    if block["state"] in ("ready", "partial") and known_generation and known_generation == block["generation"]:
        block.update(state="unchanged", items=[], overflow_refs=[])
    held = principal.invocation_served()
    if held is not None:
        held[_pin_key(root, caller, block)] = (copy.deepcopy(block), compiled)
    return block


def _compile(
    root: Path, caller: Any, max_chars: int | None, *, today: date, paths: set[str],
) -> _Compiled:
    types = note_types.Basis(root)
    admitted, basis = session_units.admit(
        root, caller, paths, lambda page: takes_page(page, types),
    )
    configured = activation_conventions.load_conventions(root).conventions.budget("stance_max_chars")
    bounds = [value for value in (configured, max_chars) if value is not None]
    # The shipped conventions file always sets the budget; the range's top only caps a broken install.
    limit = max(0, min(bounds) if bounds else activation_conventions.BUDGET_BOUNDS["stance_max_chars"][1])
    key = (str(root), caller.binding, _digest(session_units.identity(admitted)), tuple(item.title for item in admitted), limit)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None and (cached[0] is None or today < cached[0]) and (
            not caller.restricted or cached[1].block["state"] != "partial"
        ):
            _CACHE.move_to_end(key)
            return cached[1]
    block = _empty()
    now = session_units.current(admitted, basis, today=today)
    block["expired"] = now.expired
    used = 0
    omitted = []
    for item, review_due in now.items:
        line = {"ref": item.ref, "text": item.text}
        if item.categories:
            line["categories"] = list(item.categories)
        if review_due:
            line["review_due"] = review_due
        cost = len(item_line(line)) + 1
        if not item.text or used + cost > limit:
            omitted.append(item)
            continue
        block["items"].append(line)
        used += cost
    named_units = {}
    if omitted:
        bounds = egress.page_text_bounds(root, {item.path for item in omitted}, purpose=caller.purpose)
        nameable = [
            (item, {"ref": item.ref, "title": " ".join(item.title.split())})
            for item in omitted if bounds[item.path] is None
        ]
        named = [
            {**working_set._served_unit(item), "title": ref["title"]}  # noqa: SLF001 - decide the ref's title too
            for item, ref in nameable
        ]
        verdicts = egress.classify_units(root, named, purpose=caller.purpose, whole_pages=True)
        for (item, ref), unit, verdict in zip(nameable, named, verdicts, strict=True):
            cost = len(overflow_line(ref)) + 1
            if verdict != egress.UNIT_KEPT or used + cost > limit:
                continue
            block["overflow_refs"].append(ref)
            named_units[item.ref] = unit
            used += cost
        block["omitted"] = len(omitted) - len(named_units)
    if omitted:
        block.update(state="partial", reason="truncated")
    elif block["items"]:
        block["state"] = "ready"
    block["generation"] = _digest(block)
    counted_and_served = [item for item, _ in now.items] + now.expired_items
    compiled = _Compiled(
        block,
        # Terminal egress decides the admitted unit shape, path included, for prose, refs and counts.
        [named_units.get(item.ref) or working_set._served_unit(item) for item in counted_and_served],  # noqa: SLF001
        frozenset(item.ref for item in omitted if item.text),
        frozenset(line["ref"] for line in block["items"]),
    )
    with _LOCK:
        _CACHE[key] = (min(now.boundaries) if now.boundaries else None, compiled)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_SIZE:
            _CACHE.popitem(last=False)
    return compiled


def write_states(
    root: Path, caller: Any, catalogue: Any, *, today: date, required_path: str | None = None,
) -> dict[str, tuple[str, str]] | None:
    """Report units served or omitted for space. Return None if the required page is missing."""
    paths = _catalogue_paths(root, caller, catalogue)
    if required_path is not None and required_path not in paths:
        return None
    compiled = _compile(root, caller, None, today=today, paths=paths)
    states = {**dict.fromkeys(compiled.prose_refs, "every_turn"), **dict.fromkeys(compiled.omitted_refs, "over_bound")}
    return {context_refs.stored(unit["ref"]): (states[unit["ref"]], unit["text"])
            for unit in compiled.units if unit["ref"] in states}


def _pin_key(root: Path, caller: Any, block: dict[str, Any]) -> tuple[Any, ...]:
    return ("stance", str(root), caller.binding, block.get("generation"), block.get("state"))


def served_refs(root: Path, caller: Any, block: dict[str, Any]) -> frozenset[str]:
    """The prose this generation serves, including the lines a caller already holds."""
    held = principal.invocation_served()
    pinned = None if held is None else held.get(_pin_key(root, caller, block))
    return frozenset() if pinned is None else pinned[1].prose_refs


def guard_block(root: Path, caller: Any, block: dict[str, Any]) -> dict[str, Any]:
    """Restore this invocation's block and decide its complete unit prose at terminal egress."""
    held = principal.invocation_served()
    pinned = None if held is None else held.get(_pin_key(root, caller, block))
    if pinned is None:
        return _empty("unavailable")
    block, compiled = pinned
    # A bare {ref, text} line lacks the page path a release-gated vault needs for an identified page's unit refs.
    if any(verdict != egress.UNIT_KEPT for verdict in egress.classify_units(
        root, copy.deepcopy(compiled.units), purpose=caller.purpose, whole_pages=True,
    )):
        return _empty("unavailable", reason="guard")
    named_paths = {unit["provenance"]["path"] for unit in compiled.units if "title" in unit}
    if named_paths and any(bound is not None for bound in egress.page_text_bounds(root, named_paths, purpose=caller.purpose).values()):
        return _empty("unavailable", reason="guard")
    return copy.deepcopy(block)
