"""The link-providers pack: what `evermatter save` keeps for a link, and what makes a pack unusable."""

from __future__ import annotations

import pytest

from evermatter import link_providers
from evermatter.vocabulary import registry


def _row(key: str, **attributes: object) -> registry.Entry:
    return registry.Entry(key=key, attributes=attributes)


def test_the_shipped_pack_keeps_the_original_of_its_provider_and_the_link_of_any_other() -> None:
    """A fallback that keeps media, so a link with no row would download a file the person never chose to keep."""
    shipped = [row for row in link_providers.rows() if row.extractor]

    assert shipped and all(link_providers.keeps(row.extractor) == "original" for row in shipped)
    assert link_providers.keeps("SomeOtherExtractor") == "link"
    assert link_providers.keeps(None) == "link"


def test_a_pack_with_two_fallback_rows_is_refused() -> None:
    """Two fallbacks, so which policy covers an unknown link would depend on row order."""
    with pytest.raises(registry.RegistryError, match="exactly one row sets fallback"):
        link_providers.parse([
            _row("a", keeps="link", source_kind="article", fallback=True),
            _row("b", keeps="original", source_kind="video", fallback=True),
        ])


def test_a_pack_without_a_fallback_row_is_refused() -> None:
    with pytest.raises(registry.RegistryError, match="exactly one row sets fallback"):
        link_providers.parse([_row("a", extractor="X", keeps="original", source_kind="video")])


def test_a_row_that_names_no_shipped_source_kind_is_refused() -> None:
    """A kind the shipped registry lacks would write a new kind into every vault that saves such a link."""
    with pytest.raises(registry.RegistryError, match="source_kind must name a shipped source kind"):
        link_providers.parse([_row("a", keeps="link", source_kind="audio", fallback=True)])
