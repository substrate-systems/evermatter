"""The gh call and the checks on what it prints. The cryptography is gh's; these tests cover how it is asked."""

from __future__ import annotations

import pytest

from releaseverifier import attestation
from releaseverifier.attestation import BundleRefused, GhUnknown, verify_bundle

from .conftest import (
    BUILDER,
    CLAIM,
    COMMIT,
    DIGEST,
    PREDICATE,
    REPOSITORY,
    WORKFLOW,
    FakeGh,
    statement_json,
)


def test_a_bundle_that_gh_verifies_and_the_statement_matches_is_accepted(gh: FakeGh) -> None:
    gh.say(stdout=statement_json())

    verify_bundle(str(gh.path), CLAIM, b'{"bundle": true}')


def test_gh_is_told_every_value_that_binds_the_bundle_to_this_release(gh: FakeGh) -> None:
    """Defect: a dropped flag lets the bundle of one release vouch for an image as another (version forgery)."""
    gh.say(stdout=statement_json())
    verify_bundle(str(gh.path), CLAIM, b"{}")
    argv = gh.call()["argv"]

    assert argv[:3] == ["attestation", "verify", f"oci://{REPOSITORY}@{DIGEST}"]
    pairs = {argv[i]: argv[i + 1] for i, word in enumerate(argv) if word.startswith("--") and i + 1 < len(argv)}
    assert pairs["--repo"] == BUILDER
    assert pairs["--signer-workflow"] == f"{BUILDER}/{WORKFLOW}"
    assert pairs["--source-ref"] == "refs/tags/v1.2.3"
    assert pairs["--source-digest"] == COMMIT
    assert pairs["--predicate-type"] == PREDICATE
    assert "--deny-self-hosted-runners" in argv


def test_gh_runs_with_no_ambient_credential(gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a token in the Job's environment reaches gh and verification depends on a credential it should not hold."""
    monkeypatch.setenv("GH_TOKEN", "ambient-secret")
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    gh.say(stdout=statement_json())
    verify_bundle(str(gh.path), CLAIM, b"{}")
    env = gh.call()["env"]

    assert "GH_TOKEN" not in env and "KUBERNETES_SERVICE_HOST" not in env
    assert env["XDG_CACHE_HOME"].startswith(env["HOME"])


def test_a_nonzero_gh_refuses_the_bundle_and_names_why(gh: FakeGh) -> None:
    gh.say(exit=1, stderr="Error: verifying with issuer sigstore.dev")

    with pytest.raises(BundleRefused, match="verifying with issuer"):
        verify_bundle(str(gh.path), CLAIM, b"{}")


def test_a_gh_that_hangs_is_killed_and_its_answer_is_unknown_not_a_refusal(gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a stalled TUF fetch is reported as proof failure, so a network outage reads as a forged release."""
    monkeypatch.setattr(attestation, "GH_TIMEOUT_SECONDS", 1)
    gh.say(sleep=30, stdout=statement_json())

    with pytest.raises(GhUnknown, match="did not finish"):
        verify_bundle(str(gh.path), CLAIM, b"{}")


def test_a_missing_gh_binary_refuses_instead_of_crashing_the_run(tmp_path) -> None:
    with pytest.raises(GhUnknown, match="could not run"):
        verify_bundle(str(tmp_path / "no-such-gh"), CLAIM, b"{}")


@pytest.mark.parametrize("output", ["[]", "{}", "not json", "[{}]", '[{"verificationResult": {"statement": {}}}]'])
def test_an_empty_or_malformed_gh_result_is_a_refusal_not_a_pass(gh: FakeGh, output: str) -> None:
    """Defect: gh exits 0 with an empty list and the empty result is read as 'nothing wrong'."""
    gh.say(stdout=output)

    with pytest.raises(BundleRefused):
        verify_bundle(str(gh.path), CLAIM, b"{}")


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"predicate__family": "cuda"}, "family"),
        ({"predicate__source__repository": "other/app"}, "source"),
        ({"predicate__source__ref": "refs/tags/v9.9.9"}, "ref"),
        ({"predicate__source__commit": "d" * 40}, "commit"),
        ({"subject": [{"name": "ghcr.io/other/app", "digest": {"sha256": "a" * 64}}]}, "not about"),
        ({"subject": [{"name": REPOSITORY, "digest": {"sha256": "b" * 64}}]}, "not about"),
    ],
)
def test_a_verified_statement_that_says_something_else_is_refused(gh: FakeGh, override: dict, message: str) -> None:
    """Defect: gh verifies the signature, and a signed statement about another family, repository or ref is accepted."""
    gh.say(stdout=statement_json(**override))

    with pytest.raises(BundleRefused, match=message):
        verify_bundle(str(gh.path), CLAIM, b"{}")
