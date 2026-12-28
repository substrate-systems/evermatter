"""The whole profile of a product in a connector recall (OpenSpec show-the-whole-profile-through-the-connector).

An assistant with only the connector learns the person's goals from its recalls alone, where every other client gets
them at the start of its session. So a connector recall of the default size or more, in full detail too, serves its
profiles with a budget of its own. In a compact one they stand beside the caller's `max_chars`, and last in the text that
is sent: a client that cuts a long reply then loses the names of the profiles without room, then the end of the profiles,
and nothing else.

All of this is for a caller with unrestricted access (`unrestricted`). A caller from whom a page or a line may be
withheld gets the ordinary recall: the same choice of profiles, budgets and fit as on every other surface.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: The vault setting that takes the place of each smaller budget of the profiles while one is served whole.
SETTING = "connector_profiles_max_chars"
BLOCK = "domain_profiles"
#: The most characters of JSON that the names of the skills without a description take in such a recall.
SKILL_NAMES_CHARS = 600
#: The most profiles without room that a compact connector recall names. `omitted_more` counts the further ones.
NAMED_MOST = 3

_COMPACT: ContextVar[bool] = ContextVar("evermatter_connector_compact_recall", default=False)
_WHOLE: ContextVar[bool] = ContextVar("evermatter_connector_profiles", default=False)


def asked(arguments: Mapping[str, Any]) -> bool:
    """Whether a connector recall with these arguments leaves room for whole profiles: one of the default size or more."""
    from . import working_set

    return working_set.clamp_budget(arguments.get("max_chars")) >= working_set.DEFAULT_BUDGET_CHARS


def unrestricted(root: Path | None) -> bool:
    """Whether nothing can be withheld from the bound caller (`egress.caller_restricted`).

    Asked once, where the connector's seam opens `scope`, so the compile and the fit of one recall hold one answer.
    An answer that cannot be read counts as restricted: that caller gets the ordinary recall, which every caller had.
    """
    from .governance import egress

    if root is None:
        return False
    try:
        return not egress.caller_restricted(root)
    except Exception:  # noqa: BLE001 - the recall itself words an access state that cannot be read
        log.debug("connector profiles: access not read", exc_info=True)
        return False


@contextmanager
def scope(*, compact: bool, whole: bool) -> Iterator[None]:
    """Whether this call is a compact connector recall, and whether it is one of any detail that serves whole profiles.

    Both are False for a caller with restricted access, whatever it asked for.
    """
    tokens = _COMPACT.set(compact), _WHOLE.set(whole)
    try:
        yield
    finally:
        _COMPACT.reset(tokens[0])
        _WHOLE.reset(tokens[1])


def whole() -> bool:
    """Whether this call serves whole profiles. Only the connector's seam says so: a REST call has the same arguments."""
    return _WHOLE.get()


def forms(budget: Callable[[str], int | float | None]) -> tuple[tuple[int, int], ...]:
    """The forms in which this call may serve a profile, the fullest first, by the vault's own settings.

    A form is the characters of one profile and of all profiles together. A profile that has no room whole gets the
    ordinary budgets, as in every other call. A budget of 0 switches the profiles off for every caller. Otherwise the
    larger number holds, so the connector's setting never lowers what the owner set.
    """
    each, total = (max(0, int(budget(name) or 0)) for name in ("domain_profile_max_chars", "profiles_max_chars"))
    larger = int(budget(SETTING) or 0) if whole() and each and total else 0
    return tuple(dict.fromkeys(((max(each, larger), max(total, larger)), (each, total))))


def named_most() -> int | None:
    """How many profiles without room this call names, or None for a call that names each."""
    return NAMED_MOST if _COMPACT.get() else None


def ends_with_profiles(reply: Mapping[str, Any]) -> bool:
    return next(reversed(reply), None) == BLOCK


def with_field(reply: Mapping[str, Any], name: str, value: Any) -> dict[str, Any]:
    """`reply` with a field that is added after the fit: before the profiles where those stand last, else at the end."""
    if not ends_with_profiles(reply):
        return {**reply, name: value}
    return {**{key: held for key, held in reply.items() if key != BLOCK}, name: value, BLOCK: reply[BLOCK]}


def last(reply: Mapping[str, Any], packet: Mapping[str, Any]) -> dict[str, Any]:
    """The short `reply` of the released `packet` with its profiles last.

    Each says before its lines how many it shows and how many it lacks, so that a cut is seen wherever it falls. The
    profiles without room stand after every line: a client that cuts the reply loses their names before a goal.
    """
    if BLOCK not in reply:
        return dict(reply)
    block = reply[BLOCK]
    missing = {entry["domain"]: entry.get("omitted") for entry in packet[BLOCK].get("profiles") or ()}
    profiles = []
    for entry in block.get("profiles") or ():
        shown = {key: value for key, value in entry.items() if key != "lines"}
        if entry.get("lines"):
            shown["lines_shown"] = len(entry["lines"])
        if missing.get(entry["domain"]):
            shown["omitted"] = missing[entry["domain"]]
        profiles.append(shown | {key: entry[key] for key in ("lines",) if key in entry})
    after = {key: block[key] for key in ("omitted", "omitted_more") if key in block}
    ordered = {key: value for key, value in block.items() if key != "profiles" and key not in after}
    ordered |= {"profiles": profiles} | after
    return {key: value for key, value in reply.items() if key != BLOCK} | {BLOCK: ordered}


def skill_names(block: Mapping[str, Any], shown: Iterable[Mapping[str, Any]], most: int) -> list[str]:
    """The skills that the packet's `block` lists or names and that are not among the `shown` items, within `most`
    characters."""
    from .vault_skills import KIND_SKILL

    listed = [item["name"] for item in block.get("items") or () if item.get("kind") == KIND_SKILL]
    listed += (block.get("names") or {}).get(KIND_SKILL) or ()
    taken = {item.get("name") for item in shown if item.get("kind") == KIND_SKILL}
    names: list[str] = []
    used = len(json.dumps({KIND_SKILL: []}))
    for name in dict.fromkeys(listed):
        cost = len(json.dumps(name, ensure_ascii=False)) + len(", ")
        if name not in taken and used + cost <= most:
            names.append(name)
            used += cost
    return names


def names_open() -> str:
    """The sentence that tells how to open a skill of which the reply holds the name alone."""
    from . import capabilities

    return f"{capabilities.active_call_text('read_memory', {'path': '<name>'})} opens a skill by its name."


def beside(reply: Mapping[str, Any], *, names: bool) -> dict[str, Any]:
    """What of such a `reply` counts in the caller's size: all but the profiles, and all that the fit added for names.

    Those are the names and the sentence that opens one, and the whole block where it holds nothing else. If any of
    that counted, a short reply would give up a page that the turn reached for the names of skills it did not ask for.
    """
    counted = {key: value for key, value in reply.items() if key != BLOCK}
    skills = counted.get("skills")
    if not names or not skills or "names" not in skills:
        return counted
    if "turn_items" not in skills:
        del counted["skills"]
        return counted
    bare = {key: value for key, value in skills.items() if key not in ("names", "note")}
    if note := str(skills.get("note") or "").removesuffix(names_open()).rstrip():
        bare["note"] = note
    return counted | {"skills": bare}
