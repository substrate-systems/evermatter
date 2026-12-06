"""Tag discovery: the commit that a release attestation names, and the reads that must not become refusals."""

from __future__ import annotations

import httpx
import pytest

from releaseverifier import fetch
from releaseverifier.discovery import DiscoveryError, discover_releases

from .conftest import advertisement

TAG_OBJECT = "1" * 40
COMMIT = "2" * 40


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_the_read_is_the_info_refs_get_that_git_ls_remote_makes() -> None:
    """Defect: the read moves to another protocol and a server that answers only the v0
    advertisement — the read `git ls-remote` makes everywhere — starves the run."""
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=advertisement({"refs/tags/v1.0.0": COMMIT}))

    with _client(handler) as client:
        assert discover_releases(client, "example/app") == {"1.0.0": COMMIT}

    (request,) = requests
    assert request.method == "GET"
    assert request.url.path == "/example/app.git/info/refs"
    assert request.url.params["service"] == "git-upload-pack"


def test_an_annotated_tag_resolves_to_its_peeled_commit_not_the_tag_object() -> None:
    """Defect: the tag object's name goes to --source-digest, so every annotated release is refused."""
    body = advertisement({"refs/tags/v1.2.3": TAG_OBJECT, "refs/tags/v1.2.3^{}": COMMIT, "refs/tags/v1.2.4": "3" * 40})
    with _client(lambda request: httpx.Response(200, content=body)) as client:
        releases = discover_releases(client, "example/app")

    assert releases == {"1.2.3": COMMIT, "1.2.4": "3" * 40}


def test_only_stable_release_tags_are_releases() -> None:
    """Defect: a prerelease or a branch-like tag becomes a candidate that is then refused on every run."""
    body = advertisement({
        "refs/tags/v1.0.0": "1" * 40,
        "refs/tags/v1.0.0-rc.1": "2" * 40,
        "refs/tags/1.0.1": "3" * 40,
        "refs/tags/v01.0.2": "4" * 40,
        "refs/heads/main": "5" * 40,
    })  # fmt: skip
    with _client(lambda request: httpx.Response(200, content=body)) as client:
        assert discover_releases(client, "example/app") == {"1.0.0": "1" * 40}


def test_a_renamed_repository_redirect_is_followed() -> None:
    """Defect: GitHub redirects a renamed repository, and the read fails on the 301 so its releases never verify."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/old/name"):
            return httpx.Response(301, headers={"Location": "https://github.com/new/name.git/info/refs?service=git-upload-pack"})
        return httpx.Response(200, content=advertisement({"refs/tags/v2.0.0": COMMIT}))

    with _client(handler) as client:
        assert discover_releases(client, "old/name") == {"2.0.0": COMMIT}


@pytest.mark.parametrize("status", [404, 429, 500, 503])
def test_a_failed_read_raises_an_error_the_run_counts_as_failed(status: int) -> None:
    """Defect: an outage reads as an empty tag list, or as a refusal that fails the Job."""
    with _client(lambda request: httpx.Response(status)) as client, pytest.raises(DiscoveryError):
        discover_releases(client, "example/app")


def test_a_response_that_is_not_an_advertisement_is_an_error_not_an_empty_list() -> None:
    """Defect: an HTML error page parses as no tags, so the run reports success having looked at nothing."""
    with _client(lambda request: httpx.Response(200, content=b"<html>rate limited</html>")) as client:
        with pytest.raises(DiscoveryError):
            discover_releases(client, "example/app")


def test_an_oversized_advertisement_stops_at_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a hostile or broken server streams without end and the Job holds memory until its deadline."""
    monkeypatch.setattr("releaseverifier.discovery.ADVERTISEMENT_CAP", 1024)
    body = advertisement({f"refs/tags/v1.0.{n}": "1" * 40 for n in range(100)})
    with _client(lambda request: httpx.Response(200, content=body)) as client:
        with pytest.raises(DiscoveryError, match="more than 1024 bytes"):
            discover_releases(client, "example/app")


def test_a_read_that_trickles_past_its_deadline_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a server that sends a byte under each wait timeout holds the run past its schedule."""
    monkeypatch.setattr(fetch, "READ_DEADLINE_SECONDS", -1.0)
    with _client(lambda request: httpx.Response(200, content=advertisement({"refs/tags/v1.0.0": COMMIT}))) as client:
        with pytest.raises(DiscoveryError, match="share of the run is spent"):
            discover_releases(client, "example/app")
