"""A whole run, from tag discovery through gh to the record patch, against a fake GitHub, ghcr, gh and cluster."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from kubernetes.client.exceptions import ApiException

from releaseverifier import attestation
from releaseverifier.cli import main
from releaseverifier.record import Record
from releaseverifier.registry import Registry
from releaseverifier.runner import run_once, seed_entries
from releaseverifier.verify import Pair, Pending, Settings, verify_digest

from .conftest import (
    BUILDER,
    COMMIT,
    DIGEST,
    FAMILY,
    NEXT_PREDICATE,
    PREDICATE,
    REPOSITORY,
    WORKFLOW,
    FakeGh,
    FakeWorld,
    advertisement,
    statement_json,
)  # fmt: skip

OLD_REPOSITORY, OLD_BUILDER = "ghcr.io/example/old", "example/old"
PAIRS = [Pair(REPOSITORY, BUILDER), Pair(OLD_REPOSITORY, OLD_BUILDER)]
KEY = f"{REPOSITORY}@{DIGEST}"


class FakeApi:
    """The one custom-object API the record uses: a record in memory and every patch it received."""

    def __init__(self, floor: str = "1.0.0", images: dict[str, str] | None = None, reject: ApiException | None = None):
        self.spec = {"floor": floor, "images": images or {f"{REPOSITORY}@sha256:{'0' * 64}": "1.0.0"}}
        self.patches: list[dict] = []
        self.reject = reject

    def get_namespaced_custom_object(self, *args: object, **kwargs: object) -> dict:
        return {"spec": self.spec}

    def patch_namespaced_custom_object(self, group, version, namespace, plural, name, body, **kwargs) -> None:
        if self.reject is not None:
            raise self.reject
        self.patches.append(body)


def _settings(gh: FakeGh) -> Settings:
    return Settings(WORKFLOW, FAMILY, (PREDICATE, NEXT_PREDICATE), str(gh.path))


def _world(*tags: str) -> FakeWorld:
    """A release repository at v1.2.3 (plus `tags`), with 1.2.3's image and family bundle published."""
    world = FakeWorld()
    world.advertisement = advertisement({f"refs/tags/v{tag}": COMMIT for tag in ("1.2.3", *tags)})
    world.publish("1.2.3-cloud", DIGEST, b'{"bundle":"1.2.3"}')
    return world


def _run(world: FakeWorld, api: FakeApi, gh: FakeGh, pairs: list[Pair] | None = None):
    record = Record(api, "exomem-release-policy", "current")  # type: ignore[arg-type]
    with world.client() as client:
        return run_once(record, Registry(client), client, pairs or PAIRS[:1], _settings(gh))


def test_a_verified_release_is_appended_to_the_record_by_merge_patch(gh: FakeGh) -> None:
    gh.say(stdout=statement_json())
    api = FakeApi()

    summary = _run(_world(), api, gh)

    assert api.patches == [{"spec": {"images": {KEY: "1.2.3"}}}]
    assert (summary.verified, summary.exit_code) == (1, 0)


def test_an_image_attested_under_either_accepted_predicate_type_is_verified_with_the_type_it_carries(gh: FakeGh) -> None:
    """Defect: the verifier insists on one type, so a release signed under the new type never joins the record."""
    for predicate in (PREDICATE, NEXT_PREDICATE):
        world = FakeWorld()
        world.advertisement = advertisement({"refs/tags/v1.2.3": COMMIT})
        world.publish("1.2.3-cloud", DIGEST, b'{"bundle":"1.2.3"}', predicate=predicate)
        gh.say(stdout=statement_json())
        api = FakeApi()

        summary = _run(world, api, gh)

        assert (summary.verified, summary.exit_code) == (1, 0)
        argv = gh.call()["argv"]
        assert argv[argv.index("--predicate-type") + 1] == predicate


def test_an_image_attested_under_neither_accepted_predicate_type_is_never_qualified(gh: FakeGh) -> None:
    """Defect: a bundle of some other type, or none, is taken for the family proof and the image joins the record."""
    world = FakeWorld()
    world.advertisement = advertisement({"refs/tags/v1.2.3": COMMIT})
    world.publish("1.2.3-cloud", DIGEST, b'{"bundle":"1.2.3"}', predicate="https://example.test/other/v1")
    gh.say(stdout=statement_json())
    api = FakeApi()

    summary = _run(world, api, gh)

    assert api.patches == [] and not gh.was_called()
    assert (summary.verified, summary.pending) == (0, 1)


def test_a_release_whose_gh_verification_fails_is_named_refused_and_nothing_is_patched(gh: FakeGh) -> None:
    """Defect: a failed verification is skipped quietly or patched anyway, so a forged image joins the record."""
    gh.say(exit=1, stderr="Error: no matching attestations")
    api = FakeApi()

    summary = _run(_world(), api, gh)

    assert api.patches == []
    assert (summary.refused, summary.exit_code) == (1, 1)


def test_a_release_whose_image_or_bundle_is_not_published_yet_is_pending_and_the_run_succeeds(gh: FakeGh) -> None:
    """Defect: a tag exists before its image and attestation, and the quiet window fails the Job every five minutes."""
    world = FakeWorld()
    world.advertisement = advertisement({"refs/tags/v1.2.3": COMMIT, "refs/tags/v1.2.4": COMMIT, "refs/tags/v1.2.5": COMMIT})
    world.publish("1.2.4-cloud", DIGEST)  # image present, family bundle absent; v1.2.3 and v1.2.5 have no image
    api = FakeApi()

    summary = _run(world, api, gh)

    assert api.patches == [] and not gh.was_called()
    assert (summary.pending, summary.refused, summary.exit_code) == (3, 0, 0)


def test_releases_below_the_floor_and_already_recorded_ones_are_not_checked_again(gh: FakeGh) -> None:
    """Defect: every run re-verifies the whole tag history, and a recorded release costs a registry read each time."""
    gh.say(stdout=statement_json())
    world = _world("0.9.0", "1.0.0")  # below the floor and the seeded entry
    world.publish("1.0.0-cloud", DIGEST)
    api = FakeApi(floor="1.0.0", images={f"{REPOSITORY}@sha256:{'0' * 64}": "1.0.0"})

    _run(world, api, gh)

    read_tags = {request.url.path.rsplit("/", 1)[1] for request in world.requests if "/manifests/" in request.url.path}
    assert "1.2.3-cloud" in read_tags
    assert not read_tags & {"0.9.0-cloud", "1.0.0-cloud"}


def test_a_failed_tag_read_for_one_pair_is_a_named_failure_and_the_other_pair_still_runs(
    gh: FakeGh, caplog: pytest.LogCaptureFixture
) -> None:
    """Defect: one repository's outage reads as pending, so a lasting failure stays invisible and green."""
    gh.say(stdout=statement_json())
    world = _world()
    handler = world._handle  # noqa: SLF001 - wrap the fake world to fail only the old repository's tag read

    def failing_old(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503) if request.url.path.startswith("/example/old") else handler(request)

    api = FakeApi()
    record = Record(api, "exomem-release-policy", "current")  # type: ignore[arg-type]
    with httpx.Client(transport=httpx.MockTransport(failing_old), follow_redirects=True) as client:
        summary = run_once(record, Registry(client), client, [PAIRS[1], PAIRS[0]], _settings(gh))

    assert api.patches == [{"spec": {"images": {KEY: "1.2.3"}}}]
    assert (summary.verified, summary.failed, summary.exit_code) == (1, 1, 1)
    assert f"failed: tags of {OLD_BUILDER} could not be read" in caplog.text


def test_the_old_repository_without_an_image_stays_pending_while_the_current_one_records(gh: FakeGh) -> None:
    """Defect: the renamed repository redirects to the new tags but holds no image, and its absence fails the Job."""
    gh.say(stdout=statement_json())
    api = FakeApi()

    summary = _run(_world(), api, gh, PAIRS)

    assert api.patches == [{"spec": {"images": {KEY: "1.2.3"}}}]
    assert (summary.verified, summary.pending, summary.refused, summary.exit_code) == (1, 1, 0, 0)


def test_a_refused_release_does_not_stop_the_releases_after_it(gh: FakeGh) -> None:
    """Defect: the first failure ends the run, so one bad tag blocks every later good release."""
    world = _world("1.2.4")
    world.publish("1.2.4-cloud", "sha256:" + "b" * 64, b'{"bundle":"1.2.4"}')
    # The fake gh proves only 1.2.3: its statement names that release, so 1.2.4's check fails on the statement.
    gh.say(stdout=statement_json())
    api = FakeApi()

    summary = _run(world, api, gh)

    assert api.patches == [{"spec": {"images": {KEY: "1.2.3"}}}]
    assert (summary.verified, summary.refused, summary.exit_code) == (1, 1, 1)


def test_a_full_record_fails_the_run_and_tells_the_operator_to_raise_the_floor(gh: FakeGh, caplog: pytest.LogCaptureFixture) -> None:
    """Defect: the API server refuses the entry and the run stays green, so new releases silently never qualify."""
    gh.say(stdout=statement_json())
    body = json.dumps({"message": "spec.images: Too many: 1025: must have at most 1024 items"})
    api = FakeApi(reject=ApiException(status=422, reason="Unprocessable Entity", http_resp=_Response(body)))

    summary = _run(_world(), api, gh)

    assert (summary.failed, summary.exit_code) == (1, 1)
    assert "raise the floor" in caplog.text and "Too many: 1025" in caplog.text


class _Response:
    def __init__(self, body: str) -> None:
        self.status, self.reason, self.data, self.headers = 422, "Unprocessable Entity", body, {}

    def getheaders(self) -> dict:
        return {}


def test_seed_mode_returns_the_entries_a_release_earns_and_never_calls_the_cluster(gh: FakeGh) -> None:
    gh.say(stdout=statement_json())
    world = _world()
    with world.client() as client:
        entries, summary = seed_entries(Registry(client), client, PAIRS, _settings(gh), "1.2.3")

    assert entries == {KEY: "1.2.3"}
    assert (summary.verified, summary.pending, summary.exit_code) == (1, 1, 0)


def test_seed_mode_with_nothing_verified_exits_nonzero(gh: FakeGh, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Defect: the seed prints an empty object and exits 0, and the operator seeds a record with no entries."""
    world = FakeWorld()
    world.advertisement = advertisement({"refs/tags/v1.2.3": COMMIT})
    monkeypatch.setattr("releaseverifier.cli.new_client", world.client)
    required = ["--repository", f"{REPOSITORY}={BUILDER}", "--workflow", WORKFLOW, "--family", FAMILY,
                "--predicate-type", PREDICATE, "--gh", str(gh.path)]

    assert main(required + ["--release", "v1.2.3", "--print"]) == 1
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("arguments", [["--release", "v1.2.3"], ["--print"], ["--release", "1.2.3", "--print"]])
def test_seed_mode_needs_a_release_tag_and_print_together(arguments: list[str]) -> None:
    """Defect: --release alone would fall through to a run that writes the record."""
    required = ["--repository", f"{REPOSITORY}={BUILDER}", "--workflow", WORKFLOW, "--family", FAMILY, "--predicate-type", PREDICATE]
    with pytest.raises(SystemExit) as stopped:
        main(required + arguments)

    assert stopped.value.code == 2


def test_candidates_are_checked_newest_first_after_the_floor(gh: FakeGh) -> None:
    """Defect: a run that dies part-way through has checked only old releases, and every new one waits
    another five minutes while the newest tags were seen first."""
    world = _world("1.2.4")
    world.publish("1.2.4-cloud", "sha256:" + "b" * 64, b'{"bundle":"1.2.4"}')
    # The fake gh proves only 1.2.3's statement, so 1.2.4's check is refused on the statement.
    gh.say(stdout=statement_json())
    api = FakeApi()

    _run(world, api, gh)

    read_tags = [request.url.path.rsplit("/", 1)[1] for request in world.requests
                 if "/manifests/" in request.url.path and request.url.path.endswith("-cloud")]
    assert read_tags[:2] == ["1.2.4-cloud", "1.2.3-cloud"]


def test_a_candidate_that_keeps_timing_out_cannot_hold_back_the_releases_behind_it(
    gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: oldest-first with one stuck gh spends the whole Job deadline on it, and a release cut
    after it is never reached in any run."""
    monkeypatch.setattr(attestation, "GH_TIMEOUT_SECONDS", 1)
    world = _world("1.2.4")
    world.publish("1.2.4-cloud", "sha256:" + "b" * 64, b'{"bundle":"1.2.4"}')
    gh.say(sleep=30)
    api = FakeApi()
    record = Record(api, "exomem-release-policy", "current")  # type: ignore[arg-type]

    with world.client() as client:
        summary = run_once(record, Registry(client), client, PAIRS[:1], _settings(gh),
                           deadline=time.monotonic() + 1.2)

    # Both candidates got their own slice; each timeout is unknown work for the next run, never proof failure.
    assert (summary.pending, summary.refused, summary.verified) == (2, 0, 0)


def test_a_run_past_its_deadline_leaves_every_candidate_pending(gh: FakeGh) -> None:
    """A run whose time is already spent checks nothing and names the pending work for the next run."""
    gh.say(stdout=statement_json())
    api = FakeApi()
    record = Record(api, "exomem-release-policy", "current")  # type: ignore[arg-type]

    with _world().client() as client:
        summary = run_once(record, Registry(client), client, PAIRS[:1], _settings(gh),
                           deadline=time.monotonic() - 1)

    assert (summary.pending, summary.exit_code) == (1, 0)
    assert not gh.was_called()


def test_a_candidate_whose_share_runs_out_at_the_gh_call_is_pending_not_refused(
    gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a spent share counts as a refusal, so a merely slow run reports a failed proof and
    sends the operator to Sigstore's status page."""
    monkeypatch.setattr(attestation, "GH_TIMEOUT_SECONDS", -1)
    world = _world()
    with world.client() as client:
        outcome = verify_digest(Registry(client), PAIRS[0], DIGEST, "1.2.3", COMMIT, _settings(gh))

    assert isinstance(outcome, Pending)
    assert not gh.was_called()


def test_a_record_read_that_fails_is_one_named_failed_line_and_no_traceback(
    gh: FakeGh, caplog: pytest.LogCaptureFixture
) -> None:
    """Defect: a failed record read crashes with a traceback, so a lasting failure has no named line."""
    api = FakeApi()
    api.spec = "not-a-spec"  # the API answered but the object is unusable

    summary = _run(_world(), api, gh)

    assert (summary.failed, summary.exit_code) == (1, 1)
    assert "failed: the record exomem-release-policy/current could not be read" in caplog.text
    assert "Traceback" not in caplog.text


def test_a_run_whose_incluster_config_cannot_load_fails_with_one_named_line(
    gh: FakeGh, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Defect: running outside a Pod crashes with a traceback instead of the line the runbook names."""
    monkeypatch.setattr("releaseverifier.cli.new_client", lambda: FakeWorld().client())
    monkeypatch.setattr(
        "releaseverifier.cli.k8s_config.load_incluster_config",
        lambda: (_ for _ in ()).throw(OSError("no token file")))
    required = ["--repository", f"{REPOSITORY}={BUILDER}", "--workflow", WORKFLOW, "--family", FAMILY,
                "--predicate-type", PREDICATE, "--gh", str(gh.path)]

    assert main(required) == 1
    assert "failed: the in-cluster Kubernetes configuration could not be loaded" in caplog.text
    assert "Traceback" not in caplog.text


def test_an_entry_the_repository_policy_refuses_names_the_policy_not_the_floor(
    gh: FakeGh, caplog: pytest.LogCaptureFixture
) -> None:
    """Defect: a repository-list refusal is told to raise the floor, which can never fix it."""
    gh.say(stdout=statement_json())
    body = json.dumps({
        "kind": "Status", "status": "Failure", "reason": "Invalid", "code": 422,
        "message": "cellimagequalifications.release.exomem.io \"current\" is invalid: spec.images: Invalid value: "
                   "ValidatingAdmissionPolicy 'exomem-release-verifier-repositories' with binding "
                   "'exomem-release-verifier-repositories' denied request: the repository is not in the set"})
    api = FakeApi(reject=ApiException(status=422, reason="Unprocessable Entity", http_resp=_Response(body)))

    summary = _run(_world(), api, gh)

    assert (summary.failed, summary.exit_code) == (1, 1)
    assert "exomem-release-verifier-repositories" in caplog.text
    assert "raise the floor" not in caplog.text
