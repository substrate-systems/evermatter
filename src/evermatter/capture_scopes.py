"""What the agent may save unasked, narrowed to the subject of the save.

The vault-wide value (`envelope.active()["proactive_capture"]`) says how freely the agent saves. A
domain entry may carry a lower value of its own (`attributes.proactive_capture`), which only ever
lowers the vault-wide one: a subject the owner wants kept quiet stays quiet, and no value here raises
anything. One resolver answers for every server path that decides capture authority for a subject.

A page's value is the lowest of the vault-wide value and its domains' values. A page's domains are the
page-domain rule's (`vocabulary_topics.page_domains`: its topics, and each of its projects' declared and
carried domains). For each domain a deprecated key resolves to its replacement, then the nearest ancestor
that carries a value on a live entry decides. A value left on an entry that is now deprecated is not in
force. At involvement `off` no domain value applies. A row or plan item has no domains and takes the
vault-wide value.

The resolver reads at owner level: a capture value is the owner's setting, and a caller that cannot read
the project registry must not get a higher value than the owner set. It reads only the cached registry
snapshots that a save already holds, never the vault.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import envelope

log = logging.getLogger(__name__)

#: The most characters the activation block spends on the lowered domains.
BLOCK_MAX_CHARS = 600

#: The most domains one save reply names as lowering a page's value.
MAX_NAMED_DOMAINS = 5

#: One short phrase per value below the top of the closed `envelope.RANGES["proactive_capture"]` range;
#: `silent` is the top and never lowers anything. Keyed on that closed range, not on vocabulary.
PHRASE = {"advisory": "ask first", "off": "save only when asked"}  # nosemgrep: ep-word-dict -- closed envelope disposition range.

#: How the owner's value on a domain stands.
IN_FORCE = "in_force"
#: The value is above the vault-wide one, so it lowers nothing.
RAISES = "raises"
#: The entry is deprecated; `DomainValue.replaced_by` names what took its place, when it has one.
DEPRECATED = "deprecated"
#: The overlay holds a value on a key the registry no longer resolves.
UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class DomainValue:
    """One domain's own saving value and whether it is in force."""

    key: str
    label: str
    value: str
    state: str
    replaced_by: str | None = None


def rank(value: str) -> int:
    """Order of a value in its closed range, lowest (saves least) first."""
    return envelope.RANGES["proactive_capture"].index(value)


def lowest(*values: str) -> str:
    """The lowest of values of the closed range."""
    return min(values, key=rank)


def vault_wide() -> str:
    """The vault-wide value this request is under."""
    return envelope.active()["proactive_capture"]


def _involvement_off() -> bool:
    from . import prominence

    return prominence.effective_capture_level() == "off"


def _taxonomy(vault_root: Path) -> Any:
    from . import source_taxonomy

    return source_taxonomy.load_taxonomy(vault_root)


def _carries_a_value(taxonomy: Any) -> bool:
    return any(definition.proactive_capture for definition in taxonomy.domains.values())


def _own_value(taxonomy: Any, key: str) -> str | None:
    """The value that decides for `key`: its own, else the nearest ancestor's, each on a live entry."""
    for candidate in (key, *taxonomy.domain_ancestors(key)):
        definition = taxonomy.domains.get(candidate)
        # A value left on an entry that was deprecated since is not in force.
        if definition is not None and definition.status == "active" and definition.proactive_capture:
            return definition.proactive_capture
    return None


def _lowest(wide: str, taxonomy: Any, domains: Iterable[str]) -> str:
    from . import vocabulary_resolution

    lowest = wide
    for key in vocabulary_resolution.resolve_topics(taxonomy, domains).resolved:
        value = _own_value(taxonomy, key)
        if value is not None and rank(value) < rank(lowest):
            lowest = value
    return lowest


def _unreadable(wide: str) -> str:
    # A registry that cannot be read must not hand back a value the owner may have lowered: ask first.
    return lowest(wide, "advisory")


def value_for(vault_root: Path, domains: Iterable[str]) -> str:
    """The capture value for a set of domain keys: the lowest of the vault-wide value and theirs."""
    wide = vault_wide()
    if _involvement_off():
        return wide
    try:
        taxonomy = _taxonomy(Path(vault_root))
        return _lowest(wide, taxonomy, domains) if _carries_a_value(taxonomy) else wide
    except Exception:  # noqa: BLE001 - a read that fails lowers, never raises, a save's advice
        log.debug("capture scopes unreadable (non-fatal)", exc_info=True)
        return _unreadable(wide)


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


def value_for_page(vault_root: Path, frontmatter: Mapping[str, Any]) -> str:
    """The capture value for a page, through its domains."""
    wide = vault_wide()
    if _involvement_off():
        return wide
    try:
        taxonomy = _taxonomy(Path(vault_root))
        if not _carries_a_value(taxonomy):
            return wide
        return _lowest(wide, taxonomy, domains_of_page(Path(vault_root), frontmatter))
    except Exception:  # noqa: BLE001 - a read that fails lowers, never raises, a save's advice
        log.debug("capture scopes unreadable (non-fatal)", exc_info=True)
        return _unreadable(wide)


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
    """A workflow contract's effective capture, with proactive capture withheld where the context's domains lowered it.

    The level's own gate already follows the vault-wide value, so a context whose domains leave that value
    alone keeps the gate as the level gave it; only a domain value below the vault-wide one withholds.
    """
    try:
        domains = context_domains(vault_root, context)
        lowered = bool(domains) and value_for(vault_root, domains) != vault_wide()
    except Exception:  # noqa: BLE001 - a value that cannot be read withholds, as the resolver does
        log.debug("capture scopes unreadable (non-fatal)", exc_info=True)
        lowered = True
    if not lowered:
        return effective
    return {
        kind: {**rule, "proactive_permitted": False, "proactive_requires": []}
        for kind, rule in effective.items()
    }


def diagnostic(vault_root: Path, frontmatter: Mapping[str, Any]) -> dict[str, Any] | None:
    """The one diagnostics line for a committed page whose value is below the vault-wide one, or None.

    It names each lowering domain only as far as the caller's view admits it: the domain registry for a
    page's own topic, plus the project registry for a project's declared domain, or the topic carriers
    for a carried one. Without that, it says only that a lowered setting applies. It never changes the save.
    """
    wide = vault_wide()
    if _involvement_off():
        return None
    taxonomy = _taxonomy(Path(vault_root))
    if not _carries_a_value(taxonomy):
        return None
    from . import context_views, vocabulary_resolution, vocabulary_topics

    origins = vocabulary_topics.page_domain_origins(frontmatter, lambda: _owner_project_topics(Path(vault_root)))
    lowering: dict[str, tuple[str, str]] = {}  # the domain's own key -> (value, where the page got it)
    for domain, origin in origins.items():
        for key in vocabulary_resolution.resolve_topics(taxonomy, [domain]).resolved:
            value = _own_value(taxonomy, key)
            if value is not None and rank(value) < rank(wide):
                lowering.setdefault(domain, (value, origin))
    if not lowering:
        return None
    value = lowest(*(item[0] for item in lowering.values()))
    caller = context_views.CallerView.current(Path(vault_root))
    admitted_by_origin = {
        vocabulary_topics.FROM_TOPIC: caller.domains_admitted,
        vocabulary_topics.FROM_DECLARED: caller.domains_admitted and caller.projects_admitted,
        vocabulary_topics.FROM_CARRIER: caller.domains_admitted and caller.carriers_admitted,
    }
    admitted = [domain for domain, (_value, origin) in lowering.items() if admitted_by_origin[origin]]
    # The save reply carries this line at every detail level, so the names it lists stay few.
    named = admitted[:MAX_NAMED_DOMAINS]
    more = f" and {len(admitted) - len(named)} more" if len(admitted) > len(named) else ""
    say = (
        f"The owner's setting for {', '.join(named)}{more} lowers saving here: {PHRASE[value]}."
        if named
        else f"A lowered saving setting applies to this page: {PHRASE[value]}."
    )
    return {"value": value, "domains": named, "say": say}


def domain_values(vault_root: Path, *, with_unresolved: bool = False) -> tuple[DomainValue, ...]:
    """Every domain that carries its own value, in key order, with whether the value is in force.

    `with_unresolved` also reads the overlay's own rows to find a value on a key the registry no longer
    resolves; the settings view asks for it, the activation block does not.
    """
    taxonomy = _taxonomy(Path(vault_root))
    wide = vault_wide()
    found: dict[str, DomainValue] = {}
    for key, definition in taxonomy.domains.items():
        value = definition.proactive_capture
        if not value:
            continue
        if definition.status != "active":
            state = DEPRECATED
        else:
            state = IN_FORCE if rank(value) <= rank(wide) else RAISES
        found[key] = DomainValue(key, definition.label, value, state, definition.replaced_by)
    if with_unresolved:
        for key, value in _overlay_values(Path(vault_root)).items():
            if key not in taxonomy.domains:
                found[key] = DomainValue(key, key, value, UNRESOLVED)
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


def lowered(vault_root: Path) -> tuple[DomainValue, ...]:
    """The domains whose value is in force below the vault-wide one: what the owner has quieted."""
    wide = vault_wide()
    return tuple(
        item for item in domain_values(vault_root)
        if item.state == IN_FORCE and rank(item.value) < rank(wide)
    )


def block(vault_root: Path) -> dict[str, str] | None:
    """The activation block naming each lowered domain, or None when the owner lowered none.

    One sentence per domain, within `BLOCK_MAX_CHARS`; past it the block says how many it left out and the
    call that lists them. It reads the registry snapshot only, never the turn.
    """
    if _involvement_off():
        return None
    items = lowered(vault_root)
    if not items:
        return None
    sentences = [f"{item.label}: {PHRASE[item.value]}." for item in items]
    for shown in range(len(sentences), 0, -1):
        left_out = len(sentences) - shown
        tail = [f"{left_out} more not shown: call memory_settings."] if left_out else []
        text = " ".join([*sentences[:shown], *tail])
        if len(text) <= BLOCK_MAX_CHARS:
            return {"say": text}
    return {"say": f"{len(sentences)} not shown: call memory_settings."}
