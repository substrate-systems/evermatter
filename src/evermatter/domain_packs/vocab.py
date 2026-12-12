"""Vocabulary parts: a pack only adds keys, through the registry's own save (design D2, D5; task 2.11).

A pack's ``upsert`` is a patch over the vault's entry. A key the vault lacks is added; a key whose patch changes
nothing is present already; a key whose patch would change the vault's entry is a collision, and the only
resolution is ``skip``, which keeps the vault's entry.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import vocabulary
from ..vocabulary import contract, registry
from . import canonical
from .errors import PackError
from .format import Part


@dataclass(slots=True)
class VocabularyState:
    registry: str
    #: Entries (key to the pack's raw upsert) that install would add, the keys the vault holds identically, and the
    #: keys the vault holds differently.
    adds: dict[str, Any] = field(default_factory=dict)
    present: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    collides: list[str] = field(default_factory=list)
    #: The overlay hash the classification read; the save is guarded by it.
    expected_hash: str = ""


def classify(root: Path, part: Part, *, skipped: bool = False, confirmed: Collection[str] | None = None,
             previous: Collection[str] = ()) -> VocabularyState:
    """Which of the part's keys install adds, finds present, or finds colliding, and the registry with the additions."""
    spec = _spec(part)
    snapshot = registry.load(spec, Path(root))
    state = VocabularyState(registry=spec.name, expected_hash=snapshot.content_hash)
    held: dict[str, Any] = {}
    for key, raw in part.entries.items():
        if confirmed is not None and key not in confirmed:
            continue
        if snapshot.entries.get(key) is None:
            if key in previous:
                state.deleted.append(key)
            else:
                state.adds[key] = raw
        else:
            held[key] = raw
    same = _already_hold(spec, snapshot, held, part)
    state.present = [key for key in held if key in same]
    state.collides = [key for key in held if key not in same]
    if skipped:
        # A skipped part leaves every key to the vault's own entry.
        state.adds = {}
    if state.adds:
        verdict = contract.propose(Path(root), spec, {"upsert": state.adds})
        if verdict.get("valid") is not True:
            findings = verdict.get("findings") or [verdict]
            first = findings[0]
            raise _invalid(part, str(first.get("detail") or first.get("reason") or first))
    return state


def proposed_view(root: Path, spec: registry.RegistrySpec, adds: dict[str, Any]) -> Any:
    """The registry as a whole after this plan's additions."""
    snapshot = registry.load(spec, root)
    document, _touched, _reverted = registry.apply_delta(spec, snapshot, {"upsert": adds})
    return spec.adapter.parse_document(document)


def _already_hold(spec, snapshot, held: dict[str, Any], part: Part) -> set[str]:
    """The keys of ``held`` for which upserting the pack's entry over the vault's changes nothing.

    One delta for every held key, because each apply re-parses the whole overlay: a delta per key costs the square of the key count.
    """
    if not held:
        return set()
    try:
        document, _touched, _reverted = registry.apply_delta(spec, snapshot, {"upsert": held})
    except registry.RegistryError as error:
        # The registry refuses an in-place change by an IMMUTABLE_* code. It also refuses a list written in another order
        # than the loaded entry keeps, so the refusal alone cannot tell a collision from the same entry; compare instead.
        if not str(error).startswith("IMMUTABLE_"):
            raise _invalid(part, str(error)) from error
        return {key for key, raw in held.items() if _same_entry(snapshot.entries[key], raw)}
    after = spec.adapter.entries(spec.adapter.parse_document(document))
    return {key for key in held if canonical.vocabulary_entry(after[key]) == canonical.vocabulary_entry(snapshot.entries[key])}


def _same_entry(before, raw: Any) -> bool:
    """Whether every field the pack writes equals the vault's entry; a list compares as a set."""
    def same(held: Any, wanted: Any) -> bool:
        if isinstance(wanted, (list, tuple)) and isinstance(held, (list, tuple, set, frozenset)):
            return sorted(map(str, held)) == sorted(map(str, wanted))
        return held == wanted

    for name, wanted in raw.items():
        if name == "attributes":
            if not all(same(before.attributes.get(attribute), value) for attribute, value in wanted.items()):
                return False
        elif name == "aliases":
            if not set(map(str, wanted)) <= set(before.aliases):
                return False
        elif not same(getattr(before, name, None), wanted):
            return False
    return True


def apply(root: Path, part: Part, state: VocabularyState, *, why: str) -> dict[str, Any]:
    """Add the keys that ``classify`` found absent, through the registry save; the registry's history names ``why``."""
    if not state.adds:
        return {"registry": state.registry, "added": []}
    spec = _spec(part)
    result = contract.save(Path(root), spec, delta={"upsert": state.adds}, expected_hash=state.expected_hash, why=why)
    if result.get("valid") is not True or not result.get("saved"):
        findings = result.get("findings") or [result]
        raise _invalid(part, str(findings[0].get("detail") or findings[0]))
    return {"registry": state.registry, "added": sorted(state.adds)}


def entry_hashes(root: Path, part: Part, keys: list[str]) -> dict[str, str]:
    """The canonical hash of each named key as the vault now holds it."""
    snapshot = registry.load(_spec(part), Path(root))
    return {key: canonical.vocabulary_entry(snapshot.entries[key]) for key in keys if key in snapshot.entries}


def _spec(part: Part):
    try:
        return vocabulary.registry_spec(str(part.registry))
    except registry.RegistryError as error:
        raise PackError("PACK_VOCABULARY_INVALID", f"vocabulary part {part.id!r} names the registry {part.registry!r}, which does not exist.",
                        "Name one of the vault's registries, such as relations.", part=part.id) from error


def _invalid(part: Part, detail: str) -> PackError:
    return PackError("PACK_VOCABULARY_INVALID", f"vocabulary part {part.id!r} is refused by the {part.registry} registry: {detail}",
                     "Correct the entry in the part's file so the registry accepts it.", part=part.id)
