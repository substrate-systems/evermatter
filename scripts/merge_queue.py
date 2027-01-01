"""Test queued pull requests together on main's full CI run before they land.

GitHub's merge queue is available only to organization-owned repositories, so
this script is the repository's queue. Pull request CI runs only the changed
tests and the guard modules, and a change can still break a test it never
touched. The queue runs every shard on the exact tree main will have, before
main has it.

A pull request joins the queue when auto-merge was enabled on its current head
and its own required checks passed. The `merge queue` commit status on its head is the
queue's whole state, and main's branch protection requires it:

1. `advance` (merge-queue.yml) squashes the queued pull requests onto main in
   the order auto-merge was enabled, pushes the result as a `merge-queue/`
   branch, and dispatches ci.yml on it with `queue` naming the members.
2. ci.yml runs the jobs that a push to main runs. Its `merge queue verdict` job
   calls `verdict`. A failure first reruns the failed jobs once, so a flaky test
   fails nothing. If the tested batch is still intact, success lets the members
   land. A batch that still fails sends each member to a solo retest or to a
   smaller batch on the same main. A run without a verdict is rerun too.
3. `tested` runs in a push to main. It reports whether the merged pull
   request's queue run passed on the same tree, so main's run can skip the core
   and harness shards that would repeat those tests on the same files.

When the failures are main's own — the batch's base fails the same tests, or
the same jobs outside their test steps, on main's CI — a second failure holds
the batch pending instead of splitting it into retests: the members did
nothing wrong, and retesting them would only fail again. While any member is held, the queue tests only a fix for main: a
pull request that changes a failing test's module, or one carrying the
`merge-queue: fixes main` label, and every other queued pull request waits
pending. A hold releases once a queue run passed the same tree or main's own
CI ran the core shards green again. One unstable test on top of main's own
failures prevents a hold, so without one the label also puts its pull request
first, alone, while main is not proven green.

A pass that has not landed within MERGE_WAIT goes back into the queue, so it
never lands later on a tree that no run tested. A release reconcile
pull request passes without a queue run: it carries release metadata that the
release cut itself checks, and a cut must not wait on the queue.

Usage: merge_queue.py advance | verdict | tested
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree
import zipfile
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from ci_change_scope import docs_only
from release_evidence import MERGE_QUEUE_CONTEXT as CONTEXT
from release_evidence import MERGE_QUEUE_PREFIX as BRANCH_PREFIX
from release_evidence import RECONCILE_PREFIX

#: The pull request's own required checks (ci.yml's gate and pr-title.yml's title check).
#: The queue tests only a pull request that can land once the queue passes it.
PR_GATE = "required CI gate"
# ci.yml's workflow name. It runs on a pull request only when a head enters it, so its newest check suite dates the head.
CI_WORKFLOW = "CI"
TITLE_CHECK = "Conventional Commit title"
#: GitHub refuses the workflow token a push that changes workflow files, and tests
#: read those files, so such a pull request passes without a queue run and main's
#: push run tests it, unless merge-queue.yml pushes with the queue's own App token.
WORKFLOWS = ".github/workflows/"
#: merge-queue.yml sets this to "true" when the queue pushes with its App token, which may write workflow files.
PUSHES_WORKFLOWS = "MERGE_QUEUE_PUSHES_WORKFLOWS"
#: A batch's cap. A failed batch can cost a solo retest per member and a retest of each smaller batch.
BATCH_LIMIT = 4
#: A queue run takes about 25 minutes. A testing status older than this lost its run.
TESTING_TIMEOUT = timedelta(minutes=120)
#: A run that ended without a verdict is rerun up to this attempt. Past it, the verdict job
#: itself is broken, and only TESTING_TIMEOUT keeps the queue from rerunning it without end.
LOST_VERDICT_ATTEMPTS = 4
#: Auto-merge lands a passed member within seconds; the next batch waits for it to land.
MERGE_WAIT = timedelta(minutes=15)
#: ci.yml's verdict job. It is still running when the verdict asks what failed,
#: and it only repeats other jobs' conclusions, so failure attribution skips it.
VERDICT_JOB = "merge queue verdict"
#: Every ci.yml step that runs pytest starts with this; a job that failed
#: elsewhere did not fail its tests.
TEST_STEP = "Run tests"
#: ci.yml's core shard jobs start with this; a green main run must have run one
#: to prove the tree's tests pass.
CORE_JOB = "core tests"
#: ci.yml's read-engine jobs. A queue run has none of them, so a red one on main says nothing about a candidate and
#: holds none back. The gate stays red, so no release is cut from that commit. GitHub names a skipped matrix job by its
#: template, as when the build fails.
ENGINE_JOBS = frozenset({
    "read engine build", "read engine (${{ matrix.part }})",
    "read engine (pages and searches)", "read engine (recalls)", "read engine (doors)",
})
#: ci.yml's jobs that the gate does not need. A run may skip them and still have every required result.
OPTIONAL_JOBS = frozenset({
    "cancel the push run this full run supersedes", "publish the measured test times", "quality", "quality-report",
    "track a failing main run", VERDICT_JOB, "signal release evidence landed",
})
#: ci.yml's junit artifact names end with this.
JUNIT_SUFFIX = "-junit"
#: A closed protocol token, like the status tokens: the one label that marks a
#: fix for main that changes only source code.
FIX_LABEL = "merge-queue: fixes main"
#: The classname marker for a failed job that is not a test step; no junit
#: classname can take this form, and fixes_main never matches it.
JOB_FAILURE = "<job>"

# Status descriptions are this script's own protocol: each starts with one of these
# tokens, which the next step reads back. A passed status ends with the tested tree.
TESTING, RETEST, QUEUED, PASSED, FAILED = "testing", "retest alone", "queued again", "passed", "failed"
RERUN = "rerunning failed jobs"
#: A second failure on only main's own tests holds the batch pending, not failed:
#: retesting it would only fail again, and a failure would drop it out of the queue.
HELD = "held: main"
#: A second failure whose test ids could not be read yet; advance() resolves it
#: once main's own CI reports.
HELD_UNKNOWN = "held until main's CI finishes"
#: Posted on a queued pull request while the queue tests only a fix for main.
WAITING = "waiting: main is red"
#: The verdicts() causes beyond members' own failures: the failing tests are
#: main's own, or main's own result is not known yet.
MAIN, MAIN_UNKNOWN = "main", "main unknown"


def run(*args: str, env: dict | None = None) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, env=env).stdout


def git(*args: str, env: dict | None = None) -> str:
    return run("git", *args, env=env).strip()


def repository() -> str:
    return os.environ["GITHUB_REPOSITORY"]


def api(path: str, *fields: str, method: str = "GET") -> object:
    flags = [arg for field in fields for arg in ("-f", field)]
    out = run("gh", "api", "-X", method, f"repos/{repository()}/{path}", *flags)
    return json.loads(out) if out.strip() else None


def api_items(path: str, key: str) -> list[dict]:
    """Every item of a paginated API collection; gh writes one JSON object per line."""
    out = run("gh", "api", "--paginate", f"repos/{repository()}/{path}", "--jq", f".{key}[]")
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def artifact_xml(artifact_id: int) -> list[bytes]:
    """Every XML member of one artifact's zip; the download is binary, so no text decoding."""
    blob = subprocess.run(
        ["gh", "api", f"repos/{repository()}/actions/artifacts/{artifact_id}/zip"],
        check=True,
        capture_output=True,
    ).stdout
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return [archive.read(name) for name in archive.namelist() if name.endswith(".xml")]


def junit_failures(xml: bytes) -> frozenset[tuple[str, str]]:
    """The (classname, name) test ids of every failed or errored testcase in one junit document.

    A collection error produces a testcase with an empty classname and the
    module in name; it is kept as ("", name).
    """
    return frozenset(
        (case.get("classname") or "", case.get("name") or "")
        for case in ElementTree.fromstring(xml).iter("testcase")
        if case.find("failure") is not None or case.find("error") is not None
    )


def set_status(sha: str, state: str, description: str, target_url: str = "") -> None:
    fields = [f"state={state}", f"context={CONTEXT}", f"description={description[:140]}"]
    if target_url:
        fields.append(f"target_url={target_url}")
    api(f"statuses/{sha}", *fields, method="POST")


@dataclass(frozen=True)
class Status:
    state: str  # GitHub's commit status states, lowercase: pending, success, failure, error
    description: str
    created: datetime
    target_url: str = ""


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    head: str
    branch: str
    draft: bool
    fork: bool
    auto_merge: datetime | None
    checks_passed: bool
    queue: Status | None
    files: tuple[str, ...] = ()  # filled from git, and only while main is red (with_changed_files)
    labels: tuple[str, ...] = ()
    # When this head last entered the pull request, by GitHub's clock. None before its CI starts.
    head_since: datetime | None = None


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# A head can have more than 100 checks. Read every page for check results
# and use the named status lookup for queue state, independently of paging.
_CHECKS_FRAGMENT = """
fragment Checks on Commit {
  statusCheckRollup {
    contexts(first: 100, after: $contexts) {
      pageInfo { hasNextPage endCursor }
      nodes {
        ... on CheckRun { name conclusion checkSuite { createdAt workflowRun { workflow { name } } } }
      }
    }
  }
}
"""

_OPEN_PULLS = """
query($owner: String!, $name: String!, $cursor: String, $contexts: String, $queueContext: String!) {
  repository(owner: $owner, name: $name) {
    ref(qualifiedName: "refs/heads/main") { target { oid } }
    pullRequests(states: OPEN, baseRefName: "main", first: 50, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title isDraft isCrossRepository headRefOid headRefName
        labels(first: 20) { nodes { name } }
        autoMergeRequest { enabledAt }
        commits(last: 1) {
          nodes {
            commit {
              oid
              status { context(name: $queueContext) { state description createdAt targetUrl } }
              ...Checks
            }
          }
        }
      }
    }
  }
}
""" + _CHECKS_FRAGMENT

_MORE_CONTEXTS = """
query($owner: String!, $name: String!, $oid: GitObjectID!, $contexts: String) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) { ...Checks }
  }
}
""" + _CHECKS_FRAGMENT


def all_contexts(owner: str, name: str, oid: str, page: dict) -> list[dict]:
    """Every check and status on commit `oid`, from its first rollup page onwards."""
    contexts = list(page["nodes"])
    while page["pageInfo"]["hasNextPage"]:
        args = ["gh", "api", "graphql", "-f", f"query={_MORE_CONTEXTS}", "-f", f"owner={owner}", "-f", f"name={name}"]
        args += ["-f", f"oid={oid}", "-f", f"contexts={page['pageInfo']['endCursor']}"]
        page = json.loads(run(*args))["data"]["repository"]["object"]["statusCheckRollup"]["contexts"]
        contexts += page["nodes"]
    return contexts


def open_pulls() -> tuple[str, list[PullRequest]]:
    """Main's head and every open pull request into main."""
    owner, name = repository().split("/")
    pulls, cursor, main = [], None, ""
    while True:
        args = [
            "gh", "api", "graphql", "-f", f"query={_OPEN_PULLS}", "-f", f"owner={owner}", "-f", f"name={name}",
            "-f", f"queueContext={CONTEXT}",
        ]
        if cursor:
            args += ["-f", f"cursor={cursor}"]
        data = json.loads(run(*args))["data"]["repository"]
        main = data["ref"]["target"]["oid"]
        page = data["pullRequests"]
        for node in page["nodes"]:
            commits = node["commits"]["nodes"]
            # Statuses are written to the head, so read them only from the head.
            commit = commits[0]["commit"] if commits else {}
            current = commit if commit.get("oid") == node["headRefOid"] else {}
            rollup = current.get("statusCheckRollup")
            contexts = all_contexts(owner, name, node["headRefOid"], rollup["contexts"]) if rollup else []
            passed = {c.get("name") for c in contexts if c.get("conclusion") == "SUCCESS"}
            status = (current.get("status") or {}).get("context")
            queue = None
            # An EXPECTED placeholder only says the status is missing.
            if status and status["state"] != "EXPECTED":
                queue = Status(
                    status["state"].lower(), status.get("description") or "", _time(status["createdAt"]),
                    status.get("targetUrl") or "",
                )
            auto = node["autoMergeRequest"]
            # ci.yml starts a new check suite each time a head enters the pull request, and a rerun keeps
            # its suite, so its newest suite dates the latest push, even of a commit pushed before. Any of
            # its check runs names the suite: the gate's own run appears only when every other job is done.
            suites = [
                _time(suite["createdAt"])
                for c in contexts
                if ((suite := c.get("checkSuite") or {}).get("workflowRun") or {}).get("workflow", {}).get("name") == CI_WORKFLOW
            ]
            pulls.append(
                PullRequest(
                    number=node["number"],
                    title=node["title"],
                    head=node["headRefOid"],
                    branch=node["headRefName"],
                    draft=node["isDraft"],
                    fork=node["isCrossRepository"],
                    auto_merge=_time(auto["enabledAt"]) if auto else None,
                    checks_passed={PR_GATE, TITLE_CHECK} <= passed,
                    queue=queue,
                    labels=tuple(label["name"] for label in node["labels"]["nodes"]),
                    head_since=max(suites) if suites else None,
                )
            )
        if not page["pageInfo"]["hasNextPage"]:
            return main, pulls
        cursor = page["pageInfo"]["endCursor"]


def _is(status: Status | None, state: str, token: str) -> bool:
    return status is not None and status.state == state and status.description.startswith(token)


def stale_passes(pulls: list[PullRequest], now: datetime) -> list[PullRequest]:
    """Open pull requests whose pass did not land in time.

    Such a pass would let the pull request land later, during another batch or
    on a newer main, on a tree no queue run tested.
    """
    return [
        pull
        for pull in pulls
        if not pull.branch.startswith(RECONCILE_PREFIX)
        and _is(pull.queue, "success", PASSED)
        and now - pull.queue.created >= MERGE_WAIT
    ]


def armed_on_head(pull: PullRequest) -> bool:
    """True when auto-merge was enabled after the current head appeared.

    The merge guard checks a pull request's review when auto-merge is enabled.
    GitHub keeps auto-merge enabled when a writer pushes a new head, so a head
    pushed after that check has no review behind it until auto-merge is enabled again.
    """
    return pull.auto_merge is not None and (pull.head_since is None or pull.auto_merge > pull.head_since)


def stale_arms(pulls: list[PullRequest]) -> list[PullRequest]:
    """Pull requests whose auto-merge predates their head and that have not been told so."""
    return [
        pull
        for pull in pulls
        if pull.auto_merge
        and not armed_on_head(pull)
        and not pull.fork
        and not pull.draft
        and not pull.branch.startswith(RECONCILE_PREFIX)
        and not _is(pull.queue, "failure", FAILED)
    ]


def forks(pulls: list[PullRequest]) -> list[PullRequest]:
    """Fork pull requests asking to land that have not been told why they cannot."""
    return [pull for pull in pulls if pull.fork and pull.auto_merge and not _is(pull.queue, "failure", FAILED)]


def reconciles(pulls: list[PullRequest]) -> list[PullRequest]:
    """Release reconcile pull requests that still need their pass."""
    return [
        pull
        for pull in pulls
        if pull.branch.startswith(RECONCILE_PREFIX)
        and not pull.fork
        and pull.checks_passed
        and not _is(pull.queue, "success", PASSED)
    ]


@dataclass(frozen=True)
class Plan:
    wait: str = ""  # why nothing starts now; empty when the plan has work
    kind: str = ""  # "batch", or "retest" for one member of a failed batch
    members: tuple[PullRequest, ...] = ()
    held_back: tuple[PullRequest, ...] = ()  # waiting pull requests left out while main is red


def busy(pulls: list[PullRequest], now: datetime) -> str:
    """Why nothing starts now, or "" — main moves only between batches."""
    for pull in pulls:
        if _is(pull.queue, "pending", TESTING) and now - pull.queue.created < TESTING_TIMEOUT:
            return f"#{pull.number} is in a queue run"
    for pull in pulls:
        if pull.auto_merge and _is(pull.queue, "success", PASSED) and now - pull.queue.created < MERGE_WAIT:
            return f"#{pull.number} passed and is landing"
    return ""


def fixes_main(pull: PullRequest, failing: frozenset[tuple[str, str]]) -> bool:
    """True when the pull request plausibly repairs a red main.

    A changed .py file counts when its module equals a failing test's classname
    or prefixes it with a dot — a structural path comparison, not a word list.
    For a collection error the module is in the test id's name. A fix that
    changes only source code asks to go first with the FIX_LABEL instead.
    """
    for path in pull.files:
        if not path.endswith(".py"):
            continue
        module = path[:-3].replace("/", ".")
        for classname, name in failing:
            if module == classname or classname.startswith(module + ".") or (not classname and name == module):
                return True
    return FIX_LABEL in pull.labels


def marked_batch(description: str) -> tuple[int, str]:
    _, _, details = description.partition("; ")
    size, _, base = details.partition(" on ")
    return (int(size), base) if size.isdecimal() and base else (0, "")


def plan(pulls: list[PullRequest], now: datetime, red: frozenset[tuple[str, str]] | None = None, *, main: str = "", green: bool = True) -> Plan:
    """What the queue does next, from the pull requests' state alone.

    Main moves only between batches, so a queue run always tests the tree main
    gets. Enabling auto-merge again after a failure asks for a fresh test. When
    `red` holds the test ids main itself fails, only a pull request that
    plausibly fixes main is tested; every other waiting pull request is held
    back so it cannot fail a run on main's own failure. While main is not proven
    `green`, a labelled fix for it is tested first and alone, before any retest.
    """
    reason = busy(pulls, now)
    if reason:
        return Plan(wait=reason)

    def waiting(pull: PullRequest) -> bool:
        if pull.draft or not armed_on_head(pull) or not pull.checks_passed:
            return False
        # A fork's code would run with this repository's write token before it lands.
        if pull.fork or pull.branch.startswith(RECONCILE_PREFIX):
            return False
        status = pull.queue
        if _is(status, "pending", HELD_UNKNOWN):
            # Its base's own CI has not reported; advance() resolves it, never a queue run.
            return False
        if status is None or status.state == "pending":
            # Pending here is a retest, a requeue, a hold, or a testing status whose run was lost.
            return True
        # Auto-merge enabled after the failure asks for a fresh test.
        return status.state in ("failure", "error") and pull.auto_merge > status.created

    queued = sorted((pull for pull in pulls if waiting(pull)), key=lambda pull: pull.auto_merge)
    if red is not None:
        candidates = [pull for pull in queued if fixes_main(pull, red)]
        members = tuple(candidates[:BATCH_LIMIT])
        held_back = tuple(pull for pull in queued if pull not in members)
        if not members:
            return Plan(wait="main is red and no queued pull request fixes it", held_back=held_back)
        return Plan(kind="batch", members=members, held_back=held_back)
    labelled = [pull for pull in queued if FIX_LABEL in pull.labels]
    if labelled and not green:
        return Plan(kind="batch", members=(labelled[0],))
    retests = [pull for pull in queued if _is(pull.queue, "pending", RETEST)]
    if retests:
        first = retests[0]
        status = first.queue
        size, base = marked_batch(status.description)
        if base and base == main and status.target_url:
            members = tuple(
                pull for pull in retests
                if pull.queue.target_url == status.target_url and pull.queue.description == status.description
            )
            if 1 < len(members) < size:
                return Plan(kind="batch", members=members)
        return Plan(kind="retest", members=(first,))
    if not queued:
        return Plan(wait="no pull request is queued")
    return Plan(kind="batch", members=tuple(queued[:BATCH_LIMIT]))


def changed_paths(base: str, head: str) -> list[str]:
    merge_base = git("merge-base", base, head)
    return [p for p in git("diff", "--name-only", "--no-renames", "-z", merge_base, head).split("\0") if p]


def squash(tip: str, main: str, head: str, message: str) -> str | None:
    """The commit that applies `head`'s change onto `tip`, as a squash merge would, or None on a conflict.

    The change is `head` against its merge base with main, the diff GitHub's
    squash merge applies, so the candidate's tree is the tree main gets.
    """
    merge_base = git("merge-base", main, head)
    result = subprocess.run(
        ["git", "merge-tree", "--write-tree", f"--merge-base={merge_base}", tip, head],
        capture_output=True,
        text=True,
    )
    if result.returncode == 1:
        return None
    result.check_returncode()
    return git("commit-tree", result.stdout.splitlines()[0], "-p", tip, "-m", message)


def run_id(url: str) -> str:
    # verdict() sets the target URL to the run's page, which ends with its id.
    return url.rstrip("/").rsplit("/", 1)[-1]


def candidate_url(branch: str) -> str:
    return f"https://github.com/{repository()}/actions/workflows/ci.yml?query=branch%3A{branch}"


def queue_run(url: str) -> dict | None:
    """The run behind a testing status: advance() links its branch's runs, and verdict() the run itself."""
    branch = parse_qs(urlsplit(url).query).get("query", [""])[0].removeprefix("branch:")
    if not branch:
        return api(f"actions/runs/{run_id(url)}")
    runs = api(f"actions/workflows/ci.yml/runs?branch={branch}&per_page=1")["workflow_runs"]
    return runs[0] if runs else None


def lost_verdict(run_: dict | None, now: datetime) -> bool:
    """True when the run ended without its verdict, as when the network drops under both.

    `now` is from before the statuses were read. A verdict posts before its run ends, so a run
    that had ended by then had posted every status it ever will.
    """
    return (
        run_ is not None
        and run_["status"] == "completed"
        and _time(run_["updated_at"]) < now
        and run_["run_attempt"] < LOST_VERDICT_ATTEMPTS
    )


def rerun_failed_jobs(pulls: list[PullRequest], now: datetime) -> bool:
    """Rerun the failed jobs of each queue run whose verdict asked for it or never arrived; True when one was."""
    reran = False
    testing: dict[str, list[PullRequest]] = {}
    for pull in pulls:
        if _is(pull.queue, "pending", TESTING):
            testing.setdefault(pull.queue.target_url, []).append(pull)
    for url, members in testing.items():
        asked = any(pull.queue.description.endswith(RERUN) for pull in members)
        try:
            run_ = queue_run(url)
            if not asked and not lost_verdict(run_, now):
                continue
            identifier = str(run_["id"])
            # The verdict job asks for the rerun as the run's last step; the run finishes seconds later.
            for _ in range(30):
                if run_["status"] == "completed":
                    break
                time.sleep(10)
                run_ = api(f"actions/runs/{identifier}")
            run("gh", "run", "rerun", identifier, "--failed", "--repo", repository())
        except (subprocess.CalledProcessError, KeyError, TypeError, ValueError) as error:
            # The testing status times out and queues the members again; the rest of the queue moves on.
            print(f"Could not rerun the queue run at {url}: {getattr(error, 'stderr', None) or error}", file=sys.stderr)
            continue
        for pull in members:
            description = pull.queue.description.removesuffix(RERUN).rstrip(": ")
            set_status(pull.head, "pending", description, run_["html_url"])
        print(f"Reran the failed jobs of run {identifier}{'' if asked else ', which ended without a verdict'}.")
        reran = True
    return reran


def wake() -> None:
    """Start another controller run, which reads the statuses this one just wrote."""
    run("gh", "workflow", "run", "merge-queue.yml", "--repo", repository(), "--ref", "main")


def unbuildable(pull: PullRequest, error: subprocess.CalledProcessError) -> None:
    """Fail one pull request the queue cannot build, so it never stops the others."""
    reason = (error.stderr or "").strip().splitlines()[-1:] or [f"git exited {error.returncode}"]
    set_status(pull.head, "failure", f"{FAILED}: the queue could not build it: {reason[0]}")
    print(f"#{pull.number} could not be built: {reason[0]}", file=sys.stderr)


def failed_on_tests(job: dict) -> bool:
    """A failed job failed its tests only when every failed step ran pytest."""
    steps = [step for step in job.get("steps") or [] if step["conclusion"] == "failure"]
    return bool(steps) and all(step["name"].startswith(TEST_STEP) for step in steps)


def run_failures(run_id: str, attempt: int) -> frozenset[tuple[str, str]] | None:
    """The failure ids of one attempt of a ci.yml run, or None when that is unknown.

    A failed test job contributes its junit test ids; a job that failed outside
    a test step contributes (JOB_FAILURE, job name). None means a job is still
    running, was cancelled or timed out, a failed test job left no junit
    failure (a timeout or a crash), or the run has no failures at all.
    """
    started = _time(api(f"actions/runs/{run_id}/attempts/{attempt}")["run_started_at"])
    failures: set[tuple[str, str]] = set()
    failed_test_jobs = 0
    for job in api_items(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100", "jobs"):
        # The gate and the verdict only repeat the real jobs' conclusions, and
        # the verdict job is still running when the verdict calls this.
        if job["name"] in (PR_GATE, VERDICT_JOB):
            continue
        if job["status"] != "completed":
            return None
        if job["conclusion"] in ("success", "skipped", "neutral"):
            continue
        if job["conclusion"] != "failure":
            return None
        if failed_on_tests(job):
            failed_test_jobs += 1
        else:
            failures.add((JOB_FAILURE, job["name"]))
    artifacts_with_failures = 0
    for artifact in api_items(f"actions/runs/{run_id}/artifacts?per_page=100", "artifacts"):
        # A rerun uploads each artifact again under the same name, so the
        # attempt's artifacts are chosen by time, never by name.
        if not artifact["name"].endswith(JUNIT_SUFFIX) or artifact["expired"] or _time(artifact["created_at"]) < started:
            continue
        found: frozenset[tuple[str, str]] = frozenset()
        for xml in artifact_xml(artifact["id"]):
            found |= junit_failures(xml)
        failures |= found
        if found:
            artifacts_with_failures += 1
    if artifacts_with_failures != failed_test_jobs or not failures:
        return None
    return frozenset(failures)


def main_failures(sha: str) -> frozenset[tuple[str, str]] | None:
    """The union of the failure ids main's own ci.yml runs fail at `sha`, or None when unknown.

    Test ids from junit artifacts plus a (JOB_FAILURE, name) id for each job
    that failed outside a test step. Missing failures on main only make a hold
    less likely, so there is no completeness check here.
    """
    runs = [
        run_
        for run_ in api_items(
            f"actions/workflows/ci.yml/runs?branch=main&head_sha={sha}&status=completed&per_page=100",
            "workflow_runs",
        )
        # A Full dispatch cancels the push run at the same commit.
        if run_["conclusion"] != "cancelled"
    ]
    if not runs:
        return None
    failures: set[tuple[str, str]] = set()
    for run_ in runs:
        if run_["conclusion"] == "success":
            continue
        # The run object's run_started_at is the latest attempt's start, and a
        # rerun re-uploads same-named artifacts, so the attempt is chosen by time.
        started = _time(run_["run_started_at"])
        for artifact in api_items(f"actions/runs/{run_['id']}/artifacts?per_page=100", "artifacts"):
            if not artifact["name"].endswith(JUNIT_SUFFIX) or artifact["expired"] or _time(artifact["created_at"]) < started:
                continue
            for xml in artifact_xml(artifact["id"]):
                failures |= junit_failures(xml)
        for job in api_items(f"actions/runs/{run_['id']}/jobs?filter=latest&per_page=100", "jobs"):
            if job["name"] not in (PR_GATE, VERDICT_JOB) and job["conclusion"] == "failure" and not failed_on_tests(job):
                failures.add((JOB_FAILURE, job["name"]))
    return frozenset(failures)


def queue_passed(sha: str) -> bool:
    """True when the queue passed this commit's merged pull request on this exact tree."""
    try:
        tree = api(f"git/commits/{sha}")["tree"]["sha"]
        for pull in api(f"commits/{sha}/pulls"):
            statuses = api(f"commits/{pull['head']['sha']}/statuses")
            latest = next((s for s in statuses if s["context"] == CONTEXT), None)
            if latest and latest["state"] == "success" and latest["description"].endswith(f"tree {tree}"):
                return True
    except (subprocess.CalledProcessError, KeyError, TypeError) as error:
        # Unknown means untested.
        print(f"Could not read the queue's result: {error}", file=sys.stderr)
    return False


def main_green(sha: str) -> bool:
    """True when main's newest completed ci.yml run at `sha` ran a core shard and passed, or only the read engine failed.

    In a run that failed, a skipped required job proves nothing, so each one outside the engine must have passed.
    """
    runs = [
        run_
        for run_ in api_items(
            f"actions/workflows/ci.yml/runs?branch=main&head_sha={sha}&status=completed&per_page=100",
            "workflow_runs",
        )
        # A Full dispatch cancels the push run at the same commit.
        if run_["conclusion"] != "cancelled"
    ]
    if not runs:
        return False
    jobs = api_items(f"actions/runs/{runs[0]['id']}/jobs?filter=latest&per_page=100", "jobs")
    if runs[0]["conclusion"] != "success":
        lacking = {
            job["name"] for job in jobs
            if job["conclusion"] != "success" and not (job["conclusion"] == "skipped" and job["name"] in OPTIONAL_JOBS)
        } - {PR_GATE}
        if not lacking or not lacking <= ENGINE_JOBS:
            return False
    # A docs-only push runs no shards; that green must not release a hold.
    return any(job["name"].startswith(CORE_JOB) and job["conclusion"] == "success" for job in jobs)


def released(sha: str) -> bool:
    """Main counts as green again when a queue run passed this tree or main's own CI did."""
    return queue_passed(sha) or main_green(sha)


def main_state(pulls: list[PullRequest], main: str, now: datetime) -> tuple[bool, frozenset[tuple[str, str]] | None]:
    """Resolve holds whose base had no CI result, then say whether main is red and on which tests.

    Returns (resolved, red): resolved is True when a hold changed and the queue must read its
    statuses again; red is None while main is not known to be red.
    """
    # A hold posted while main's own CI had not reported resolves now that it has.
    unknown: dict[str, list[PullRequest]] = {}
    for pull in pulls:
        if pull.auto_merge and _is(pull.queue, "pending", HELD_UNKNOWN):
            unknown.setdefault(pull.queue.target_url, []).append(pull)
    resolved = False
    for url, members in unknown.items():
        description = members[0].queue.description
        base = description.split()[-1]  # the description's last token is the held base
        sha = api(f"commits/{base}")["sha"]
        on_main = main_failures(sha)
        if on_main is None:
            # main's CI at the held base may never report; a hold must not wait forever.
            if not main.startswith(base) or now - members[0].queue.created >= TESTING_TIMEOUT:
                for pull in members:
                    set_status(pull.head, "pending", f"{QUEUED}: main's CI at {base} gave no result", url)
                resolved = True
            continue
        identifier = run_id(url)
        failures = run_failures(identifier, api(f"actions/runs/{identifier}")["run_attempt"])
        cause = MAIN if failures and on_main and failures <= on_main else ""
        size, _ = marked_batch(description)
        # A legacy mark cannot prove that the one member still waiting was tested alone.
        outcome = verdicts("batch", [(pull.number, pull.head) for pull in members], "failure", 2, "", sha, "", cause, batch_size=size)
        for head, state, description in outcome:
            set_status(head, state, description, url)
        resolved = True
    if resolved:
        return True, None

    red = None
    holds = [pull for pull in pulls if _is(pull.queue, "pending", HELD)]
    if holds and not released(main):
        # The queue tests only a fix for main; the failing test ids mark what a fix must touch.
        failing: set[tuple[str, str]] = set()
        for url in {pull.queue.target_url for pull in holds}:
            identifier = run_id(url)
            failures = run_failures(identifier, api(f"actions/runs/{identifier}")["run_attempt"])
            if failures:
                failing |= failures
        red = frozenset(failing)

    return False, red


def with_changed_files(pulls: list[PullRequest], main: str) -> list[PullRequest]:
    """The pull requests with the files each changes, read from git, for those that could be queued.

    Only red mode needs them. The open-pulls GraphQL query can return them, but
    with them it ran past GitHub's timeout on most tries.
    """
    wanted = [pull for pull in pulls if pull.auto_merge and not pull.draft and not pull.fork and pull.checks_passed]
    if not wanted:
        return pulls
    refs = [f"+refs/pull/{pull.number}/head:refs/queue/{pull.number}" for pull in wanted]
    git("fetch", "--no-tags", "origin", main, *refs)
    filled = {}
    for pull in wanted:
        try:
            filled[pull.number] = replace(pull, files=tuple(changed_paths(main, pull.head)))
        except subprocess.CalledProcessError as error:
            # A head that moved since the query has no files here; only the label can mark it a fix.
            print(f"#{pull.number}: could not read its changed files: {error.stderr}", file=sys.stderr)
    return [filled.get(pull.number, pull) for pull in pulls]


def advance() -> int:
    now = datetime.now(timezone.utc)
    main, pulls = open_pulls()

    if rerun_failed_jobs(pulls, now):
        # `pulls` still holds the statuses from before the rerun. One past TESTING_TIMEOUT would queue
        # the same members beside the run that just restarted.
        wake()
        return 0
    for pull in reconciles(pulls):
        set_status(pull.head, "success", f"{PASSED} on main {main[:7]} without a queue run: release metadata that the cut checks")
        print(f"#{pull.number} passed without a queue run: a release reconcile.")
    for pull in stale_passes(pulls, now):
        set_status(pull.head, "pending", f"{QUEUED}: it passed but did not land in time")
        print(f"#{pull.number} is queued again: it passed but did not land in time.")
    for pull in stale_arms(pulls):
        set_status(pull.head, "failure", f"{FAILED}: auto-merge was enabled before this head; get this head reviewed, then disable and enable auto-merge again")
        print(f"#{pull.number}: auto-merge predates its head and needs enabling again after review.")
    for pull in forks(pulls):
        set_status(pull.head, "failure", f"{FAILED}: a fork cannot join the queue; push the branch to this repository")
        print(f"#{pull.number} is a fork and cannot join the queue.")
    if stale_passes(pulls, now) or reconciles(pulls):
        wake()
        return 0

    reason = busy(pulls, now)
    if reason:
        print(f"Nothing to start: {reason}.")
        return 0

    try:
        resolved, red = main_state(pulls, main, now)
        green = not any(FIX_LABEL in pull.labels for pull in pulls) or released(main)
    except (subprocess.CalledProcessError, KeyError, TypeError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as error:
        # Nothing changes this round; the next wake-up reads main's state again.
        print(f"Could not read whether main is red: {getattr(error, 'stderr', None) or error}", file=sys.stderr)
        return 0
    if resolved:
        wake()
        return 0
    if red is not None:
        try:
            pulls = with_changed_files(pulls, main)
        except subprocess.CalledProcessError as error:
            print(f"Could not fetch the queued pull requests: {error.stderr}", file=sys.stderr)
            return 0

    decision = plan(pulls, now, red, main=main, green=green)
    for pull in decision.held_back:
        if pull.queue is None or pull.queue.state in ("failure", "error"):
            set_status(pull.head, "pending", f"{WAITING}; a fix goes first. A fix that changes no test file: label it {FIX_LABEL}")
            print(f"#{pull.number} waits while main is red.")
    if decision.wait:
        print(f"Nothing to start: {decision.wait}.")
        return 0

    git("fetch", "--no-tags", "origin", main)
    testable, bypassed = [], False
    for pull in decision.members:
        try:
            git("fetch", "--no-tags", "origin", f"+refs/pull/{pull.number}/head:refs/queue/{pull.number}")
            head = git("rev-parse", f"refs/queue/{pull.number}")
            if head != pull.head:
                print(f"#{pull.number} moved while the queue read it; the next run takes it.")
                continue
            if squash(main, main, head, "conflict check") is None:
                set_status(head, "failure", f"{FAILED}: conflicts with main; rebase onto main")
                print(f"#{pull.number} conflicts with main.")
                continue
            paths = changed_paths(main, head)
        except subprocess.CalledProcessError as error:
            unbuildable(pull, error)
            continue
        bypass = ""
        if docs_only(paths):
            # Only docs-marked tests read these paths, and the pull request's own CI ran them.
            bypass = "a docs-only change"
        elif os.environ.get(PUSHES_WORKFLOWS) != "true" and any(path.startswith(WORKFLOWS) for path in paths):
            bypass = "it changes workflows, which the queue cannot push; main's push run tests it"
        if bypass:
            set_status(head, "success", f"{PASSED} on main {main[:7]} without a queue run: {bypass}")
            print(f"#{pull.number} passed without a queue run: {bypass}.")
            bypassed = True
        else:
            testable.append(pull)
    if bypassed:
        # Main moves only between batches: the next run starts the batch after these land.
        return 0

    tip, members = main, []
    for pull in testable:
        message = f"Merge queue: #{pull.number} {pull.title}\n\nHead: {pull.head}"
        try:
            commit = squash(tip, main, pull.head, message)
        except subprocess.CalledProcessError as error:
            unbuildable(pull, error)
            continue
        if commit is None:
            print(f"#{pull.number} conflicts with a pull request ahead of it; the next batch takes it.")
            continue
        tip = commit
        members.append(pull)
    if not members:
        print("No queued pull request could join this batch.")
        return 0

    branch = f"{BRANCH_PREFIX}{main[:12]}-{os.environ.get('GITHUB_RUN_ID', 'local')}"
    git("push", "origin", f"{tip}:refs/heads/{branch}")
    queue = " ".join([decision.kind, *(f"{pull.number}@{pull.head}" for pull in members)])
    run("gh", "workflow", "run", "ci.yml", "--repo", repository(), "--ref", branch, "-f", f"queue={queue}")
    others = " ".join(f"#{pull.number}" for pull in members)
    label = "alone" if len(members) == 1 else f"with {others}"
    url = candidate_url(branch)
    for pull in members:
        set_status(pull.head, "pending", f"{TESTING} on main {main[:7]} {label}", url)
    print(f"Testing {others} on {branch}.")
    return 0


def parse_queue(queue: str) -> tuple[str, list[tuple[int, str]]]:
    kind, *tokens = queue.split()
    if kind not in ("batch", "retest") or not tokens:
        raise ValueError(f"unexpected queue input: {queue!r}")
    members = []
    for token in tokens:
        number, head = token.split("@")
        members.append((int(number), head))
    return kind, members


def verdicts(
    kind: str,
    members: list[tuple[int, str]],
    result: str,
    attempt: int,
    tree: str,
    base: str,
    main: str,
    cause: str = "",
    *,
    batch_size: int | None = None,
) -> list[tuple[str, str, str]]:
    """The (head, state, description) each member gets from a finished queue run attempt.

    A pass holds only while main is still the base the run tested: otherwise the
    members would land on a tree no run tested, so they are tested again. A
    first failure reruns the failed jobs, so a flaky test fails nothing. A batch
    that fails again marks each member for retest. A failure alone fails the member.

    Unless `cause` says otherwise. `cause` MAIN means the second failure is only
    main's own tests: the members hold pending — never failed, never retested —
    until main is green again. `cause` MAIN_UNKNOWN means main's own result is
    not known yet: the members hold until it reports and advance() resolves the
    hold using the size and base in its mark.
    """
    if result == "success" and not main.startswith(base):
        return [(head, "pending", f"{QUEUED}: main moved during the queue run") for _, head in members]
    if result == "success":
        return [(head, "success", f"{PASSED} on main {base[:7]}; tree {tree}") for _, head in members]
    if result == "cancelled":
        return [(head, "pending", f"{QUEUED}: the queue run was cancelled") for _, head in members]
    label = "alone" if len(members) == 1 else "with " + " ".join(f"#{number}" for number, _ in members)
    if attempt == 1:
        return [(head, "pending", f"{TESTING} on main {base[:7]} {label}: {RERUN}") for _, head in members]
    if cause == MAIN:
        return [(head, "pending", f"{HELD} {base[:12]} fails the same tests") for _, head in members]
    size = len(members) if batch_size is None else batch_size
    if cause == MAIN_UNKNOWN:
        return [(head, "pending", f"{HELD_UNKNOWN}; {size} on {base[:12]}") for _, head in members]
    if kind == "batch" and size != 1:
        details = f"; {size} on {base}" if size else ""
        return [(head, "pending", f"{RETEST}: the batch failed twice{details}") for _, head in members]
    return [(head, "failure", f"{FAILED}: the queue run failed twice") for _, head in members]


def verdict() -> int:
    branch = os.environ["GITHUB_REF_NAME"]
    if not branch.startswith(BRANCH_PREFIX):
        raise ValueError(f"a verdict reports only a queue run on a {BRANCH_PREFIX} branch, not {branch}")
    kind, members = parse_queue(os.environ["QUEUE"])
    sha = os.environ["GITHUB_SHA"]
    tree = api(f"git/commits/{sha}")["tree"]["sha"]
    base = branch.removeprefix(BRANCH_PREFIX).split("-", 1)[0]
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    url = f"{os.environ['GITHUB_SERVER_URL']}/{repository()}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    own = (candidate_url(branch), url)  # A member's status names this run by its branch, or by its page after a rerun.
    result = os.environ["RESULT"]
    left = False
    if result == "success" and len(members) > 1:
        # One read shows main and every member. A failed read fails this job, and advance() reruns a run that ended
        # without its verdict.
        main, pulls = open_pulls()
        mine = [pull for pull in pulls if _is(pull.queue, "pending", TESTING) and pull.queue.target_url in own]
        landing = {(pull.number, pull.head) for pull in mine if not pull.draft and pull.checks_passed and armed_on_head(pull)}
        left = not landing.issuperset(members)
    else:
        main = api("git/ref/heads/main")["object"]["sha"]
    cause = ""
    if result == "failure" and attempt >= 2:
        try:
            base = api(f"commits/{base}")["sha"]
            failures = run_failures(os.environ["GITHUB_RUN_ID"], attempt)
            if failures:
                on_main = main_failures(base)
                if on_main is None:
                    cause = MAIN_UNKNOWN
                elif failures <= on_main:
                    cause = MAIN
        except (subprocess.CalledProcessError, KeyError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as error:
            # Unknown keeps the retest-and-fail path; classification must never crash the verdict.
            print(f"Could not tell whether the failures are main's own: {error}", file=sys.stderr)
    outcome = verdicts(kind, members, result, attempt, tree, base, main, cause)
    if left:
        # The others would land on a tree that no run tested. The one that left goes back too: its "testing" status would
        # keep the queue busy.
        outcome = [(pull.head, "pending", f"{QUEUED}: a member left during the run") for pull in mine]
    for head, state, description in outcome:
        # Only a member the controller put into this kind of run can get its verdict.
        statuses = api(f"commits/{head}/statuses")
        latest = next((status for status in statuses if status["context"] == CONTEXT), None)
        if not (latest and latest["state"] == "pending" and latest["description"].startswith(TESTING)):
            print(f"{head} is not in a queue run; its status stays as it is.", file=sys.stderr)
            continue
        # A newer run can test the same head by now. Only a proven failure holds against its status.
        if state != "failure" and latest.get("target_url") not in own:
            print(f"{head} is in another queue run; its status stays as it is.", file=sys.stderr)
            continue
        set_status(head, state, description, url)
    wake()
    if all(not description.endswith(RERUN) for _, _, description in outcome):
        try:
            api(f"git/refs/heads/{branch}", method="DELETE")
        except subprocess.CalledProcessError as error:
            # A leftover candidate branch costs nothing and protects nothing.
            print(f"Could not delete {branch}: {error.stderr}", file=sys.stderr)
    return 0


def tested() -> int:
    """Write `tested=true` when the queue passed this push's merged pull request on this exact tree."""
    found = queue_passed(os.environ["GITHUB_SHA"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"tested={'true' if found else 'false'}\n")
    print("The queue passed this tree." if found else "The queue did not pass this tree; the shards run.")
    return 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    sys.exit({"advance": advance, "verdict": verdict, "tested": tested}[command]())
