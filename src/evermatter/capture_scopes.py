"""What the agent may save unasked, narrowed to the subject of the save.

The vault-wide value (`envelope.active()["proactive_capture"]`) says how freely the agent saves. A
domain entry may carry a lower value of its own (`attributes.proactive_capture`), which only ever
lowers the vault-wide one: a subject the owner wants kept quiet stays quiet, and no value here raises
anything. One resolver answers for every server path that decides capture authority for a subject.

A page's value is the lowest of the vault-wide value and the values along each of its domains' chains. A
page's domains are the page-domain rule's (`vocabulary_topics.page_domains`: its topics, and each of its
projects' declared and carried domains). A domain's chain is the domain, its replacement when it is
deprecated, and every ancestor of either. A deprecated entry keeps the owner's value: it applies to pages
still tagged with it and flows to the entry that replaced it. A subject under a quieter parent is as quiet
as the parent; no child overrides upward. A row or plan item has no domains and takes the vault-wide value.

A registry overlay that cannot be read counts as unreadable, not as empty: the resolver then answers
`advisory` (ask first), because an owner value may be hidden in the part it could not read.

The resolver reads at owner level: a capture value is the owner's setting, and a caller that cannot read
the project registry must not get a higher value than the owner set. It reads only the cached registry
snapshots that a save already holds, never the vault.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import envelope

log = logging.getLogger(__name__)

#: The most characters the activation block spends on the lowered domains.
BLOCK_MAX_CHARS = 600

#: The most domains one save reply names as lowering a page's value.
MAX_NAMED_DOMAINS = 5

#: The most characters the save line's `say` takes. The producer holds this bound; the terminal imports it.
SAY_MAX_CHARS = 400

#: One short phrase per value below the top of the closed `envelope.RANGES["proactive_capture"]` range;
#: `silent` is the top and never lowers anything. Keyed on that closed range, not on vocabulary.
PHRASE = {"advisory": "ask first", "off": "save only when asked"}  # nosemgrep: ep-word-dict -- closed envelope disposition range.

#: Opens the activation block: a lowered subject beats every general keep-unasked rule the agent also holds.
BLOCK_LEAD = (
    "These outrank the capture policy and every keep-unasked rule, for each subject named and the subjects under it."
)

#: Served in place of the block when the owner's registry cannot be read, so no value is silently dropped.
UNREADABLE_BLOCK = (
    "The owner's saving settings for some subjects could not be read. Ask before saving anything unasked until they can."
)

#: Ends the save line: the person may not have asked for this save, so they hear of it and can undo it.
SAVE_NEXT_STEP = "If the person did not ask for this save, tell them you made it and offer to undo it."

#: How the owner's value on a domain stands.
IN_FORCE = "in_force"
#: The value is above the vault-wide one, so it lowers nothing.
RAISES = "raises"
#: A lower value on the domain's chain decides instead; `DomainValue.lowered_by` names the domain holding it.
OVERRIDDEN = "overridden"
#: The overlay holds a value on a key the registry no longer resolves.
UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class DomainValue:
    """One domain's own saving value and whether it is in force."""

    key: str
    value: str
    state: str
    #: The entry is deprecated; its value still applies, and flows to `replaced_by` when it has one.
    deprecated: bool = False
    replaced_by: str | None = None
    lowered_by: str | None = None


def rank(value: str) -> int:
    """Order of a value in its closed range, lowest (saves least) first."""
    return envelope.RANGES["proactive_capture"].index(value)


def lowest(*values: str) -> str:
    """The lowest of values of the closed range."""
    return min(values, key=rank)


def vault_wide() -> str:
    """The vault-wide value this request is under."""
    return envelope.active()["proactive_capture"]


def _taxonomy(vault_root: Path) -> Any:
    from . import source_taxonomy

    return source_taxonomy.load_taxonomy(vault_root)


def _unreadable(wide: str) -> str:
    # A registry that cannot be read must not hand back a value the owner may have lowered: ask first.
    return lowest(wide, "advisory")


def _successor(taxonomy: Any, key: str) -> str | None:
    """The active key a deprecated key's replacement chain ends on, or None when it ends nowhere."""
    resolution = taxonomy.resolve_domain_for_write(key)
    return None if resolution.status == "unregistered" else resolution.key


def _values(taxonomy: Any) -> dict[str, str]:
    """Each key's own lowest value: its own, deprecated or not, and every deprecated predecessor's that flows to it."""
    found: dict[str, str] = {}
    for key, definition in taxonomy.domains.items():
        value = definition.proactive_capture
        if not value:
            continue
        targets = [key]
        if definition.status == "deprecated" and (successor := _successor(taxonomy, key)) is not None:
            targets.append(successor)
        for target in targets:
            found[target] = lowest(found.get(target, value), value)
    return found


def _holder(taxonomy: Any, values: Mapping[str, str], raw: str) -> tuple[str, str] | None:
    """The lowest value on a domain's chain and the key that holds it, or None when nothing on the chain has one.

    The chain is the domain, its replacement when it is deprecated, and every ancestor of either. Of equal
    values the farthest key holds it, so a child that repeats its parent's value names the parent.
    """
    from . import source_taxonomy

    try:
        resolution = taxonomy.resolve_domain(raw)
    except source_taxonomy.TaxonomyError:
        return None
    if resolution.status == "unregistered":
        return None
    starts = [resolution.key]
    if resolution.status == "deprecated" and (successor := _successor(taxonomy, resolution.key)) is not None:
        starts.append(successor)
    best: tuple[str, str] | None = None
    for start in starts:
        for candidate in (start, *taxonomy.domain_ancestors(start)):
            value = values.get(candidate)
            if value is not None and (best is None or rank(value) <= rank(best[0])):
                best = (value, candidate)
    return best


def _value(vault_root: Path, domains: Callable[[], Iterable[str]]) -> str:
    """The lowest of the vault-wide value and the values on the chains of `domains()`; advisory when the registry is unreadable."""
    wide = vault_wide()
    try:
        taxonomy = _taxonomy(Path(vault_root))
        values = _values(taxonomy) if taxonomy.readable else None
        if values is not None and not values:
            return wide
        named = tuple(domains())
        if not named:
            return wide
        if values is None:
            return _unreadable(wide)
        return lowest(wide, *(found[0] for raw in named if (found := _holder(taxonomy, values, raw))))
    except Exception:  # noqa: BLE001 - a read that fails lowers, never raises, a save's advice
        log.debug("capture scopes unreadable (non-fatal)", exc_info=True)
        return _unreadable(wide)


def value_for(vault_root: Path, domains: Iterable[str]) -> str:
    """The capture value for a set of domain keys: the lowest of the vault-wide value and theirs."""
    return _value(vault_root, lambda: domains)


def value_for_page(vault_root: Path, frontmatter: Mapping[str, Any]) -> str:
    """The capture value for a page, through its domains."""
    return _value(vault_root, lambda: domains_of_page(Path(vault_root), frontmatter))


def _owner_project_topics(vault_root: Path) -> tuple[Mapping[str, tuple[str, ...]], Mapping[str, tuple[str, ...]]]:
    """Each project's declared and carried domains, read without the caller's admission (see the module doc)."""
    from . import project_keys, topic_carriers
    from .vocabulary import registry

    declared = project_keys.load_project_domains(vault_root, max_bytes=registry.MAX_OVERLAY_BYTES)
    carried = {item.match: item.topics for item in topic_carriers.load(vault_root).of_kind(topic_carriers.KIND_PROJECT)}
    return declared, carried


def domains_of_page(vault_root: Path, frontmatter: Mapping[str, Any]) -> tuple[str, ...]:
    """A page's domains by the one page-domain rule, with the project data read at owner level."""
    from . import vocabulary_topics

    return vocabulary_topics.page_domains(frontmatter, lambda: _owner_project_topics(Path(vault_root)))


def context_domains(vault_root: Path, context: Mapping[str, Any]) -> tuple[str, ...]:
    """The domains a workflow context names: its domain, and its project's declared and carried domains.

    `context` is a workflow contract's normalized context: each of `project`, `domain` and `activity` is a
    `(state, value)` pair, and only a `known` value names anything.
    """
    def known(name: str) -> str | None:
        state, value = context.get(name) or ("unknown", None)
        return value if state == "known" else None

    found: list[str] = []
    if (domain := known("domain")) is not None:
        found.append(domain)
    if (project := known("project")) is not None:
        declared, carried = _owner_project_topics(Path(vault_root))
        found.extend((*declared.get(project, ()), *carried.get(project, ())))
    return tuple(dict.fromkeys(found))


def cap_effective_capture(vault_root: Path, context: Mapping[str, Any], effective: dict[str, Any]) -> dict[str, Any]:
    """A workflow contract's effective capture, with proactive capture permitted only where the resolved value is silent.

    The level's own gate ignores the owner's vault-wide setting, so an `advisory` or `off` vault would
    report proactive capture as permitted here. The resolved value, the vault-wide one lowered by the
    context's domains, is the ceiling.
    """
    try:
        resolved = value_for(vault_root, context_domains(vault_root, context))
    except Exception:  # noqa: BLE001 - a value that cannot be read withholds, as the resolver does
        log.debug("capture scopes unreadable (non-fatal)", exc_info=True)
        resolved = _unreadable(vault_wide())
    if resolved == envelope.RANGES["proactive_capture"][-1]:
        return effective
    return {
        kind: {**rule, "proactive_permitted": False, "proactive_requires": []}
        for kind, rule in effective.items()
    }


def _save_say(value: str, named: list[str], more: int, *, unreadable: bool = False) -> str:
    if unreadable:
        lead = "The owner's saving settings could not be read"
    elif named:
        lead = f"The owner's setting for {', '.join(named)}{f' and {more} more' if more else ''} lowers saving here"
    else:
        lead = "A lowered saving setting applies to this page"
    return f"{lead}: {PHRASE[value]}. {SAVE_NEXT_STEP}"


def _bounded_line(value: str, named: list[str], *, unreadable: bool = False) -> dict[str, Any]:
    """The save line naming as many of `named` as `SAY_MAX_CHARS` and `MAX_NAMED_DOMAINS` allow."""
    for count in range(min(len(named), MAX_NAMED_DOMAINS), -1, -1):
        say = _save_say(value, named[:count], len(named) - count, unreadable=unreadable)
        if len(say) <= SAY_MAX_CHARS:
            return {"value": value, "domains": named[:count], "say": say}
    raise AssertionError("the neutral save line is shorter than its bound")  # pragma: no cover


def diagnostic(vault_root: Path, frontmatter: Mapping[str, Any]) -> dict[str, Any] | None:
    """The one diagnostics line for a committed page whose value is below the vault-wide one, or None.

    It names each domain that holds a lowering value, as far as the caller's view admits it: the domain
    registry for a page's own topic, plus the project registry for a project's declared domain, or the topic
    carriers for a carried one. Without that, it says only that a lowered setting applies. A registry that
    could not be read says so. It never changes the save.
    """
    wide = vault_wide()
    taxonomy = _taxonomy(Path(vault_root))
    if not taxonomy.readable:
        value = _unreadable(wide)
        return None if value == wide else _bounded_line(value, [], unreadable=True)
    values = _values(taxonomy)
    if not values:
        return None
    from . import context_views, vocabulary_topics

    origins = vocabulary_topics.page_domain_origins(frontmatter, lambda: _owner_project_topics(Path(vault_root)))
    holders: dict[str, tuple[str, set[str]]] = {}  # the key that holds the value -> (value, where the page got it)
    for domain, origin in origins.items():
        found = _holder(taxonomy, values, domain)
        if found is not None and rank(found[0]) < rank(wide):
            holders.setdefault(found[1], (found[0], set()))[1].add(origin)
    if not holders:
        return None
    value = lowest(*(item[0] for item in holders.values()))
    caller = context_views.CallerView.current(Path(vault_root))
    admitted_by_origin = {
        vocabulary_topics.FROM_TOPIC: caller.domains_admitted,
        vocabulary_topics.FROM_DECLARED: caller.domains_admitted and caller.projects_admitted,
        vocabulary_topics.FROM_CARRIER: caller.domains_admitted and caller.carriers_admitted,
    }
    admitted = [key for key, (_value, found_in) in holders.items() if any(admitted_by_origin[o] for o in found_in)]
    return _bounded_line(value, admitted)


def domain_values(vault_root: Path, *, with_unresolved: bool = False) -> tuple[DomainValue, ...]:
    """Every domain that carries its own value, in key order, with whether the value is in force.

    `with_unresolved` also reads the overlay's own rows to find a value on a key the registry no longer
    resolves; the settings view asks for it, the activation block does not.
    """
    taxonomy = _taxonomy(Path(vault_root))
    wide = vault_wide()
    values = _values(taxonomy)
    found: dict[str, DomainValue] = {}
    for key, definition in taxonomy.domains.items():
        value = definition.proactive_capture
        if not value:
            continue
        holder_value, holder = _holder(taxonomy, values, key) or (value, key)
        if rank(value) > rank(wide):
            state, lowered_by = RAISES, None
        elif rank(holder_value) < rank(value):
            state, lowered_by = OVERRIDDEN, holder
        else:
            state, lowered_by = IN_FORCE, None
        found[key] = DomainValue(
            key, value, state, definition.status == "deprecated", definition.replaced_by, lowered_by
        )
    if with_unresolved:
        for key, value in _overlay_values(Path(vault_root)).items():
            if key not in taxonomy.domains:
                found[key] = DomainValue(key, value, UNRESOLVED)
    return tuple(sorted(found.values(), key=lambda item: item.key))


def _overlay_values(vault_root: Path) -> dict[str, str]:
    """The `proactive_capture` values the overlay holds, by key, whether or not the registry still resolves the key."""
    from . import source_taxonomy
    from .vocabulary import registry

    spec = source_taxonomy.DOMAIN_SPEC
    snapshot = registry.load(spec, vault_root)
    rows = spec.adapter.document(snapshot.overlay_text).get(source_taxonomy._DOMAIN_SECTION, {})  # noqa: SLF001
    return {
        str(key): row["proactive_capture"]
        for key, row in rows.items()
        if isinstance(row, Mapping) and row.get("proactive_capture") in envelope.RANGES["proactive_capture"]
    }


def _lowered(taxonomy: Any, wide: str) -> list[tuple[str, str]]:
    """Each key whose own value decides below the vault-wide one: what the owner has quieted, as (key, value).

    A deprecated key whose value flows to a replacement is named by the replacement, and a key under a
    quieter or equally quiet ancestor by that ancestor.
    """
    values = _values(taxonomy)
    lowered = []
    for key in sorted(values):
        if taxonomy.domains[key].status == "deprecated" and _successor(taxonomy, key) is not None:
            continue
        value, holder = _holder(taxonomy, values, key) or (values[key], key)
        if holder == key and rank(value) < rank(wide):
            lowered.append((key, value))
    return lowered


def block(vault_root: Path) -> dict[str, str] | None:
    """The activation block naming each lowered domain, or None when the owner lowered none.

    It names the canonical key, never the entry's label, which an agent's own save may rewrite. One sentence
    per domain, within `BLOCK_MAX_CHARS`; past it the block says how many it left out and the call that lists
    them. A registry that cannot be read is served as such, never as no lowered domain. It reads the registry
    snapshot only, never the turn.
    """
    taxonomy = _taxonomy(Path(vault_root))
    if not taxonomy.readable:
        return {"say": UNREADABLE_BLOCK}
    items = _lowered(taxonomy, vault_wide())
    if not items:
        return None
    sentences = [f"{key}: {PHRASE[value]}." for key, value in items]
    for shown in range(len(sentences), 0, -1):
        left_out = len(sentences) - shown
        tail = [f"{left_out} more not shown: call memory_settings."] if left_out else []
        text = " ".join([BLOCK_LEAD, *sentences[:shown], *tail])
        if len(text) <= BLOCK_MAX_CHARS:
            return {"say": text}
    return {"say": f"{BLOCK_LEAD} {len(sentences)} not shown: call memory_settings."}


def carried_note(value: str, replacement: str | None, *, removed: bool) -> str:
    """The receipt sentence for a domain that was deprecated or removed while it carried the owner's value.

    A removed domain was unused, so its value goes with it. A deprecated one keeps the value for pages
    still tagged with it, and passes it to `replacement` when it has one.
    """
    if removed:
        return f"Its saving value {value} went with it; no domain carries it now."
    if replacement:
        return f"Its saving value {value} now applies to {replacement}, and to pages still tagged with it."
    return f"Its saving value {value} applies to pages still tagged with it; no other domain carries it."
