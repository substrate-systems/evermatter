"""One candidate image: fetch its family bundle, check it with gh, and report one of three outcomes.

Verified: the signed proof holds, so the image may join the record. Pending: the proof or the image is not
there yet, or a registry or tag read failed, so the next run tries again and nothing is said. Refused: a proof is
there and any part of its check failed, so the run names the image and ends non-zero. That includes a `gh`
failure of any cause, such as an outage of Sigstore, because `gh`'s error text is never read to tell causes
apart; the logged reason carries it for the operator. A missing proof is never a refusal, because every tag
exists before its image and attestation are published.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .attestation import BundleRefused, Claim, GhUnknown, ShareSpent, verify_bundle
from .registry import Registry, RegistryError


@dataclass(frozen=True)
class Pair:
    """A cell image repository and the GitHub repository that builds it (cellctl.cellImageRepositories)."""

    repository: str
    builder: str


@dataclass(frozen=True)
class Settings:
    """Values that the platform chart sets from operatorDeploy and the admission file."""

    workflow: str
    family: str
    predicate_types: tuple[str, ...]  # the family attestation's accepted predicate types; never empty
    gh: str


@dataclass(frozen=True)
class Verified:
    key: str  # the record's image key: repository@digest
    version: str


@dataclass(frozen=True)
class Pending:
    reason: str


@dataclass(frozen=True)
class Refused:
    reason: str


Outcome = Verified | Pending | Refused


def verify_digest(
    registry: Registry, pair: Pair, digest: str, version: str, commit: str, settings: Settings,
    deadline: float | None = None,
) -> Outcome:
    """Check that the signed proof of pair.repository@digest says the image is release `version`."""
    try:
        bundles = registry.family_bundles(pair.repository, digest, settings.predicate_types, deadline)
    except RegistryError as error:
        return Pending(str(error))
    if not bundles:
        return Pending(f"{pair.repository}@{digest} has no family bundle yet")
    claim = Claim(
        repository=pair.repository,
        digest=digest,
        version=version,
        commit=commit,
        builder=pair.builder,
        workflow=settings.workflow,
        family=settings.family,
        predicate_type="",  # set per bundle below, to the type that bundle carries
    )
    reasons = []
    for predicate_type, bundle in bundles:
        try:
            # gh checks the signed statement's own type against the one passed here, so the registry
            # annotation that picked the type is not trusted: a bundle signed as another type is refused.
            verify_bundle(settings.gh, replace(claim, predicate_type=predicate_type), bundle, deadline)
        except (ShareSpent, GhUnknown) as error:
            # Timing and a gh that never answered are unknown, not a verdict on the proof.
            return Pending(str(error))
        except BundleRefused as error:
            reasons.append(str(error))
            continue
        return Verified(f"{pair.repository}@{digest}", version)
    return Refused(f"{pair.repository}@{digest} as {version}: {'; '.join(reasons)}")


def check_release(
    registry: Registry, pair: Pair, version: str, commit: str, settings: Settings,
    deadline: float | None = None,
) -> Outcome:
    """Resolve the release's family image by its tag, then verify it. `deadline` is a `time.monotonic`
    timestamp: the candidate's own share of the run."""
    tag = f"{version}-{settings.family}"
    try:
        digest = registry.resolve_digest(pair.repository, tag, deadline)
    except RegistryError as error:
        return Pending(str(error))
    if digest is None:
        return Pending(f"{pair.repository}:{tag} is not published")
    return verify_digest(registry, pair, digest, version, commit, settings, deadline)
