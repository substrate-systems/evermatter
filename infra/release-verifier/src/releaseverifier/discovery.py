"""Tag discovery by the smart-HTTP `info/refs` read that `git ls-remote` makes.

It needs no git binary, no REST token and no rate limit. A tag's commit is the peeled `^{}` commit when the
tag is annotated, because the release attestation names the commit that the tag points at.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import httpx

from .fetch import FetchError, fetch
from .versions import parse_version

# The advertisement grows with every ref in the repository, so the cap is what bounds a read's memory;
# a protocol v2 `ls-refs` POST with `ref-prefix refs/tags/` is the upgrade path if it ever nears.
ADVERTISEMENT_CAP = 8 * 1024 * 1024
_TAG_REF = "refs/tags/"
_PEELED = "^{}"
# A Git object name: SHA-1 or SHA-256 in hex. This checks the field's shape, not its meaning.
_OBJECT_NAME = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class DiscoveryError(Exception):
    """The advertisement could not be read or parsed."""


def _packets(body: bytes) -> Iterator[bytes | None]:
    """Yield each pkt-line payload; a flush packet yields None."""
    position = 0
    while position < len(body):
        try:
            length = int(body[position : position + 4], 16)
        except ValueError as error:
            raise DiscoveryError("the advertisement is not in pkt-line format") from error
        if length == 0:
            yield None
            position += 4
            continue
        if length < 4 or position + length > len(body):
            raise DiscoveryError("the advertisement ends inside a packet")
        yield body[position + 4 : position + length]
        position += length


def parse_advertisement(body: bytes) -> dict[str, str]:
    """Return each release tag's commit, keyed by tag name, from a `git-upload-pack` advertisement."""
    direct: dict[str, str] = {}
    peeled: dict[str, str] = {}
    seen_service_line = False
    for packet in _packets(body):
        if packet is None:
            continue
        text = packet.split(b"\0", 1)[0].decode("utf-8", errors="replace").rstrip("\n")
        if text.startswith("# service="):
            seen_service_line = True
            continue
        name, _, ref = text.partition(" ")
        if not ref.startswith(_TAG_REF):
            continue
        if _OBJECT_NAME.fullmatch(name) is None:
            raise DiscoveryError(f"{ref} has no object name")
        tag = ref.removeprefix(_TAG_REF)
        if tag.endswith(_PEELED):
            peeled[tag.removesuffix(_PEELED)] = name
        else:
            direct[tag] = name
    if not seen_service_line:
        raise DiscoveryError("the response is not a git-upload-pack advertisement")
    return {tag: peeled.get(tag, commit) for tag, commit in direct.items()}


def discover_releases(client: httpx.Client, source_repository: str) -> dict[str, str]:
    """Return the commit of each stable release tag `vX.Y.Z` of owner/name, keyed by version `X.Y.Z`."""
    url = f"https://github.com/{source_repository}.git/info/refs?service=git-upload-pack"
    try:
        response = fetch(client, url, cap=ADVERTISEMENT_CAP)
    except FetchError as error:
        raise DiscoveryError(str(error)) from error
    if response.status != 200:
        raise DiscoveryError(f"GET {url} answered {response.status}")
    releases: dict[str, str] = {}
    for tag, commit in parse_advertisement(response.body).items():
        if tag.startswith("v") and parse_version(tag[1:]) is not None:
            releases[tag[1:]] = commit
    return releases
