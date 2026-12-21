#!/usr/bin/env python3
"""The recall door ratchet: which doors are armed, what their verdicts decide for a cut, and the nightly issue.

A door is armed when the tag `recall-ratchet/<door>` exists. The tag names the commit whose door series
judges that door (design D3 of keep-recall-under-its-bar-once-met). A cut reads the verdicts that
`recall-ratchet.yml` uploaded for its source and decides per door (D4):

- any `met` verdict for the source's tree and the door's armed tag lets the cut proceed;
- two `missed` verdicts refuse the cut, unless the owner approved a one-cut override (D6);
- a first `missed` gets one confirming rerun, and `unknown` gets reruns up to the acceptance gate's limit;
- a final `unknown` proceeds, and the release page says the door's latency is unverified.

This module holds the decisions as pure functions over verdict documents and git refs, and the thin
GitHub glue that `release_cuts.py` and the workflows call.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TAG_PREFIX = "recall-ratchet/"
WORKFLOW = ".github/workflows/recall-ratchet.yml"
#: One artifact per door job: `<prefix><run id>-<attempt>-<door>`, holding `<door>.json`.
ARTIFACT = "recall-ratchet-verdict-"
NIGHTLY_ARTIFACT = "recall-door-verdict-"
ISSUE_LABEL = "recall-ratchet"
OVERRIDE_ENVIRONMENT = "latency-ratchet"
OVERRIDE_JOB = "Approve recall override"
MET, MISSED, UNKNOWN = "met", "missed", "unknown"


def series_reference() -> dict[str, Any]:
    """The series block of the contract in this tree: doors, sample floor and the unknown-night limit."""
    contract = json.loads((ROOT / "src/evermatter/request_latency_contract.json").read_text(encoding="utf-8"))
    return contract["references"]["recall-door-series"]


def door_ids() -> list[str]:
    return [door["id"] for door in series_reference()["doors"]]


# --- Armed doors ----------------------------------------------------------------------------


def git(root: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, check=True,
                          timeout=120).stdout.strip()


def fetch_tags(root: Path) -> None:
    """Mirror the remote's ratchet tags, deletions included, so a disarmed door stops refusing."""
    git(root, "fetch", "--quiet", "--prune", "--force", "origin",
        f"+refs/tags/{TAG_PREFIX}*:refs/tags/{TAG_PREFIX}*")


def armed_doors(root: Path) -> dict[str, str]:
    """Each armed door and the commit its tag names; a tag for a door the contract lacks is ignored."""
    known = set(door_ids())
    listed = git(root, "for-each-ref", "--format=%(refname:strip=2) %(objectname) %(*objectname)",
                 f"refs/tags/{TAG_PREFIX}")
    armed = {}
    for line in listed.splitlines():
        name, target, *peeled = line.split()
        door = name[len(TAG_PREFIX):]
        if door in known:
            armed[door] = peeled[0] if peeled else target
    return armed


# --- Decisions --------------------------------------------------------------------------------


def judged_pair(document: dict, *, tree: str, door: str, commit: str) -> bool:
    """Whether a verdict judged this tree with this door's armed instrument, as a full run."""
    return (
        document.get("door") == door
        and (document.get("candidate") or {}).get("tree") == tree
        and (document.get("candidate") or {}).get("clean") is True
        and (document.get("instrument") or {}).get("tag") == f"{TAG_PREFIX}{door}"
        and (document.get("reference") or {}).get("commit") == commit
        and document.get("reduced") is False
    )


def miss_statement(door: str, document: dict) -> str:
    test = document.get("test") or {}
    return (f"recall latency missed for {door}: {test.get('share_candidate_above_t_factor', 0):.1%} of candidate "
            f"calls above T x {test.get('factor')} against {test.get('share_reference_above_t', 0):.1%} of "
            f"reference calls above T, T = {test.get('t_ms', 0):.0f} ms")


def door_decision(door: str, verdicts: list[dict], *, limit: int) -> dict[str, Any]:
    """What one armed door's verdicts, in run order, decide for the cut.

    `final` says whether no further run is due and `proceed` whether the cut may land. Only `met` ends the
    door early; a refusal needs a confirmed miss; `unknown` never refuses.
    """
    outcomes = [document.get("verdict") for document in verdicts]
    if MET in outcomes:
        return {"door": door, "outcome": MET, "proceed": True, "final": True, "statement": None}
    misses = [document for document in verdicts if document.get("verdict") == MISSED]
    if len(misses) >= 2:
        return {"door": door, "outcome": MISSED, "proceed": False, "final": True,
                "statement": miss_statement(door, misses[-1])}
    # A first miss always gets its confirming run, even when unknown runs used up the limit before it.
    confirming = len(misses) == 1 and outcomes[-1] == MISSED
    if confirming or len(verdicts) < limit:
        return {"door": door, "outcome": "pending", "proceed": True, "final": False, "statement": None}
    return {"door": door, "outcome": UNKNOWN, "proceed": True, "final": True,
            "statement": f"recall latency unverified for {door}"}


def cut_decision(decisions: list[dict], *, override_reason: str | None) -> dict[str, Any]:
    """The cut's ratchet result. An approved override lets a confirmed miss ship and says so on the page."""
    statements, refused = [], []
    for decision in decisions:
        if decision["outcome"] == MISSED:
            if override_reason:
                statements.append(f"Shipped above the armed recall latency bar for {decision['door']}, "
                                  f"approved by the owner: {override_reason}")
            else:
                refused.append(decision)
        elif decision["statement"]:
            statements.append(decision["statement"][0].upper() + decision["statement"][1:])
    return {
        "doors": decisions,
        "final": all(decision["final"] for decision in decisions),
        "proceed": not refused,
        "refusal": "; ".join(decision["statement"] for decision in refused) or None,
        "statements": [statement.rstrip(".") + "." for statement in statements],
    }


# --- Arming --------------------------------------------------------------------------------

ARM_ACTIONS = ("arm", "move", "harness-only", "delete")


def tree_reference(root: Path, revision: str) -> dict[str, Any]:
    """The series block of the contract at `revision`, read from git, not from this checkout."""
    contract = json.loads(git(root, "show", f"{revision}:src/evermatter/request_latency_contract.json"))
    return contract["references"]["recall-door-series"]


def door_terms(root: Path, revision: str, door: str) -> dict[str, Any]:
    """What judges a door at `revision`: the series' thresholds, the paired margin and the door's entry."""
    contract = json.loads(git(root, "show", f"{revision}:src/evermatter/request_latency_contract.json"))
    series = contract["references"]["recall-door-series"]
    entry = next((item for item in series["doors"] if item["id"] == door), None)
    if entry is None:
        raise ValueError(f"{revision} has no door {door}")
    terms = {key: value for key, value in series.items() if key != "doors" and not isinstance(value, dict | list)}
    paired = contract["references"][series["paired_from"]].get("paired")
    bars = [bar for bar in contract["bars"] if bar["id"] in entry.get("live_bars", ())]
    return {"series": terms, "paired": paired, "door": entry, "bars": bars}


def arm_plan(root: Path, *, door: str, action: str, release_tag: str | None, live_met: bool, live_hours: float,
             armed: dict[str, str], series_runs: list[dict]) -> dict[str, Any]:
    """Check one arm dispatch against design D5 and return the tag write it allows; raises with the reason.

    `series_runs` are nightly verdict documents for the door. Arming or moving needs one that was not `unknown`
    with the release as its reference arm, and the owner's statement that the installed service met the door's
    live bar for the contract's minimum hours. A harness-only re-arm needs neither, but keeps the door's bars.
    """
    if action not in ARM_ACTIONS:
        raise ValueError(f"unknown action {action}; use one of {', '.join(ARM_ACTIONS)}")
    if door not in door_ids():
        raise ValueError(f"unknown door {door}; use one of {', '.join(door_ids())}")
    if action == "delete":
        if door not in armed:
            raise ValueError(f"{door} is not armed")
        return {"door": door, "action": action, "commit": None}
    if not release_tag or not release_tag.startswith("v"):
        raise ValueError("name the release tag to arm at, such as v1.2.3")
    commit = git(root, "rev-parse", "--verify", f"refs/tags/{release_tag}^{{commit}}")
    if action == "arm" and door in armed:
        raise ValueError(f"{door} is armed; use move or harness-only")
    if action in ("move", "harness-only") and door not in armed:
        raise ValueError(f"{door} is not armed; use arm")
    if action == "harness-only":
        if door_terms(root, commit, door) != door_terms(root, armed[door], door):
            raise ValueError(f"{release_tag} changes the bars that judge {door}; a harness-only re-arm keeps them")
        return {"door": door, "action": action, "commit": commit}
    minimum = tree_reference(root, commit)["live_hours_min"]
    if not live_met or live_hours < minimum:
        raise ValueError(f"state that the installed service met the live bar for {door} over at least {minimum} hours")
    if not any((document.get("reference") or {}).get("commit") == commit and document.get("door") == door
               and document.get("verdict") in (MET, MISSED) for document in series_runs):
        raise ValueError(f"no door series run on {release_tag} for {door} gave met or missed; run the nightly first")
    return {"door": door, "action": action, "commit": commit}


def write_tag(root: Path, remote: str, plan: dict[str, Any], *, prefix: str = TAG_PREFIX) -> None:
    """Create, move or delete the door's tag on `remote`; the only writer of the ratchet's tags."""
    reference = f"refs/tags/{prefix}{plan['door']}"
    if plan["action"] == "delete":
        git(root, "push", remote, f":{reference}")
    elif plan["action"] == "arm":
        git(root, "push", remote, f"{plan['commit']}:{reference}")
    else:
        git(root, "push", "--force", remote, f"{plan['commit']}:{reference}")


# --- The nightly issue ---------------------------------------------------------------------


def unknown_streaks(nights: list[dict[str, str]], *, limit: int, doors: list[str]) -> list[str]:
    """Doors whose verdict was `unknown` on each of the last `limit` nights, oldest night first in `nights`.

    A night without a verdict for a door counts as `unknown`: a job that died before its upload verified nothing.
    """
    if len(nights) < limit:
        return []
    recent = nights[-limit:]
    return [door for door in sorted(doors) if all(night.get(door, UNKNOWN) == UNKNOWN for night in recent)]


def issue_body(doors: list[str], *, limit: int) -> str:
    """The issue states the doors and the outcome only: never a number, a path or a runner detail."""
    lines = [f"The nightly recall door series reported `unknown` for these doors on {limit} nights in a row:", ""]
    lines += [f"- `{door}`" for door in doors]
    lines += ["", "An unknown verdict refuses nothing, but an armed door that stays unknown is not protected. "
              "Read the door's verdict artifact in the latest nightly run for the fault and its phase."]
    return "\n".join(lines) + "\n"


# --- GitHub glue ---------------------------------------------------------------------------


def gh(*arguments: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["gh", *arguments], input=data, capture_output=True, check=True, timeout=300).stdout


def api(path: str) -> Any:
    return json.loads(gh("api", path))


def artifact_documents(run: dict, prefix: str, repository: str) -> list[dict]:
    """The verdict documents that `run` uploaded under artifacts named `<prefix>...`; one per artifact."""
    documents = []
    page = api(f"repos/{repository}/actions/runs/{run['id']}/artifacts?per_page=100")
    for artifact in page["artifacts"]:
        identity = artifact.get("workflow_run") or {}
        if (not artifact["name"].startswith(prefix) or artifact["expired"]
                or identity.get("id") != run["id"] or identity.get("head_sha") != run["head_sha"]):
            continue
        archive = gh("api", f"repos/{repository}/actions/artifacts/{artifact['id']}/zip")
        with zipfile.ZipFile(io.BytesIO(archive)) as files:
            for name in files.namelist():
                if name.endswith(".json"):
                    documents.append(json.loads(files.read(name)))
    return documents


def trusted_ratchet_run(run: dict, repository: str, workflow_id: int, branch: str) -> bool:
    """A dispatched run of the ratchet workflow on the cut branch; a run on any other ref never counts."""
    return (
        run.get("event") == "workflow_dispatch"
        and run.get("head_branch") == branch
        and run.get("path") == WORKFLOW
        and run.get("workflow_id") == workflow_id
        and (run.get("repository") or {}).get("full_name") == repository
        and (run.get("head_repository") or {}).get("full_name") == repository
    )


def select_verdicts(source: str, branch: str, repository: str) -> tuple[list[dict], bool]:
    """Every verdict document for `source`, oldest run first, and whether a run is still in flight."""
    workflow = api(f"repos/{repository}/actions/workflows/{Path(WORKFLOW).name}")
    runs = sorted(
        (run for run in api(f"repos/{repository}/actions/workflows/{workflow['id']}/runs?head_sha={source}"
                             "&per_page=100")["workflow_runs"]
         if run.get("head_sha") == source and trusted_ratchet_run(run, repository, workflow["id"], branch)),
        key=lambda run: run["id"],
    )
    documents = []
    for run in runs:
        if run.get("status") == "completed":
            try:
                documents += artifact_documents(run, f"{ARTIFACT}{run['id']}-", repository)
            except (subprocess.SubprocessError, ValueError, KeyError, zipfile.BadZipFile) as error:
                print(f"ratchet run {run['id']} supplies no verdict: {error}", file=sys.stderr)
    return documents, any(run.get("status") != "completed" for run in runs)


def override_approved(repository: str) -> bool:
    """Whether the owner approved this controller run's override job in the `latency-ratchet` environment."""
    run_id = os.environ.get("GITHUB_RUN_ID")
    if not run_id:
        return False
    approvals = api(f"repos/{repository}/actions/runs/{run_id}/approvals")
    approved = any(
        approval.get("state") == "approved"
        and any(environment.get("name") == OVERRIDE_ENVIRONMENT for environment in approval.get("environments") or ())
        for approval in approvals
    )
    jobs = api(f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100")["jobs"]
    return approved and any(job.get("name") == OVERRIDE_JOB and job.get("conclusion") == "success" for job in jobs)


def ensure_issue(doors: list[str], *, limit: int, repository: str) -> None:
    """Open the one `recall-ratchet` issue, or rewrite the open one, for the doors in a streak."""
    listed = json.loads(gh("issue", "list", "--repo", repository, "--label", ISSUE_LABEL, "--state", "open",
                           "--json", "number"))
    body = issue_body(doors, limit=limit)
    if listed:
        gh("issue", "edit", str(listed[0]["number"]), "--repo", repository, "--body-file", "-", data=body.encode())
    else:
        gh("issue", "create", "--repo", repository, "--label", ISSUE_LABEL,
           "--title", "Recall door series reports unknown", "--body-file", "-", data=body.encode())


def nightly_documents(repository: str, workflow: str, runs: int, *, event: str = "schedule") -> list[list[dict]]:
    """The door verdicts of the last `runs` completed runs on main, one list per run, oldest first."""
    listed = api(f"repos/{repository}/actions/workflows/{workflow}/runs?event={event}&branch=main&status=completed"
                 f"&per_page={runs}")["workflow_runs"]
    return [artifact_documents(run, NIGHTLY_ARTIFACT, repository) for run in sorted(listed, key=lambda run: run["id"])]


def nightly_outcomes(repository: str, workflow: str, nights: int) -> list[dict[str, str]]:
    """Each of the last `nights` completed scheduled runs' door verdicts, oldest first."""
    return [{document["door"]: document["verdict"] for document in documents}
            for documents in nightly_documents(repository, workflow, nights)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("armed", help="print the armed doors as JSON")
    issue = commands.add_parser("nightly-issue", help="open or update the issue for doors unknown night after night")
    issue.add_argument("--workflow", default="latency-measurements.yml")
    issue.add_argument("--current", type=Path, required=True,
                       help="directory holding this run's door verdicts; this run is still in progress")
    for name in ("arm-check", "arm-write"):
        arm = commands.add_parser(name, help="check an arm dispatch" if name == "arm-check" else "write its tag")
        arm.add_argument("--door", required=True)
        arm.add_argument("--action", required=True, choices=ARM_ACTIONS)
        arm.add_argument("--release-tag")
        arm.add_argument("--live-met", action="store_true")
        arm.add_argument("--live-hours", type=float, default=0.0)
        arm.add_argument("--workflow", default="latency-measurements.yml")
        arm.add_argument("--remote", default="origin")
    args = parser.parse_args(argv)
    if args.command == "armed":
        print(json.dumps(armed_doors(ROOT), sort_keys=True))
        return 0
    repository = os.environ["GH_REPO"]
    if args.command in ("arm-check", "arm-write"):
        # Both jobs check: the write job runs only after the owner's approval of the check's statement.
        fetch_tags(ROOT)
        runs = [] if args.action in ("delete", "harness-only") else [
            document for event in ("schedule", "workflow_dispatch")
            for documents in nightly_documents(repository, args.workflow, 30, event=event) for document in documents]
        try:
            plan = arm_plan(ROOT, door=args.door, action=args.action, release_tag=args.release_tag,
                            live_met=args.live_met, live_hours=args.live_hours, armed=armed_doors(ROOT),
                            series_runs=runs)
        except (ValueError, subprocess.CalledProcessError) as error:
            print(f"refused: {error}", file=sys.stderr)
            return 1
        if args.command == "arm-write":
            write_tag(ROOT, args.remote, plan)
        print(json.dumps(plan, sort_keys=True))
        return 0
    limit = series_reference()["unknown_nights_issue"]
    tonight = {document["door"]: document["verdict"] for document in
               (json.loads(path.read_text(encoding="utf-8")) for path in sorted(args.current.rglob("*.json")))}
    nights = [*nightly_outcomes(repository, args.workflow, limit - 1), tonight] if limit > 1 else [tonight]
    doors = unknown_streaks(nights, limit=limit, doors=door_ids())
    if doors:
        ensure_issue(doors, limit=limit, repository=repository)
    print(json.dumps({"unknown_streaks": doors}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
