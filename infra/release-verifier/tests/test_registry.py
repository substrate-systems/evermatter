"""ghcr reads: which digest a tag names, and which bundle beside it is the family attestation."""

from __future__ import annotations

import httpx
import pytest

from releaseverifier.registry import MAX_BUNDLES, Registry, RegistryError

from .conftest import DIGEST, PREDICATE, REPOSITORY, FakeWorld


def test_a_tag_resolves_to_the_digest_the_registry_names_and_a_missing_tag_to_none() -> None:
    world = FakeWorld()
    world.publish("1.2.3-cloud", DIGEST)
    with world.client() as client:
        registry = Registry(client)

        assert registry.resolve_digest(REPOSITORY, "1.2.3-cloud") == DIGEST
        assert registry.resolve_digest(REPOSITORY, "9.9.9-cloud") is None


def test_the_family_bundle_is_the_one_whose_predicate_annotation_matches_not_the_first() -> None:
    """Defect: the verifier takes the first bundle beside the image, such as a build provenance, and refuses a good release."""
    world = FakeWorld()
    world.publish("1.2.3-cloud", DIGEST, b'{"family":"bundle"}')
    with world.client() as client:
        assert Registry(client).family_bundles(REPOSITORY, DIGEST, (PREDICATE,)) == [(PREDICATE, b'{"family":"bundle"}')]


def test_an_image_with_no_fallback_index_has_no_bundles_yet() -> None:
    """Defect: a missing index raises, so a release whose attestation is still publishing fails the Job."""
    world = FakeWorld()
    world.publish("1.2.3-cloud", DIGEST)
    with world.client() as client:
        assert Registry(client).family_bundles(REPOSITORY, DIGEST, (PREDICATE,)) == []


def test_a_junk_bundle_beside_the_real_one_cannot_exhaust_the_run() -> None:
    world = FakeWorld()
    world.publish("1.2.3-cloud", DIGEST, *[f'{{"junk":{n}}}'.encode() for n in range(MAX_BUNDLES + 5)])
    with world.client() as client:
        assert len(Registry(client).family_bundles(REPOSITORY, DIGEST, (PREDICATE,))) == MAX_BUNDLES


def test_one_token_serves_every_read_of_a_repository_in_a_run() -> None:
    world = FakeWorld()
    world.publish("1.2.3-cloud", DIGEST)
    world.publish("1.2.4-cloud", "sha256:" + "b" * 64)
    with world.client() as client:
        registry = Registry(client)
        registry.resolve_digest(REPOSITORY, "1.2.3-cloud")
        registry.resolve_digest(REPOSITORY, "1.2.4-cloud")

    assert [r.url.path for r in world.requests].count("/token") == 1


def test_a_registry_that_answers_an_error_is_a_registry_error_not_an_absent_image() -> None:
    """Defect: a 500 reads as 'no such tag' and a real release is skipped as unpublished with no trace."""
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"token": "t"}) if request.url.path == "/token" else httpx.Response(500)
    ))  # fmt: skip
    with client, pytest.raises(RegistryError, match="500"):
        Registry(client).resolve_digest(REPOSITORY, "1.2.3-cloud")


def test_a_digest_that_could_change_the_url_is_refused_before_it_is_used() -> None:
    """Defect: a registry answer with a path in the digest field steers the next read to another resource."""
    world = FakeWorld()
    with world.client() as client, pytest.raises(RegistryError):
        Registry(client).family_bundles(REPOSITORY, "sha256:../../other", (PREDICATE,))


def test_only_ghcr_repositories_are_read() -> None:
    world = FakeWorld()
    with world.client() as client, pytest.raises(RegistryError, match="not a ghcr.io repository"):
        Registry(client).resolve_digest("registry.example/team/app", "1.2.3-cloud")
