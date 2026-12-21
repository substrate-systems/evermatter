"""The recall ratchet's refusal, played on recorded verdicts and real tags in a temporary git repository.

A wrong decision here either ships a release that is slower in an armed door's tail, or blocks a good
release. GitHub is replaced at its boundary only: the verdicts a ratchet run would upload, the commit
tree, and the dispatch command. The tags, the door decisions, the pooled test and the cut's gate are the
real code.
"""

from __future__ import annotations

import io
import json
import random
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import recall_door_series as series  # noqa: E402
import recall_ratchet as ratchet  # noqa: E402
import release_cuts as cuts  # noqa: E402

SAVE_INTENT = cuts.save_intent

TREE = "a" * 40
SOURCE = "b" * 40
INSTRUMENT = series.load_instrument(ROOT)
COUNT = INSTRUMENT["series"]["minimum_samples"] + 20
#: The files an instrument commit carries in these repositories: the contract and the data that judge a door.
INSTRUMENT_FILES = (series.CONTRACT_FILE, *series.instrument_data_files(series.tree_reader(ROOT)))


def run_git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def commit_all(work: Path, message: str) -> str:
    run_git(work, "add", "-A")
    run_git(work, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", message)
    return run_git(work, "rev-parse", "HEAD")


def copy_instrument(work: Path) -> None:
    for relative in INSTRUMENT_FILES:
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, work / relative)


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A clone whose origin holds two commits with this checkout's contract and door data."""
    origin = tmp_path / "origin"
    run_git(tmp_path, "init", "-q", "-b", "main", str(origin))
    copy_instrument(origin)
    for index in range(2):
        (origin / "file").write_text(str(index))
        commit_all(origin, f"c{index}")
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "-q", str(origin), str(clone))
    monkeypatch.chdir(clone)
    return origin


def arm(door: str, rev: str = "HEAD", *, reference: str | None = None, action: str = "arm") -> dict[str, str]:
    """Write the door's tag to the origin with the arm workflow's own writer."""
    commit = run_git(Path.cwd(), "rev-parse", rev)
    entry = {"instrument": commit, "reference": run_git(Path.cwd(), "rev-parse", reference) if reference else commit}
    ratchet.write_tag(Path.cwd(), "origin", {"door": door, "action": action, **entry})
    return entry


def latencies(count: int, seed: int) -> list[float]:
    """A served door's spread: most calls near 300 ms, a thin tail out to about a second."""
    rng = random.Random(seed)
    return [rng.lognormvariate(5.7, 0.35) for _ in range(count)]


def recorded(seed: int, *, slow_every: int = 0, fail_every: int = 0) -> list[dict]:
    """Samples as `time_door` records them. Every `slow_every`th candidate call is four times slower; every
    `fail_every`th candidate call fails fast, as a dropped connection does."""
    rows = []
    pairs = zip(latencies(COUNT, seed), latencies(COUNT, seed + 1), strict=True)
    for index, (reference, candidate) in enumerate(pairs):
        outcome = "ok"
        if slow_every and index % slow_every == 0:
            candidate *= 4
        if fail_every and index % fail_every == 0:
            candidate, outcome = 5.0, "call-TimeoutError"
        rows.append({"arm": "reference", "index": index, "elapsed_ms": reference, "outcome": "ok"})
        rows.append({"arm": "candidate", "index": index, "elapsed_ms": candidate, "outcome": outcome})
    return rows


def document(door: str, entry: dict[str, str], samples: list[dict], *, tree: str = TREE,
             instrument_tag: str | None = "armed", digest: str | None = None, local: bool = False,
             fault: str | None = None) -> dict:
    """A verdict document as the armed instrument writes it for a run of the cut's source."""
    judged = series.judge(INSTRUMENT, door, samples, fault=fault)
    return {
        "schema_version": series.SCHEMA_VERSION, "door": door, "verdict": judged.pop("verdict"),
        "reduced": local, "local": local,
        "candidate": {"tree": tree, "clean": True, "commit": SOURCE},
        "reference": {"tag": entry["reference"], "commit": entry["reference"]},
        "instrument": {"tag": f"recall-ratchet/{door}" if instrument_tag == "armed" else instrument_tag,
                       "digest": digest or series.instrument_digest(ratchet.commit_reader(Path.cwd(),
                                                                                          entry["instrument"]))},
        "test": judged, "samples": samples,
    }


def missed(door, entry, seed=11):
    return document(door, entry, recorded(seed, slow_every=5))


def met(door, entry, seed=21):
    return document(door, entry, recorded(seed))


def unknown(door, entry):
    return document(door, entry, [], fault="worker-exited")


class Cut:
    """The cut gate with GitHub replaced: each poll serves the next recorded list of runs, one document each."""

    def __init__(self, monkeypatch, polls: list[list[dict]], *, override: str | None = None, approved: bool = False,
                 runnable: bool = True):
        self.polls, self.dispatched, self.saved, self.reads = list(polls), [], [], 0
        monkeypatch.setenv("GH_REPO", "example/repo")
        monkeypatch.setenv("GH_TOKEN", "token")
        monkeypatch.delenv("RECALL_OVERRIDE_REASON", raising=False)
        if override is not None:
            monkeypatch.setenv("RECALL_OVERRIDE_REASON", override)
        monkeypatch.setattr(cuts, "ratchet_runnable", lambda source: runnable)
        monkeypatch.setattr(cuts, "save_intent", lambda pr, intent: self.saved.append(json.loads(json.dumps(intent))))
        monkeypatch.setattr(cuts.time, "sleep", lambda seconds: None)
        monkeypatch.setattr(cuts.evidence, "api", lambda path: {"commit": {"tree": {"sha": TREE}}})
        monkeypatch.setattr(cuts.evidence, "command", lambda *args, **kwargs: self.dispatched.append(args))
        monkeypatch.setattr(ratchet, "select_verdicts", self.select)
        monkeypatch.setattr(ratchet, "override_approved", lambda repository: approved)
        self.intent = {"source": SOURCE, "branch": "release-cuts/" + SOURCE}

    def select(self, source, branch, repository, seen):
        self.reads += 1
        current = self.polls[0] if len(self.polls) == 1 else self.polls.pop(0)
        return [{entry["door"]: entry} for entry in current], False, len(current)

    def gate(self) -> dict:
        return cuts.gate_ratchet({"number": 1}, self.intent)


# --- Armed doors -------------------------------------------------------------------------------------


def test_every_ratchet_tag_arms_its_door_with_its_instrument_and_reference(repository):
    first = arm("read_page", "HEAD~1")
    moved = arm("search_memory", reference="HEAD~1")
    # A door that this checkout's contract no longer lists stays armed: only deleting its tag disarms it.
    dropped = arm("a_door_this_contract_dropped")
    ratchet.fetch_tags(Path.cwd())
    assert ratchet.armed_doors(Path.cwd()) == {"read_page": first, "search_memory": moved,
                                               "a_door_this_contract_dropped": dropped}
    assert moved["reference"] != moved["instrument"]


def test_a_deleted_tag_disarms_its_door_on_the_next_fetch(repository):
    arm("read_page")
    run_git(repository, "tag", "-d", "recall-ratchet/read_page")
    ratchet.fetch_tags(Path.cwd())
    assert ratchet.armed_doors(Path.cwd()) == {}


def test_a_door_its_armed_instrument_cannot_time_refuses_the_cut_until_the_owner_overrides(repository,
                                                                                           monkeypatch):
    arm("a_door_this_contract_dropped")
    with pytest.raises(ValueError, match="cannot be checked for a_door_this_contract_dropped"):
        Cut(monkeypatch, [[]]).gate()
    result = Cut(monkeypatch, [[]], override="the door was retired", approved=True).gate()
    assert result["statements"] == ["Shipped without the armed recall latency check for "
                                    "a_door_this_contract_dropped, approved by the owner for this cut only: "
                                    "the door was retired."]


def test_a_source_without_the_ratchet_workflow_cannot_skip_an_armed_door(repository, monkeypatch):
    arm("read_page")
    cut = Cut(monkeypatch, [[]], runnable=False)
    with pytest.raises(ValueError, match="read_page: this source has no recall ratchet workflow"):
        cut.gate()
    assert cut.reads == 0 and cut.dispatched == []


# --- Decisions ---------------------------------------------------------------------------------------


def test_with_no_armed_door_the_cut_reads_nothing_and_keeps_no_ratchet_field(repository, monkeypatch):
    def unreachable(*args, **kwargs):
        raise AssertionError("a cut with no armed door touched the network")

    cut = Cut(monkeypatch, [[]])
    for name in ("fetch_tags", "select_verdicts", "api", "gh", "override_approved"):
        monkeypatch.setattr(ratchet, name, unreachable)
    monkeypatch.setattr(cuts.evidence, "api", unreachable)
    monkeypatch.setattr(cuts.evidence, "command", unreachable)
    monkeypatch.setattr(cuts, "ratchet_runnable", unreachable)
    cuts.start_ratchet({"number": 1}, cut.intent)
    assert cut.gate() == cuts.NO_RATCHET
    assert cut.saved == []


def test_after_arming_a_confirmed_regression_is_refused_with_door_shares_and_t(repository, monkeypatch):
    entry = arm("read_page")
    cut = Cut(monkeypatch, [[missed("read_page", entry, 11), missed("read_page", entry, 31)]])
    with pytest.raises(ValueError) as refused:
        cut.gate()
    message = str(refused.value)
    assert "recall latency missed for read_page" in message and "%" in message and " ms" in message


def test_a_first_miss_gets_one_confirming_run_before_any_refusal(repository, monkeypatch):
    entry = arm("read_page")
    # A marginal first miss: one call in ten is four times slower.
    first = [document("read_page", entry, recorded(11, slow_every=10))]
    assert first[0]["verdict"] == series.MISSED
    # The confirming run is clean; pooled with the first miss, the door's tail no longer misses.
    cut = Cut(monkeypatch, [first, first, first + [met("read_page", entry, 41)]])
    assert cut.gate()["proceed"] is True
    assert len(cut.dispatched) == 1 and "doors=read_page" in cut.dispatched[0]


def test_a_clean_confirming_run_does_not_wash_out_a_heavy_first_miss(repository, monkeypatch):
    # Judged alone, the second run would pass the cut; pooled with the first, the tail still misses.
    entry = arm("read_page")
    heavy = document("read_page", entry, recorded(11, slow_every=3))
    clean = met("read_page", entry, 41)
    assert clean["verdict"] == series.MET
    with pytest.raises(ValueError, match="recall latency missed for read_page"):
        Cut(monkeypatch, [[heavy, clean]]).gate()


def test_an_unknown_result_is_visible_but_does_not_refuse(repository, monkeypatch):
    entry = arm("bootstrap")
    cut = Cut(monkeypatch, [[unknown("bootstrap", entry)] * cuts.ACCEPTANCE_RUNS])
    result = cut.gate()
    assert result["proceed"] is True
    assert result["statements"] == ["Recall latency unverified for bootstrap."]


STALE = {
    "another tree": lambda entry: met("read_page", entry) | {"candidate": {"tree": "c" * 40, "clean": True}},
    "another instrument": lambda entry: document("read_page", entry, recorded(23), digest="another instrument"),
    "another reference": lambda entry: document(
        "read_page", {**entry, "reference": run_git(Path.cwd(), "rev-parse", "HEAD~1")}, recorded(25)),
    "a local scoreboard run": lambda entry: document("read_page", entry, recorded(27), local=True),
}


@pytest.mark.parametrize("kind", STALE)
def test_a_met_for_another_tree_instrument_reference_or_a_local_run_counts_as_unknown(repository, monkeypatch,
                                                                                      kind):
    entry = arm("read_page")
    stale = STALE[kind](entry)
    assert stale["verdict"] == series.MET
    cut = Cut(monkeypatch, [[stale], [stale, met("read_page", entry)]])
    assert cut.gate()["statements"] == []
    # The stale `met` did not end the door, so the cut asked for a run of its own.
    assert len(cut.dispatched) == 1


def test_a_verdict_from_the_candidates_own_instrument_never_judges_an_armed_door(repository, monkeypatch):
    # A pull request that loosens a bar produces verdicts from its own instrument; only the tag's instrument counts.
    entry = arm("read_page")
    own = [document("read_page", entry, recorded(21), instrument_tag=None)]
    cut = Cut(monkeypatch, [own, own + [missed("read_page", entry, 11), missed("read_page", entry, 31)]])
    with pytest.raises(ValueError):
        cut.gate()


def test_an_approved_override_ships_a_confirmed_miss_for_this_cut_only(repository, monkeypatch):
    entry = arm("read_page")
    misses = [missed("read_page", entry, 11), missed("read_page", entry, 31)]
    result = Cut(monkeypatch, [misses], override="known cost of a fix", approved=True).gate()
    assert result["proceed"] is True
    assert result["statements"] == [
        "Shipped above the armed recall latency bar for read_page, approved by the owner for this cut only: "
        "known cost of a fix."]
    # The override lives in one controller run's input; another cut, dispatched without it, is refused.
    other = Cut(monkeypatch, [misses])
    other.intent["source"] = "d" * 40
    with pytest.raises(ValueError, match="read_page"):
        other.gate()


def test_an_override_without_the_approved_environment_job_is_refused(repository, monkeypatch):
    entry = arm("read_page")
    cut = Cut(monkeypatch, [[met("read_page", entry)]], override="no approval", approved=False)
    with pytest.raises(ValueError, match="latency-ratchet"):
        cut.gate()


# --- One decision from evidence to publish ------------------------------------------------------------


def qualify_harness(monkeypatch, cut: Cut) -> dict:
    """The release controller's qualify() with GitHub and the other gates replaced; returns the cut proposal.

    The proposal's body is where the controller keeps its intent between steps, as on GitHub.
    """
    branch = cuts.evidence.cut_branch(SOURCE)
    head, release_commit = "e" * 40, "f" * 40
    pr = {"number": 1, "merged": False, "merge_commit_sha": release_commit, "base": {"ref": branch},
          "head": {"sha": head, "ref": f"release-please--branches--{branch}", "repo": {"full_name": "example/repo"}},
          "body": "Release.\n\n" + cuts.INTENT_START + json.dumps(
              {"source": SOURCE, "head": head, "branch": branch, "evidence": {"run_id": "1"}}) + cuts.INTENT_END}
    monkeypatch.setattr(cuts, "save_intent", SAVE_INTENT)
    monkeypatch.setattr(cuts, "write_api", lambda method, path, value: pr.update(value))
    monkeypatch.setattr(cuts, "release_pull", lambda branch: pr)
    monkeypatch.setattr(cuts, "trusted_main", lambda: "c" * 40)
    monkeypatch.setattr(cuts, "accepted_origin", lambda *args: None)
    monkeypatch.setattr(cuts, "git", lambda *args, **kwargs: "")
    monkeypatch.setattr(cuts, "predecessor", lambda *args: ({"version": "1.0.0"}, None))
    monkeypatch.setattr(cuts, "check_metadata_delta", lambda *args: "1.1.0")
    monkeypatch.setattr(cuts, "verify_metadata", lambda *args: "1.1.0")
    monkeypatch.setattr(cuts, "authenticate_evidence", lambda source, producer: producer)
    monkeypatch.setattr(cuts, "start_acceptance", lambda pr, intent: None)
    monkeypatch.setattr(cuts, "gate_acceptance", lambda pr, intent: {})
    monkeypatch.setattr(cuts, "verify_squash", lambda *args: {"commit": {"tree": {"sha": TREE}}})
    monkeypatch.setattr(cuts.evidence, "release_pr", lambda *args: pr)
    monkeypatch.setattr(cuts.evidence, "release_pr_check_policy", lambda: [])
    monkeypatch.setattr(cuts.evidence, "inherited_checks", lambda *args: [])
    monkeypatch.setattr(cuts.evidence, "optional_api", lambda path: {"object": {"sha": release_commit}})
    monkeypatch.setattr(cuts.evidence, "api", lambda path: pr if path == "pulls/1" else
                        {"commit": {"tree": {"sha": TREE}}})

    def command(*args, **kwargs):
        cut.dispatched.append(args)
        if args[:3] == ("gh", "pr", "merge"):
            pr["merged"] = True

    monkeypatch.setattr(cuts.evidence, "command", command)
    return pr


def test_an_override_approved_at_the_evidence_step_ships_at_the_publish_step(repository, monkeypatch):
    entry = arm("read_page")
    cut = Cut(monkeypatch, [[missed("read_page", entry, 11), missed("read_page", entry, 31)]],
              override="known cost of a fix", approved=True)
    qualify_harness(monkeypatch, cut)
    selected = {"source": SOURCE, "branch": cuts.evidence.cut_branch(SOURCE)}
    cuts.qualify(selected, evidence_only=True)
    reads = cut.reads
    # The publish step's approval check would fail if it ran again; the evidence step's decision holds.
    monkeypatch.setattr(ratchet, "override_approved", lambda repository: False)
    origin = cuts.qualify(selected)
    assert cut.reads == reads
    assert origin["recall_ratchet"]["statements"] == [
        "Shipped above the armed recall latency bar for read_page, approved by the owner for this cut only: "
        "known cost of a fix."]


def test_a_tag_moved_between_evidence_and_publish_is_decided_again(repository, monkeypatch):
    entry = arm("read_page", "HEAD~1")
    cut = Cut(monkeypatch, [[missed("read_page", entry, 11), missed("read_page", entry, 31)]],
              override="known cost of a fix", approved=True)
    qualify_harness(monkeypatch, cut)
    selected = {"source": SOURCE, "branch": cuts.evidence.cut_branch(SOURCE)}
    cuts.qualify(selected, evidence_only=True)
    arm("read_page", action="move")
    monkeypatch.delenv("RECALL_OVERRIDE_REASON")
    monkeypatch.setattr(cuts, "ACCEPTANCE_POLLS", 2)
    with pytest.raises(ValueError, match="pending"):
        cuts.qualify(selected)


def test_with_no_armed_door_qualify_writes_and_calls_what_it_did_before_the_ratchet(repository, monkeypatch):
    def run() -> tuple[list, str, dict]:
        cut = Cut(monkeypatch, [[]])
        pr = qualify_harness(monkeypatch, cut)
        origin = cuts.qualify({"source": SOURCE, "branch": cuts.evidence.cut_branch(SOURCE)})
        return cut.dispatched, pr["body"], origin

    kept = run()
    # The same cut with the ratchet's two entry points removed, as the controller ran before the ratchet.
    monkeypatch.setattr(cuts, "start_ratchet", lambda pr, intent: None)
    monkeypatch.setattr(cuts, "gate_ratchet", lambda pr, intent: cuts.NO_RATCHET)
    assert kept == run()
    assert "ratchet" not in kept[1] and "recall_ratchet" not in kept[2]


# --- Ratchet runs on GitHub, read at the boundary ---------------------------------------------------


def zipped(name: str, payload: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, json.dumps(payload))
    return buffer.getvalue()


def test_a_run_that_left_no_verdict_for_a_door_counts_as_unknown_for_it(repository, monkeypatch):
    # Without this, a job that died before its upload would stall the cut: no run would ever count for the door.
    entry_read = arm("read_page")
    repository_name = {"full_name": "example/repo"}
    runs = [{"id": 100 + index, "run_attempt": 1, "status": "completed", "head_sha": SOURCE,
             "event": "workflow_dispatch", "head_branch": "branch", "path": ratchet.WORKFLOW, "workflow_id": 7,
             "repository": repository_name, "head_repository": repository_name,
             "display_title": ratchet.RUN_NAME_PREFIX + "read_page,search_memory"} for index in range(3)]
    downloads = []

    def api(path):
        if path.endswith("recall-ratchet.yml"):
            return {"id": 7}
        if "/runs?head_sha=" in path:
            return {"workflow_runs": runs}
        run_id = int(path.split("/runs/")[1].split("/")[0])
        return {"artifacts": [{"id": run_id, "name": f"{ratchet.ARTIFACT}{run_id}-1-read_page", "expired": False,
                               "workflow_run": {"id": run_id, "head_sha": SOURCE}}]}

    def gh(*arguments, data=None):
        downloads.append(arguments[-1])
        run_id = int(arguments[-1].split("/artifacts/")[1].split("/")[0])
        if run_id == 101:
            raise subprocess.CalledProcessError(1, "gh")
        return zipped("read_page.json", unknown("read_page", entry_read))

    monkeypatch.setattr(ratchet, "api", api)
    monkeypatch.setattr(ratchet, "gh", gh)
    seen: dict = {}
    found, pending, count = ratchet.select_verdicts(SOURCE, "branch", "example/repo", seen)
    assert count == 3 and pending is False
    assert [run["search_memory"]["reason"] for run in found] == ["no-verdict-artifact"] * 3
    # A failed download is that door's `unknown`, never a gap the cut skips.
    assert found[1]["read_page"]["reason"] == "artifact-read-failed"
    # A poll that already read a run and attempt downloads nothing again.
    before = len(downloads)
    ratchet.select_verdicts(SOURCE, "branch", "example/repo", seen)
    assert len(downloads) == before
    decision = ratchet.door_decision("search_memory", [{"verdict": run["search_memory"]["verdict"]} for run in found],
                                     limit=cuts.ACCEPTANCE_RUNS)
    assert decision["final"] is True and decision["outcome"] == series.UNKNOWN


# --- The nightly issue ---------------------------------------------------------------------------


def test_three_unknown_nights_name_the_door_and_a_known_night_breaks_the_streak():
    limit, doors = ratchet.series_reference()["unknown_nights_issue"], ["bootstrap", "read_page", "search_memory"]
    nights = [{"read_page": "unknown", "bootstrap": "unknown", "search_memory": "met"}] * limit
    assert ratchet.unknown_streaks(nights, limit=limit, doors=doors) == ["bootstrap", "read_page"]
    broken = nights[:-1] + [{"read_page": "unknown", "bootstrap": "met", "search_memory": "met"}]
    assert ratchet.unknown_streaks(broken, limit=limit, doors=doors) == ["read_page"]
    assert ratchet.unknown_streaks(nights[:-1], limit=limit, doors=doors) == []


def test_a_night_from_before_the_series_is_not_an_unknown_night(monkeypatch):
    runs = [{"id": 1, "head_sha": "x"}, {"id": 2, "head_sha": "y"}]

    def api(path):
        if "/jobs" in path:
            ran = "/runs/2/" in path
            return {"jobs": [{"name": ratchet.NIGHTLY_JOB + "read_page)" if ran else "retrieval latency"}]}
        if "/artifacts" in path:
            return {"artifacts": []}
        return {"workflow_runs": runs}

    monkeypatch.setattr(ratchet, "api", api)
    assert ratchet.nightly_outcomes("example/repo", "latency-measurements.yml", 2) == [{}]


def test_the_issue_opens_with_its_label_and_closes_when_the_streak_ends(monkeypatch):
    calls, open_issues = [], []

    def gh(*arguments, data=None):
        calls.append(arguments[:2])
        if arguments[:2] == ("issue", "list"):
            return json.dumps(open_issues).encode()
        return b""

    monkeypatch.setattr(ratchet, "gh", gh)
    ratchet.sync_issue(["read_page"], limit=3, repository="example/repo")
    assert calls[1:] == [("label", "create"), ("issue", "create")]
    calls.clear()
    open_issues.append({"number": 9})
    ratchet.sync_issue([], limit=3, repository="example/repo")
    assert calls[1:] == [("issue", "close")]


def test_the_issue_states_the_door_and_the_outcome_only():
    body = ratchet.issue_body(["read_page"], limit=3)
    assert "`read_page`" in body and "unknown" in body
    assert "ms" not in body.split() and "/" not in body


def test_the_release_page_gets_each_ratchet_statement_once(monkeypatch):
    page = {"id": 7, "body": "Notes."}
    monkeypatch.setattr(cuts.evidence, "api", lambda path: page)
    monkeypatch.setattr(cuts, "write_api", lambda method, path, value: page.update(value))
    record = {"tag": "v1.2.3", "recall_ratchet": {"statements": ["Recall latency unverified for bootstrap."]}}
    cuts.annotate_release(record)
    cuts.annotate_release(record)
    assert page["body"].count("Recall latency unverified for bootstrap.") == 1


# --- Arming ------------------------------------------------------------------------------------------


@pytest.fixture
def released(tmp_path):
    """A repository with two releases whose trees hold this checkout's contract and door data, and a remote."""
    work = tmp_path / "work"
    run_git(tmp_path, "init", "-q", "-b", "main", str(work))
    copy_instrument(work)
    for version in ("v1.0.0", "v1.1.0"):
        (work / "notes").write_text(version)
        commit_all(work, version)
        run_git(work, "tag", version)
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "-q", "--bare", str(remote))
    run_git(work, "remote", "add", "origin", str(remote))
    return work


def plan(work: Path, **overrides):
    arguments = {"door": "read_page", "action": "arm", "release_tag": "v1.1.0", "live_met": True,
                 "live_hours": float(ratchet.series_reference()["live_hours_min"]), "armed": {},
                 "series_runs": [{"door": "read_page", "verdict": "met", "local": False,
                                  "reference": {"commit": run_git(work, "rev-parse", "v1.1.0")}}]}
    return ratchet.arm_plan(work, **{**arguments, **overrides})


def release(work: Path, tag: str, path: str, old: str, new: str) -> None:
    target = work / path
    text = target.read_text(encoding="utf-8")
    assert old in text
    target.write_text(text.replace(old, new, 1), encoding="utf-8")
    commit_all(work, tag)
    run_git(work, "tag", tag)


def test_arming_needs_the_live_statement_and_a_known_series_run_on_that_release(released):
    commit = run_git(released, "rev-parse", "v1.1.0")
    assert plan(released) == {"door": "read_page", "action": "arm", "reference": commit, "instrument": commit}
    with pytest.raises(ValueError, match="live bar"):
        plan(released, live_met=False)
    with pytest.raises(ValueError, match="live bar"):
        plan(released, live_hours=1.0)
    with pytest.raises(ValueError, match="no door series run"):
        plan(released, series_runs=[{"door": "read_page", "verdict": "unknown", "local": False,
                                     "reference": {"commit": commit}}])
    with pytest.raises(ValueError, match="no door series run"):
        plan(released, series_runs=[{"door": "read_page", "verdict": "met", "local": True,
                                     "reference": {"commit": commit}}])
    with pytest.raises(ValueError, match="no door series run"):
        plan(released, release_tag="v1.0.0")


def test_a_harness_only_rearm_moves_the_instrument_and_never_the_reference(released):
    first = run_git(released, "rev-parse", "v1.0.0")
    armed = {"read_page": {"instrument": first, "reference": first}}
    rearm = plan(released, action="harness-only", armed=armed, live_met=False, series_runs=[])
    assert rearm["reference"] == first and rearm["instrument"] == run_git(released, "rev-parse", "v1.1.0")


@pytest.mark.parametrize("path,old,new", [
    (series.CONTRACT_FILE, '"miss_share_ratio": 2', '"miss_share_ratio": 3'),
    (INSTRUMENT_FILES[-1], '"query"', '"query" '),
    (series.PROFILE_FILE, '"seed": 11', '"seed": 12'),
])
def test_a_harness_only_rearm_refuses_any_change_to_the_bars_or_the_data(released, path, old, new):
    first = run_git(released, "rev-parse", "v1.0.0")
    release(released, "v1.2.0", path, old, new)
    with pytest.raises(ValueError, match="harness-only re-arm keeps"):
        plan(released, action="harness-only", armed={"read_page": {"instrument": first, "reference": first}},
             release_tag="v1.2.0", live_met=False, series_runs=[])


def test_arm_move_and_delete_refuse_the_wrong_armed_state(released):
    first = run_git(released, "rev-parse", "v1.0.0")
    armed = {"read_page": {"instrument": first, "reference": first}}
    with pytest.raises(ValueError, match="is armed"):
        plan(released, armed=armed)
    with pytest.raises(ValueError, match="not armed"):
        plan(released, action="move")
    with pytest.raises(ValueError, match="not armed"):
        plan(released, action="delete")
    with pytest.raises(ValueError, match="unknown door"):
        plan(released, door="not_a_door")
    # A tag for a door that the current contract no longer lists can still be deleted.
    assert plan(released, door="retired", action="delete", armed={"retired": armed["read_page"]})["action"] == \
        "delete"


def test_tag_writes_create_move_and_delete_only_the_doors_tag_in_their_namespace(released):
    remote = "origin"
    first, second = run_git(released, "rev-parse", "v1.0.0"), run_git(released, "rev-parse", "v1.1.0")
    prefix = "test-recall-ratchet/"
    write = {"door": "read_page", "reference": first}
    ratchet.write_tag(released, remote, {**write, "action": "arm", "instrument": first}, prefix=prefix)
    listed = run_git(released, "ls-remote", remote, f"refs/tags/{prefix}read_page^{{}}")
    assert listed.split()[0] == first
    ratchet.write_tag(released, remote, {**write, "action": "harness-only", "instrument": second}, prefix=prefix)
    assert run_git(released, "ls-remote", remote, f"refs/tags/{prefix}read_page^{{}}").split()[0] == second
    # Arming an armed door never moves it silently.
    with pytest.raises(subprocess.CalledProcessError):
        ratchet.write_tag(released, remote, {**write, "action": "arm", "instrument": first}, prefix=prefix)
    ratchet.write_tag(released, remote, {"door": "read_page", "action": "delete"}, prefix=prefix)
    assert run_git(released, "ls-remote", remote, "refs/tags/*") == ""
