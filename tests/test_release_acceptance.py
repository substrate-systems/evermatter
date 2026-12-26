"""A release cut reads the acceptance journeys' evidence for its exact source and decides on it.

Each test builds the GitHub replies a cut sees: the acceptance runs for a commit, one run's artifact and the
summary inside it. A misread lets a failed journey ship, blocks a release on a provider outage, strands a cut, or reads evidence
for another commit or from an untrusted run as the cut's own.
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from membench.outcome.incidents import acceptance

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_cuts as cuts  # noqa: E402

evidence = cuts.evidence
REPOSITORY = "owner/project"
SOURCE = "a" * 40
OTHER = "b" * 40


def journey(id_: str, status: str, failed: list[str] | None = None) -> dict:
    return {"id": id_, "status": status, "failed_steps": failed or []}


def summary(*journeys: dict, sha: str = SOURCE) -> dict:
    return {"schema": 1, "sha": sha, "actor": "claude", "model": "model-x", "journeys": list(journeys)}


def archive_of(content: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        target.writestr("summary.json", json.dumps(content))
    return buffer.getvalue()


def acceptance_run(run_id: int, *, sha: str = SOURCE, **change) -> dict:
    return {
        "id": run_id,
        "run_attempt": 1,
        "head_sha": sha,
        "head_branch": evidence.cut_branch(SOURCE),
        "event": "workflow_dispatch",
        "path": evidence.ACCEPTANCE_WORKFLOW,
        "workflow_id": 7,
        "status": "completed",
        "conclusion": "success",
        "repository": {"full_name": REPOSITORY},
        "head_repository": {"full_name": REPOSITORY},
        **change,
    }


def github(monkeypatch, runs: list[tuple[dict, dict]], *, digest: str | None = None) -> None:
    """Serve ``runs`` (each a run and the summary its artifact holds) as the GitHub API would."""
    archives = {run["id"]: archive_of(content) for run, content in runs}

    def api(path, *, pages=False):
        if path == "actions/workflows/acceptance.yml":
            return {"id": 7}
        if path.startswith("actions/workflows/acceptance.yml/runs?head_sha="):
            commit = path.split("head_sha=", 1)[1].split("&", 1)[0]
            return [{"workflow_runs": [run for run, _ in runs if run["head_sha"] == commit]}]
        for run, _ in runs:
            if path == f"actions/runs/{run['id']}/attempts/1":
                return run
            if path == f"actions/runs/{run['id']}/artifacts?per_page=100":
                data = archives[run["id"]]
                return [
                    {
                        "artifacts": [
                            {
                                "id": run["id"] * 10,
                                "name": f"acceptance-evidence-{run['id']}-1",
                                "expired": False,
                                "digest": digest or "sha256:" + hashlib.sha256(data).hexdigest(),
                                "workflow_run": {"id": run["id"], "head_sha": run["head_sha"]},
                            }
                        ]
                    }
                ]
        raise AssertionError(path)

    def command(*args, **kwargs):
        artifact_id = int(args[-1].split("/")[-2])
        return archives[artifact_id // 10]

    monkeypatch.setattr(evidence, "api", api)
    monkeypatch.setattr(evidence, "command", command)


def decide(monkeypatch, *summaries: dict, enabled: bool = True, **extra) -> dict:
    """The decision on one completed run per summary."""
    github(monkeypatch, [(acceptance_run(n + 1), content) for n, content in enumerate(summaries)], **extra)
    return evidence.acceptance_decision(evidence.select_acceptance(SOURCE, REPOSITORY)[0], enabled=enabled)


PASSED = summary(journey("j", "passed"))
FAILED = summary(journey("j", "failed", ["s"]))
HUNG = summary(journey("j", "timed-out"))
EXPIRED_LOGIN = summary(journey("j", "harness-fault"))
CAPPED = summary(journey("j", "cap-reached"))
OUTAGE = summary(journey("j", "unavailable"))


@pytest.mark.parametrize(
    ("plays", "outcome", "said"),
    [
        ([PASSED], "verified", "acceptance verified: j"),
        ([FAILED, PASSED], "verified", "acceptance verified: j; passed after one failed play: j (steps s)"),
        ([FAILED, FAILED], "failed", "acceptance failed: j (steps s)"),
        ([FAILED, FAILED, PASSED], "failed", "acceptance failed: j (steps s)"),
        ([OUTAGE, FAILED], "unsettled", "one failed play and no passed one of j (steps s)"),
        ([FAILED, OUTAGE], "unsettled", "one failed play and no passed one of j (steps s)"),
        ([HUNG, OUTAGE], "unsettled", "ran out of time in j"),
        ([EXPIRED_LOGIN, OUTAGE], "unsettled", "could not grade j"),
        ([CAPPED, OUTAGE], "unsettled", "spend cap in j"),
        ([HUNG, PASSED], "verified", "acceptance verified: j; ran out of time at least once: j"),
        ([EXPIRED_LOGIN, PASSED], "verified", "acceptance verified: j"),
        ([OUTAGE, OUTAGE], "unavailable", "acceptance unavailable: the model provider did not serve j"),
        ([], "not-run", "acceptance not run"),
    ],
)
def test_a_journey_is_settled_over_every_run_of_the_source(monkeypatch, plays, outcome, said) -> None:
    # Fails if one chance miss is final, a source is played until green, or an outage hides a failure, a hang or a
    # fault of the runner.
    decision = decide(monkeypatch, *plays)

    assert decision["outcome"] == outcome and said in decision["statement"]
    assert decision["proceed"] is (outcome in ("verified", "unavailable"))
    assert decision["final"] is (outcome in ("verified", "failed"))


def test_one_journey_never_speaks_for_another(monkeypatch) -> None:
    # Fails if a pass, or an outage, of one journey covers another that failed or was not settled.
    outage, hung = journey("one", "unavailable"), journey("two", "timed-out")

    assert decide(monkeypatch, summary(outage, hung))["statement"] == "acceptance unsettled: ran out of time in two"
    decision = decide(monkeypatch, summary(journey("one", "passed"), outage | {"id": "two"}))
    assert (decision["outcome"], decision["statement"]) == (
        "unavailable",
        "acceptance unavailable: the model provider did not serve two",
    )


def test_evidence_for_another_commit_or_of_no_journey_is_no_evidence(monkeypatch) -> None:
    # Fails if a summary for another commit, or one that played nothing, verifies this source.
    forged, empty = summary(journey("j", "passed"), sha=OTHER), summary()

    assert decide(monkeypatch, forged, empty)["outcome"] == "not-run"


def test_a_failed_read_of_github_is_not_a_missing_result(monkeypatch) -> None:
    # Fails if a network fault while reading a failure drops it, so a later pass verifies the source unqualified.
    github(monkeypatch, [(acceptance_run(1), FAILED), (acceptance_run(2), PASSED)])

    def refuse(*args, **kwargs):
        raise cuts.subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(evidence, "command", refuse)
    with pytest.raises(cuts.subprocess.CalledProcessError):
        evidence.select_acceptance(SOURCE, REPOSITORY)


@pytest.mark.parametrize(
    "change",
    [
        {"event": "push"},
        {"path": ".github/workflows/other.yml"},
        {"head_branch": "feature"},
        {"head_branch": "main"},
        {"head_repository": {"full_name": "fork/project"}},
    ],
    ids=["event", "workflow", "branch", "trial-on-main", "fork"],
)
def test_an_untrusted_run_supplies_no_evidence(monkeypatch, change) -> None:
    # Fails if a run from another workflow, event, branch or fork, or a trial run on main, decides a release.
    github(monkeypatch, [(acceptance_run(1, **change), PASSED)])

    assert evidence.select_acceptance(SOURCE, REPOSITORY)[0] == []


def test_an_archive_whose_digest_differs_supplies_no_evidence(monkeypatch) -> None:
    # Fails if an archive that is not the one GitHub recorded is read.
    assert decide(monkeypatch, PASSED, digest="sha256:" + "0" * 64)["outcome"] == "not-run"


def test_the_gate_reads_every_status_the_run_writes() -> None:
    # Fails when the acceptance run gains a status the gate does not read, which would block every cut.
    assert set(acceptance.STATUSES) == set(evidence.ACCEPTANCE_STATUSES)


class Cut:
    """A cut whose dispatches add the next scripted acceptance run; ``gate`` takes the decision."""

    def __init__(self, monkeypatch, results: list[dict], *, enabled: bool = True, runnable: bool = True):
        self.runs: list[tuple[dict, dict]] = []
        self.results, self.dispatched, self.saved = iter(results), [], []
        self.intent = {"source": SOURCE, "branch": evidence.cut_branch(SOURCE)}
        self.monkeypatch = monkeypatch
        monkeypatch.setenv("GH_REPO", REPOSITORY)
        monkeypatch.setenv("GH_TOKEN", "token")
        monkeypatch.setenv("RELEASE_ACCEPTANCE", "on" if enabled else "off")
        monkeypatch.setattr(cuts.time, "sleep", lambda seconds: None)
        monkeypatch.setattr(cuts, "save_intent", lambda pr, intent: self.saved.append(dict(intent)))
        monkeypatch.setattr(cuts, "acceptance_runnable", lambda source: runnable)
        self.serve()

    def serve(self) -> None:
        github(self.monkeypatch, self.runs)
        download = evidence.command

        def command(*args, **kwargs):
            if args[:3] != ("gh", "workflow", "run"):
                return download(*args, **kwargs)
            self.dispatched.append(args)
            self.runs.append((acceptance_run(len(self.runs) + 1), next(self.results)))
            self.serve()
            return b""

        self.monkeypatch.setattr(evidence, "command", command)

    def gate(self, *, merged: bool = False) -> dict:
        return cuts.gate_acceptance({"merged": merged}, self.intent)


def test_the_cut_reruns_an_unsettled_result_on_its_branch_and_stops_at_a_final_one(monkeypatch) -> None:
    # Fails if a wrong block needs a person to clear it, or the run tests another ref than the cut's source.
    cut = Cut(monkeypatch, [EXPIRED_LOGIN, PASSED, PASSED])

    assert cut.gate()["outcome"] == "verified"
    run = ("gh", "workflow", "run", "acceptance.yml", "--ref", evidence.cut_branch(SOURCE))
    assert cut.dispatched == [run, run]
    assert cut.saved[0]["acceptance_requests"] == 1


def test_an_outage_lets_the_cut_proceed_only_after_its_runs_are_spent(monkeypatch) -> None:
    # Fails if a short outage ships an unverified release that one more run would have verified, or if a long one
    # blocks the release.
    assert Cut(monkeypatch, [OUTAGE, PASSED]).gate()["outcome"] == "verified"
    long = Cut(monkeypatch, [OUTAGE] * 9)
    assert (long.gate()["outcome"], len(long.dispatched)) == ("unavailable", cuts.ACCEPTANCE_RUNS)


def test_the_cut_stops_after_its_runs_are_spent(monkeypatch) -> None:
    # Fails if a fault that never clears spends without end, or the error hides the way out.
    cut = Cut(monkeypatch, [EXPIRED_LOGIN] * 9)

    with pytest.raises(ValueError, match=r"could not grade j, after 3 runs; see docs/release.md"):
        cut.gate()
    assert len(cut.dispatched) == cuts.ACCEPTANCE_RUNS


def test_turning_acceptance_off_releases_all_but_a_failed_source_and_says_what_it_saw(monkeypatch) -> None:
    # Fails if the switch ships a source whose journey failed, hides an unsettled result, or still starts a run.
    cut = Cut(monkeypatch, [], enabled=False)
    assert cut.gate()["statement"] == "acceptance unavailable: it is turned off"

    cut.runs.append((acceptance_run(1), HUNG))
    cut.serve()
    assert cut.gate()["statement"] == "acceptance unavailable: it is turned off; its last runs ran out of time in j"

    cut.runs += [(acceptance_run(2), FAILED), (acceptance_run(3), FAILED)]
    cut.serve()
    with pytest.raises(ValueError, match="acceptance failed: j"):
        cut.gate()
    assert cut.dispatched == []


def test_a_cut_that_cannot_run_acceptance_is_not_stranded(monkeypatch) -> None:
    # Fails if a source from before the gate waits for a run that cannot exist.
    assert "predates" in Cut(monkeypatch, [], runnable=False).gate()["statement"]


def test_a_landed_cut_keeps_the_decision_it_landed_on(monkeypatch) -> None:
    # Fails if a retried publication strands a release, or states another result than its write-once record.
    landed = Cut(monkeypatch, [])
    assert landed.gate(merged=True)["proceed"] is True
    landed.intent["acceptance"] = {"outcome": "verified"}
    assert landed.gate(merged=True) == {"outcome": "verified"}
    assert landed.dispatched == []


def test_a_refused_dispatch_is_asked_again_on_the_next_retry(monkeypatch) -> None:
    # Fails if one refused request leaves every retry waiting for a run that GitHub never started.
    cut = Cut(monkeypatch, [])

    def refuse(*args, **kwargs):
        raise cuts.subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(evidence, "command", refuse)
    with pytest.raises(ValueError, match="did not start"):
        cut.gate()
    assert cut.saved[-1]["acceptance_requests"] == 0


def test_a_release_page_states_its_acceptance_once(monkeypatch) -> None:
    # Fails if a release publishes no acceptance statement, or a retried publish repeats it.
    monkeypatch.setenv("GH_REPO", REPOSITORY)
    page = {"id": 5, "body": "## Changes\n"}
    monkeypatch.setattr(evidence, "api", lambda path, **kwargs: page)
    monkeypatch.setattr(cuts, "write_api", lambda method, path, value: page.update(value))
    record = {
        "tag": "v1.2.3",
        "acceptance": {"outcome": "unavailable", "statement": "acceptance unavailable: it is turned off"},
    }

    cuts.annotate_release(record)
    cuts.annotate_release(record)
    assert page["body"] == "## Changes\n\nAcceptance unavailable: it is turned off.\n"

    assert cuts.release_statement({"tag": "v1.2.3"}) is None
