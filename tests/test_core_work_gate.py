"""The work gate of the core commands: what it counts, and what it lets through."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from core_work import gate, judge

REPOSITORY = Path(__file__).resolve().parent.parent
TODAY = date(2026, 1, 31)
CASE = "read-title"
ENGINE_CASE = f"{CASE}{judge.ENGINE}-nested"


def _row(count: int | None, scans: dict[str, dict[str, int]] | None = None) -> dict[str, Any]:
    return {"op": "read", "count": count, "counts": [count] * 5 if count else [31000, 40300, 52700], "scans": scans or {},
            "command": "read_memory", "tool": "read_page"}


def _case(small: int | None, large: int | None, scans: dict[str, dict[str, int]] | None = None) -> dict[str, dict[str, Any]]:
    return {"small": _row(small, scans), "large": _row(large, scans)}


ONE = (31000, 31000)


def _report(base: Any = ONE, head: Any = ONE, release: Any = ONE, *, case: str = CASE, scans: dict[str, dict[str, int]] | None = None,
            **changes: Any) -> dict[str, Any]:
    """A report as the gate writes it, from the counts of one case. None for an arm is a case that the arm does not have."""
    arms = [{case: _case(*counts)} if counts else {} for counts in (base, None, release)]
    arms[1] = {case: _case(*head, scans)} if head else {}
    return {"release": "v1.2.3", "cases": judge.compare(*arms), "removed": [], "unserved": [], "unplanned": {},
            "missing": {"base": ["create_note"], "head": ["create_note"]}, **changes}


def _failures(report: dict[str, Any], body: str = "", queue: bool = False) -> list[str]:
    return judge.judge(report, body, TODAY, queue).failures


REASON = "Core work: the reply now lists its links"


def _approval(allowed: str, case: str = CASE, day: str = "2026-01-30") -> str:
    return f"Core work approval: {case} {allowed} {day}"


@pytest.mark.parametrize(
    ("report", "body", "said"),
    [
        (_report(head=(32550, 32550)), "Some prose.", "5.0% more work than the base on the large vault. Do less work, or state why"),
        (_report(head=(34720, 34720)), REASON, "1.12 times the base's work on the small vault"),
        (_report(base=(36800, 36800), head=(37300, 37300)), REASON, "1.20 times the work of v1.2.3, the last release"),
        (_report(head=(31000, 33480)), REASON, "grows 1.08 times from the small vault to the large one, and 1.00 times at the base"),
        (_report(head=(31000, None)), "", "do not repeat on the large vault (the highest is 1.70 times the lowest)"),
        (_report(scans={"store.sqlite:pages": {"rows": 2014, "walks": 1}}), "", "walks the whole table store.sqlite:pages"),
        (_report(head=(40300, 40300)), REASON, f"`Core work approval: {CASE} 1.35x <date>`"),
        (_report(head=(40300, 40300)), _approval("1.25x"), "allows 1.25 times"),
        (_report(base=(36000, 36000), head=(40300, 40300)), _approval("1.15x"), "allows 1.15 times"),
        (_report(head=(40300, 40300)), _approval("1.35x", day="2026-02-30"), "1.30 times the base's work"),
        (_report(removed=["read-alias"]), "", "read-alias: this pull request removes the case"),
        (_report(case=ENGINE_CASE, head=(35650, 35650)), REASON, f"{ENGINE_CASE}: 1.15 times the base's work"),
        (_report(case=ENGINE_CASE, head=None), REASON, "the engine no longer serves this case on the large and the small vault"),
        (_report(missing={"base": [], "head": ["pin_memory"]}), "", "pin_memory: a new sub-second command has no case"),
    ],
    ids=["unexplained rise", "loud rise with a reason only", "slow creep since the release", "growth with the vault", "timed poll",
         "lost index", "the line to ask for", "more than the owner allowed", "allowed over the base, and not over the release",
         "approval on no real date", "removed case", "slower engine", "engine that stops serving", "new command without a case"],
)
def test_a_pull_request_that_adds_work_or_weakens_the_check_fails_by_name(report: dict[str, Any], body: str, said: str) -> None:
    failures = _failures(report, body)
    assert any(said in failure for failure in failures), failures


@pytest.mark.parametrize(
    ("report", "body"),
    [
        (_report(head=(31600, 31600)), ""),
        (_report(head=(32550, 32550)), REASON),
        (_report(head=(40300, 40300)), _approval("1.35x")),
        (_report(case=ENGINE_CASE, head=(40300, 40300)), _approval("1.35x", ENGINE_CASE)),
        (_report(base=(40300, 40300), head=(40450, 40300)), ""),
        (_report(scans={"store.sqlite:schema_version": {"rows": 1, "walks": 1}}), ""),
        (_report(base=(33700, 31000), head=(31000, 31000)), ""),
        (_report(base=(None, 31000), head=(None, 31000)), ""),
        (_report(base=None, release=None), ""),
        (_report(removed=["read-alias"]), "Core work approval: read-alias removed 2026-01-30"),
        (_report(case=ENGINE_CASE, head=None), _approval("removed", ENGINE_CASE)),
    ],
    ids=["one more call", "reasoned rise", "approved rise", "approved rise of the engine", "after an approved rise merged",
         "look at a one-row table", "noise on the small vault of the base", "unsteady at the base too", "new case", "approved removal", "approved return to Python"],
)
def test_a_pull_request_that_stays_within_the_rules_is_not_held_up(report: dict[str, Any], body: str) -> None:
    assert _failures(report, body) == []


def test_a_queue_run_asks_for_no_reason_and_still_meets_the_limits() -> None:
    """Three small rises were each stated in their own pull request, and together they must still not pass as one loud rise."""
    assert _failures(_report(head=(32550, 32550)), "", queue=True) == []
    assert _failures(_report(head=(35650, 35650)), f"{REASON}\n\n{REASON}", queue=True)
    assert _failures(_report(head=(40300, 40300)), f"Some prose.\n\n{_approval('1.35x')}", queue=True) == []


def test_the_public_part_of_a_run_holds_no_count() -> None:
    """The report is an artifact and the verdict is a log, and both are public."""
    counts = {"31000", "31800", "36900", "40300", "52700"}
    for report in (_report((31800, 31000), (36900, 40300)), _report(head=(None, 40300)), _report(base=(None, 31000))):
        verdict = judge.judge(report, _approval("1.10x"), TODAY)
        said = json.dumps([report, verdict.failures, verdict.notes])
        assert not [count for count in counts if count in said], said


class _Counting:
    """Stands in for the product: `counts` gives the next head count of the case, among cases that never move."""

    counts: Any = None
    trusted: dict[str, dict[str, Any]] = {CASE: {"op": "read"}}
    unplanned: dict[str, str] = {}
    settle = gate.Counting.settle
    start = staticmethod(lambda arm: None)

    def __init__(self, home: Path, arms: list[gate.Arm], work: Path) -> None:
        self.arms = arms

    def everywhere(self, only: frozenset[str] | None = None) -> dict[str, Any]:
        others = {} if only else {f"other-{number}": _case(*ONE) for number in range(3)}
        return {arm.name: {CASE: _case(*[next(self.counts)] * 2) if arm.name != "base" else _case(*ONE), **others} for arm in self.arms}


@pytest.fixture
def counting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> type[_Counting]:
    (tmp_path / gate.CASES).parent.mkdir(parents=True)
    (tmp_path / gate.CASES).write_text(json.dumps({"id": CASE}), encoding="utf-8")
    monkeypatch.setattr(gate, "Counting", _Counting)
    monkeypatch.setattr(gate, "missing", lambda *_: [])
    return _Counting


def _arm(name: str, root: Path) -> gate.Arm:
    return gate.Arm(name, root, Path(sys.executable), None)


@pytest.mark.parametrize(("later", "rounds", "fails"), [([37200, 31040], 2, False), ([37200, 36900, 37200, 31000], gate.RECOUNTS, True)],
                         ids=["an accident", "a real rise"])
def test_a_doubtful_case_is_counted_again_until_it_clears_or_the_recounts_end(
        later: list[int], rounds: int, fails: bool, counting: type[_Counting], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The product's caches move a count between two processes of one revision, so one recount can repeat the accident."""
    monkeypatch.setattr(counting, "counts", iter([37200, *later]))
    report = gate.count(tmp_path, _arm("base", tmp_path), _arm("head", tmp_path), {}, "v1.2.3", tmp_path)
    assert report["counted_again"] == [[CASE]] * rounds
    assert bool(_failures(report)) is fails


def test_a_release_case_that_one_vault_lost_is_counted_again() -> None:
    """The engine can fail to answer once on a busy machine. The kept counts would then never compare that case."""
    whole = _case(*ONE)
    assert gate._unsettled({"release": {CASE: {"small": whole["small"]}, "other": whole}}) == [CASE]


def test_the_release_is_counted_once_and_a_release_that_cannot_be_counted_is_said(
        counting: type[_Counting], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Counting it in every run would double the job. A pull request cannot repair a release, and must hear that nothing compared it."""
    monkeypatch.setattr(counting, "counts", iter([31000]))
    kept, arm = tmp_path / "kept.json", _arm("release", tmp_path)
    first = gate.release_counts(tmp_path, arm, kept, tmp_path)
    assert first[CASE] == {"small": {"count": 31000}, "large": {"count": 31000}}
    assert gate.release_counts(tmp_path, arm, kept, tmp_path) == first

    def fails(*_: Any) -> None:
        raise gate.GateError("no such module")

    monkeypatch.setattr(counting, "everywhere", fails)
    assert gate.release_counts(tmp_path, arm, tmp_path / "none.json", tmp_path) == {}
    assert not (tmp_path / "none.json").exists()
    assert "could not be counted" in capsys.readouterr().out
    assert any("nothing compared the head with it" in note for note in judge.judge({**_report(), "release": None}, "", TODAY).notes)


def test_a_base_without_a_settled_count_is_counted_again_and_never_passes_in_silence() -> None:
    """The comparison with the base falls away for such a case, so more work could pass unseen."""
    base, head = {CASE: _case(31000, None)}, {CASE: _case(31000, 32300)}
    assert judge.doubtful(base, head, {}) == [CASE]
    verdict = judge.judge(_report(base=(31000, None), head=(31000, 32300)), "", TODAY)
    assert not verdict.failures
    assert any("no settled count on the large vault" in note for note in verdict.notes)


@pytest.mark.reads_repository_docs
def test_the_list_of_commands_without_a_case_comes_from_the_scope_table_and_the_contract() -> None:
    """A command that only one of the two sources names must not drop out, and a read case must not cover a write."""
    counted = [_row(1), {"command": "record_memory", "tool": "query_records"}]
    listed = gate.missing(REPOSITORY, counted)
    assert {"create_note", "remember", "search_memory", "record_memory (writes)"} <= {*listed}
    assert not {"read_memory", "read_page", "record_memory", "record_memory (reads)"} & {*listed}


COUNTER = """
    import json, sqlite3, sys, threading, time
    from core_work.counter import Clock, Counter, Planner
    clock, counter = Clock(), Counter()
    path = sys.argv[1]
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT, size INT); CREATE INDEX by_title ON pages(title)")
    db.executemany("INSERT INTO pages(title, size) VALUES (?, ?)", [(f"page {n}", n) for n in range(500)])
    db.commit()
    db.execute("CREATE TEMP VIEW tv_0123456789abcdef_pages AS SELECT title, size FROM pages")

    def visit(times):
        for _ in range(times):
            len("page")

    def on_new_thread(times):
        thread = threading.Thread(target=visit, args=(times,)); thread.start(); thread.join()

    def counted(call):
        counter.start(); call()
        steps, statements = counter.stop()
        return steps, Planner(counter.temporary).scans(statements)

    begin, ended = threading.Event(), threading.Event()
    background = threading.Thread(target=lambda: (begin.wait(), on_new_thread(5000), ended.set()))
    background.start()
    clock.slow(20)
    before = time.monotonic()
    time.sleep(0.2)
    print(json.dumps({
        "slowed": time.monotonic() - before,
        "indexed": counted(lambda: db.execute("SELECT size FROM pages WHERE title = 'page 7'").fetchall()),
        "walked": counted(lambda: db.execute("SELECT size FROM pages WHERE +title = 'page 7'").fetchall()),
        "through_a_view": counted(lambda: db.execute("SELECT p.size FROM tv_0123456789abcdef_pages p WHERE p.size = 7").fetchall()),
        "own_thread": counted(lambda: on_new_thread(5000))[0],
        "background": counted(lambda: (begin.set(), ended.wait()))[0],
    }))
"""


@pytest.mark.skipif(sys.version_info < (3, 13), reason="the gate counts on Python 3.13 only")
def test_the_counter_sees_a_lost_index_and_a_walk_on_a_new_thread_but_no_background_pass(tmp_path: Path) -> None:
    """A step count alone passes a lost index, and a count of one thread passes a walk that a read hands to another."""
    ran = subprocess.run([sys.executable, "-c", textwrap.dedent(COUNTER), str(tmp_path / "store.sqlite")], capture_output=True, text=True,
                         env={"PYTHONPATH": str(REPOSITORY / "benchmarks")}, timeout=60, check=False)
    assert ran.returncode == 0, ran.stderr
    seen = json.loads(ran.stdout)
    walk = {"store.sqlite:pages": {"rows": 500, "walks": 1}}
    assert (seen["indexed"][1], seen["walked"][1], seen["through_a_view"][1]) == ({}, walk, walk)
    assert abs(seen["indexed"][0] - seen["walked"][0]) <= 2
    assert seen["own_thread"] > 10_000 > 1_000 > seen["background"]
    assert seen["slowed"] < 0.1
