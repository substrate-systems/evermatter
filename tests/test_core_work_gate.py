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


def _row(count: int | None, scans: dict[str, dict[str, int]] | None = None) -> dict[str, Any]:
    return {"count": count, "counts": [count] * 5 if count else [100, 140, 190], "scans": scans or {}, "command": "read_memory", "tool": "read_page"}


def _case(count: int) -> dict[str, dict[str, Any]]:
    return {size: _row(count) for size in judge.SIZES}


def _report(base: Any = (1000, 1000), head: Any = (1000, 1000), *, limits: dict[str, Any] | None = None,
            head_limits: dict[str, Any] | None = None, scans: dict[str, dict[str, int]] | None = None, **changes: Any) -> dict[str, Any]:
    old = {CASE: limits or {"small": 1100, "large": 1100, "growth": 1.05}}
    return {
        "base": {CASE: dict(zip(judge.SIZES, map(_row, base), strict=True))},
        "head": {CASE: {size: _row(count, scans) for size, count in zip(judge.SIZES, head, strict=True)}},
        "ceilings": {"base": old, "head": {CASE: head_limits} if head_limits else old},
        "removed": [], "missing": {"base": ["create_note"], "head": ["create_note"]}, "unplanned": {}, **changes,
    }


def _failures(report: dict[str, Any], body: str | None = "") -> list[str]:
    return judge.judge(report, body, TODAY).failures


RAISED = {"small": 1400, "large": 1400, "growth": 1.05}
APPROVED = f"Core work approval: {CASE} 1400 2026-01-30"


@pytest.mark.parametrize(
    ("report", "body", "said"),
    [
        (_report(head=(1050, 1050)), "Some prose.", "Core work: <reason>"),
        (_report(limits=RAISED, head=(1120, 1120)), "Core work: the reply now lists its links", "12.0% more work"),
        (_report(base=(1090, 1090), head=(1105, 1105)), "Core work: a small and reasoned rise", "over its ceiling of 1100"),
        (_report(head=(1000, 1080)), "Core work: the reply now lists its links", "grows 1.08 times"),
        (_report(head=(1000, None)), "", "does not repeat on the large vault (100, 140, 190)"),
        (_report(scans={"store.sqlite:pages": {"rows": 2014, "walks": 1}}), "", "walks the whole table store.sqlite:pages"),
        (_report(head_limits=RAISED), "Core work: the ceiling was too tight", "loosens its limits (small 1100 -> 1400"),
        (_report(head_limits={"small": 1100, "large": 1100, "growth": 3.0}), "", "growth 1.05 -> 3.0"),
        (_report(head=(1300, 1300), head_limits=RAISED), f"Core work approval: {CASE} 1500 2026-01-30", "names the ceiling 1500"),
        (_report(head=(1300, 1300), head_limits=RAISED), f"Core work approval: {CASE} 1400 2026-02-30", "loosens its limits"),
        (_report(removed=["read-alias"]), "", "read-alias: this pull request removes the case"),
        (_report(missing={"base": [], "head": ["pin_memory"]}), "", "pin_memory: a new sub-second command has no case"),
    ],
    ids=["unexplained rise", "reason for a loud rise", "slow creep over the ceiling", "growth", "timed poll", "lost index",
         "raised ceiling, only explained", "loosened growth bound", "approval of another number", "approval on no real date",
         "removed case", "new command without a case"],
)
def test_a_pull_request_that_adds_work_or_weakens_the_check_fails_by_name(report: dict[str, Any], body: str, said: str) -> None:
    failures = _failures(report, body)
    assert any(said in failure for failure in failures), failures


@pytest.mark.parametrize(
    ("report", "body"),
    [
        (_report(head=(1019, 1019)), ""),
        (_report(head=(1050, 1050)), "Core work: the reply now lists its links"),
        (_report(head=(1300, 1300), head_limits=RAISED), APPROVED),
        (_report(scans={"store.sqlite:schema_version": {"rows": 1, "walks": 1}}), ""),
        (_report(base=(None, 1000), head=(None, 1000)), ""),
        (_report(removed=["read-alias"]), "Core work approval: read-alias removed 2026-01-30"),
    ],
    ids=["one more call", "reasoned rise", "approved ceiling", "look at a one-row table", "unsteady at the base too", "approved removal"],
)
def test_a_pull_request_that_stays_within_the_rules_is_not_held_up(report: dict[str, Any], body: str) -> None:
    assert _failures(report, body) == []


def test_a_queue_run_has_no_body_and_holds_only_the_limits_at_its_head() -> None:
    """An approved raise must not fail again in the queue, and three small rises together must still meet the ceiling."""
    report = {**_report(head=(1300, 1300), head_limits=RAISED), "base": {}}
    assert _failures(report, None) == []
    assert any("over its ceiling" in failure for failure in _failures({**_report(head=(1200, 1200)), "base": {}}, None))


@pytest.mark.parametrize(("later", "rounds", "fails"), [([1200, 1001], 2, False), ([1200, 1190, 1200, 1000], gate.RECOUNTS, True)],
                         ids=["an accident", "a real rise"])
def test_a_doubtful_case_is_counted_again_until_it_clears_or_the_recounts_end(
        later: list[int], rounds: int, fails: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The product's caches move a count between two processes of one revision, so one recount can repeat the accident."""
    counts = iter([1200, *later])

    class Counting:
        trusted, cases, unplanned = {CASE: {}}, {"head": {CASE: {}}}, {}

        def __init__(self, *_: Any) -> None: ...

        def everywhere(self, only: frozenset[str] | None = None) -> dict[str, Any]:
            others = {} if only else {f"other-{number}": _case(1000) for number in range(3)}
            return {"base": {CASE: _case(1000), **others}, "head": {CASE: _case(next(counts)), **others}}

    monkeypatch.setattr(gate, "Counting", Counting)
    monkeypatch.setattr(gate, "missing", lambda *_: [])
    report = gate.count(tmp_path, [gate.Arm(name, tmp_path, tmp_path, None) for name in ("base", "head")], tmp_path)
    assert report["counted_again"] == [[CASE]] * rounds
    assert bool(_failures(report)) is fails


def test_a_base_without_a_settled_count_is_counted_again_and_never_passes_in_silence() -> None:
    """The comparison with the base falls away for such a case, so more work could pass unseen."""
    report = _report(base=(1000, None), head=(1000, 1040))
    assert judge.doubtful(report) == [CASE]
    verdict = judge.judge(report, "", TODAY)
    assert not verdict.failures
    assert any("no settled count on the large vault" in note for note in verdict.notes)


@pytest.mark.reads_repository_docs
def test_the_list_of_commands_without_a_case_comes_from_the_scope_table_and_the_contract() -> None:
    """A command that only one of the two sources names must not drop out, and a read case must not cover a write."""
    counted = {CASE: _row(1), "records": {"command": "record_memory", "tool": "query_records"}}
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
