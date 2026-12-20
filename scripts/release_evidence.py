#!/usr/bin/env python3
"""Record authentic Full evidence, select matching trees and refresh release checks."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

# These names and events are the repository's closed Actions/release protocol.
WORKFLOW = ".github/workflows/ci.yml"
AUTOMATION = ".github/workflows/release-evidence-automation.yml"
RELEASE_BRANCH = "release-please--branches--main"
FULL_EVENTS = ("workflow_dispatch", "schedule")
# The cut controller pushes a release's post-release metadata to main from this branch family.
RECONCILE_PREFIX = "release-reconcile/"
# The merge queue's candidate branches and its commit status (scripts/merge_queue.py).
MERGE_QUEUE_PREFIX = "merge-queue/"
CUT_PREFIX = "release-cuts/"
# Each accepted release adds its write-once origin record here in its reconciliation commit.
RELEASE_ORIGINS = ".github/release-cuts"
MERGE_QUEUE_CONTEXT = "merge queue"
# Full's required package-build job checks lock, Cloud output and committed plugin content/version.
PACKAGE_CHECKS = "release-packages-v1"
# Release PR checks take about 2 minutes after a re-run; 20 minutes bounds a stuck one.
CHECK_POLLS, CHECK_POLL_SECONDS = 60, 20
# The acceptance journeys' run on a candidate (benchmarks/membench/outcome/incidents/acceptance.py).
ACCEPTANCE_WORKFLOW = ".github/workflows/acceptance.yml"
ACCEPTANCE_ARTIFACT = "acceptance-evidence-"
ACCEPTANCE_SUMMARY = "summary.json"
ACCEPTANCE_SCHEMA = 1
# A journey's status, as acceptance.py STATUSES writes it; tests/test_release_acceptance.py keeps the two sets equal.
# These stop a cut until another run settles the journey, with the words that name what happened.
ACCEPTANCE_UNSETTLED = {
    "timed-out": "ran out of time in",
    "harness-fault": "could not grade",
    "cap-reached": "stopped at its spend cap in",
}
ACCEPTANCE_STATUSES = ("passed", "failed", "unavailable", *ACCEPTANCE_UNSETTLED)


def ci_scope(event_name: str, event: dict) -> dict[str, bool]:
    """One policy owns release-PR targeting and the scheduled/manual Full scope."""
    pr = event.get("pull_request", {})
    # GitHub's PR schema fixes these types; a malformed payload cannot name the release PR.
    if event_name == "pull_request" and (
        not isinstance(pr, dict) or not isinstance(pr.get("head"), dict)
    ):
        raise ValueError("pull request scope requires the GitHub PR schema")
    base = pr.get("base", {}).get("ref", "")
    head = pr.get("head", {}).get("ref", "")
    reconcile = event_name == "pull_request" and base == "main" and head.startswith(
        RECONCILE_PREFIX
    )
    release = reconcile or (
        event_name == "pull_request"
        and (
            head == RELEASE_BRANCH
            or (base.startswith(CUT_PREFIX) and head == f"release-please--branches--{base}")
        )
    )
    # A merge queue dispatch (scripts/merge_queue.py) runs what a push to main runs, not Full.
    queued = bool((event.get("inputs") or {}).get("queue"))
    full = event_name in FULL_EVENTS and not queued
    return {"full": full, "release": release, "reconcile": reconcile}


def full_dispatch_refusal(event_name: str, event: dict) -> str | None:
    """Full runs on main, on schedule and on release cuts, never on a feature branch.

    A Full run takes about 90 jobs; on a feature branch it holds the shared runner pool and
    delays the merge queue and release cuts. A merge queue dispatch is not Full.
    """
    if event_name != "workflow_dispatch":
        return None
    branch = str(event.get("ref", "")).removeprefix("refs/heads/")
    if (event.get("inputs") or {}).get("queue"):
        # The queue input selects the push-to-main tier, so only the queue's own branches carry it.
        if branch.startswith(MERGE_QUEUE_PREFIX):
            return None
        return f"Only a {MERGE_QUEUE_PREFIX} branch may pass the queue input, not {branch!r}."
    if branch == "main" or branch.startswith(CUT_PREFIX):
        return None
    return (
        f"Full runs only on main, on schedule and on release cuts, not on {branch!r}. "
        "To prove a fix to a Full-only check, fix forward on main and dispatch Full there."
    )


def event_payload() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    return json.loads(Path(path).read_text()) if path else {}


def command(*args: str, env: dict | None = None, cwd: Path | None = None) -> bytes:
    return subprocess.check_output(args, env=env, cwd=cwd, timeout=180)


def api(path: str, *, pages: bool = False):
    args = ["gh", "api", f"repos/{os.environ['GH_REPO']}/{path}"]
    if pages:
        args.extend(("--paginate", "--slurp"))
    return json.loads(command(*args))


def runs(commit: str) -> list[dict]:
    return [
        run
        for page in api(f"actions/workflows/ci.yml/runs?head_sha={commit}&per_page=100", pages=True)
        for run in page["workflow_runs"]
    ]


def trusted_full(run: dict, repository: str, workflow_id: int) -> bool:
    return (
        run.get("event") in FULL_EVENTS
        # Merge queue runs are dispatches too, but run only what a push to main runs.
        and not (run.get("head_branch") or "").startswith(MERGE_QUEUE_PREFIX)
        and run.get("path") == WORKFLOW
        and run.get("workflow_id") == workflow_id
        and (run.get("repository") or {}).get("full_name") == repository
        and (run.get("head_repository") or {}).get("full_name") == repository
    )


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def main_full_due(repository: str, hours: float) -> tuple[bool, str]:
    """A release cut reuses Full evidence on main (release_cuts.py pick-source); keep it recent.

    Full on main is due when no Full run on main or on a cut is queued or running, none has
    tested main's current commit, no release-evidence run is in progress, and no Full run on
    main started within `hours` since the newest release reconciliation. pick-source accepts
    only evidence created after that reconciliation, so older runs cannot serve the next cut.
    Returns the decision and its reason.
    """
    workflow_id = api("actions/workflows/ci.yml")["id"]
    latest = [
        run
        for event in FULL_EVENTS
        for run in api(f"actions/workflows/ci.yml/runs?event={event}&per_page=100")["workflow_runs"]
        if (
            run.get("head_branch") == "main"
            or (run.get("head_branch") or "").startswith(CUT_PREFIX)
        )
        and trusted_full(run, repository, workflow_id)
    ]
    if any(run["status"] != "completed" for run in latest):
        return False, "a Full run on main or on a cut is queued or running"
    tip = api("commits/main")["sha"]
    if any(run["head_sha"] == tip for run in latest):
        return False, f"a Full run already tested main's commit {tip}"
    # An open cut's controller runs until its reconciliation is on main; a Full run before
    # then could not serve the next cut (about 90 jobs wasted). When this fires wrongly, on a
    # short evidence callback or a stalled controller, the dispatch waits for the next landing
    # or scheduled check, and the next cut may run its own Full instead.
    running = api(f"actions/workflows/{Path(AUTOMATION).name}/runs?status=in_progress&per_page=1")
    if running["total_count"]:
        return False, "a release-evidence run, such as an open cut, is in progress"
    reconciled = api(f"commits?sha=main&path={RELEASE_ORIGINS}&per_page=1")
    since = (
        _timestamp(reconciled[0]["commit"]["committer"]["date"])
        if reconciled
        else datetime.min.replace(tzinfo=UTC)
    )
    usable = [
        run
        for run in latest
        if run.get("head_branch") == "main" and _timestamp(run["created_at"]) >= since
    ]
    newest = max(usable, key=lambda run: run["created_at"], default=None)
    if newest is None:
        return True, "no Full run on main since the newest release reconciliation"
    if datetime.now(UTC) - _timestamp(newest["created_at"]) > timedelta(hours=hours):
        return True, f"main's newest usable Full run started more than {hours:g} h ago"
    return False, f"main's newest usable Full run started within {hours:g} h"


def legacy_workflow(commit: str) -> bool:
    """Old source has no receipt writer; new missing receipts must use full fallback."""
    root = api(f"git/trees/{commit}")["tree"]
    scripts = next((entry for entry in root if entry["path"] == "scripts"), None)
    return scripts is None or not any(
        entry["path"] == Path(__file__).name for entry in api(f"git/trees/{scripts['sha']}")["tree"]
    )


def read_receipt(run: dict, repository: str) -> dict | None:
    run_id, latest_attempt = str(run["id"]), int(run["run_attempt"])
    prefix = f"full-ci-evidence-{run_id}-"
    artifacts = [
        artifact
        for page in api(f"actions/runs/{run_id}/artifacts?per_page=100", pages=True)
        for artifact in page["artifacts"]
        if artifact["name"].startswith(prefix)
    ]
    if not artifacts:
        return None
    for artifact in reversed(artifacts):
        try:
            # Artifact names encode the issuing attempt, not the successful retry.
            attempt = int(artifact["name"].removeprefix(prefix))
            identity = artifact.get("workflow_run") or {}
            if (
                artifact["expired"]
                or not 1 <= attempt <= latest_attempt
                or identity.get("id") != run["id"]
                or identity.get("head_sha") != run["head_sha"]
            ):
                raise ValueError("Full evidence artifact identity is unavailable or mismatched")
            issuer = api(f"actions/runs/{run_id}/attempts/{attempt}")
            if (
                issuer["id"] != run["id"]
                or issuer["run_attempt"] != attempt
                or issuer["head_sha"] != run["head_sha"]
                or not trusted_full(issuer, repository, run["workflow_id"])
            ):
                raise ValueError("Full evidence issuing attempt differs")
            gates = [
                job
                for page in api(
                    f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=30", pages=True
                )
                for job in page["jobs"]
                if job["name"] == "required CI gate" and job["conclusion"] == "success"
            ]
            if (
                len(gates) != 1
                or gates[0]["started_at"] < issuer["run_started_at"]
                or not gates[0]["started_at"] <= artifact["created_at"] <= gates[0]["completed_at"]
            ):
                raise ValueError("Full receipt has no successful issuing gate")
            archive = command(
                "gh", "api", f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"
            )
            if (
                artifact.get("digest")
                and artifact["digest"] != "sha256:" + hashlib.sha256(archive).hexdigest()
            ):
                raise ValueError("Full evidence archive digest differs")
            with zipfile.ZipFile(io.BytesIO(archive)) as files:
                receipt = json.loads(files.read("full-ci-evidence.json"))
            if not isinstance(receipt, dict):
                raise ValueError("Full evidence receipt must be an object")
            expected = {
                "repository": repository,
                "workflow": WORKFLOW,
                "run_id": run_id,
                "run_attempt": str(attempt),
                "event": run["event"],
                "scope": "full",
            }
            if any(receipt.get(key) != value for key, value in expected.items()):
                raise ValueError("Full evidence receipt does not match its producer")
            tested = api(f"commits/{receipt['tested_commit']}")
            if tested["commit"]["tree"]["sha"] != receipt.get("tested_tree"):
                raise ValueError("Full receipt tree differs from its tested commit")
            if receipt["tested_commit"] != run["head_sha"]:
                raise ValueError("Full receipt commit differs from its producer")
            return {
                **receipt,
                "artifact_id": artifact["id"],
                "successful_attempt": str(latest_attempt),
            }
        except (
            subprocess.CalledProcessError,
            ValueError,
            KeyError,
            TypeError,
            zipfile.BadZipFile,
        ) as error:
            print(
                f"artifact {artifact['id']} cannot supply Full evidence: {error}", file=sys.stderr
            )
    raise ValueError("no authentic Full receipt remains for this run")


def evidence_sources(source: str, repository: str) -> tuple[str, set[str]]:
    commit = api(f"commits/{source}")
    tree = commit["commit"]["tree"]["sha"]
    candidates = {source}
    for pr in api(f"commits/{source}/pulls"):
        if (
            pr.get("merged_at")
            and pr.get("merge_commit_sha") == source
            and pr["base"]["ref"] == "main"
            and (pr["head"].get("repo") or {}).get("full_name") == repository
        ):
            candidates.add(pr["head"]["sha"])
    return tree, candidates


def full_inflight(source: str, repository: str) -> bool:
    """A matching source-PR producer also prevents a duplicate fallback after squash."""
    workflow_id = api("actions/workflows/ci.yml")["id"]
    tree, candidates = evidence_sources(source, repository)
    for candidate in candidates:
        if candidate != source and api(f"commits/{candidate}")["commit"]["tree"]["sha"] != tree:
            continue
        if any(
            trusted_full(run, repository, workflow_id)
            and run["head_sha"] == candidate
            and run["status"] in ("queued", "in_progress")
            for run in runs(candidate)
        ):
            return True
    return False


def select_evidence(source: str, repository: str) -> dict | None:
    workflow_id = api("actions/workflows/ci.yml")["id"]
    tree, candidates = evidence_sources(source, repository)
    for candidate in sorted(candidates):
        for run in runs(candidate):
            if run.get("head_sha") != candidate or not trusted_full(run, repository, workflow_id):
                continue
            if run.get("status") != "completed" or run.get("conclusion") != "success":
                continue
            try:
                exact = api(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}")
                if (
                    not trusted_full(exact, repository, workflow_id)
                    or exact.get("status") != "completed"
                    or exact.get("conclusion") != "success"
                    or any(
                        exact.get(key) != run.get(key) for key in ("id", "run_attempt", "head_sha")
                    )
                ):
                    continue
                receipt = read_receipt(exact, repository)
                if receipt is not None:
                    if receipt.get("tested_tree") == tree:
                        return {**receipt, "source_commit": source}
                elif (
                    exact["event"] in FULL_EVENTS
                    and candidate == source
                    and exact["head_branch"] == "main"
                    and legacy_workflow(source)
                ):
                    return {
                        "repository": repository,
                        "workflow": WORKFLOW,
                        "run_id": str(run["id"]),
                        "run_attempt": str(run["run_attempt"]),
                        "event": run["event"],
                        "scope": "full",
                        "tested_commit": source,
                        "tested_tree": tree,
                        "source_commit": source,
                        "contract": "legacy-exact-main",
                    }
            except (
                subprocess.CalledProcessError,
                ValueError,
                KeyError,
                zipfile.BadZipFile,
            ) as error:
                print(f"run {run['id']} cannot supply Full evidence: {error}", file=sys.stderr)
    return None


def trusted_acceptance(run: dict, repository: str, workflow_id: int) -> bool:
    """A run of acceptance.yml dispatched on the cut branch of the commit it tested.

    A trial run on main never counts: a source that failed there twice could otherwise not be released.
    """
    return (
        run.get("event") == "workflow_dispatch"
        and run.get("head_branch") == cut_branch(run["head_sha"])
        and run.get("path") == ACCEPTANCE_WORKFLOW
        and run.get("workflow_id") == workflow_id
        and (run.get("repository") or {}).get("full_name") == repository
        and (run.get("head_repository") or {}).get("full_name") == repository
    )


def read_acceptance(run: dict, attempt: int, repository: str) -> dict:
    """The authentic acceptance summary that attempt ``attempt`` of ``run`` uploaded; raises when there is none."""
    run_id = str(run["id"])
    name = f"{ACCEPTANCE_ARTIFACT}{run_id}-{attempt}"
    artifacts = [
        artifact
        for page in api(f"actions/runs/{run_id}/artifacts?per_page=100", pages=True)
        for artifact in page["artifacts"]
        if artifact["name"] == name
    ]
    if len(artifacts) != 1:
        raise ValueError(f"run {run_id} attempt {attempt} has no single {name} artifact")
    artifact = artifacts[0]
    identity = artifact.get("workflow_run") or {}
    if (
        artifact["expired"]
        or identity.get("id") != run["id"]
        or identity.get("head_sha") != run["head_sha"]
    ):
        raise ValueError("acceptance artifact identity is unavailable or mismatched")
    issuer = api(f"actions/runs/{run_id}/attempts/{attempt}")
    if (
        issuer["id"] != run["id"]
        or issuer["run_attempt"] != attempt
        or issuer["head_sha"] != run["head_sha"]
        or not trusted_acceptance(issuer, repository, run["workflow_id"])
    ):
        raise ValueError("acceptance issuing attempt differs")
    archive = command("gh", "api", f"repos/{repository}/actions/artifacts/{artifact['id']}/zip")
    digest = "sha256:" + hashlib.sha256(archive).hexdigest()
    if artifact.get("digest") and artifact["digest"] != digest:
        raise ValueError("acceptance archive digest differs")
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        summary = json.loads(files.read(ACCEPTANCE_SUMMARY))
    if not isinstance(summary, dict) or summary.get("schema") != ACCEPTANCE_SCHEMA:
        raise ValueError("acceptance summary has another layout")
    if summary.get("sha") != run["head_sha"]:
        raise ValueError("acceptance summary names another commit than its run tested")
    if not summary["journeys"] or any(
        entry["status"] not in ACCEPTANCE_STATUSES for entry in summary["journeys"]
    ):
        raise ValueError("acceptance summary has no journey, or a status the gate does not read")
    return {
        "workflow": ACCEPTANCE_WORKFLOW,
        "run_id": run_id,
        "run_attempt": str(attempt),
        "artifact_id": artifact["id"],
        "digest": digest,
        "summary": summary,
    }


def select_acceptance(
    source: str, repository: str, seen: dict | None = None
) -> tuple[list[dict], bool, int]:
    """The acceptance evidence for ``source``: (one entry per run attempt, pending, runs).

    ``pending`` is true while a run for ``source`` has not completed, and ``runs`` counts the trusted ones. ``seen``
    keeps what a caller that polls has read. A run that holds no valid evidence supplies none; a failed read of
    GitHub raises, so a result that exists is never left out.
    """
    seen = {} if seen is None else seen
    workflow = f"actions/workflows/{Path(ACCEPTANCE_WORKFLOW).name}"
    workflow_id = api(workflow)["id"]
    found = sorted(
        (
            run
            for page in api(f"{workflow}/runs?head_sha={source}&per_page=100", pages=True)
            for run in page["workflow_runs"]
            if run.get("head_sha") == source and trusted_acceptance(run, repository, workflow_id)
        ),
        key=lambda run: run["id"],
    )
    completed = [run for run in found if run.get("status") == "completed"]
    for run in completed:
        for attempt in range(1, int(run["run_attempt"]) + 1):
            if (run["id"], attempt) in seen:
                continue
            try:
                read = read_acceptance(run, attempt, repository)
            except (ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
                print(
                    f"run {run['id']} attempt {attempt} cannot supply acceptance evidence: {error}",
                    file=sys.stderr,
                )
                read = None
            seen[run["id"], attempt] = read
    return [read for read in seen.values() if read], len(completed) < len(found), len(found)


def settle_journeys(plays: list[dict]) -> list[dict]:
    """Each journey's status over every play of the source, whatever their order, and the steps that failed in any.

    Two failed plays fail a journey, and otherwise one passed play passes it. One failed play with no passed one is
    ``failed-once``. A journey is ``unavailable`` only when the provider served none of its plays, so an outage
    never hides a failure, a hang or a fault of the runner.
    """
    entries: dict[str, list[dict]] = {}
    for found in plays:
        for entry in found["summary"]["journeys"]:
            entries.setdefault(entry["id"], []).append(entry)
    settled = []
    for id_, played in entries.items():
        statuses = [entry["status"] for entry in played]
        if statuses.count("failed") > 1:
            status = "failed"
        elif "passed" in statuses:
            status = "passed"
        elif "failed" in statuses:
            status = "failed-once"
        else:
            status = next((s for s in reversed(statuses) if s != "unavailable"), "unavailable")
        missed = dict.fromkeys(step for entry in played for step in entry.get("failed_steps") or ())
        settled.append({
            "id": id_, "status": status, "failed_steps": list(missed), "timed_out": "timed-out" in statuses,
        })
    return settled


def acceptance_unavailable(reason: str) -> dict:
    """The decision of a cut that proceeds with no acceptance result, and why."""
    return {
        "outcome": "unavailable",
        "proceed": True,
        "final": True,
        "statement": f"acceptance unavailable: {reason}",
        "journeys": [],
    }


def acceptance_decision(plays: list[dict], *, enabled: bool) -> dict:
    """What the acceptance evidence decides for a cut, and the sentence its release states.

    ``proceed`` says whether the cut may land, and ``final`` whether no further run is due. A failed journey stops
    the cut, also after acceptance is turned off. Turned off, anything short of a failure or a full pass proceeds, and
    the release says so.
    """
    settled = settle_journeys(plays)

    def named(status: str) -> str:
        return ", ".join(
            entry["id"] + (f" (steps {', '.join(entry['failed_steps'])})" if entry["failed_steps"] else "")
            for entry in settled
            if entry["status"] == status
        )

    words = {"failed-once": "saw one failed play and no passed one of", **ACCEPTANCE_UNSETTLED}
    unsettled = "; ".join(f"{said} {named(status)}" for status, said in words.items() if named(status))
    if named("failed"):
        outcome, proceed, final, said = "failed", False, True, f"acceptance failed: {named('failed')}"
    elif settled and all(entry["status"] == "passed" for entry in settled):
        said = "acceptance verified: " + ", ".join(entry["id"] for entry in settled)
        once = "; ".join(
            f"{entry['id']} (steps {', '.join(entry['failed_steps'])})" for entry in settled if entry["failed_steps"]
        )
        outcome, proceed, final = "verified", True, True
        said += f"; passed after one failed play: {once}" if once else ""
        # A hang can be the product's, so a later pass never hides it.
        hung = ", ".join(entry["id"] for entry in settled if entry["timed_out"])
        said += f"; ran out of time at least once: {hung}" if hung else ""
    elif not enabled:
        return acceptance_unavailable("it is turned off" + (f"; its last runs {unsettled}" if unsettled else ""))
    elif unsettled:
        outcome, proceed, final, said = "unsettled", False, False, f"acceptance unsettled: {unsettled}"
    elif settled:
        outcome, proceed, final = "unavailable", True, False
        said = f"acceptance unavailable: the model provider did not serve {named('unavailable')}"
    else:
        outcome, proceed, final, said = "not-run", False, False, "acceptance not run: no run left a result"
    return {
        "outcome": outcome,
        "proceed": proceed,
        "final": final,
        "statement": said,
        "journeys": settled,
        "actor": plays[-1]["summary"].get("actor") if plays else None,
        "model": plays[-1]["summary"].get("model") if plays else None,
        "evidence": [
            {key: found[key] for key in ("workflow", "run_id", "run_attempt", "artifact_id", "digest")}
            for found in plays
        ],
    }


def release_pr(number: int, base: str, head: str | None = None) -> dict:
    pr = api(f"pulls/{number}")
    if (
        pr["state"] != "open"
        or pr["base"]["ref"] != cut_branch(base)
        or pr["base"]["sha"] != base
        or pr["head"]["ref"] != f"release-please--branches--{cut_branch(base)}"
        or pr["head"]["repo"]["full_name"] != os.environ["GH_REPO"]
        or (head is not None and pr["head"]["sha"] != head)
    ):
        raise ValueError("release PR source or reviewed head changed")
    return pr


def cut_branch(source: str) -> str:
    """The full Git object name is the cut's immutable, collision-free identity."""
    # Git's SHA-1 wire format is fixed by this repository's object format.
    if len(source) != 40 or any(char not in "0123456789abcdef" for char in source):
        raise ValueError("select a full lowercase source commit SHA")
    return f"{CUT_PREFIX}{source}"


def reconcile_branch(source: str) -> str:
    """The branch from which the cut controller proposes a release's metadata to main."""
    cut_branch(source)
    return RECONCILE_PREFIX + source


def optional_api(path: str):
    result = subprocess.run(
        ("gh", "api", f"repos/{os.environ['GH_REPO']}/{path}"),
        capture_output=True,
        timeout=60,
    )
    if result.returncode:
        # gh's documented HTTP diagnostic distinguishes absence from denied or failed reads.
        if "HTTP 404" in result.stderr.decode(errors="replace"):
            return None
        raise ValueError(result.stderr.decode(errors="replace").strip())
    return json.loads(result.stdout)


def main_check_policy() -> list[dict]:
    """The public branch endpoint exposes classic required contexts and App identities."""
    protection = api("branches/main").get("protection", {})
    checks = protection.get("required_status_checks", {}).get("checks", [])
    policy = [{"context": check["context"], "app_id": check.get("app_id")} for check in checks]
    if not policy:
        raise ValueError("main has no readable required-check policy; no cut can land")
    return sorted(policy, key=lambda check: (check["context"], check.get("app_id") or -1))


def release_pr_check_policy() -> list[dict]:
    """Main's required checks for a release PR, which lands on its cut branch, not main.

    The merge queue gates only what lands on main and never reads a PR on another
    base, so its status never appears on a release PR. Full evidence covers that tree.
    """
    return [check for check in main_check_policy() if check["context"] != MERGE_QUEUE_CONTEXT]


def inherited_checks(head: str, policy: list[dict]) -> list[dict] | None:
    """An absent context or foreign App is pending, never an empty-list success."""
    if not policy:
        raise ValueError("required-check policy is empty")
    checks = [
        check
        for page in api(f"commits/{head}/check-runs?per_page=100", pages=True)
        for check in page["check_runs"]
    ]
    statuses = [
        status
        for page in api(f"commits/{head}/status?per_page=100", pages=True)
        for status in page["statuses"]
    ]
    result = []
    for required in policy:
        matches = [
            check
            for check in checks
            if check["name"] == required["context"]
            and (
                required.get("app_id") in (None, -1)
                or check.get("app", {}).get("id") == required["app_id"]
            )
        ]
        if matches:
            latest = max(matches, key=lambda check: check.get("id", 0))
            if latest["status"] != "completed":
                return None
            bucket = "pass" if latest["conclusion"] == "success" else "fail"
        else:
            matching_statuses = [
                status
                for status in statuses
                if status["context"] == required["context"] and required.get("app_id") in (None, -1)
            ]
            if not matching_statuses:
                return None
            latest = max(matching_statuses, key=lambda status: status.get("id", 0))
            if latest["state"] == "pending":
                return None
            bucket = "pass" if latest["state"] == "success" else "fail"
        result.append({"name": required["context"], "bucket": bucket})
    return result


def bind_evidence(intent: dict, selected: dict) -> dict:
    previous = intent.get("evidence")
    # Producer identity stays fixed even if GitHub later reports another successful retry.
    identity = (
        "repository",
        "workflow",
        "run_id",
        "run_attempt",
        "tested_commit",
        "tested_tree",
        "source_commit",
        "artifact_id",
        "contract",
        "package_checks",
    )
    if previous is not None and any(previous.get(key) != selected.get(key) for key in identity):
        raise ValueError("the cut already names a different Full producer")
    return previous if previous is not None else selected


def validate_predecessor(source: str, version: str, previous: dict) -> None:
    try:
        if version != previous["version"]:
            raise ValueError("version differs")
        command("git", "merge-base", "--is-ancestor", previous["reconciliation_commit"], source)
    except (ValueError, subprocess.CalledProcessError) as error:
        raise ValueError("source must contain the preceding reconciliation and version") from error


def require_evidence(source: str, repository: str) -> dict:
    selected = select_evidence(source, repository)
    if selected is None:
        raise ValueError(f"no complete Full evidence for {source}; resume its selected release cut")
    return selected


def refresh_checks(repository: str) -> None:
    for page in api("pulls?state=open&per_page=100", pages=True):
        for pr in page:
            source = pr["base"]["sha"]
            branch = pr["base"]["ref"]
            if pr["head"]["ref"] != f"release-please--branches--{branch}":
                continue
            if branch != cut_branch(source) and branch != "main":
                continue
            if select_evidence(source, repository) is None:
                continue
            for run in runs(pr["head"]["sha"]):
                if (
                    run["event"] == "pull_request"
                    and run["head_sha"] == pr["head"]["sha"]
                    and run["status"] == "completed"
                    and run["conclusion"] == "failure"
                ):
                    command("gh", "run", "rerun", str(run["id"]), "--failed")
                    print(f"re-ran failed release checks from run {run['id']}")
                    break


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    # The command names are this helper's closed CLI protocol.
    parser.add_argument("command", choices=("scope", "record", "select", "refresh", "main-full"))
    parser.add_argument("--source")
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    repository = os.environ.get("GH_REPO") or os.environ["GITHUB_REPOSITORY"]
    os.environ["GH_REPO"] = repository
    if args.command == "scope":
        event = event_payload()
        refusal = full_dispatch_refusal(os.environ["GITHUB_EVENT_NAME"], event)
        if refusal:
            print(f"::error::{refusal}")
            return 1
        selected = ci_scope(os.environ["GITHUB_EVENT_NAME"], event)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key, value in selected.items():
                output.write(f"{key}={str(value).lower()}\n")
    elif args.command == "record":
        event = event_payload()
        if not ci_scope(os.environ["GITHUB_EVENT_NAME"], event)["full"] or args.output is None:
            parser.error("record requires Full scope and --output")
        receipt = {
            "repository": repository,
            "workflow": WORKFLOW,
            "run_id": os.environ["GITHUB_RUN_ID"],
            "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
            "event": os.environ["GITHUB_EVENT_NAME"],
            "scope": "full",
            "package_checks": PACKAGE_CHECKS,
            "tested_commit": command("git", "rev-parse", "HEAD").decode().strip(),
            "tested_tree": command("git", "rev-parse", "HEAD^{tree}").decode().strip(),
        }
        if receipt["tested_commit"] != os.environ["GITHUB_SHA"]:
            raise ValueError("actual checkout differs from GITHUB_SHA")
        args.output.write_text(json.dumps(receipt, indent=2) + "\n")
    elif args.command == "main-full":
        hours = float(os.environ.get("FULL_EVIDENCE_HOURS") or 4)
        if hours <= 0:
            print("Full-evidence dispatch is switched off (FULL_EVIDENCE_HOURS <= 0)")
            return 0
        due, reason = main_full_due(repository, hours)
        if not due:
            print(f"nothing dispatched: {reason}")
            return 0
        command("gh", "workflow", "run", "ci.yml", "--ref", "main")
        # The next check must see this run as in flight, or it would dispatch a second one.
        for _ in range(12):
            time.sleep(5)
            if not main_full_due(repository, hours)[0]:
                break
        print(f"dispatched Full on main: {reason}")
    elif args.command == "select":
        if not args.source:
            parser.error("select requires --source")
        print(json.dumps(require_evidence(args.source, repository)))
    else:
        if not args.run_id or not args.attempt:
            parser.error("refresh requires --run-id and --attempt")
        for _ in range(40):
            run = api(f"actions/runs/{args.run_id}/attempts/{args.attempt}")
            if run["status"] == "completed":
                break
            time.sleep(15)
        else:
            # A silent success here would let a release PR wait for checks that never re-run.
            raise ValueError(
                f"Full run {args.run_id} attempt {args.attempt} had not completed "
                f"(status {run['status']}) when the poll ended; release checks were not re-run"
            )
        if run["conclusion"] != "success":
            raise ValueError(
                f"Full run {args.run_id} attempt {args.attempt} concluded {run['conclusion']}; "
                "no evidence was recorded and release checks were not re-run"
            )
        if not trusted_full(run, repository, api("actions/workflows/ci.yml")["id"]):
            raise ValueError(
                f"Full run {args.run_id} attempt {args.attempt} is not a trusted Full run of "
                f"{WORKFLOW}; release checks were not re-run"
            )
        refresh_checks(repository)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
