"""The signature check: `gh attestation verify` on a bundle fetched from the registry, then the predicate.

`gh` does the cryptography and the identity binding. This module passes it the values that bind a bundle to one
release (the builder repository, its workflow, the tag ref and the tag's commit), and then reads the signed
statement for the claims that `gh` has no flag for. `--source-ref` is what stops a version forgery: it ties the
claimed version to the ref that the workflow ran on, so the bundle of release A cannot vouch for an image as B.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

# `gh` fetches Sigstore's trusted root over TUF and may reach Rekor, so it gets a generous bound of its own.
GH_TIMEOUT_SECONDS = 90
_REASON_TAIL = 400
# One gh home per process: the Sigstore trust root is fetched once per run, not once per verification,
# because gh keeps its TUF cache under HOME. The Job's writable /tmp is where tempfile puts it.
_PROCESS_HOME: Path | None = None


class BundleRefused(Exception):
    """The bundle does not prove the claim. The reason names what failed."""


class ShareSpent(Exception):
    """The candidate's share of the run's deadline is gone; the next run tries again."""


class GhUnknown(Exception):
    """gh gave no verdict on the proof: the call itself timed out or could not start. The next run tries again."""


def _process_home() -> Path:
    global _PROCESS_HOME
    if _PROCESS_HOME is None:
        _PROCESS_HOME = Path(tempfile.mkdtemp(prefix="release-verifier-"))
    return _PROCESS_HOME


@dataclass(frozen=True)
class Claim:
    """What the verifier asks the signed proof to establish for one image."""

    repository: str  # ghcr.io/owner/name
    digest: str  # sha256:<hex>
    version: str  # X.Y.Z
    commit: str  # the commit that tag vX.Y.Z points at
    builder: str  # owner/name of the repository that built it
    workflow: str  # the release workflow's path in the builder
    family: str  # the image family the statement must name
    predicate_type: str  # the family attestation's predicate type


def _gh_environment(home: Path) -> dict[str, str]:
    # An explicit minimal environment: no token reaches `gh`, so it cannot use an ambient credential, and the
    # config and the TUF cache sit under the Job's writable /tmp.
    return {
        "HOME": str(home),
        "GH_CONFIG_DIR": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "GH_TELEMETRY": "false",
        "DO_NOT_TRACK": "1",
        "GH_NO_UPDATE_NOTIFIER": "1",
        "GH_PROMPT_DISABLED": "1",
        "NO_COLOR": "1",
    }


def verify_bundle(gh: str, claim: Claim, bundle: bytes, deadline: float | None = None) -> None:
    """Return when `bundle` proves `claim`, else raise BundleRefused. `deadline` is a `time.monotonic`
    timestamp — the candidate's own share of the run — which bounds the gh wait further."""
    home = _process_home()
    timeout = GH_TIMEOUT_SECONDS if deadline is None else min(GH_TIMEOUT_SECONDS, deadline - time.monotonic())
    if timeout <= 0:
        raise ShareSpent("the candidate's share of the run is spent")
    with tempfile.TemporaryDirectory(prefix="bundle-", dir=home) as work:
        bundle_file = Path(work) / "bundle.json"
        bundle_file.write_bytes(bundle)
        command = [
            gh, "attestation", "verify", f"oci://{claim.repository}@{claim.digest}",
            "--bundle", str(bundle_file),
            "--repo", claim.builder,
            "--signer-workflow", f"{claim.builder}/{claim.workflow}",
            "--source-ref", f"refs/tags/v{claim.version}",
            "--source-digest", claim.commit,
            "--predicate-type", claim.predicate_type,
            "--deny-self-hosted-runners",
            "--format", "json",
        ]  # fmt: skip
        try:
            result = subprocess.run(  # noqa: S603 - a fixed argument list, no shell
                command, env=_gh_environment(home), capture_output=True, text=True,
                timeout=timeout, check=False, stdin=subprocess.DEVNULL,
            )  # fmt: skip
        except subprocess.TimeoutExpired as error:
            raise GhUnknown(f"gh did not finish within {timeout:.0f} s") from error
        except OSError as error:
            raise GhUnknown(f"gh could not run: {error}") from error
    if result.returncode != 0:
        # Every non-zero exit is a refusal: telling an outage from a forgery would mean matching gh's error text.
        raise BundleRefused(f"gh refused the bundle: {result.stderr.strip()[-_REASON_TAIL:]}")
    _check_statements(claim, result.stdout)


def _check_statements(claim: Claim, output: str) -> None:
    try:
        results = json.loads(output)
    except ValueError as error:
        raise BundleRefused("gh printed no JSON result") from error
    if not isinstance(results, list) or not results:
        raise BundleRefused("gh verified no attestation")
    for result in results:
        try:
            statement = result["verificationResult"]["statement"]
            subjects = {(s["name"], s["digest"]["sha256"]) for s in statement["subject"]}
            predicate = statement["predicate"]
            family = predicate["family"]
            source = predicate["source"]
            source_repository, source_ref, source_commit = source["repository"], source["ref"], source["commit"]
        except (KeyError, TypeError) as error:
            raise BundleRefused(f"the verified statement lacks a field: {error!r}") from error
        wanted = (claim.repository, claim.digest.removeprefix("sha256:"))
        if wanted not in subjects:
            raise BundleRefused(f"the statement is not about {claim.repository}@{claim.digest}")
        if family != claim.family:
            raise BundleRefused(f"the statement names family {family!r}, not {claim.family!r}")
        if source_repository != claim.builder:
            raise BundleRefused(f"the statement names source {source_repository!r}, not {claim.builder!r}")
        if source_ref != f"refs/tags/v{claim.version}":
            raise BundleRefused(f"the statement names ref {source_ref!r}, not refs/tags/v{claim.version}")
        if source_commit != claim.commit:
            raise BundleRefused(f"the statement names commit {source_commit!r}, not the tag's {claim.commit!r}")
