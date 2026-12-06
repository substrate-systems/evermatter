"""Tag discovery by the `ls-refs` command of git protocol v2 over smart HTTP.

The `ref-prefix` asks for `refs/tags/v` only, so the answer grows with release tags, not with the
builder repository's branches and pull requests. It needs no git binary, no REST token and no rate
limit. A tag's commit is the peeled `^{}` commit when the tag is annotated, because the release
attestation names the commit that the tag points at.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import urljoin

import httpx

from .fetch import FetchError, fetch
from .versions import parse_version

# The answer grows by one line per release tag; the cap leaves room for many years of them.
ADVERTISEMENT_CAP = 8 * 1024 * 1024
_TAG_PREFIX = "refs/tags/v"
_TAG_REF = "refs/tags/"
_REDIRECT_CODES = (301, 302, 303, 307, 308)
_MAX_REDIRECTS = 5
# A Git object name: SHA-1 or SHA-256 in hex. This checks the field's shape, not its meaning.
_OBJECT_NAME = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class DiscoveryError(Exception):
    """The ls-refs answer could not be read or parsed."""


def _packet(payload: bytes) -> bytes:
    return f"{len(payload) + 4:04x}".encode() + payload


def _packets(body: bytes) -> Iterator[bytes | None]:
    """Yield each pkt-line payload; a flush packet yields None."""
    position = 0
    while position < len(body):
        try:
            length = int(body[position : position + 4], 16)
        except ValueError as error:
            raise DiscoveryError("the answer is not in pkt-line format") from error
        if length == 0:
            yield None
            position += 4
            continue
        if length < 4 or position + length > len(body):
            raise DiscoveryError("the answer ends inside a packet")
        yield body[position + 4 : position + length]
        position += length


def parse_ls_refs(body: bytes) -> dict[str, str]:
    """Return each advertised ref's commit, keyed by full ref name, from a protocol v2 `ls-refs` answer."""
    direct: dict[str, str] = {}
    peeled: dict[str, str] = {}
    seen_version = False
    last_ref: str | None = None
    for packet in _packets(body):
        if packet is None:
            continue
        text = packet.decode("utf-8", errors="replace").rstrip("\n")
        if text == "version 2":
            seen_version = True
            continue
        if text.startswith("peeled:"):
            if last_ref is not None:
                peeled[last_ref] = text.removeprefix("peeled:").strip()
            continue
        if text.startswith("symref-target:"):
            continue
        name, _, ref = text.partition(" ")
        if not ref or _OBJECT_NAME.fullmatch(name) is None:
            raise DiscoveryError("the ls-refs answer has a line that is not a ref")
        last_ref = ref
        direct[ref] = name
    if not seen_version:
        raise DiscoveryError("the response is not a git protocol v2 ls-refs answer")
    return {ref: peeled.get(ref, commit) for ref, commit in direct.items()}


def discover_releases(client: httpx.Client, source_repository: str) -> dict[str, str]:
    """Return the commit of each stable release tag `vX.Y.Z` of owner/name, keyed by version `X.Y.Z`."""
    request = b"".join((
        _packet(b"command=ls-refs\n"),
        _packet(b"object-format=sha1\n"),
        b"0001",
        _packet(b"peel\n"),
        _packet(f"ref-prefix {_TAG_PREFIX}\n".encode()),
        b"0000",
    ))
    headers = {
        "Content-Type": "application/x-git-upload-pack-request",
        "Accept": "application/x-git-upload-pack-result",
        "Git-Protocol": "version=2",
    }
    url = f"https://github.com/{source_repository}.git/git-upload-pack"
    try:
        for _ in range(_MAX_REDIRECTS):
            # httpx would turn a POST's 301 into a GET; git re-sends the POST, so redirects are
            # followed by hand. An unrenamed repository never leaves the loop.
            response = fetch(client, url, cap=ADVERTISEMENT_CAP, method="POST", headers=headers,
                             content=request, follow_redirects=False)
            if response.status in _REDIRECT_CODES and response.headers.get("location"):
                url = urljoin(url, response.headers["location"])
                continue
            break
        else:
            raise DiscoveryError(f"POST {url} redirected more than {_MAX_REDIRECTS} times")
    except FetchError as error:
        raise DiscoveryError(str(error)) from error
    if response.status != 200:
        raise DiscoveryError(f"POST {url} answered {response.status}")
    releases: dict[str, str] = {}
    for ref, commit in parse_ls_refs(response.body).items():
        if not ref.startswith(_TAG_REF):
            continue
        tag = ref.removeprefix(_TAG_REF)
        if tag.startswith("v") and parse_version(tag[1:]) is not None:
            releases[tag[1:]] = commit
    return releases
