"""The provider policy of `evermatter save`: what to keep for a link, read from a shipped pack.

Which providers keep the original is data, not code (`vocabulary/packs/core/link-providers.yaml`).
The command branches only on a row's closed `keeps` and `fallback` attributes, never on its key.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

from . import source_taxonomy
from .vocabulary import registry

PACK = "link-providers.yaml"
#: The two things a link can keep. The command implements exactly these.
# nosemgrep: ep-word-set -- closed protocol values of the `keeps` attribute, not provider names.
KEEPS = frozenset({"original", "link"})


@dataclass(frozen=True, slots=True)
class ProviderRow:
    extractor: str | None
    keeps: str
    fallback: bool
    #: The page address of one item as `https://host/path/{id}`, so every form of a link shares one saved address.
    canonical: str | None = None
    #: The shipped source kind its Source is filed under (`source-kinds.yaml`), checked when the pack loads.
    source_kind: str | None = None


def parse(entries: Sequence[registry.Entry]) -> tuple[ProviderRow, ...]:
    """The rows of a pack, or a RegistryError when a row is malformed or the fallback is not exactly one."""
    rows: list[ProviderRow] = []
    seen: set[str] = set()
    for entry in entries:
        attributes = entry.attributes
        unknown = set(attributes) - {"extractor", "keeps", "fallback", "canonical", "source_kind"}
        if unknown:
            raise registry.RegistryError(
                f"INVALID_LINK_PROVIDER: {entry.key}: remove the attribute {sorted(unknown)[0]}")
        keeps = attributes.get("keeps")
        if keeps not in KEEPS:
            raise registry.RegistryError(
                f"INVALID_LINK_PROVIDER: {entry.key}: keeps must be one of {', '.join(sorted(KEEPS))}")
        fallback = attributes.get("fallback", False)
        if not isinstance(fallback, bool):
            raise registry.RegistryError(f"INVALID_LINK_PROVIDER: {entry.key}: fallback must be true or false")
        extractor = attributes.get("extractor")
        if fallback == (extractor is not None):
            raise registry.RegistryError(
                f"INVALID_LINK_PROVIDER: {entry.key}: a row sets either an extractor or fallback: true")
        if extractor is not None:
            if not isinstance(extractor, str) or not extractor.strip() or extractor in seen:
                raise registry.RegistryError(
                    f"INVALID_LINK_PROVIDER: {entry.key}: extractor must be one new non-empty name")
            seen.add(extractor)
        canonical = attributes.get("canonical")
        if canonical is not None and (
            fallback
            or not isinstance(canonical, str)
            or not canonical.startswith("https://")
            or canonical.count("{id}") != 1
            or any(character in canonical for character in "?#\n ")
        ):
            raise registry.RegistryError(
                f"INVALID_LINK_PROVIDER: {entry.key}: canonical is one https address with a single {{id}}, on an extractor row")
        source_kind = attributes.get("source_kind")
        if source_kind not in source_taxonomy.builtin_kinds():
            raise registry.RegistryError(
                f"INVALID_LINK_PROVIDER: {entry.key}: source_kind must name a shipped source kind")
        rows.append(
            ProviderRow(
                extractor=extractor, keeps=keeps, fallback=fallback, canonical=canonical, source_kind=source_kind
            )
        )
    fallbacks = sum(row.fallback for row in rows)
    if fallbacks != 1:
        raise registry.RegistryError(
            f"INVALID_LINK_PROVIDER: exactly one row sets fallback: true; found {fallbacks}")
    return tuple(rows)


@cache
def rows() -> tuple[ProviderRow, ...]:
    """The shipped rows. A malformed shipped pack is a build defect and raises."""
    return parse(registry.pack_entries(PACK))


def keeps(extractor: str | None) -> str:
    """What to keep for a link the resolver's URL match gave `extractor` for: `original` or `link`."""
    for row in rows():
        if row.extractor is not None and row.extractor == extractor:
            return row.keeps
    return next(row.keeps for row in rows() if row.fallback)


def canonical_url(extractor: str | None, provider_id: str | None) -> str | None:
    """The one page address that every form of an item's link shares, or None when its row names none."""
    if not extractor or not provider_id:
        return None
    for row in rows():
        if row.extractor == extractor and row.canonical:
            return row.canonical.replace("{id}", provider_id)
    return None


def matched_source_kind(extractor: str | None) -> str | None:
    """The source kind of the row that names `extractor`, or None: the fallback row's kind suits a saved note, not a media file."""
    return next((row.source_kind for row in rows() if row.extractor is not None and row.extractor == extractor), None)


def source_kind(extractor: str | None) -> str:
    """The shipped source kind a link's Source is filed under, from the row that `keeps` reads."""
    return matched_source_kind(extractor) or next(row.source_kind for row in rows() if row.fallback)
