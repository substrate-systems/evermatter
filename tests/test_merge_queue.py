"""The merge queue tests the tree main gets, and a failure holds only the change that causes it."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("merge_queue", ROOT / "scripts/merge_queue.py")
assert spec and spec.loader
queue = importlib.util.module_from_spec(spec)
# dataclasses resolve their module through sys.modules.
sys.modules["merge_queue"] = queue
spec.loader.exec_module(queue)

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def _pull(
    number,
    *,
    status=None,
    enabled_minutes_ago=30,
    gate=True,
    draft=False,
    auto=True,
    fork=False,
    branch=None,
    files=(),
    labels=(),
):
    return queue.PullRequest(
        number=number,
        title=f"change {number}",
        head=f"{number:040d}",
        branch=branch or f"topic-{number}",
        draft=draft,
        fork=fork,
        auto_merge=NOW - timedelta(minutes=enabled_minutes_ago) if auto else None,
        checks_passed=gate,
        queue=status,
        files=files,
        labels=labels,
    )


def _status(state, description, minutes_ago=1):
    return queue.Status(state, description, NOW - timedelta(minutes=minutes_ago))


def _failed_batch(numbers, main, url="https://github.com/owner/repo/actions/runs/9"):
    pulls = [_pull(number) for number in numbers]
    outcome = queue.verdicts("batch", [(pull.number, pull.head) for pull in pulls], "failure", 2, "", main, main)
    return [
        replace(pull, queue=replace(_status(state, description), target_url=url))
        for pull, (_, state, description) in zip(pulls, outcome, strict=True)
    ]


def test_a_batch_takes_every_ready_pull_request_in_auto_merge_order():
    pulls = [
        _pull(2, enabled_minutes_ago=5),
        _pull(1, enabled_minutes_ago=50),
        _pull(3, gate=False),
        _pull(4, draft=True),
        _pull(5, auto=False),
        # A fork's code would run with the repository's write token before it lands.
        _pull(6, fork=True),
    ]

    decision = queue.plan(pulls, NOW)

    assert decision.kind == "batch"
    assert [pull.number for pull in decision.members] == [1, 2]


def test_nothing_starts_while_a_queue_run_tests_main_or_a_passed_batch_is_landing():
    """Main moves only between batches, so a candidate is always main's next tree."""
    testing = _pull(1, status=_status("pending", "testing on main abc1234 alone", minutes_ago=20))
    landing = _pull(2, status=_status("success", "passed on main abc1234; tree x", minutes_ago=2))

    assert queue.plan([testing, _pull(3)], NOW).wait
    assert queue.plan([landing, _pull(3)], NOW).wait


def test_a_queue_run_that_never_reported_frees_the_queue_and_its_members_are_tested_again():
    lost = _pull(1, status=_status("pending", "testing on main abc1234 alone", minutes_ago=180))

    decision = queue.plan([lost], NOW)

    assert [pull.number for pull in decision.members] == [1]


def test_a_member_of_a_failed_batch_is_retested_alone_before_new_work():
    old_mark = replace(_status("pending", "retest alone: the batch failed twice"), target_url="run/9")
    retest = _pull(7, status=old_mark, enabled_minutes_ago=5)
    later_retest = _pull(8, status=old_mark, enabled_minutes_ago=4)

    decision = queue.plan([_pull(1, enabled_minutes_ago=60), retest, later_retest], NOW, main="a" * 40)

    assert decision.kind == "retest"
    assert [pull.number for pull in decision.members] == [7]


def test_a_failed_batch_with_a_member_gone_retests_only_the_rest_together():
    main = "a" * 40
    departed, first, second = _failed_batch((1, 2, 3), main)
    first = replace(first, auto_merge=NOW - timedelta(minutes=31))
    departed = replace(departed, head="b" * 40, queue=None, head_since=NOW)
    other_run = _failed_batch((4, 5, 6), main, "https://github.com/owner/repo/actions/runs/10")

    # Even eligible survivors of another run and older new work stay out.
    decision = queue.plan([departed, second, first, *other_run[:2], _pull(7, enabled_minutes_ago=60)], NOW, main=main)

    assert decision.kind == "batch"
    assert decision.members == (first, second)


@pytest.mark.parametrize("situation", ["main moved", "all wait", "one waits"])
def test_a_failed_batch_retests_alone_unless_multiple_survivors_can_share_the_same_base(situation):
    base = "a" * 40
    pulls = _failed_batch((1, 2, 3), base)
    main = base[:12] + "b" * 28 if situation == "main moved" else base
    waiting = {"main moved": 2, "all wait": 3, "one waits": 1}[situation]

    decision = queue.plan(pulls[:waiting], NOW, main=main)

    assert decision.kind == "retest"
    assert decision.members == (pulls[0],)


def test_a_batch_failure_names_its_size_and_base_within_the_status_description_limit():
    main = "a" * 40
    pulls = _failed_batch(range(1, queue.BATCH_LIMIT + 1), main)

    for pull in pulls:
        assert len(pull.queue.description) <= 140
        assert pull.queue.description == f"retest alone: the batch failed twice; {len(pulls)} on {main}"


def test_after_the_first_of_three_fails_alone_the_other_two_batch_once_then_retest_alone():
    main = "a" * 40
    first, second, third = _failed_batch((1, 2, 3), main)
    decision = queue.plan([first, second, third], NOW, main=main)
    assert decision.kind == "retest"
    assert decision.members == (first,)

    _, state, description = queue.verdicts("retest", [(first.number, first.head)], "failure", 2, "", main, main)[0]
    assert state == "failure"
    first = replace(first, queue=_status(state, description))
    decision = queue.plan([first, second, third], NOW, main=main)
    assert decision.kind == "batch"
    assert decision.members == (second, third)

    retry = _failed_batch([pull.number for pull in decision.members], main, "https://github.com/owner/repo/actions/runs/10")
    assert all(pull.queue.description.endswith(f"; 2 on {main}") for pull in retry)
    decision = queue.plan([first, *retry], NOW, main=main)
    assert decision.kind == "retest"
    assert decision.members == (retry[0],)


def test_a_red_main_still_chooses_fixes_over_grouping_a_failed_batch():
    main = "a" * 40
    first, second, _ = _failed_batch((1, 2, 3), main)
    fix = _pull(4, labels=(queue.FIX_LABEL,))

    decision = queue.plan([first, second, fix], NOW, frozenset(), main=main)

    assert decision.members == (fix,)
    assert decision.held_back == (first, second)


def test_a_failed_pull_request_waits_until_auto_merge_is_enabled_on_it_again():
    failed = _pull(1, status=_status("failure", "failed: the queue run failed twice", minutes_ago=10), enabled_minutes_ago=30)
    enabled_again = _pull(1, status=_status("failure", "failed: the queue run failed twice", minutes_ago=10), enabled_minutes_ago=2)

    assert queue.plan([failed], NOW).wait
    assert [pull.number for pull in queue.plan([enabled_again], NOW).members] == [1]


def test_a_labelled_fix_goes_first_and_alone_while_main_is_not_proven_green():
    """Catches a repair of main that waits behind older pull requests, each of which fails without it."""
    fix = _pull(9, labels=(queue.FIX_LABEL,), enabled_minutes_ago=5)
    retests = _failed_batch((1, 2), "c" * 40)
    older = _pull(3, enabled_minutes_ago=90)

    first = queue.plan([*retests, older, fix], NOW, main="c" * 40, green=False)
    assert (first.kind, [pull.number for pull in first.members]) == ("batch", [9])

    failed = replace(fix, queue=_status("failure", f"{queue.FAILED}: the queue run failed twice"))
    after = queue.plan([*retests, older, failed], NOW, main="c" * 40, green=False)
    assert 9 not in [pull.number for pull in after.members], "a fix that failed does not hold the queue"


@pytest.mark.parametrize("green", (True, False))
def test_the_queue_asks_whether_main_is_proven_green_before_a_label_counts(monkeypatch, green):
    asked = []
    monkeypatch.setattr(queue, "open_pulls", lambda: ("m" * 40, [_pull(1, labels=(queue.FIX_LABEL,))]))
    monkeypatch.setattr(queue, "main_state", lambda *args: (False, None))
    monkeypatch.setattr(queue, "released", lambda sha: green)
    monkeypatch.setattr(queue, "plan", lambda *args, **told: asked.append(told["green"]) or queue.Plan(wait="a test"))

    queue.advance()

    assert asked == [green]


def test_a_red_main_batches_only_pull_requests_that_plausibly_fix_it():
    """Catches an ordinary pull request starting a run on a red main, where it can only fail."""
    red = frozenset({("tests.test_x", "test_y")})
    older = _pull(1, enabled_minutes_ago=60)
    held = _pull(2, status=_status("pending", "held: main cccccccccccc fails the same tests"), labels=(queue.FIX_LABEL,), enabled_minutes_ago=10)
    fixer = _pull(3, files=("tests/test_x.py",), enabled_minutes_ago=5)

    decision = queue.plan([older, held, fixer], NOW, red)

    assert [pull.number for pull in decision.members] == [2, 3]
    assert [pull.number for pull in decision.held_back] == [1]


def test_a_red_main_with_no_fix_waits_and_holds_back_every_queued_pull():
    """Catches the queue starting an ordinary batch that can only fail on a red main."""
    decision = queue.plan([_pull(1), _pull(2)], NOW, frozenset({("tests.test_x", "test_y")}))

    assert decision.wait == "main is red and no queued pull request fixes it"
    assert [pull.number for pull in decision.held_back] == [1, 2]


def test_an_unknown_hold_waits_for_mains_own_result_instead_of_batching():
    """Catches a held-unknown pull request being tested before main's own CI reports."""
    held_unknown = _pull(
        1,
        status=_status("pending", "held until main's CI finishes on cccccccccccc"),
        files=("tests/test_x.py",),
        labels=(queue.FIX_LABEL,),
    )
    fixer = _pull(2, files=("tests/test_x.py",), enabled_minutes_ago=5)

    decision = queue.plan([held_unknown, fixer], NOW, frozenset({("tests.test_x", "test_y")}))

    assert [pull.number for pull in decision.members] == [2]


def test_a_label_does_not_jump_the_queue_while_main_is_green():
    """Catches the fix label outranking an older pull request on a green main."""
    labeled = _pull(1, labels=(queue.FIX_LABEL,), enabled_minutes_ago=5)
    older = _pull(2, enabled_minutes_ago=60)

    decision = queue.plan([labeled, older], NOW)

    assert [pull.number for pull in decision.members] == [2, 1]


@pytest.mark.parametrize(
    "kind,members,result,attempt,cause,expected,token",
    [
        ("batch", 2, "success", 1, "", "success", "passed"),
        ("batch", 2, "failure", 1, "", "pending", "testing"),
        ("batch", 2, "failure", 2, "", "pending", "retest alone"),
        ("batch", 1, "failure", 2, "", "failure", "failed"),
        ("retest", 1, "failure", 2, "", "failure", "failed"),
        ("batch", 2, "cancelled", 1, "", "pending", "queued again"),
        ("batch", 2, "failure", 2, queue.MAIN, "pending", queue.HELD),
        ("batch", 2, "failure", 2, queue.MAIN_UNKNOWN, "pending", queue.HELD_UNKNOWN),
    ],
    ids=[
        "passed",
        "first-failure-reruns",
        "batch-failed-twice-retests-alone",
        "solo-failed-twice",
        "retest-failed-twice",
        "cancelled",
        "held-on-mains-own-failures",
        "held-until-mains-ci-finishes",
    ],
)
def test_a_finished_queue_run_sets_each_members_status(kind, members, result, attempt, cause, expected, token):
    heads = [(number, chr(96 + number) * 40) for number in range(1, members + 1)]

    outcome = queue.verdicts(kind, heads, result, attempt, tree="t" * 40, base="c" * 12, main="c" * 40, cause=cause)

    assert [head for head, _, _ in outcome] == [head for _, head in heads]
    assert {state for _, state, _ in outcome} == {expected}
    # The plan reads these tokens back; a description it cannot read strands the member.
    assert all(description.startswith(token) for _, _, description in outcome)
    if expected == "success":
        # `tested` lets main's push run skip shards only on this exact tree.
        assert all(description.endswith("tree " + "t" * 40) for _, _, description in outcome)
    if attempt == 1 and result == "failure":
        # The rerun keeps the queue busy until the second attempt reports.
        assert all(description.endswith(queue.RERUN) for _, _, description in outcome)
    if cause == queue.MAIN:
        # A held member does not ask for a rerun or a retest; a fix for main goes first.
        assert all(not description.endswith(queue.RERUN) for _, _, description in outcome)
    if cause == queue.MAIN_UNKNOWN:
        # advance() reads the held base back from the description's last token.
        assert all(description.split()[-1] == "c" * 12 for _, _, description in outcome)


def test_a_pass_is_withheld_when_main_moved_during_the_queue_run():
    """Catches members landing on main plus something else, a tree no run tested."""
    outcome = queue.verdicts("batch", [(1, "a" * 40)], "success", 1, tree="t" * 40, base="c" * 12, main="d" * 40)

    assert [(state, description.split(":")[0]) for _, state, description in outcome] == [("pending", queue.QUEUED)]


def test_a_pull_request_the_queue_cannot_build_fails_alone(monkeypatch):
    """Catches one unbuildable pull request stopping every later controller run."""
    posted = []
    monkeypatch.setattr(queue, "set_status", lambda sha, state, description, url="": posted.append((sha, state, description)))
    error = subprocess.CalledProcessError(128, ["git", "merge-base"], stderr="fatal: no merge base\n")

    queue.unbuildable(_pull(1), error)

    assert posted == [(_pull(1).head, "failure", "failed: the queue could not build it: fatal: no merge base")]


def test_a_pass_that_did_not_land_is_withdrawn_and_a_reconcile_passes_without_a_run():
    """Catches an old pass landing on a tree no run tested, and a release cut waiting on the queue."""
    main = "d" * 40
    old_pass = _pull(1, status=_status("success", "passed on main ccccccc; tree x", minutes_ago=40))
    landing = _pull(2, status=_status("success", f"passed on main {main[:7]}; tree x", minutes_ago=2))
    reconcile = _pull(4, branch="release-reconcile/" + "e" * 40, auto=False)

    assert [pull.number for pull in queue.stale_passes([old_pass, landing, reconcile], NOW)] == [1]
    assert [pull.number for pull in queue.reconciles([old_pass, reconcile])] == [4]
    assert queue.plan([reconcile], NOW).wait
    # A fork asking to land is told why it cannot, once.
    fork = _pull(5, fork=True)
    told = _pull(6, fork=True, status=_status("failure", "failed: a fork cannot join the queue"))
    assert [pull.number for pull in queue.forks([fork, told, old_pass])] == [5]


def test_a_verdict_refuses_a_run_outside_the_queues_branches(monkeypatch):
    """Catches a mistaken dispatch posting passes and deleting a branch it does not own."""
    monkeypatch.setenv("GITHUB_REF_NAME", "release-cuts/" + "a" * 40)
    monkeypatch.setenv("QUEUE", "batch 1@" + "a" * 40)
    monkeypatch.setattr(queue, "api", lambda *args, **kwargs: pytest.fail("no API call"))

    with pytest.raises(ValueError):
        queue.verdict()


def _verdict_env(monkeypatch, branch, candidate, members, *, result="success", run_id="9", attempt="1"):
    for key, value in {
        "GITHUB_REF_NAME": branch,
        "GITHUB_SHA": candidate,
        "GITHUB_RUN_ID": run_id,
        "GITHUB_RUN_ATTEMPT": attempt,
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_SERVER_URL": "https://github.com",
        "QUEUE": members,
        "RESULT": result,
    }.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("change", [
    "none", "rerun", "disabled", "new head", "draft", "stale arm", "check failed", "closed", "never marked", "in another run", "main moved",
])
def test_a_batch_passes_only_while_each_member_can_still_land(monkeypatch, change):
    main, candidate, tree = "a" * 40, "b" * 40, "c" * 40
    branch = f"merge-queue/{main[:12]}-7"
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    own = "https://github.com/owner/repo/actions/runs/9" if change == "rerun" else queue.candidate_url(branch)
    testing = replace(_status("pending", "testing on main aaaaaaa with #1 #2"), target_url=own)
    first, second = _pull(1, status=testing), _pull(2, status=testing)
    _verdict_env(monkeypatch, branch, candidate, f"batch 1@{first.head} 2@{second.head}")
    left = {
        "disabled": replace(second, auto_merge=None),
        "new head": replace(second, head="d" * 40, queue=None),
        "draft": replace(second, draft=True),
        "stale arm": replace(second, head_since=NOW),
        "check failed": replace(second, checks_passed=False),
        "never marked": replace(second, queue=replace(testing, description="retest alone: the batch failed twice")),
        "in another run": replace(second, queue=replace(testing, target_url=queue.candidate_url(f"{branch}0"))),
    }
    pulls = [first] if change == "closed" else [first, left.get(change, second)]
    responses = {
        f"git/commits/{candidate}": {"tree": {"sha": tree}},
        f"git/refs/heads/{branch}": None,
        **{f"commits/{pull.head}/statuses": [
            {"context": queue.CONTEXT, "state": pull.queue.state, "description": pull.queue.description,
             "target_url": pull.queue.target_url},
        ] for pull in pulls if pull.queue},
    }
    posted = []
    monkeypatch.setattr(queue, "open_pulls", lambda: ("e" * 40 if change == "main moved" else main, pulls))
    monkeypatch.setattr(queue, "api", lambda path, **kwargs: responses[path])
    monkeypatch.setattr(queue, "set_status", lambda head, state, description, url: posted.append((head, state, description)))
    monkeypatch.setattr(queue, "wake", lambda: None)

    assert queue.verdict() == 0

    if change in ("none", "rerun"):
        assert posted == [(pull.head, "success", f"passed on main aaaaaaa; tree {tree}") for pull in (first, second)]
    elif change == "main moved":
        assert posted == [(pull.head, "pending", "queued again: main moved during the queue run") for pull in (first, second)]
    else:
        # One that left with this run's mark goes back too: a "testing" status that stays would keep the queue busy for hours.
        back = (first, second) if change in ("disabled", "draft", "stale arm", "check failed") else (first,)
        assert posted == [(pull.head, "pending", "queued again: a member left during the run") for pull in back]


@pytest.mark.parametrize(("result", "attempt", "written"), [
    ("success", "1", None),
    ("failure", "1", None),  # Its rerun request would take the member out of the other run.
    ("failure", "2", "failed: the queue run failed twice"),
])
def test_only_a_proven_failure_holds_against_the_status_of_another_run(monkeypatch, result, attempt, written):
    main, candidate, head = "a" * 40, "b" * 40, "c" * 40
    branch = f"merge-queue/{main[:12]}-7"
    _verdict_env(monkeypatch, branch, candidate, f"retest 1@{head}", result=result, attempt=attempt)
    responses = {
        f"git/commits/{candidate}": {"tree": {"sha": "d" * 40}},
        "git/ref/heads/main": {"object": {"sha": main}},
        f"commits/{main[:12]}": {"sha": main},
        f"commits/{head}/statuses": [{
            "context": queue.CONTEXT, "state": "pending", "description": "testing on main aaaaaaa with #1 #2",
            "target_url": queue.candidate_url(f"{branch}0"),
        }],
        f"git/refs/heads/{branch}": None,
    }
    posted = []
    monkeypatch.setattr(queue, "api", lambda path, **kwargs: responses[path])
    monkeypatch.setattr(queue, "run_failures", lambda *_: None)
    monkeypatch.setattr(queue, "set_status", lambda head, state, description, url: posted.append(description))
    monkeypatch.setattr(queue, "wake", lambda: None)

    assert queue.verdict() == 0
    assert posted == ([written] if written else [])


def test_a_batch_whose_members_cannot_be_read_gets_no_verdict(monkeypatch):
    """Catches a pass that nobody proved, and a requeue that would repeat every test; a run without a verdict is rerun."""
    main, candidate = "a" * 40, "b" * 40
    first, second = _pull(1), _pull(2)
    _verdict_env(monkeypatch, f"merge-queue/{main[:12]}-7", candidate, f"batch 1@{first.head} 2@{second.head}")
    responses = {f"git/commits/{candidate}": {"tree": {"sha": "c" * 40}}}

    def unreadable():
        raise subprocess.CalledProcessError(1, ["gh", "api", "graphql"])

    monkeypatch.setattr(queue, "open_pulls", unreadable)
    monkeypatch.setattr(queue, "api", lambda path, **kwargs: responses[path])
    monkeypatch.setattr(queue, "set_status", lambda *status: pytest.fail(f"posted {status}"))

    with pytest.raises(subprocess.CalledProcessError):
        queue.verdict()



def _git(repository: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        env={
            **(env or os.environ),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        },
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _branch(repository: Path, name: str, base: str, files: dict[str, str]) -> str:
    _git(repository, "checkout", "-q", "-b", name, base)
    for path, text in files.items():
        (repository / path).write_text(text)
    _git(repository, "commit", "-qam", name)
    return _git(repository, "rev-parse", "HEAD")


def test_the_candidate_is_the_tree_that_squash_merging_each_pull_request_gives_main(tmp_path, monkeypatch):
    """Catches a candidate that differs from main after the merges, which would test the wrong files."""
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init", "-q", "-b", "main")
    (repository / "a.txt").write_text("a\n")
    (repository / "b.txt").write_text("b\n")
    _git(repository, "add", ".")
    _git(repository, "commit", "-qm", "base")
    main = _git(repository, "rev-parse", "HEAD")
    first = _branch(repository, "first", main, {"a.txt": "a changed\n"})
    second = _branch(repository, "second", main, {"b.txt": "b changed\n"})
    clashing = _branch(repository, "clashing", main, {"a.txt": "a otherwise\n"})
    monkeypatch.chdir(repository)
    monkeypatch.setattr(queue, "git", lambda *args, env=None: _git(repository, *args, env=env))

    tip = queue.squash(main, main, first, "first")
    tip = queue.squash(tip, main, second, "second")
    blocked = queue.squash(tip, main, clashing, "clashing")
    alone = queue.squash(main, main, clashing, "clashing")

    _git(repository, "checkout", "-q", "main")
    _git(repository, "merge", "-q", "--squash", "first")
    _git(repository, "commit", "-qm", "first")
    _git(repository, "merge", "-q", "--squash", "second")
    _git(repository, "commit", "-qm", "second")
    assert _git(repository, "rev-parse", f"{tip}^{{tree}}") == _git(repository, "rev-parse", "HEAD^{tree}")
    # A clash with a pull request ahead of it defers the change; only a clash with main fails it.
    assert blocked is None
    assert alone is not None


def test_main_skips_the_shards_only_for_the_tree_the_queue_passed(tmp_path, monkeypatch):
    tree = "t" * 40
    statuses = {
        "commits/" + "m" * 40 + "/pulls": [{"head": {"sha": "h" * 40}}],
        "git/commits/" + "m" * 40: {"tree": {"sha": tree}},
    }
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_SHA", "m" * 40)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    for description, expected in [(f"passed on main abc1234; tree {tree}", "true"), ("passed on main abc1234; tree " + "u" * 40, "false")]:
        statuses["commits/" + "h" * 40 + "/statuses"] = [
            {"context": "merge queue", "state": "success", "description": description},
            {"context": "merge queue", "state": "pending", "description": "testing on main abc1234 alone"},
        ]
        monkeypatch.setattr(queue, "api", lambda path, *fields, method="GET": statuses[path])
        output.write_text("")

        queue.tested()

        assert output.read_text() == f"tested={expected}\n"


@pytest.mark.parametrize("tested,full,shards", [("true", "false", 0), ("false", "false", 24), ("true", "true", 48)])
def test_a_queue_tested_push_drops_only_the_core_and_harness_shards(tmp_path, tested, full, shards):
    """Catches a Full run losing shards because a queue run passed the same tree."""
    output = tmp_path / "output"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci_change_scope.py"), "the example check"],
        cwd=tmp_path,
        env={
            **os.environ,
            "EVENT_NAME": "push",
            "FULL": full,
            "QUEUE_TESTED": tested,
            "FULL_PYTHON_VERSIONS": '["3.11", "3.13"]',
            "CORE_SHARDS": "24",
            "HARNESS_SHARDS": "6",
            "GITHUB_OUTPUT": str(output),
        },
        check=True,
    )
    decision = dict(line.split("=", 1) for line in output.read_text().splitlines())

    assert len(json.loads(decision["core_matrix"])) == shards
    assert len(json.loads(decision["harness_matrix"])) == shards // 4


def _junit(*cases):
    return (
        "<testsuites><testsuite>"
        + "".join(f'<testcase classname="{classname}" name="{name}">{child}</testcase>' for classname, name, child in cases)
        + "</testsuite></testsuites>"
    ).encode()


def _job(name, conclusion="success", steps=(), status="completed"):
    return {"name": name, "status": status, "conclusion": conclusion, "steps": list(steps)}


def _step(name, conclusion="success"):
    return {"name": name, "conclusion": conclusion}


def _junit_artifact(identifier, created_at):
    return {"id": identifier, "name": "core-py3.11-shard-1-junit", "expired": False, "created_at": created_at}


def _failure_reader(monkeypatch, jobs, artifacts, xml, started="2026-11-23T11:00:00Z"):
    monkeypatch.setattr(queue, "api", lambda *args, **kwargs: {"run_started_at": started})
    monkeypatch.setattr(queue, "api_items", lambda path, key: {"jobs": jobs, "artifacts": artifacts}[key])
    monkeypatch.setattr(queue, "artifact_xml", lambda artifact_id: xml[artifact_id])


def test_run_failures_reads_only_the_attempts_own_artifacts(monkeypatch):
    """Catches a rerun's older same-named artifact being read as the new attempt's failures."""
    _failure_reader(
        monkeypatch,
        jobs=[
            _job("required CI gate", "failure"),
            _job("merge queue verdict", None, status="in_progress"),
            _job("core tests (py3.11, shard 1/1)", "failure", [_step("Run tests (core tier)", "failure")]),
        ],
        artifacts=[
            _junit_artifact(1, "2026-11-23T10:00:00Z"),
            _junit_artifact(2, "2026-11-23T11:05:00Z"),
        ],
        xml={
            1: [_junit(("tests.test_x", "test_old", '<failure message="boom"/>'))],
            2: [_junit(("tests.test_x", "test_new", '<failure message="boom"/>'))],
        },
    )

    assert queue.run_failures("42", 2) == frozenset({("tests.test_x", "test_new")})


def test_run_failures_marks_a_job_that_failed_outside_a_test_step(monkeypatch):
    """Catches a non-test job failure being dropped, which would leave a red main unheld."""
    _failure_reader(
        monkeypatch,
        jobs=[_job("product E2E (installed wheel, stdio + HTTP)", "failure", [_step("Install uv", "failure")])],
        artifacts=[],
        xml={},
    )

    assert queue.run_failures("42", 2) == frozenset({(queue.JOB_FAILURE, "product E2E (installed wheel, stdio + HTTP)")})


def test_run_failures_is_unknown_when_a_job_was_cancelled(monkeypatch):
    """Catches a cancelled job's missing results being read as an ordinary failure."""
    _failure_reader(
        monkeypatch,
        jobs=[_job("core tests (py3.11, shard 1/1)", "cancelled")],
        artifacts=[],
        xml={},
    )

    assert queue.run_failures("42", 2) is None


def test_run_failures_is_unknown_when_a_failed_test_job_left_no_junit_failure(monkeypatch):
    """Catches a timed-out or crashed test job being read as zero test failures."""
    _failure_reader(
        monkeypatch,
        jobs=[_job("core tests (py3.11, shard 1/1)", "failure", [_step("Run tests (core tier)", "failure")])],
        artifacts=[_junit_artifact(1, "2026-11-23T11:05:00Z")],
        xml={1: [_junit(("tests.test_x", "test_y", ""))]},
    )

    assert queue.run_failures("42", 2) is None


def test_run_failures_keeps_a_collection_error_as_its_module(monkeypatch):
    """Catches dropping the empty-classname testcase a collection error produces."""
    _failure_reader(
        monkeypatch,
        jobs=[_job("core tests (py3.11, shard 1/1)", "failure", [_step("Run tests (core tier)", "failure")])],
        artifacts=[_junit_artifact(1, "2026-11-23T11:05:00Z")],
        xml={1: [_junit(("", "tests.test_x", '<error message="boom"/>'))]},
    )

    assert queue.run_failures("42", 2) == frozenset({("", "tests.test_x")})


def test_main_failures_includes_a_job_that_failed_outside_a_test_step(monkeypatch):
    """Catches a red main from a non-test job holding nothing, because the job is never read."""
    e2e = "product E2E (installed wheel, stdio + HTTP)"
    items = {
        "workflow_runs": [{"id": 7, "conclusion": "failure", "run_started_at": "2026-11-23T10:00:00Z"}],
        "artifacts": [],
        "jobs": [
            _job("required CI gate", "failure"),
            _job(e2e, "failure", [_step("Build lean image", "failure")]),
        ],
    }
    monkeypatch.setattr(queue, "api_items", lambda path, key: items[key])

    on_main = queue.main_failures("b" * 40)

    # Main's own failure holds a queue run that failed the same job, and only that.
    assert frozenset({(queue.JOB_FAILURE, e2e)}) <= on_main
    assert not frozenset({(queue.JOB_FAILURE, "lint + targeted types")}) <= on_main


def test_an_unknown_hold_is_requeued_once_main_moved_past_its_base(monkeypatch):
    """Catches a hold that waits forever because main's CI at the base never reports."""
    posted = []
    monkeypatch.setattr(
        queue, "set_status", lambda sha, state, description, url="": posted.append((sha, state, description, url))
    )
    monkeypatch.setattr(queue, "api", lambda *args, **kwargs: {"sha": "d" * 40})
    # Every ci.yml run at the held base was cancelled, so main's result stays unknown.
    monkeypatch.setattr(
        queue, "api_items", lambda path, key: {"workflow_runs": [{"id": 7, "conclusion": "cancelled"}]}[key]
    )
    status = queue.Status("pending", "held until main's CI finishes on cccccccccccc", NOW - timedelta(minutes=1), "run/9")
    held = _pull(1, status=status)

    resolved, red = queue.main_state([held], "d" * 40, NOW)

    assert resolved
    assert posted == [(held.head, "pending", "queued again: main's CI at cccccccccccc gave no result", "run/9")]


def test_a_young_unknown_hold_waits_while_main_is_still_at_its_base(monkeypatch):
    """Catches a hold requeued before main's CI at the base had any chance to report."""
    posted = []
    monkeypatch.setattr(
        queue, "set_status", lambda sha, state, description, url="": posted.append((sha, state, description, url))
    )
    monkeypatch.setattr(queue, "api", lambda *args, **kwargs: {"sha": "c" * 40})
    monkeypatch.setattr(
        queue, "api_items", lambda path, key: {"workflow_runs": [{"id": 7, "conclusion": "cancelled"}]}[key]
    )
    status = queue.Status("pending", "held until main's CI finishes on cccccccccccc", NOW - timedelta(minutes=1), "run/9")
    held = _pull(1, status=status)

    resolved, red = queue.main_state([held], "c" * 40, NOW)

    assert not resolved and not posted


@pytest.mark.parametrize("tested,waiting", [(3, 2), (3, 1), (None, 1), (1, 1)], ids=[
    "two-survivors", "one-survivor", "legacy-hold", "tested-alone",
])
def test_an_unknown_hold_resolves_with_the_number_tested_not_the_number_waiting(monkeypatch, tested, waiting):
    main, url = "a" * 40, "https://github.com/owner/repo/actions/runs/9"
    pulls = [_pull(number) for number in range(1, (tested or waiting) + 1)]
    if tested is None:
        marks = [(pull.head, "pending", f"held until main's CI finishes on {main[:12]}") for pull in pulls]
    else:
        marks = queue.verdicts(
            "batch", [(pull.number, pull.head) for pull in pulls], "failure", 2, "", main, main, queue.MAIN_UNKNOWN
        )
    pulls = [
        replace(pull, queue=replace(_status(state, description), target_url=url))
        for pull, (_, state, description) in zip(pulls, marks, strict=True)
    ][:waiting]
    posted = {}
    responses = {f"commits/{main[:12]}": {"sha": main}, "actions/runs/9": {"run_attempt": 2}}
    monkeypatch.setattr(queue, "api", lambda path: responses[path])
    monkeypatch.setattr(queue, "main_failures", lambda sha: {main: frozenset()}[sha])
    monkeypatch.setattr(queue, "run_failures", lambda *_: frozenset({("tests.test_x", "test_y")}))

    def post(head, state, description, target_url):
        posted[head] = replace(_status(state, description), target_url=target_url)

    monkeypatch.setattr(queue, "set_status", post)

    assert queue.main_state(pulls, main, NOW) == (True, None)

    if tested == 1:
        assert [(status.state, status.description) for status in posted.values()] == [("failure", "failed: the queue run failed twice")]
    else:
        mark = "retest alone: the batch failed twice" + (f"; {tested} on {main}" if tested else "")
        assert set(posted) == {pull.head for pull in pulls}
        assert all((status.state, status.description, status.target_url) == ("pending", mark, url) for status in posted.values())
        decision = queue.plan([replace(pull, queue=posted[pull.head]) for pull in pulls], NOW, main=main)
        assert decision.kind == ("batch" if waiting > 1 else "retest")
        assert [pull.number for pull in decision.members] == [pull.number for pull in pulls]


def test_a_hold_releases_only_on_a_green_main_that_ran_the_core_shards(monkeypatch):
    """Catches a docs-only green run, which runs no shard, releasing the held batches."""
    monkeypatch.setattr(
        queue,
        "api",
        lambda path, *fields, method="GET": {
            "git/commits/" + "m" * 40: {"tree": {"sha": "t" * 40}},
            "commits/" + "m" * 40 + "/pulls": [],
        }[path],
    )
    green = [{"id": 7, "conclusion": "success"}]
    monkeypatch.setattr(
        queue,
        "api_items",
        lambda path, key: {"workflow_runs": green, "jobs": [{"name": "lint + targeted types", "conclusion": "success"}]}[key],
    )
    # A docs-only push runs no core shard, so its green proves nothing about the tests.
    assert not queue.released("m" * 40)

    monkeypatch.setattr(
        queue,
        "api_items",
        lambda path, key: {"workflow_runs": green, "jobs": [{"name": "core tests (py3.11, shard 1/24)", "conclusion": "success"}]}[key],
    )
    assert queue.released("m" * 40)


_BUILD, _PARTS = "read engine build", ("read engine (pages and searches)", "read engine (recalls)", "read engine (doors)")


@pytest.mark.parametrize(("ran", "released"), [
    # A failed build leaves its matrix skipped under the template's name.
    ({_BUILD: "failure", "read engine (${{ matrix.part }})": "skipped"}, True),
    ({_BUILD: "success", _PARTS[0]: "success", _PARTS[1]: "success", _PARTS[2]: "failure"}, True),
    ({_BUILD: "failure", "merge queue verdict": "skipped", "signal release evidence landed": "skipped"}, True),
    ({_BUILD: "failure", "docker (lean build + smoke)": "skipped"}, False),
    ({_BUILD: "failure", "lint + targeted types": "failure"}, False),
    ({_BUILD: "failure", "core tests (py3.11, shard 2/24)": "cancelled"}, False),
    ({_BUILD: "failure", "publish the measured test times": "failure"}, False),
    ({"read engine of another kind": "failure"}, False),
    ({}, False),
])
def test_a_red_read_engine_on_main_holds_no_other_pull_request(monkeypatch, ran, released):
    """Catches a hold that lasts until someone repairs the engine, which no queue run builds, and one let go although a
    required job outside the engine did not pass."""
    monkeypatch.setattr(
        queue,
        "api",
        lambda path, *fields, method="GET": {
            "git/commits/" + "m" * 40: {"tree": {"sha": "t" * 40}},
            "commits/" + "m" * 40 + "/pulls": [],
        }[path],
    )
    ran = {"core tests (py3.11, shard 1/24)": "success", queue.PR_GATE: "failure", **ran}
    jobs = [{"name": name, "conclusion": conclusion} for name, conclusion in ran.items()]
    monkeypatch.setattr(
        queue, "api_items", lambda path, key: {"workflow_runs": [{"id": 7, "conclusion": "failure"}], "jobs": jobs}[key]
    )

    assert queue.released("m" * 40) is released


def test_the_queue_knows_the_engine_jobs_and_those_that_the_gate_does_not_need():
    """Catches a renamed or new job in ci.yml that the queue would take for a missing result, or for the engine's."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    template = jobs["read-engine-tests"]["name"]
    parts = {template.replace("${{ matrix.part }}", part) for part in jobs["read-engine-tests"]["strategy"]["matrix"]["part"]}
    assert queue.ENGINE_JOBS == {jobs["read-engine-build"]["name"], template, *parts}
    outside = {job.get("name", key) for key, job in jobs.items() if key not in jobs["gate"]["needs"]}
    assert queue.OPTIONAL_JOBS == outside - {queue.PR_GATE}


def test_a_hold_releases_on_a_queue_passed_tree(monkeypatch):
    """Catches the holds outliving a queue run that already passed this exact tree."""
    tree = "t" * 40
    statuses = {
        "git/commits/" + "m" * 40: {"tree": {"sha": tree}},
        "commits/" + "m" * 40 + "/pulls": [{"head": {"sha": "h" * 40}}],
        "commits/" + "h" * 40 + "/statuses": [
            {"context": "merge queue", "state": "success", "description": f"passed on main abc1234; tree {tree}"}
        ],
    }
    monkeypatch.setattr(queue, "api", lambda path, *fields, method="GET": statuses[path])

    assert queue.released("m" * 40)


def test_the_queue_reads_the_gate_and_workflow_names_that_ci_yml_declares():
    """Catches a renamed required check or workflow, which would leave every pull request unqueued."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    title = yaml.safe_load((ROOT / ".github/workflows/pr-title.yml").read_text())
    controller = yaml.safe_load((ROOT / ".github/workflows/merge-queue.yml").read_text())

    assert workflow["jobs"]["gate"]["name"] == queue.PR_GATE
    # The queue dates a head by this workflow's newest check suite, so it must run only when a head enters.
    assert workflow["name"] == queue.CI_WORKFLOW
    assert workflow[True]["pull_request"]["types"] == ["opened", "synchronize", "reopened"]
    assert [job["name"] for job in title["jobs"].values()] == [queue.TITLE_CHECK]
    # PyYAML reads the bare `on` key as True. The controller wakes when either required check finishes.
    assert controller[True]["workflow_run"]["workflows"] == [workflow["name"], title["name"]]
    # A renamed export would silently restore the workflow bypass even with the App installed.
    advance = next(
        step for step in controller["jobs"]["advance"]["steps"] if step.get("run") == "python3 scripts/merge_queue.py advance"
    )
    assert queue.PUSHES_WORKFLOWS in advance["env"]
    # Failure attribution reads these names back: a rename must fail this test, not the queue.
    assert workflow["jobs"]["merge-queue-verdict"]["name"] == queue.VERDICT_JOB
    assert workflow["jobs"]["merge-queue-verdict"]["permissions"]["pull-requests"] == "read"
    assert workflow["jobs"]["core-tests"]["name"].startswith(queue.CORE_JOB)
    for job in ("core-tests", "harness-tests"):
        steps = workflow["jobs"][job]["steps"]
        assert any(step.get("name", "").startswith(queue.TEST_STEP) for step in steps)
        assert any(
            step.get("uses", "").startswith("actions/upload-artifact") and step["with"]["name"].endswith(queue.JUNIT_SUFFIX)
            for step in steps
        )


def test_frozen_verifier_excludes_pushes_to_merge_queue_branches():
    """Catches a candidate push rerunning the verifier that already checked its PR."""
    verifier = yaml.safe_load((ROOT / ".github/workflows/frozen-verifier.yml").read_text())
    assert f"{queue.BRANCH_PREFIX}**" in verifier[True]["push"]["branches-ignore"]


@pytest.mark.parametrize(
    ("status", "ended_minutes_ago", "attempt", "reran"),
    [
        ("completed", 5, 2, True),
        ("in_progress", 5, 2, False),
        # It ended after the queue read the statuses, so its verdict may be there already.
        ("completed", -1, 2, False),
        # Its verdict job never works, so only the testing timeout moves the queue on.
        ("completed", 5, 4, False),
    ],
)
def test_a_queue_run_that_ended_without_a_verdict_is_rerun(monkeypatch, status, ended_minutes_ago, attempt, reran):
    """A run that ends with no verdict, as when its verdict job fails too, must not leave the queue waiting forever."""
    ended = (NOW - timedelta(minutes=ended_minutes_ago)).isoformat()
    page = "https://github.com/owner/repo/actions/runs/7"
    found = {"id": 7, "status": status, "updated_at": ended, "run_attempt": attempt, "html_url": page}
    replies = {
        "actions/workflows/ci.yml/runs?branch=merge-queue/abc-1&per_page=1": {"workflow_runs": [found]},
        "actions/runs/7": found,
    }
    commands, posted = [], []
    monkeypatch.setattr(queue, "repository", lambda: "owner/repo")
    monkeypatch.setattr(queue, "api", lambda path: replies[path])
    monkeypatch.setattr(queue, "run", lambda *args: commands.append(args))
    monkeypatch.setattr(queue, "set_status", lambda *args: posted.append(args))
    testing = _status("pending", f"{queue.TESTING} on main abc with #1 #2")
    for url in (f"{page.rsplit('/', 2)[0]}/workflows/ci.yml?query=branch%3Amerge-queue/abc-1", page):
        commands.clear()
        posted.clear()
        pulls = [_pull(number, status=replace(testing, target_url=url)) for number in (1, 2)]

        queue.rerun_failed_jobs(pulls, NOW)

        assert bool(commands) is reran
        assert posted == ([(pull.head, "pending", testing.description, page) for pull in pulls] if reran else [])


def test_a_pass_that_reran_a_queue_run_starts_no_second_batch(monkeypatch):
    """The rerun's members looked timed out to the same pass, so it would have queued them twice."""
    page = "https://github.com/owner/repo/actions/runs/7"
    long_ago = datetime.now(timezone.utc) - queue.TESTING_TIMEOUT - timedelta(minutes=1)
    found = {"id": 7, "status": "completed", "updated_at": long_ago.isoformat(), "run_attempt": 1, "html_url": page}
    testing = replace(_status("pending", f"{queue.TESTING} on main abc alone"), target_url=page, created=long_ago)
    commands = []
    monkeypatch.setattr(queue, "repository", lambda: "owner/repo")
    monkeypatch.setattr(queue, "api", lambda path: found)
    monkeypatch.setattr(queue, "run", lambda *args: commands.append(args[:4]))
    monkeypatch.setattr(queue, "set_status", lambda *args: None)
    monkeypatch.setattr(queue, "open_pulls", lambda: ("a" * 40, [_pull(1, status=testing)]))
    monkeypatch.setattr(queue, "main_state", lambda *args: pytest.fail("the pass went on to start a batch"))

    queue.advance()

    assert commands == [("gh", "run", "rerun", "7"), ("gh", "workflow", "run", "merge-queue.yml")]


def test_advance_and_verdict_retest_the_two_survivors_of_a_failed_batch_together(monkeypatch):
    main, candidate, tree = "a" * 40, "b" * 40, "c" * 40
    page = "https://github.com/owner/repo/actions/runs/9"
    first, second, third = _pull(1), _pull(2), _pull(3)
    pulls = [first, second, third]
    statuses, dispatches, reruns = {}, [], []
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_RUN_ID", "7")
    monkeypatch.setattr(queue, "open_pulls", lambda: (main, [replace(pull, queue=statuses.get(pull.head)) for pull in pulls]))
    monkeypatch.setattr(queue, "changed_paths", lambda *_: ["src/example.py"])
    monkeypatch.setattr(queue, "squash", lambda *_: candidate)
    monkeypatch.setattr(queue, "run_failures", lambda *_: None)

    def git(command, *args):
        if command == "rev-parse":
            return {f"refs/queue/{pull.number}": pull.head for pull in pulls}[args[0]]
        assert command in ("fetch", "push")

    def api(path, method="GET"):
        if method == "DELETE":
            assert path.startswith("git/refs/heads/merge-queue/")
            return None
        if path.endswith("/statuses"):
            status = statuses[path.split("/")[1]]
            return [{"context": queue.CONTEXT, "state": status.state, "description": status.description, "target_url": status.target_url}]
        return {
            f"git/commits/{candidate}": {"tree": {"sha": tree}},
            "git/ref/heads/main": {"object": {"sha": main}},
            f"commits/{main[:12]}": {"sha": main},
            "actions/runs/9": {"id": 9, "status": "completed", "html_url": page},
        }[path]

    def run(*args):
        if args[:4] == ("gh", "workflow", "run", "ci.yml"):
            dispatches.append((args[args.index("--ref") + 1], args[-1].removeprefix("queue=")))
        elif args[:3] == ("gh", "run", "rerun"):
            reruns.append(args[3])
        else:
            assert args[:4] == ("gh", "workflow", "run", "merge-queue.yml")

    def post(head, state, description, url=""):
        statuses[head] = queue.Status(state, description, datetime.now(timezone.utc), url)

    monkeypatch.setattr(queue, "git", git)
    monkeypatch.setattr(queue, "api", api)
    monkeypatch.setattr(queue, "run", run)
    monkeypatch.setattr(queue, "set_status", post)

    assert queue.advance() == 0
    branch, members = dispatches.pop()
    assert members == f"batch 1@{first.head} 2@{second.head} 3@{third.head}"
    _verdict_env(monkeypatch, branch, candidate, members, result="failure")
    assert queue.verdict() == 0
    assert all(status.description.endswith(queue.RERUN) for status in statuses.values())
    assert queue.advance() == 0
    assert reruns == ["9"]
    assert dispatches == []

    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert queue.verdict() == 0
    assert all(status.description == f"retest alone: the batch failed twice; 3 on {main}" for status in statuses.values())

    pulls[0] = replace(first, auto_merge=None)
    monkeypatch.setenv("GITHUB_RUN_ID", "8")
    assert queue.advance() == 0
    branch, members = dispatches.pop()
    assert members == f"batch 2@{second.head} 3@{third.head}"
    _verdict_env(monkeypatch, branch, candidate, members, run_id="10")
    assert queue.verdict() == 0
    assert {head for head, status in statuses.items() if status.state == "success"} == {second.head, third.head}


def test_red_mode_reads_each_queued_pull_requests_changed_files_from_git(tmp_path, monkeypatch):
    """Catches a fix for main that is never recognised because its changed files were not read."""
    from dataclasses import replace

    repository = tmp_path / "repository"
    (repository / "tests").mkdir(parents=True)
    _git(repository, "init", "-q", "-b", "main")
    (repository / "tests/test_x.py").write_text("def test_y(): assert False\n")
    _git(repository, "add", ".")
    _git(repository, "commit", "-qm", "base")
    main = _git(repository, "rev-parse", "HEAD")
    fix = _branch(repository, "fix", main, {"tests/test_x.py": "def test_y(): assert True\n"})
    # The pull request refs come from GitHub; here the commits are already local.
    monkeypatch.setattr(queue, "git", lambda *args, env=None: "" if args[0] == "fetch" else _git(repository, *args, env=env))
    pulls = [replace(_pull(1), head=fix), _pull(2, auto=False)]

    filled = queue.with_changed_files(pulls, main)

    assert [pull.files for pull in filled] == [("tests/test_x.py",), ()]
    assert queue.fixes_main(filled[0], frozenset({("tests.test_x", "test_y")}))


def test_open_pulls_reads_queue_status_by_name_and_checks_across_pages(monkeypatch):
    # The named status survives a changing rollup. Required checks can still be on a later page.
    head = "f" * 40
    first = {
        "pageInfo": {"hasNextPage": True, "endCursor": "page-2"},
        "nodes": [{"__typename": "CheckRun", "name": f"job {i}", "conclusion": "SUCCESS"} for i in range(100)],
    }
    second = {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": [
            {
                "__typename": "CheckRun", "name": queue.PR_GATE, "conclusion": "SUCCESS",
                "checkSuite": {"createdAt": "2026-11-23T10:40:00Z", "workflowRun": {"workflow": {"name": queue.CI_WORKFLOW}}},
            },
            {
                "__typename": "CheckRun", "name": queue.TITLE_CHECK, "conclusion": "SUCCESS",
                "checkSuite": {"createdAt": "2026-11-23T10:50:00Z", "workflowRun": {"workflow": {"name": "PR title"}}},
            },
        ],
    }
    commit = {
        "oid": head,
        "status": {
            "context": {
                "state": "PENDING",
                "description": f"{queue.TESTING} on main abc1234 alone",
                "createdAt": "2026-11-23T11:50:00Z",
                "targetUrl": "https://example.invalid/runs/7",
            },
        },
        "statusCheckRollup": {"contexts": first},
    }
    pull = {
        "number": 7, "title": "fix: a change", "isDraft": False, "isCrossRepository": False,
        "headRefOid": head, "headRefName": "fix/a-change", "labels": {"nodes": []},
        "autoMergeRequest": {"enabledAt": "2026-11-23T11:00:00Z"},
        "commits": {"nodes": [{"commit": commit}]},
    }
    def gh(*args):
        if "contexts=page-2" in args:
            assert f"oid={head}" in args
            return json.dumps({"data": {"repository": {"object": {"statusCheckRollup": {"contexts": second}}}}})
        assert f"queueContext={queue.CONTEXT}" in args
        page = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [pull]}
        return json.dumps({"data": {"repository": {"ref": {"target": {"oid": "a" * 40}}, "pullRequests": page}}})

    monkeypatch.setattr(queue, "repository", lambda: "owner/repo")
    monkeypatch.setattr(queue, "run", gh)

    _, pulls = queue.open_pulls()

    assert pulls[0].checks_passed
    assert pulls[0].queue.state == "pending" and pulls[0].queue.description.startswith(queue.TESTING)
    assert queue.busy(pulls, NOW) == "#7 is in a queue run"
    # The CI workflow's check suite dates the head's push; a title edit reruns only the title workflow.
    assert pulls[0].head_since == datetime(2026, 11, 23, 10, 40, tzinfo=timezone.utc)


def test_a_head_pushed_after_auto_merge_was_enabled_waits_for_auto_merge_again(monkeypatch):
    # Auto-merge was enabled on a reviewed head; a later push kept it enabled, and the
    # queue tested the new head before its review came back. Only the merge guard
    # checks a review, when auto-merge is enabled, so the queue takes only a head
    # that auto-merge was enabled on.
    armed = NOW - timedelta(hours=3)
    pushed = NOW - timedelta(minutes=40)
    moved = replace(_pull(5), auto_merge=armed, head_since=pushed)
    ready = replace(_pull(12), auto_merge=pushed + timedelta(minutes=30), head_since=pushed)
    assert queue.plan([moved, ready], NOW).members == (ready,)

    posted = []
    monkeypatch.setattr(queue, "set_status", lambda sha, state, description, url="": posted.append((sha, state, description)))
    monkeypatch.setattr(queue, "open_pulls", lambda: ("a" * 40, [moved, ready]))
    monkeypatch.setattr(queue, "busy", lambda pulls, now: "a run is in progress")
    queue.advance()
    monkeypatch.undo()

    assert posted == [(moved.head, "failure", posted[0][2])]
    assert posted[0][2].startswith(f"{queue.FAILED}: auto-merge was enabled before this head")
    told = replace(moved, queue=_status("failure", posted[0][2]))
    assert queue.stale_arms([told]) == []
    enabled_again = replace(told, auto_merge=NOW)
    assert queue.plan([enabled_again], NOW).members == (enabled_again,)


def test_a_branch_moved_back_to_an_older_commit_is_dated_by_its_latest_push(monkeypatch):
    # A commit first pushed before auto-merge was enabled and pushed again after it
    # (a force-push back to it) has its own early check suites; only the gate's
    # newest suite shows that it entered the pull request after the review's check.
    head = "c" * 40

    def run_at(name, conclusion, created, workflow):
        suite = {"createdAt": created, "workflowRun": {"workflow": {"name": workflow}} if workflow else None}
        return {"__typename": "CheckRun", "name": name, "conclusion": conclusion, "checkSuite": suite}

    # Pushed again at 11:00: the new CI run has started but has not reached its gate,
    # so the only gate run on the head is still the passed one from the first push.
    contexts = {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": [
            run_at("secret scan", "SUCCESS", "2026-11-23T08:00:00Z", None),
            run_at(queue.PR_GATE, "SUCCESS", "2026-11-23T08:00:00Z", queue.CI_WORKFLOW),
            run_at(queue.TITLE_CHECK, "SUCCESS", "2026-11-23T11:00:00Z", "PR title"),
            run_at("scope", "SUCCESS", "2026-11-23T11:00:00Z", queue.CI_WORKFLOW),
            run_at("core tests", None, "2026-11-23T11:00:00Z", queue.CI_WORKFLOW),
        ],
    }
    pull = {
        "number": 7, "title": "fix: a change", "isDraft": False, "isCrossRepository": False,
        "headRefOid": head, "headRefName": "fix/a-change", "labels": {"nodes": []},
        "autoMergeRequest": {"enabledAt": "2026-11-23T10:00:00Z"},
        "commits": {"nodes": [{"commit": {"oid": head, "statusCheckRollup": {"contexts": contexts}}}]},
    }
    page = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [pull]}
    reply = {"data": {"repository": {"ref": {"target": {"oid": "a" * 40}}, "pullRequests": page}}}
    monkeypatch.setattr(queue, "repository", lambda: "owner/repo")
    monkeypatch.setattr(queue, "run", lambda *args: json.dumps(reply))

    _, pulls = queue.open_pulls()

    assert pulls[0].head_since == datetime(2026, 11, 23, 11, 0, tzinfo=timezone.utc)
    assert not queue.armed_on_head(pulls[0])
    assert queue.plan(pulls, NOW).members == ()
