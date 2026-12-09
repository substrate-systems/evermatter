"""Fixtures shared by the verifier tests: a fake `gh` that records its call, and a fake GitHub plus ghcr."""

from __future__ import annotations

import hashlib
import json
import stat
import sys
from pathlib import Path

import httpx
import pytest

from releaseverifier.attestation import Claim

REPOSITORY = "ghcr.io/example/app"
BUILDER = "example/app"
WORKFLOW = ".github/workflows/release.yml"
FAMILY = "cloud"
PREDICATE = "https://example.test/family/v1"
NEXT_PREDICATE = "https://example.test/family/v2"  # the type the signer moves to; the verifier accepts both
DIGEST = "sha256:" + "a" * 64
COMMIT = "c" * 40

CLAIM = Claim(
    repository=REPOSITORY, digest=DIGEST, version="1.2.3", commit=COMMIT,
    builder=BUILDER, workflow=WORKFLOW, family=FAMILY, predicate_type=PREDICATE,
)  # fmt: skip

_FAKE_GH = """#!{python}
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
behaviour = json.loads((here / "behaviour.json").read_text())
(here / "call.json").write_text(json.dumps({{"argv": sys.argv[1:], "env": __import__("os").environ.copy()}}))
time.sleep(behaviour["sleep"])
sys.stderr.write(behaviour["stderr"])
sys.stdout.write(behaviour["stdout"])
sys.exit(behaviour["exit"])
"""


class FakeGh:
    """A stand-in for the gh binary: it answers as told and records how it was called."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "gh"
        self.path.write_text(_FAKE_GH.format(python=sys.executable))
        self.path.chmod(self.path.stat().st_mode | stat.S_IXUSR)
        self.say()

    def say(self, *, stdout: str = "[]", stderr: str = "", exit: int = 0, sleep: float = 0) -> None:
        behaviour = {"stdout": stdout, "stderr": stderr, "exit": exit, "sleep": sleep}
        (self.path.parent / "behaviour.json").write_text(json.dumps(behaviour))

    def call(self) -> dict:
        return json.loads((self.path.parent / "call.json").read_text())

    def was_called(self) -> bool:
        return (self.path.parent / "call.json").exists()


@pytest.fixture
def gh(tmp_path: Path) -> FakeGh:
    directory = tmp_path / "bin"
    directory.mkdir()
    return FakeGh(directory)


def statement_json(claim: Claim = CLAIM, **override: object) -> str:
    """What `gh attestation verify --format json` prints for a bundle that proves `claim`."""
    statement = {
        "subject": [{"name": claim.repository, "digest": {"sha256": claim.digest.removeprefix("sha256:")}}],
        "predicateType": claim.predicate_type,
        "predicate": {
            "family": claim.family,
            "source": {"repository": claim.builder, "ref": f"refs/tags/v{claim.version}", "commit": claim.commit},
        },
    }
    for dotted, value in override.items():
        target = statement
        *parents, last = dotted.split("__")
        for parent in parents:
            target = target[parent]
        target[last] = value
    return json.dumps([{"verificationResult": {"statement": statement}}])


def advertisement(refs: dict[str, str]) -> bytes:
    """A `git-upload-pack` advertisement (protocol v0) in the real wire format: the `# service` header
    packet and a flush, `HEAD` carrying the capability list after its NUL, then one packet per ref —
    an annotated tag's `^{}` peeled line among them — and a closing flush."""

    def packet(payload: bytes) -> bytes:
        return f"{len(payload) + 4:04x}".encode() + payload

    body = packet(b"# service=git-upload-pack\n") + b"0000"
    capabilities = b"\0multi_ack thin-pack side-band side-band-64k ofs-delta shallow include-tag agent=fake\n"
    body += packet(b"9" * 40 + b" HEAD" + capabilities + b"\n")
    for ref, name in refs.items():
        body += packet(f"{name} {ref}\n".encode())
    return body + b"0000"


def sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


class FakeWorld:
    """A fake GitHub and ghcr behind one httpx transport. Tests fill it and read what was asked of it."""

    def __init__(self) -> None:
        self.advertisement: bytes | int = advertisement({})
        self.tags: dict[tuple[str, str], str] = {}  # (repository path, image tag) -> digest
        self.bundles: dict[str, list[bytes]] = {}  # image digest -> bundles beside it
        self.predicate_types: dict[str, str] = {}  # image digest -> the predicate type its bundles carry
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handle), follow_redirects=True)

    def publish(
        self, tag: str, digest: str, *bundles: bytes, repository: str = REPOSITORY, predicate: str = PREDICATE
    ) -> None:
        self.tags[(repository.removeprefix("ghcr.io/"), tag)] = digest
        if bundles:
            self.bundles[digest] = list(bundles)
            self.predicate_types[digest] = predicate

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        if url.host == "github.com":
            if isinstance(self.advertisement, int):
                return httpx.Response(self.advertisement)
            return httpx.Response(200, content=self.advertisement)
        path = url.path
        if path == "/token":
            return httpx.Response(200, json={"token": "anonymous"})
        marker = "/manifests/"
        if marker in path:
            repository, reference = path.removeprefix("/v2/").split(marker, 1)
            if (repository, reference) in self.tags:
                return httpx.Response(200, headers={"Docker-Content-Digest": self.tags[(repository, reference)]})
            fallback = {digest.replace(":", "-"): digest for digest in self.bundles}
            if reference in fallback:
                return self._fallback_index(fallback[reference])
            if reference.startswith("sha256:"):
                return self._bundle_manifest(reference)
            return httpx.Response(404)
        if "/blobs/" in path:
            blob = path.split("/blobs/", 1)[1]
            for bundles in self.bundles.values():
                for bundle in bundles:
                    if sha(bundle.decode()) == blob:
                        return httpx.Response(200, content=bundle)
        return httpx.Response(404)

    def _fallback_index(self, digest: str) -> httpx.Response:
        entries = [
            {
                "digest": sha("manifest:" + bundle.decode()),
                "annotations": {"dev.sigstore.bundle.predicateType": self.predicate_types[digest]},
            }
            for bundle in self.bundles[digest]
        ]
        # An unrelated bundle beside the family one: a verifier must pick the family predicate by annotation.
        entries.append({"digest": sha("manifest:other"), "annotations": {"dev.sigstore.bundle.predicateType": "other"}})
        return httpx.Response(200, json={"manifests": entries})

    def _bundle_manifest(self, manifest_digest: str) -> httpx.Response:
        for bundles in self.bundles.values():
            for bundle in bundles:
                if sha("manifest:" + bundle.decode()) == manifest_digest:
                    return httpx.Response(200, json={"layers": [{"digest": sha(bundle.decode())}]})
        return httpx.Response(404)
