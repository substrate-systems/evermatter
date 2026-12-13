"""The registers of the domains whose profiles a maps response serves, as session context.

A register lists the vocabulary keys tied to one domain or to its ancestors (`vocabulary_topics.registers`). It
follows the three rules of the domain profiles block. It has its own bound, the vault's
`budgets.domain_registers_max_chars`, outside the request's `max_chars`. The continuity token carries each register's
generation, so a register the caller holds is `unchanged` and spends nothing. The start-of-turn hook renders it beside
its render ceiling.

The block reads registry data only, in one `registers` read per response. It is compiled from the profiles block that
terminal egress released, so a register follows only a profile that the response still serves.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import activation_conventions, vocabulary_topics

#: The most keys one register lists; the rest are counted in `keys_omitted`. A size bound, not vocabulary.
MAX_KEYS = 8
DISPLAY_HEADER = "- registers: the vocabulary keys tied to this turn's domains; prefer them when you write about these domains."
STALE_NOTICE = " Previously served keys in omitted registers may be stale. Inspect them before reuse."


def _empty(state: str = "empty") -> dict[str, Any]:
    """A block with no register. `omitted` lists the registers that did not fit; an unavailable block cannot say."""
    return {"state": state, "registers": [], "omitted": None if state == "unavailable" else []}


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def register_line(label: str, keys: Iterable[object], omitted: object) -> str:
    """Render a register on one line, grouping its keys by registry."""
    groups: dict[str, list[str]] = {}
    for item in keys:
        if isinstance(item, Mapping) and item.get("registry") and item.get("key"):
            groups.setdefault(str(item["registry"]), []).append(str(item["key"]))
    body = "; ".join(f"{name}: {', '.join(found)}" for name, found in groups.items()) or "empty"
    more = f" (+{omitted} more)" if type(omitted) is int and omitted > 0 else ""
    return " ".join(f"- register {label}: {body}{more}".split())


def unavailable() -> dict[str, Any]:
    return _empty("unavailable")


def compile_block(
    root: Path, profiles: Mapping[str, Any] | None, *, known_generations: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """One register for each domain whose profile `profiles` serves, `ready` or `unchanged`, in the profiles' order.

    A register lists up to `MAX_KEYS` tied keys, ordered by registry then key, and counts the rest in
    `keys_omitted`. Registers fit whole within the vault's `budgets.domain_registers_max_chars`. A register that
    does not fit is listed in `omitted` by domain and label, and no later register passes over it. A register the
    caller holds at its current generation is `unchanged`, with no keys, and spends nothing. A new empty register
    costs nothing. An empty replacement clears the earlier register. When the profiles are unknown, so are the registers.

    The admission of every registry read here follows the bound principal, so the caller binds the request's
    purpose first.
    """
    if not isinstance(profiles, Mapping) or profiles.get("state") == "unavailable":
        return unavailable()
    served: dict[str, str] = {}
    for entry in profiles.get("profiles") or ():
        # nosemgrep: ep-word-membership -- the closed states of a served profile entry, which the profiles block declares.
        if isinstance(entry, Mapping) and entry.get("state") in ("ready", "unchanged") and isinstance(entry.get("domain"), str):
            served.setdefault(entry["domain"], str(entry.get("label") or entry["domain"]))
    if not served:
        return _empty()
    known = known_generations or {}
    conventions = activation_conventions.load_conventions(root).conventions
    budget = "domain_registers_max_chars"
    _, hook_cap = activation_conventions.BUDGET_BOUNDS[budget]
    # Leave room for the framing line even when a vault uses the full hook allowance.
    total = min(conventions.budget(budget) or 0, hook_cap - len(DISPLAY_HEADER + STALE_NOTICE))
    # A maps response names no page, so it reads the public instance, as its domain registry does.
    found = vocabulary_topics.registers(root, list(served))
    if any(not register.available for register in found.values()):
        return unavailable()
    block = _empty()
    used = 0
    stopped = False
    for domain, label in served.items():
        ties = found[domain].ties if domain in found else ()
        keys = [{"registry": tie.registry, "key": tie.key} for tie in ties[:MAX_KEYS]]
        entry: dict[str, Any] = {
            "domain": domain, "label": label, "generation": "", "state": "ready", "keys": keys,
            "keys_omitted": max(0, len(ties) - MAX_KEYS),
        }
        entry["generation"] = _digest(entry)
        if entry["generation"] == known.get(domain):
            block["registers"].append({**entry, "state": "unchanged", "keys": []})
            continue
        if not keys and domain in known:
            entry["cleared"] = True
        cost = len(register_line(label, keys, entry["keys_omitted"])) + 1 if keys or entry.get("cleared") else 0
        if cost and (stopped or used + cost > total):
            stopped = True
            omitted = {"domain": domain, "label": label}
            if domain in known:
                omitted["stale"] = True
            block["omitted"].append(omitted)
            continue
        block["registers"].append(entry)
        used += cost
    block["state"] = "ready" if block["registers"] or block["omitted"] else "empty"
    return block
