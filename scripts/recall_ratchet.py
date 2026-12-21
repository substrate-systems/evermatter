#!/usr/bin/env python3
"""The recall door ratchet: which doors are armed, what their verdicts decide for a cut, and the nightly issue.

A door is armed while the tag `recall-ratchet/<door>` exists; only deleting the tag disarms it. The annotated
tag points at the instrument commit, whose door series judges the door, and its message names the reference
commit, the release the candidate is paired against (design D3 of keep-recall-under-its-bar-once-met). A
harness-only re-arm moves the instrument and keeps the reference. A cut reads the verdicts that
`recall-ratchet.yml` uploaded for its source and decides per door (D4):

- any `met` verdict for the source's tree and the door's armed instrument, before any miss, lets the cut proceed;
- a first `missed` gets one confirming run, and the cut refuses when both runs' samples, pooled, miss again;
- `unknown` gets reruns up to the acceptance gate's limit, and a final `unknown` proceeds while the release page
  says the door's latency is unverified;
- an armed door that the source cannot run refuses, as a confirmed miss does.

The owner can approve a one-cut override of a refusal (D6). This module holds the decisions as pure functions
over verdict documents and git refs, and the thin GitHub glue that `release_cuts.py` and the workflows call.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Run with `python -I`, the module finds its sibling instrument only through its own directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import recall_door_series as series  # noqa: E402
from recall_door_series import MET, MISSED, UNKNOWN  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TAG_PREFIX = "recall-ratchet/"
WORKFLOW = ".github/workflows/recall-ratchet.yml"
#: The ratchet workflow's run-name: this prefix, then the requested doors joined by commas (recall-ratchet.yml).
RUN_NAME_PREFIX = "recall ratchet doors="
#: One artifact per door job: `<prefix><run id>-<attempt>-<door>`, holding `<door>.json`.
ARTIFACT = "recall-ratchet-verdict-"
#: One artifact per nightly door job: `<prefix><door>` (latency-measurements.yml).
NIGHTLY_ARTIFACT = "recall-door-verdict-"
#: The nightly door job's name up to its door (latency-measurements.yml); a night without it predates the series.
NIGHTLY_JOB = "recall door series ("
ISSUE_LABEL = "recall-ratchet"
OVERRIDE_ENVIRONMENT = "latency-ratchet"
OVERRIDE_JOB = "Approve recall override"
#: A door decision for an armed door that the cut's source cannot run; it refuses like a confirmed miss.
UNRUNNABLE = "unrunnable"
#: The identity that signs a ratchet tag's annotation: GitHub's documented Actions bot.
TAGGER = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")


def series_reference(root: Path = ROOT) -> dict[str, Any]:
    """The series block of the contract in this tree: doors, sample floor and the unknown-night limit."""
    contract = json.loads((root / series.CONTRACT_FILE).read_text(encoding="utf-8"))
    return contract["references"][series.SERIES_REFERENCE]


def door_ids() -> list[str]:
    return [door["id"] for door in series_reference()["doors"]]


# --- Armed doors ----------------------------------------------------------------------------


def git(root: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, check=True,
                          timeout=120).stdout.strip()


def commit_reader(root: Path, commit: str) -> Callable[[str], bytes | None]:
    """Read a repository-relative file at `commit` from git; None when the commit lacks it."""
    def read(relative: str) -> bytes | None:
        done = subprocess.run(["git", "show", f"{commit}:{relative}"], cwd=root, capture_output=True, timeout=120)
        return done.stdout if done.returncode == 0 else None
    return read


def fetch_tags(root: Path) -> None:
    """Mirror the remote's ratchet tags, deletions included, so a disarmed door stops refusing."""
    git(root, "fetch", "--quiet", "--prune", "--force", "origin",
        f"+refs/tags/{TAG_PREFIX}*:refs/tags/{TAG_PREFIX}*")


def armed_doors(root: Path) -> dict[str, dict[str, str]]:
    """Every ratchet tag in `root`, keyed by door: the instrument commit and the reference commit.

    Every tag arms its door, whatever this checkout's contract lists, so a source that drops a door from its
    contract cannot disarm it. A tag without a ratchet annotation pairs against its own commit.
    """
    armed = {}
    for name in git(root, "for-each-ref", "--format=%(refname:strip=2)", f"refs/tags/{TAG_PREFIX}").splitlines():
        instrument = git(root, "rev-parse", "--verify", f"refs/tags/{name}^{{commit}}")
        annotation: dict[str, Any] = {}
        if git(root, "for-each-ref", "--format=%(objecttype)", f"refs/tags/{name}") == "tag":
            try:
                annotation = json.loads(git(root, "for-each-ref", "--format=%(contents)", f"refs/tags/{name}"))
            except ValueError:
                annotation = {}
        if not isinstance(annotation, dict):
            annotation = {}
        reference = annotation.get("reference")
        if annotation.get("instrument") != instrument or not reference or subprocess.run(
                ["git", "cat-file", "-e", f"{reference}^{{commit}}"], cwd=root, capture_output=True).returncode:
            reference = instrument
        armed[name[len(TAG_PREFIX):]] = {"instrument": instrument, "reference": reference}
    return armed


def instrument_doors(root: Path, commit: str) -> list[str]:
    """The doors that the instrument at `commit` can time, from its own contract."""
    contract = commit_reader(root, commit)(series.CONTRACT_FILE)
    try:
        return [door["id"] for door in json.loads(contract or b"{}")["references"][series.SERIES_REFERENCE]["doors"]]
    except (KeyError, TypeError, ValueError):
        return []


# --- Decisions --------------------------------------------------------------------------------


def judged_pair(document: dict, *, tree: str, door: str, armed: dict[str, str], digest: str) -> bool:
    """Whether a verdict judged this tree with this door's armed instrument and reference, as a full CI run."""
    return (
        document.get("door") == door
        and (document.get("candidate") or {}).get("tree") == tree
        and (document.get("candidate") or {}).get("clean") is True
        and (document.get("instrument") or {}).get("tag") == f"{TAG_PREFIX}{door}"
        and (document.get("instrument") or {}).get("digest") == digest
        and (document.get("reference") or {}).get("commit") == armed["reference"]
        and document.get("reduced") is False
        # A local scoreboard run is never release evidence, whatever else it matches.
        and document.get("local") is False
    )


def miss_statement(door: str, test: dict) -> str:
    return (f"recall latency missed for {door}: {test.get('share_candidate_above_t_factor', 0):.1%} of candidate "
            f"calls above T x {test.get('factor')} against {test.get('share_reference_above_t', 0):.1%} of "
            f"reference calls above T, T = {test.get('t_ms', 0):.0f} ms")


def pooled_test(first: dict, confirming: dict) -> dict:
    """The tail test over a first miss and its confirming run, pooled, with the parameters the runs recorded."""
    test = first.get("test") or {}
    try:
        return series.sample_test(
            [*first["samples"], *confirming["samples"]], minimum=test["minimum_samples"], factor=test["factor"],
            confidence=test["confidence"], share_ratio=test["share_ratio"])
    except (KeyError, TypeError):
        return {"verdict": UNKNOWN, "reason": "unpoolable"}


def door_decision(door: str, verdicts: list[dict], *, limit: int) -> dict[str, Any]:
    """What one armed door's verdicts, in run order, decide for the cut.

    `final` says whether no further run is due and `proceed` whether the cut may land. A `met` before any miss
    ends the door early. A first miss is confirmed by the next run that judged the door: the two runs' samples,
    pooled, decide. `unknown` never refuses.
    """
    outcomes = [document.get("verdict") for document in verdicts]
    first = outcomes.index(MISSED) if MISSED in outcomes else len(outcomes)
    if MET in outcomes[:first]:
        return {"door": door, "outcome": MET, "proceed": True, "final": True, "statement": None}
    if first < len(outcomes):
        confirming = next((document for document in verdicts[first + 1:] if document.get("verdict") in (MET, MISSED)),
                          None)
        if confirming is not None:
            pooled = pooled_test(verdicts[first], confirming)
            if pooled["verdict"] == MISSED:
                return {"door": door, "outcome": MISSED, "proceed": False, "final": True,
                        "statement": miss_statement(door, pooled)}
            if pooled["verdict"] == MET:
                return {"door": door, "outcome": MET, "proceed": True, "final": True, "statement": None}
        # A first miss always gets its confirming run, even when unknown runs used up the limit before it.
        elif outcomes[-1] == MISSED:
            return {"door": door, "outcome": "pending", "proceed": True, "final": False, "statement": None}
    if len(verdicts) < limit:
        return {"door": door, "outcome": "pending", "proceed": True, "final": False, "statement": None}
    return {"door": door, "outcome": UNKNOWN, "proceed": True, "final": True,
            "statement": f"recall latency unverified for {door}"}


def unrunnable_decision(door: str, why: str) -> dict[str, Any]:
    """An armed door that this source cannot run: it refuses the cut, and the owner's override can still ship it."""
    return {"door": door, "outcome": UNRUNNABLE, "proceed": False, "final": True,
            "statement": f"recall latency cannot be checked for {door}: {why}"}


def override_statement(decision: dict, reason: str) -> str:
    what = ("above the armed recall latency bar" if decision["outcome"] == MISSED
            else "without the armed recall latency check")
    return f"Shipped {what} for {decision['door']}, approved by the owner for this cut only: {reason}"


def cut_decision(decisions: list[dict], *, override_reason: str | None) -> dict[str, Any]:
    """The cut's ratchet result. An approved override lets a refused door ship and says so on the page."""
    statements, refused = [], []
    for decision in decisions:
        if not decision["proceed"] and decision["final"]:
            if override_reason:
                statements.append(override_statement(decision, override_reason))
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
    contract = json.loads(git(root, "show", f"{revision}:{series.CONTRACT_FILE}"))
    return contract["references"][series.SERIES_REFERENCE]


def door_terms(root: Path, revision: str, door: str) -> dict[str, Any]:
    """What judges a door at `revision`: the series' thresholds, the paired margin, the door's entry and its bars."""
    contract = json.loads(git(root, "show", f"{revision}:{series.CONTRACT_FILE}"))
    block = contract["references"][series.SERIES_REFERENCE]
    entry = next((item for item in block["doors"] if item["id"] == door), None)
    if entry is None:
        raise ValueError(f"{revision} has no door {door}")
    terms = {key: value for key, value in block.items() if key != "doors" and not isinstance(value, dict | list)}
    paired = contract["references"][block["paired_from"]].get("paired")
    bars = [bar for bar in contract["bars"] if bar["id"] in entry.get("live_bars", ())]
    return {"series": terms, "paired": paired, "door": entry, "bars": bars}


def instrument_data(root: Path, commit: str) -> dict[str, bytes | None]:
    """The bytes of the data files that judge a door at `commit`: profile, reference profile and cases."""
    read = commit_reader(root, commit)
    return {relative: read(relative) for relative in series.instrument_data_files(read)}


def arm_plan(root: Path, *, door: str, action: str, release_tag: str | None, live_met: bool, live_hours: float,
             armed: dict[str, dict[str, str]], series_runs: list[dict]) -> dict[str, Any]:
    """Check one arm dispatch against design D5 and return the tag write it allows; raises with the reason.

    `series_runs` are nightly verdict documents for the door. Arming or moving needs one that was not `unknown`
    with the release as its reference arm, and the owner's statement that the installed service met the door's
    live bar for the contract's minimum hours; both the reference and the instrument become the release. A
    harness-only re-arm needs neither: it takes the release's harness as the instrument and keeps the reference,
    and only when the release judges the door with byte-identical data files and the same contract terms.
    """
    if action not in ARM_ACTIONS:
        raise ValueError(f"unknown action {action}; use one of {', '.join(ARM_ACTIONS)}")
    if action == "delete":
        # Any ratchet tag can be deleted, also one for a door that this checkout's contract no longer lists.
        if door not in armed:
            raise ValueError(f"{door} is not armed")
        return {"door": door, "action": action, "reference": None, "instrument": None}
    if not release_tag or not release_tag.startswith("v"):
        raise ValueError("name the release tag to arm at, such as v1.2.3")
    commit = git(root, "rev-parse", "--verify", f"refs/tags/{release_tag}^{{commit}}")
    if door not in instrument_doors(root, commit):
        raise ValueError(f"unknown door {door}; {release_tag} times {', '.join(instrument_doors(root, commit))}")
    if action == "arm" and door in armed:
        raise ValueError(f"{door} is armed; use move or harness-only")
    if action in ("move", "harness-only") and door not in armed:
        raise ValueError(f"{door} is not armed; use arm")
    if action == "harness-only":
        current = armed[door]["instrument"]
        if door not in instrument_doors(root, current) or door_terms(root, commit, door) != door_terms(
                root, current, door):
            raise ValueError(f"{release_tag} changes the bars that judge {door}; a harness-only re-arm keeps them")
        if instrument_data(root, commit) != instrument_data(root, current):
            raise ValueError(f"{release_tag} changes the profile, cases or reference profile that judge {door}; "
                             "a harness-only re-arm keeps them byte for byte, so move the door instead")
        return {"door": door, "action": action, "reference": armed[door]["reference"], "instrument": commit}
    minimum = tree_reference(root, commit)["live_hours_min"]
    if not live_met or live_hours < minimum:
        raise ValueError(f"state that the installed service met the live bar for {door} over at least {minimum} hours")
    if not any((document.get("reference") or {}).get("commit") == commit and document.get("door") == door
               and document.get("local") is False and document.get("verdict") in (MET, MISSED)
               for document in series_runs):
        raise ValueError(f"no door series run on {release_tag} for {door} gave met or missed; run the nightly first")
    return {"door": door, "action": action, "reference": commit, "instrument": commit}


def write_tag(root: Path, remote: str, plan: dict[str, Any], *, prefix: str = TAG_PREFIX) -> None:
    """Create, move or delete the door's tag on `remote`; the only writer of the ratchet's tags.

    The annotated tag points at the instrument commit and its message names both commits, so a reader never
    takes the reference from the tag's target.
    """
    name = f"{prefix}{plan['door']}"
    if plan["action"] == "delete":
        git(root, "push", remote, f":refs/tags/{name}")
        return
    message = json.dumps({"door": plan["door"], "instrument": plan["instrument"], "reference": plan["reference"]},
                         sort_keys=True)
    git(root, "-c", f"user.name={TAGGER[0]}", "-c", f"user.email={TAGGER[1]}", "tag", "--force", "--annotate",
        "--message", message, name, plan["instrument"])
    # Arming never overwrites a tag on the remote; move and harness-only replace it.
    force = [] if plan["action"] == "arm" else ["--force"]
    git(root, "push", *force, remote, f"refs/tags/{name}:refs/tags/{name}")


# --- The nightly issue ---------------------------------------------------------------------


def unknown_streaks(nights: list[dict[str, str]], *, limit: int, doors: list[str]) -> list[str]:
    """Doors whose verdict was `unknown` on each of the last `limit` nights, oldest night first in `nights`.

    `nights` holds only nights that ran the series. A night without a verdict for a door counts as `unknown`:
    a job that died before its upload verified nothing.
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


def run_artifacts(run: dict, repository: str, wanted: Callable[[str], bool]) -> list[dict]:
    """The run's own unexpired artifacts whose names `wanted` accepts, listed before anything is downloaded."""
    page = api(f"repos/{repository}/actions/runs/{run['id']}/artifacts?per_page=100")
    return [artifact for artifact in page["artifacts"]
            if wanted(artifact["name"]) and not artifact["expired"]
            and (artifact.get("workflow_run") or {}).get("id") == run["id"]
            and (artifact.get("workflow_run") or {}).get("head_sha") == run["head_sha"]]


def artifact_document(artifact: dict, repository: str, member: str | None = None) -> list[dict]:
    """The verdict documents in one artifact (`member` only, when named), read with the series' own parser."""
    archive = gh("api", f"repos/{repository}/actions/artifacts/{artifact['id']}/zip")
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        names = [member] if member else [name for name in files.namelist() if name.endswith(".json")]
        return [series.read_verdict(json.loads(files.read(name))) for name in names]


def artifact_documents(run: dict, repository: str, wanted: Callable[[str], bool]) -> list[dict]:
    return [document for artifact in run_artifacts(run, repository, wanted)
            for document in artifact_document(artifact, repository)]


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


def requested_doors(run: dict) -> list[str]:
    """The doors a ratchet run was asked to judge, from its run-name; none for a run that names none."""
    title = run.get("display_title") or ""
    return [door for door in title[len(RUN_NAME_PREFIX):].split(",") if door] if title.startswith(RUN_NAME_PREFIX) \
        else []


def unread(reason: str) -> dict:
    return {"verdict": UNKNOWN, "reason": reason}


def run_verdicts(run: dict, repository: str) -> dict[str, dict]:
    """Each door the run asked for and its verdict document; a door the run left no readable document for is unknown.

    The run's latest attempt that uploaded a door's artifact supplies it. A failed listing or download makes the
    doors it covers `unknown`, so a partial read is never taken for the whole run.
    """
    doors = requested_doors(run)
    prefix = f"{ARTIFACT}{run['id']}-"
    try:
        artifacts = run_artifacts(run, repository, lambda name: name.startswith(prefix))
    except (subprocess.SubprocessError, ValueError, KeyError) as error:
        print(f"ratchet run {run['id']} lists no artifacts: {error}", file=sys.stderr)
        return {door: unread("artifact-list-failed") for door in doors}
    found: dict[str, dict] = {door: unread("no-verdict-artifact") for door in doors}
    for door in doors:
        attempts = sorted((attempt, artifact) for artifact in artifacts
                          for attempt, named in [artifact_slot(artifact["name"], prefix)] if named == door)
        if not attempts:
            continue
        try:
            documents = artifact_document(attempts[-1][1], repository, f"{door}.json")
        except (subprocess.SubprocessError, ValueError, KeyError, zipfile.BadZipFile) as error:
            print(f"ratchet run {run['id']} verdict for {door} is unreadable: {error}", file=sys.stderr)
            found[door] = unread("artifact-read-failed")
            continue
        found[door] = documents[0] if documents and documents[0].get("door") == door else unread("artifact-mismatch")
    return found


def artifact_slot(name: str, prefix: str) -> tuple[int, str | None]:
    """The attempt and door of a ratchet artifact named `<prefix><attempt>-<door>`; no door for any other name."""
    attempt, _, door = name[len(prefix):].partition("-")
    return (int(attempt), door) if attempt.isdigit() and door else (0, None)


def select_verdicts(source: str, branch: str, repository: str,
                    seen: dict | None = None) -> tuple[list[dict[str, dict]], bool, int]:
    """For `source`: each completed trusted run's door verdicts, oldest first; whether a run is in flight; runs seen.

    `seen` keeps what a polling caller has read, per run and attempt, so a poll downloads only new artifacts.
    """
    seen = {} if seen is None else seen
    workflow = api(f"repos/{repository}/actions/workflows/{Path(WORKFLOW).name}")
    found = sorted(
        (run for run in api(f"repos/{repository}/actions/workflows/{workflow['id']}/runs?head_sha={source}"
                            "&per_page=100")["workflow_runs"]
         if run.get("head_sha") == source and trusted_ratchet_run(run, repository, workflow["id"], branch)),
        key=lambda run: run["id"],
    )
    completed = [run for run in found if run.get("status") == "completed"]
    keys = [(run["id"], run.get("run_attempt", 1)) for run in completed]
    for run, key in zip(completed, keys, strict=True):
        if key not in seen:
            seen[key] = run_verdicts(run, repository)
    return [seen[key] for key in keys], len(completed) < len(found), len(found)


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


def sync_issue(doors: list[str], *, limit: int, repository: str) -> None:
    """Open or rewrite the one `recall-ratchet` issue while a door is in a streak; close it when none is."""
    listed = json.loads(gh("issue", "list", "--repo", repository, "--label", ISSUE_LABEL, "--state", "open",
                           "--json", "number"))
    if not doors:
        for issue in listed:
            gh("issue", "close", str(issue["number"]), "--repo", repository, "--comment",
               "No recall door is unknown night after night any more.")
        return
    body = issue_body(doors, limit=limit)
    if listed:
        gh("issue", "edit", str(listed[0]["number"]), "--repo", repository, "--body-file", "-", data=body.encode())
        return
    # The label may not exist yet in a new repository; --force makes the create idempotent.
    gh("label", "create", ISSUE_LABEL, "--repo", repository, "--force",
       "--description", "The nightly recall door series reports unknown")
    gh("issue", "create", "--repo", repository, "--label", ISSUE_LABEL,
       "--title", "Recall door series reports unknown", "--body-file", "-", data=body.encode())


def nightly_runs(repository: str, workflow: str, count: int, *, event: str = "schedule") -> list[dict]:
    """The last `count` completed runs of the nightly workflow on main, oldest first."""
    listed = api(f"repos/{repository}/actions/workflows/{workflow}/runs?event={event}&branch=main&status=completed"
                 f"&per_page={count}")["workflow_runs"]
    return sorted(listed, key=lambda run: run["id"])


def series_ran(run: dict, repository: str) -> bool:
    """Whether a nightly run had door jobs; a night from before the series is not an unknown night."""
    jobs = api(f"repos/{repository}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    return any((job.get("name") or "").startswith(NIGHTLY_JOB) for job in jobs)


def nightly_documents(repository: str, workflow: str, count: int, *, event: str, door: str) -> list[dict]:
    """The door's nightly verdicts over the last `count` runs; only that door's artifact is downloaded."""
    return [document for run in nightly_runs(repository, workflow, count, event=event)
            for document in artifact_documents(run, repository, lambda name: name == f"{NIGHTLY_ARTIFACT}{door}")]


def nightly_outcomes(repository: str, workflow: str, nights: int) -> list[dict[str, str]]:
    """The door verdicts of each of the last `nights` completed scheduled runs that ran the series, oldest first."""
    return [{document["door"]: document["verdict"] for document in
             artifact_documents(run, repository, lambda name: name.startswith(NIGHTLY_ARTIFACT))}
            for run in nightly_runs(repository, workflow, nights) if series_ran(run, repository)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("armed", help="print the armed doors, each with its instrument and reference")
    listing.add_argument("--root", type=Path, default=ROOT, help="the checkout whose tags to read")
    issue = commands.add_parser("nightly-issue", help="open, update or close the issue for doors unknown night "
                                                      "after night")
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
        print(json.dumps(armed_doors(args.root), sort_keys=True))
        return 0
    repository = os.environ["GH_REPO"]
    if args.command in ("arm-check", "arm-write"):
        # Both jobs check: the write job runs only after the owner's approval of the check's statement.
        fetch_tags(ROOT)
        runs = [] if args.action in ("delete", "harness-only") else [
            document for event in ("schedule", "workflow_dispatch")
            for document in nightly_documents(repository, args.workflow, 30, event=event, door=args.door)]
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
               (series.read_verdict(json.loads(path.read_text(encoding="utf-8")))
                for path in sorted(args.current.rglob("*.json")))}
    nights = [*nightly_outcomes(repository, args.workflow, limit - 1), tonight] if limit > 1 else [tonight]
    doors = unknown_streaks(nights, limit=limit, doors=door_ids())
    sync_issue(doors, limit=limit, repository=repository)
    print(json.dumps({"unknown_streaks": doors}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
