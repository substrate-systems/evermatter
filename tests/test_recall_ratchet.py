"""The recall ratchet's refusal, played on recorded verdicts and real tags in a temporary git repository.

A wrong decision here either ships a release that is slower in an armed door's tail, or blocks a good
release. GitHub is replaced at its boundary only: the verdicts a ratchet run would upload, the commit
tree, and the dispatch command. The tags, the door decisions and the cut's gate are the real code.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import recall_ratchet as ratchet  # noqa: E402
import release_cuts as cuts  # noqa: E402

TREE = "a" * 40
SOURCE = "b" * 40


def run_git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A clone whose origin holds two commits; tags are created on the origin, as the arm workflow does."""
    origin = tmp_path / "origin"
    origin.mkdir()
    run_git(origin, "init", "-q", "-b", "main")
    for index in range(2):
        (origin / "file").write_text(str(index))
        run_git(origin, "add", "file")
        run_git(origin, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", f"c{index}")
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "-q", str(origin), str(clone))
    monkeypatch.chdir(clone)
    return origin


def arm(origin: Path, door: str, rev: str = "HEAD", *, annotated: bool = False) -> str:
    commit = run_git(origin, "rev-parse", rev)
    extra = ["-a", "-m", "armed"] if annotated else []
    run_git(origin, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-f", *extra,
            f"recall-ratchet/{door}", commit)
    return commit


def verdict(door: str, outcome: str, commit: str, *, tree: str = TREE, instrument_tag: str | None = "armed",
            share_candidate: float = 0.21, share_reference: float = 0.05, t_ms: float = 640.0) -> dict:
    """A verdict document as the armed instrument writes it for a full run of the cut's source."""
    return {
        "door": door, "verdict": outcome, "reduced": False,
        "candidate": {"tree": tree, "clean": True, "commit": SOURCE},
        "reference": {"tag": f"recall-ratchet/{door}", "commit": commit},
        "instrument": {"tag": f"recall-ratchet/{door}" if instrument_tag == "armed" else instrument_tag},
        "test": {"share_candidate_above_t_factor": share_candidate, "share_reference_above_t": share_reference,
                 "t_ms": t_ms, "factor": 1.1},
    }


class Cut:
    """The cut gate with GitHub replaced: each poll serves the next recorded list of verdicts."""

    def __init__(self, monkeypatch, polls: list[list[dict]], *, override: str | None = None, approved: bool = False):
        self.polls, self.dispatched, self.saved = list(polls), [], []
        monkeypatch.setenv("GH_REPO", "example/repo")
        monkeypatch.setenv("GH_TOKEN", "token")
        if override is not None:
            monkeypatch.setenv("RECALL_OVERRIDE_REASON", override)
        monkeypatch.setattr(cuts, "ratchet_runnable", lambda source: True)
        monkeypatch.setattr(cuts, "save_intent", lambda pr, intent: self.saved.append(dict(intent)))
        monkeypatch.setattr(cuts.time, "sleep", lambda seconds: None)
        monkeypatch.setattr(cuts.evidence, "api", lambda path: {"commit": {"tree": {"sha": TREE}}})
        monkeypatch.setattr(cuts.evidence, "command", lambda *args, **kwargs: self.dispatched.append(args))
        monkeypatch.setattr(ratchet, "select_verdicts", self.select)
        monkeypatch.setattr(ratchet, "override_approved", lambda repository: approved)
        self.intent = {"source": SOURCE, "branch": "release-cuts/" + SOURCE}

    def select(self, source, branch, repository):
        current = self.polls[0] if len(self.polls) == 1 else self.polls.pop(0)
        return list(current), False

    def gate(self) -> dict:
        return cuts.gate_ratchet({"number": 1}, self.intent)


def test_armed_doors_read_lightweight_and_annotated_tags_and_ignore_unknown_doors(repository):
    first = arm(repository, "read_page", "HEAD~1")
    second = arm(repository, "search_memory", annotated=True)
    arm(repository, "not-a-door")
    ratchet.fetch_tags(Path.cwd())
    assert ratchet.armed_doors(Path.cwd()) == {"read_page": first, "search_memory": second}


def test_a_deleted_tag_disarms_its_door_on_the_next_fetch(repository):
    arm(repository, "read_page")
    ratchet.fetch_tags(Path.cwd())
    run_git(repository, "tag", "-d", "recall-ratchet/read_page")
    ratchet.fetch_tags(Path.cwd())
    assert ratchet.armed_doors(Path.cwd()) == {}


def test_before_arming_a_miss_does_not_stop_a_release(repository, monkeypatch):
    commit = run_git(repository, "rev-parse", "HEAD")
    cut = Cut(monkeypatch, [[verdict("read_page", "missed", commit), verdict("read_page", "missed", commit)]])
    result = cut.gate()
    assert result["proceed"] is True and result["doors"] == [] and result["statements"] == []


def test_after_arming_a_confirmed_regression_is_refused_with_door_shares_and_t(repository, monkeypatch):
    commit = arm(repository, "read_page")
    cut = Cut(monkeypatch, [[verdict("read_page", "missed", commit)] * 2])
    with pytest.raises(ValueError) as refused:
        cut.gate()
    message = str(refused.value)
    assert "read_page" in message and "21.0%" in message and "5.0%" in message and "640 ms" in message


def test_a_first_miss_gets_one_confirming_run_before_any_refusal(repository, monkeypatch):
    commit = arm(repository, "read_page")
    first = [verdict("read_page", "missed", commit)]
    cut = Cut(monkeypatch, [first, first, first + [verdict("read_page", "met", commit)]])
    assert cut.gate()["proceed"] is True
    assert len(cut.dispatched) == 1 and "doors=read_page" in cut.dispatched[0]


def test_an_unknown_result_is_visible_but_does_not_refuse(repository, monkeypatch):
    commit = arm(repository, "bootstrap")
    cut = Cut(monkeypatch, [[verdict("bootstrap", "unknown", commit)] * cuts.ACCEPTANCE_RUNS])
    result = cut.gate()
    assert result["proceed"] is True
    assert result["statements"] == ["Recall latency unverified for bootstrap."]


def test_only_met_for_the_same_tree_and_armed_tag_is_reused(repository, monkeypatch):
    commit = arm(repository, "read_page")
    stale = [verdict("read_page", "met", commit, tree="c" * 40),
             verdict("read_page", "met", run_git(repository, "rev-parse", "HEAD~1"))]
    cut = Cut(monkeypatch, [stale, stale + [verdict("read_page", "met", commit)]])
    assert cut.gate()["proceed"] is True
    # Neither stale `met` counted, so the cut asked for a run of its own.
    assert len(cut.dispatched) == 1


def test_a_verdict_from_the_candidates_own_instrument_never_judges_an_armed_door(repository, monkeypatch):
    # A pull request that loosens a bar produces verdicts from its own instrument; only the tag's instrument counts.
    commit = arm(repository, "read_page")
    own = [verdict("read_page", "met", commit, instrument_tag=None)]
    cut = Cut(monkeypatch, [own, own + [verdict("read_page", "missed", commit)] * 2])
    with pytest.raises(ValueError):
        cut.gate()


def test_an_approved_override_ships_a_confirmed_miss_and_says_so(repository, monkeypatch):
    commit = arm(repository, "read_page")
    cut = Cut(monkeypatch, [[verdict("read_page", "missed", commit)] * 2], override="known cost of a fix",
              approved=True)
    result = cut.gate()
    assert result["proceed"] is True
    assert result["statements"] == [
        "Shipped above the armed recall latency bar for read_page, approved by the owner: known cost of a fix."]
    # The override lives in one controller run's input; the next cut, dispatched without it, is refused.
    monkeypatch.delenv("RECALL_OVERRIDE_REASON")
    with pytest.raises(ValueError, match="read_page"):
        cut.gate()


def test_an_override_without_the_approved_environment_job_is_refused(repository, monkeypatch):
    commit = arm(repository, "read_page")
    cut = Cut(monkeypatch, [[verdict("read_page", "met", commit)]], override="no approval", approved=False)
    with pytest.raises(ValueError, match="latency-ratchet"):
        cut.gate()


def test_the_release_page_gets_each_ratchet_statement_once(monkeypatch):
    page = {"id": 7, "body": "Notes."}
    monkeypatch.setattr(cuts.evidence, "api", lambda path: page)
    monkeypatch.setattr(cuts, "write_api", lambda method, path, value: page.update(value))
    record = {"tag": "v1.2.3", "recall_ratchet": {"statements": ["Recall latency unverified for bootstrap."]}}
    cuts.annotate_release(record)
    cuts.annotate_release(record)
    assert page["body"].count("Recall latency unverified for bootstrap.") == 1


def test_three_unknown_nights_name_the_door_and_a_known_night_breaks_the_streak():
    limit, doors = ratchet.series_reference()["unknown_nights_issue"], ["bootstrap", "read_page", "search_memory"]
    nights = [{"read_page": "unknown", "bootstrap": "unknown", "search_memory": "met"}] * limit
    assert ratchet.unknown_streaks(nights, limit=limit, doors=doors) == ["bootstrap", "read_page"]
    broken = nights[:-1] + [{"read_page": "unknown", "bootstrap": "met", "search_memory": "met"}]
    assert ratchet.unknown_streaks(broken, limit=limit, doors=doors) == ["read_page"]
    assert ratchet.unknown_streaks(nights[:-1], limit=limit, doors=doors) == []


def test_a_door_whose_job_uploaded_nothing_counts_as_unknown():
    limit = ratchet.series_reference()["unknown_nights_issue"]
    nights = [{"read_page": "met"}] + [{}] * (limit - 1) + [{"read_page": "met"}]
    assert ratchet.unknown_streaks(nights, limit=limit, doors=["bootstrap", "read_page"]) == ["bootstrap"]


def test_the_issue_states_the_door_and_the_outcome_only():
    body = ratchet.issue_body(["read_page"], limit=3)
    assert "`read_page`" in body and "unknown" in body
    assert "ms" not in body.split() and "/" not in body


@pytest.fixture
def released(tmp_path):
    """A repository with two releases whose trees hold this checkout's contract, and a bare remote."""
    work = tmp_path / "work"
    (work / "src/evermatter").mkdir(parents=True)
    contract = (ROOT / "src/evermatter/request_latency_contract.json").read_text(encoding="utf-8")
    run_git(tmp_path, "init", "-q", "-b", "main", str(work))
    for version in ("v1.0.0", "v1.1.0"):
        (work / "src/evermatter/request_latency_contract.json").write_text(contract, encoding="utf-8")
        (work / "notes").write_text(version)
        run_git(work, "add", "-A")
        run_git(work, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", version)
        run_git(work, "tag", version)
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "-q", "--bare", str(remote))
    run_git(work, "remote", "add", "origin", str(remote))
    return work


def plan(work: Path, **overrides):
    arguments = {"door": "read_page", "action": "arm", "release_tag": "v1.1.0", "live_met": True,
                 "live_hours": float(ratchet.series_reference()["live_hours_min"]), "armed": {},
                 "series_runs": [{"door": "read_page", "verdict": "met",
                                  "reference": {"commit": run_git(work, "rev-parse", "v1.1.0")}}]}
    return ratchet.arm_plan(work, **{**arguments, **overrides})


def test_arming_needs_the_live_statement_and_a_known_series_run_on_that_release(released):
    assert plan(released)["commit"] == run_git(released, "rev-parse", "v1.1.0")
    with pytest.raises(ValueError, match="live bar"):
        plan(released, live_met=False)
    with pytest.raises(ValueError, match="live bar"):
        plan(released, live_hours=1.0)
    with pytest.raises(ValueError, match="no door series run"):
        plan(released, series_runs=[{"door": "read_page", "verdict": "unknown",
                                     "reference": {"commit": run_git(released, "rev-parse", "v1.1.0")}}])
    with pytest.raises(ValueError, match="no door series run"):
        plan(released, release_tag="v1.0.0")


def test_a_harness_only_rearm_needs_no_live_statement_but_keeps_the_bars(released):
    armed = {"read_page": run_git(released, "rev-parse", "v1.0.0")}
    assert plan(released, action="harness-only", armed=armed, live_met=False, series_runs=[])["commit"] == \
        run_git(released, "rev-parse", "v1.1.0")
    path = released / "src/evermatter/request_latency_contract.json"
    path.write_text(path.read_text(encoding="utf-8").replace('"miss_share_ratio": 2', '"miss_share_ratio": 3'),
                    encoding="utf-8")
    run_git(released, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "looser")
    run_git(released, "tag", "v1.2.0")
    with pytest.raises(ValueError, match="keeps them"):
        plan(released, action="harness-only", armed=armed, release_tag="v1.2.0", live_met=False, series_runs=[])


def test_arm_move_and_delete_refuse_the_wrong_armed_state(released):
    armed = {"read_page": run_git(released, "rev-parse", "v1.0.0")}
    with pytest.raises(ValueError, match="is armed"):
        plan(released, armed=armed)
    with pytest.raises(ValueError, match="not armed"):
        plan(released, action="move")
    with pytest.raises(ValueError, match="not armed"):
        plan(released, action="delete")
    with pytest.raises(ValueError, match="unknown door"):
        plan(released, door="not_a_door")


def test_tag_writes_create_move_and_delete_only_the_doors_tag_in_their_namespace(released):
    remote = "origin"
    first, second = run_git(released, "rev-parse", "v1.0.0"), run_git(released, "rev-parse", "v1.1.0")
    prefix = "test-recall-ratchet/"
    ratchet.write_tag(released, remote, {"door": "read_page", "action": "arm", "commit": first}, prefix=prefix)
    listed = run_git(released, "ls-remote", remote, "refs/tags/*")
    assert listed == f"{first}\trefs/tags/{prefix}read_page"
    ratchet.write_tag(released, remote, {"door": "read_page", "action": "move", "commit": second}, prefix=prefix)
    assert run_git(released, "ls-remote", remote, "refs/tags/*").split()[0] == second
    # Arming an armed door never moves it silently.
    with pytest.raises(subprocess.CalledProcessError):
        ratchet.write_tag(released, remote, {"door": "read_page", "action": "arm", "commit": first}, prefix=prefix)
    ratchet.write_tag(released, remote, {"door": "read_page", "action": "delete", "commit": None}, prefix=prefix)
    assert run_git(released, "ls-remote", remote, "refs/tags/*") == ""
