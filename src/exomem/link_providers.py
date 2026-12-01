"""The provider policy of `evermatter save`: what to keep for a link, read from a shipped pack.

Which providers keep the original is data, not code (`vocabulary/packs/core/link-providers.yaml`).
The command branches only on a row's closed `keeps` and `fallback` attributes, never on its key.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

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


def parse(entries: Sequence[registry.Entry]) -> tuple[ProviderRow, ...]:
    """The rows of a pack, or a RegistryError when a row is malformed or the fallback is not exactly one."""
    rows: list[ProviderRow] = []
    seen: set[str] = set()
    for entry in entries:
        attributes = entry.attributes
        unknown = set(attributes) - {"extractor", "keeps", "fallback"}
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
        rows.append(ProviderRow(extractor=extractor, keeps=keeps, fallback=fallback))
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
