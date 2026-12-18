"""Anonymous reads from ghcr: a tag's digest and the Sigstore bundles that sit beside an image.

The release build pushes each family attestation as a bundle in the registry's fallback index, the OCI index at
the tag `sha256-<hex of the image digest>` (the Sigstore bundle spec's referrers fallback). Each manifest of that
index carries its predicate type in an annotation, and the first layer of the manifest is the bundle. Nothing here
decides trust: `gh attestation verify` checks the bundle, and this module only fetches it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from urllib.parse import urlencode

import httpx

from .fetch import Fetched, FetchError, fetch

# The record policy admits only ghcr.io keys (qualification-record.yaml), so one registry is the closed set.
REGISTRY_HOST = "ghcr.io"
# The annotation that the Sigstore bundle spec puts on a fallback index entry.
BUNDLE_PREDICATE_ANNOTATION = "dev.sigstore.bundle.predicateType"
_INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, "
    "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"
)
_MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
# A content digest: sha256 in hex. This checks the field's shape before it joins a URL.
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_TOKEN_CAP = 64 * 1024
_MANIFEST_CAP = 1024 * 1024
_BUNDLE_CAP = 2 * 1024 * 1024
# A junk bundle pushed beside the real one must not block it, and must not make a run unbounded.
MAX_BUNDLES = 8


class RegistryError(Exception):
    """A registry read failed or answered something unusable. The caller treats the candidate as pending."""


def split_repository(repository: str) -> str:
    """Return the path of a `ghcr.io/<path>` repository."""
    host, _, path = repository.partition("/")
    if host != REGISTRY_HOST or not path:
        raise RegistryError(f"{repository} is not a {REGISTRY_HOST} repository")
    return path


class Registry:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client
        self._tokens: dict[str, str] = {}

    def _token(self, path: str, deadline: float | None = None) -> str:
        if path not in self._tokens:
            query = urlencode({"service": REGISTRY_HOST, "scope": f"repository:{path}:pull"})
            response = self._read(f"https://{REGISTRY_HOST}/token?{query}", cap=_TOKEN_CAP, deadline=deadline)
            try:
                self._tokens[path] = json.loads(response.body)["token"]
            except (ValueError, KeyError, TypeError) as error:
                raise RegistryError(f"the {REGISTRY_HOST} token answer for {path} has no token") from error
        return self._tokens[path]

    def _read(
        self, url: str, *, cap: int, method: str = "GET", headers: dict[str, str] | None = None,
        deadline: float | None = None,
    ) -> Fetched:
        try:
            response = fetch(self._client, url, cap=cap, method=method, headers=headers, deadline=deadline)
        except FetchError as error:
            raise RegistryError(str(error)) from error
        if response.status not in (200, 404):
            raise RegistryError(f"{method} {url} answered {response.status}")
        return response

    def _registry_read(
        self, path: str, suffix: str, *, accept: str, cap: int, method: str = "GET",
        deadline: float | None = None,
    ) -> Fetched:
        headers = {"Authorization": f"Bearer {self._token(path, deadline)}", "Accept": accept}
        return self._read(f"https://{REGISTRY_HOST}/v2/{path}/{suffix}", cap=cap, method=method,
                          headers=headers, deadline=deadline)

    def resolve_digest(self, repository: str, tag: str, deadline: float | None = None) -> str | None:
        """Return the digest that the tag names now, or None when the repository has no such tag."""
        path = split_repository(repository)
        response = self._registry_read(path, f"manifests/{tag}", accept=_INDEX_TYPES, cap=_MANIFEST_CAP,
                                       method="HEAD", deadline=deadline)
        if response.status == 404:
            return None
        digest = response.headers.get("Docker-Content-Digest", "")
        if _DIGEST.fullmatch(digest) is None:
            raise RegistryError(f"{repository}:{tag} answered no usable content digest")
        return digest

    def family_bundles(
        self, repository: str, digest: str, predicate_types: Collection[str], deadline: float | None = None
    ) -> list[tuple[str, bytes]]:
        """Return each bundle beside the image that carries one of the predicate types, with the type it
        carries, or an empty list when none exist yet."""
        path = split_repository(repository)
        if _DIGEST.fullmatch(digest) is None:
            raise RegistryError(f"{digest} is not a sha256 digest")
        fallback_tag = digest.replace(":", "-")
        index = self._registry_read(path, f"manifests/{fallback_tag}", accept=_INDEX_TYPES,
                                    cap=_MANIFEST_CAP, deadline=deadline)
        if index.status == 404:
            return []
        try:
            entries = json.loads(index.body)["manifests"]
            matching = [
                (entry["annotations"][BUNDLE_PREDICATE_ANNOTATION], entry["digest"])
                for entry in entries
                if entry.get("annotations", {}).get(BUNDLE_PREDICATE_ANNOTATION) in predicate_types
            ]
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise RegistryError(f"the fallback index of {repository}@{digest} is malformed") from error
        return [
            (predicate_type, self._bundle(path, manifest_digest, deadline))
            for predicate_type, manifest_digest in matching[:MAX_BUNDLES]
        ]

    def _bundle(self, path: str, manifest_digest: str, deadline: float | None = None) -> bytes:
        if _DIGEST.fullmatch(manifest_digest) is None:
            raise RegistryError(f"{manifest_digest} is not a sha256 digest")
        manifest = self._registry_read(path, f"manifests/{manifest_digest}", accept=_MANIFEST_TYPE,
                                       cap=_MANIFEST_CAP, deadline=deadline)
        try:
            blob_digest = json.loads(manifest.body)["layers"][0]["digest"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise RegistryError(f"the bundle manifest {manifest_digest} has no layer") from error
        if _DIGEST.fullmatch(blob_digest) is None:
            raise RegistryError(f"{blob_digest} is not a sha256 digest")
        blob = self._registry_read(path, f"blobs/{blob_digest}", accept="*/*", cap=_BUNDLE_CAP,
                                   deadline=deadline)
        if blob.status == 404:
            raise RegistryError(f"the bundle blob {blob_digest} is missing")
        return blob.body
