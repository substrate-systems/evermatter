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
        link_providers.parse([_row("a", keeps="link", source_kind="no-such-kind", fallback=True)])


def _acquisition(key: str = "page", **attributes: object) -> registry.Entry:
    base = {"mime": ["text/html"], "route": "page-capture", "max_bytes": 1024, "source_kind": "webpage-snapshot",
            "deployments": {"personal": "on", "hosted": "on", "business": "link-only"}}
    return _row(key, **{**base, **attributes})


def _fallback() -> registry.Entry:
    return _row("other", keeps="link", source_kind="article", fallback=True)


def test_the_shipped_pack_fetches_pages_documents_audio_and_feeds_for_personal_and_hosted_and_keeps_the_link_for_business() -> None:
    fetching = [row for row in link_providers.rows() if row.acquisition and row.route != "link-only" and row.mime]

    assert {row.route for row in fetching} == {"page-capture", "direct-http", "feed-list"}
    assert all(row.state("personal") == row.state("hosted") == "on" and row.state("business") == "link-only" for row in fetching)


def test_the_shipped_pack_keeps_only_the_link_of_a_host_whose_terms_forbid_storing_for_hosted_and_business() -> None:
    (row,) = [row for row in link_providers.rows() if "substack.com" in row.hosts]

    assert (row.state("personal"), row.state("hosted"), row.state("business")) == ("on", "link-only", "link-only")
    assert row.reason


@pytest.mark.parametrize(("attributes", "detail"), [
    ({"route": "teleport"}, "route must be one of"),
    ({"max_bytes": 300 * 1024 * 1024}, "max_bytes"),
    ({"max_bytes": 0}, "max_bytes"),
    ({"source_kind": "no-such-kind"}, "source_kind must name a shipped source kind"),
    ({"deployments": {"personal": True, "hosted": "on", "business": "on"}}, "each as a quoted"),
    ({"deployments": {"personal": "on", "hosted": "on"}}, "deployments names"),
    ({"hosts": ["example.com"]}, "hosts or by mime, not both"),
    ({"mime": ["Text/HTML"]}, "lower-case names"),
])
def test_an_acquisition_row_that_the_service_cannot_serve_is_refused(attributes: dict, detail: str) -> None:
    with pytest.raises(registry.RegistryError, match=detail):
        link_providers.parse([_acquisition(**attributes), _fallback()])


def test_a_host_row_that_keeps_only_the_link_gives_its_reason() -> None:
    row = _row("host", hosts=["example.com"], route="link-only", max_bytes=0, source_kind="article",
               deployments={"personal": "on", "hosted": "link-only", "business": "link-only"})

    with pytest.raises(registry.RegistryError, match="gives its reason"):
        link_providers.parse([row, _fallback()])


def test_a_direct_http_row_lists_the_signatures_of_its_files_and_no_other_row_does() -> None:
    with pytest.raises(registry.RegistryError, match="direct-http row lists the signatures"):
        link_providers.parse([_acquisition(route="direct-http"), _fallback()])
    with pytest.raises(registry.RegistryError, match="direct-http row lists the signatures"):
        link_providers.parse([_acquisition(magic=[{"at": 0, "hex": "25504446"}]), _fallback()])


def _captions_row(**attributes: object) -> registry.Entry:
    base = {"hosts": ["example.com"], "route": "captions-vendor", "max_bytes": 1024, "source_kind": "video",
            "deployments": {"personal": "link-only", "hosted": "on", "business": "link-only"}, "reason": "a reason"}
    return _row("captions", **{**base, **attributes})


def _canonical_attributes(**overrides: object) -> dict[str, object]:
    base = {"canonical_url": "https://example.com/watch?v={id}",
            "id_from": [{"host": "youtu.be", "segment": 0}, {"path": "/watch", "query": "v"}],
            "id_shape": "^[A-Za-z0-9_-]{11}$"}
    return {**base, **overrides}


def test_a_host_row_carries_canonical_url_id_from_and_id_shape_together_or_none() -> None:
    """Only part of the triple, so an id could never be checked and every link would look uncanonical."""
    for missing in ("canonical_url", "id_from", "id_shape"):
        attributes = {name: value for name, value in _canonical_attributes().items() if name != missing}
        with pytest.raises(registry.RegistryError, match="together, or none"):
            link_providers.parse([_captions_row(**attributes), _fallback()])


@pytest.mark.parametrize(("attributes", "detail"), [
    (_canonical_attributes(canonical_url="https://example.com/watch"), "a single {id}"),
    (_canonical_attributes(canonical_url="not-https://x/{id}"), "a single {id}"),
    (_canonical_attributes(id_shape="(unclosed"), "id_shape is a regular expression"),
    (_canonical_attributes(id_from="v"), "one matcher and one extractor"),
    (_canonical_attributes(id_from=[{"path": "/watch"}]), "exactly one of"),
    (_canonical_attributes(id_from=[{"path": "/watch", "query": "v", "extra": 1}]), "exactly one of"),
    (_canonical_attributes(id_from=[{"query": "has&bad", "path": "/watch"}]), "a query name"),
])
def test_a_canonical_row_the_service_cannot_serve_is_refused(attributes: dict, detail: str) -> None:
    with pytest.raises(registry.RegistryError, match=detail):
        link_providers.parse([_captions_row(**attributes), _fallback()])


def test_a_mime_row_never_carries_the_canonical_attributes() -> None:
    attributes = {name: value for name, value in _canonical_attributes().items() if name != "id_shape"}
    with pytest.raises(registry.RegistryError, match="together, or none"):
        link_providers.parse([_acquisition(**attributes), _fallback()])


def test_canonical_address_tries_each_id_from_entry_until_one_yields_a_shaped_id() -> None:
    (row,) = [row for row in link_providers.parse([_captions_row(**_canonical_attributes()), _fallback()])
              if row.hosts]

    from_short = link_providers.canonical_address(row, "https://youtu.be/A1b2C3d4E5f")
    assert (from_short.address, from_short.item_id) == ("https://example.com/watch?v=A1b2C3d4E5f", "A1b2C3d4E5f")
    assert link_providers.canonical_address(row, "https://example.com/watch?v=A1b2C3d4E5f&t=9").address == \
        "https://example.com/watch?v=A1b2C3d4E5f"
    assert link_providers.canonical_address(row, "https://example.com/watch?v=too-short") is None
    assert link_providers.canonical_address(row, "https://example.com/channel/x") is None
    assert link_providers.canonical_address(row, "https://youtu.be/") is None
