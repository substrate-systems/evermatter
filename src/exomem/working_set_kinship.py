"""Kinship in recall: an owner-marked role phrase ("my mother", "minu emal") names the owner's holders of that role.

A person page's `relationship` value is relative to the vault's owner (`relationship_roles`). The index stores that
value folded and nothing else; this module turns the registry's roles, the activation conventions' owner markers and
the index rows into one request-scoped lexicon that the resolver reads as extra names:

* a phrase names every entity that holds its role, so the lexicon maps each phrase to its holders;
* one holder is an entity whose name the turn spelled (`exact_alias`), several holders are each a weak lead
  (`rare_term`), because the role alone does not say which one was meant;
* the phrase joins names only: never an entity's name terms, vocabulary or term counts, so the bare word "mother"
  never counts towards lexical overlap, and the index's `spellings` (link and egress name matching) never see it.

Only the owner has these names. A reader other than the owner gets none, whatever pages it may see: "my" means the
owner. Nothing here reads a vault page.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from . import relationship_roles


class Reach(NamedTuple):
    """The role phrases one turn spelled, by the anchors that hold them."""

    #: anchor id -> the phrases whose role only this anchor holds
    sole: Mapping[str, frozenset[str]]
    #: anchor id -> the phrases whose role several anchors hold
    shared: Mapping[str, frozenset[str]]

    def __bool__(self) -> bool:
        return bool(self.sole or self.shared)


NO_REACH = Reach({}, {})


class Kinship:
    """The role phrases of one vault state, each with the anchors that hold its role."""

    __slots__ = ("_holders", "_words")

    def __init__(
        self, holders: Mapping[str, tuple[str, ...]], words: Mapping[str, tuple[str, ...]]
    ) -> None:
        #: phrase -> ids of the anchors holding the phrase's role
        self._holders = holders
        #: phrase -> the words of the role form itself, never the marker
        self._words = words

    def __bool__(self) -> bool:
        return bool(self._holders)

    def reach(self, turn_phrases: frozenset[str]) -> Reach:
        """The phrases of `turn_phrases` that name a role someone holds, grouped by holder."""
        sole: dict[str, set[str]] = {}
        shared: dict[str, set[str]] = {}
        for phrase in self._holders.keys() & turn_phrases:
            holders = self._holders[phrase]
            into = sole if len(holders) == 1 else shared
            for anchor_id in holders:
                into.setdefault(anchor_id, set()).add(phrase)
        return Reach(
            {anchor_id: frozenset(found) for anchor_id, found in sole.items()},
            {anchor_id: frozenset(found) for anchor_id, found in shared.items()},
        )

    def words(self, phrases: Iterable[str]) -> frozenset[str]:
        """The words of these phrases' role forms. A phrase's marker is not one of them."""
        return frozenset(word for phrase in phrases for word in self._words.get(phrase, ()))


def owner_gate() -> bool:
    """Is this request the vault owner's? A remote connector is the owner only when the deployment binds it."""
    from .governance import principal, raw_protection

    return raw_protection.is_owner(principal.effective_principal())


def digest(vault_root: Path) -> str:
    """What joins the packet cache key: the roles' identity for the owner, `none` for anyone else.

    A reader other than the owner never gets the lexicon, so its packets must not depend on the roles."""
    return relationship_roles.load(Path(vault_root)).digest if owner_gate() else "none"


_CACHE_LIMIT = 8
_CACHE: OrderedDict[tuple[str, str, tuple[str, ...], Any], Kinship] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def lexicon(
    vault_root: Path, rows: Sequence[Any], *, markers: Sequence[str], index_token: Any
) -> Kinship | None:
    """The request's lexicon over `rows` (every anchor of the index), or None when it adds no name.

    None for a reader other than the owner and when no entity holds a role. Cached on the roles' digest, the
    markers and the index token, so an overlay or conventions edit takes effect on the next request and a
    request builds nothing when none of them moved."""
    if not owner_gate():
        return None
    root = Path(vault_root)
    roles = relationship_roles.load(root)
    key = (str(root.absolute()), roles.digest, tuple(markers), index_token)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
    if cached is None:
        cached = _build(roles, rows, markers)
        with _CACHE_LOCK:
            _CACHE[key] = cached
            while len(_CACHE) > _CACHE_LIMIT:
                _CACHE.popitem(last=False)
    return cached or None


def _build(roles: relationship_roles.Roles, rows: Sequence[Any], markers: Sequence[str]) -> Kinship:
    held: dict[str, list[str]] = {}
    for row in rows:
        value = getattr(row, "relationship", "")
        role = roles.role_of(value) if value else None
        if role is not None:
            held.setdefault(role, []).append(row.anchor_id)
    table = relationship_roles.phrase_table(roles, markers)
    return Kinship(
        holders={phrase: tuple(held[named.role]) for phrase, named in table.items() if named.role in held},
        words={phrase: named.tokens for phrase, named in table.items() if named.role in held},
    )
