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


def _row(count: int | None, **parts: Any) -> dict[str, Any]:
    return {"op": "read", "count": count, "counts": [count] * 5 if count else [31000, 40300, 52700, 53000, 54000], "scans": {}, "places": {},
            "refused": False, "command": "read_memory", "tool": "read_page", **parts}


def _case(small: int | None, large: int | None, **parts: Any) -> dict[str, dict[str, Any]]:
    """One case on both vaults. A part is the same on both, or a pair of the small and the large one."""
    small_part, large_part = ({key: value[at] if isinstance(value, tuple) else value for key, value in parts.items()} for at in (0, 1))
    return {"small": _row(small, **small_part), "large": _row(large, **large_part)}


ONE = (31000, 31000)
HELD = {"commit": "0123456789ab", "counted": True}
NEXT = {"commit": "ba9876543210", "counted": True, "risen": {}}


def _report(base: Any = ONE, head: Any = ONE, anchor: Any = ONE, *, case: str = CASE, was: dict[str, Any] | None = None,
            now: dict[str, Any] | None = None, held: dict[str, Any] | None = HELD, **changes: Any) -> dict[str, Any]:
    """A report as the gate writes it, from the counts of one case. None for an arm is a case that the arm does not have."""
    arms = [{case: _case(*counts, **(parts or {}))} if counts else {}
            for counts, parts in ((base, was), (head, now), (anchor, None))]
    arms[2]["other"] = _case(*ONE)
    return {"anchor": held, "next_anchor": None, "cases": judge.compare(*arms), "removed": [], "unserved": [], "unplanned": {},
            "missing": {"base": ["create_note"], "head": ["create_note"]}, **changes}


def _failures(report: dict[str, Any], body: str = "", queue: bool = False) -> list[str]:
    return judge.judge(report, body, TODAY, queue).failures


def _walks(times: int, rows: int = 2014, table: str = "store.sqlite:pages") -> dict[str, Any]:
    return {"scans": {table: {"rows": rows, "walks": times}}}


def _steps(per_page: float, at: str = "evermatter/recall.py:rank") -> dict[str, Any]:
    """A function that does this many steps for each page, beside some that the pages do not change."""
    return {"places": tuple({at: 40 + int(per_page * pages), "evermatter/door.py:answer": 900} for pages in judge.SIZES.values())}


REASON = "Core work: the reply now lists its links"


def _approval(allowed: str, case: str = CASE, day: str = "2026-01-30") -> str:
    return f"Core work approval: {case} {allowed} {day}"


RANK = "evermatter/recall.py:rank"


@pytest.mark.parametrize(
    ("report", "body", "said"),
    [
        (_report(head=(32550, 32550)), "Some prose.", "5.0% more work than the base on the large vault. Do less work, or state why"),
        (_report(head=(34720, 34720)), REASON, "1.12 times the base's work on the small vault"),
        (_report(base=(36800, 36800), head=(37300, 37300)), REASON, "1.20 times the work of the anchor on the large vault"),
        (_report(base=(None, None), head=(37300, 37300)), REASON, "1.20 times the work of the anchor on the large vault"),
        (_report(base=(40300, 40300), head=(40600, 40600)), "", "1.31 times the work of the anchor on the small vault"),
        (_report(anchor=None, head=(31400, 31400)), REASON, "the anchor has no count that bounds this case"),
        (_report(head=(31000, 33480)), REASON, "grows 1.08 times from the small vault to the large one, and 1.00 times at the base"),
        (_report(head=(31000, 33480)), _approval("1.10x"), f"needs `Core work approval: {CASE} growth <date>`"),
        (_report(head=(31000, None)), "", "do not repeat on the large vault (the highest is 1.742 times the lowest), so look in the changed code"),
        (_report(now=_walks(1)), _approval("1.25x"), f"needs `Core work approval: {CASE} walk:store.sqlite:pages <date>`"),
        (_report(was=_walks(1), now=_walks(9)), "", "walk a whole table more often: store.sqlite:pages"),
        (_report(now=_walks(1, table="store.sqlite:links")), _approval("walk:store.sqlite:pages"), "walk a whole table more often: store.sqlite:links"),
        (_report(now=_steps(1)), "", f"needs `Core work approval: {CASE} pass:{RANK} <date>`"),
        (_report(was=_steps(3), now=_steps(4)), _approval("1.25x"), f"it does more for each page of the vault, in {RANK}"),
        (_report(base=(None, None), head=(None, None), now=_steps(1)), "", f"it does more for each page of the vault, in {RANK}"),
        (_report(head=(40300, 40300)), REASON, f"`Core work approval: {CASE} 1.35x <date>`"),
        (_report(head=(40300, 40300)), _approval("1.25x"), "allows 1.25 times"),
        (_report(base=(36000, 36000), head=(40300, 40300)), _approval("1.15x"), "allows 1.15 times"),
        (_report(head=(40300, 40300)), _approval("1.35x", day="2026-02-30"), "1.30 times the base's work"),
        (_report(removed=["read-alias"]), "", "read-alias: this pull request removes the case"),
        (_report(case=ENGINE_CASE, head=(35650, 35650)), REASON, f"{ENGINE_CASE}: 1.15 times the base's work"),
        (_report(case=ENGINE_CASE, head=None), REASON, "the engine no longer serves this case on the large and the small vault"),
        (_report(missing={"base": [], "head": ["pin_memory"]}), "", "pin_memory: a new sub-second command has no case"),
        (_report(held={**HELD, "counted": False}), REASON, "the anchor 0123456789ab could not be counted"),
        (_report(next_anchor={**NEXT, "risen": {CASE: 1.03}}), REASON, "`Core work approval: anchor ba9876543210 <date>`"),
        (_report(next_anchor={**NEXT, "risen": {ENGINE_CASE: None}}), "", f"{ENGINE_CASE} (no count)"),
        (_report(next_anchor={**NEXT, "counted": False}), _approval("ba9876543210", "anchor"), "the new anchor ba9876543210 could not be counted"),
    ],
    ids=["unexplained rise", "loud rise with a reason only", "slow creep since the anchor", "creep that an unsteady base hides",
         "more creep on a base above the limit",
         "rise that no anchor bounds", "growth with the vault", "growth inside an approved ratio", "timed poll", "walk inside an approved ratio",
         "more walks of a table that the base walks", "walk of another table than the approved one", "one small step for each page",
         "second pass in a function that has one", "new pass in a case that never settles", "the line to ask for", "more than the owner allowed",
         "allowed over the base, and not over the anchor", "approval on no real date", "removed case", "slower engine",
         "engine that stops serving", "new command without a case", "anchor that cannot be counted", "new anchor that hides a rise",
         "new anchor that loses a case", "new anchor that cannot be counted"],
)
def test_a_pull_request_that_adds_work_or_weakens_the_check_fails_by_name(report: dict[str, Any], body: str, said: str) -> None:
    failures = _failures(report, body)
    assert any(said in failure for failure in failures), failures


MOVED = {"places": tuple({RANK: 40, "evermatter/ranks.py:score": 40 + 3 * pages} for pages in judge.SIZES.values())}


@pytest.mark.parametrize(
    ("report", "body"),
    [
        (_report(head=(31600, 31600)), ""),
        (_report(head=(32550, 32550)), REASON),
        (_report(head=(40300, 40300)), _approval("1.35x")),
        (_report(case=ENGINE_CASE, head=(40300, 40300)), _approval("1.35x", ENGINE_CASE)),
        (_report(base=(40300, 40300), head=(40450, 40300)), ""),
        (_report(anchor=None, head=(31100, 31100)), ""),
        (_report(now=_walks(1, rows=1)), ""),
        (_report(was=_walks(2), now=_walks(2)), ""),
        (_report(was=_steps(3), now=_steps(3.1)), ""),
        (_report(was=_steps(3), now=MOVED), ""),
        (_report(base=(33700, 31000), head=(31000, 31000)), ""),
        (_report(base=(None, 31000), head=(None, 31000)), ""),
        (_report(base=None, anchor=None), ""),
        (_report(head=(31000, None), now=_walks(3)), f"{_approval('unsteady')}\n{_approval('walk:store.sqlite:pages')}"),
        (_report(now=_steps(2)), _approval(f"pass:{RANK}")),
        (_report(removed=["read-alias"]), _approval("removed", "read-alias")),
        (_report(case=ENGINE_CASE, head=None), _approval("removed", ENGINE_CASE)),
        (_report(next_anchor=NEXT), ""),
        (_report(next_anchor={**NEXT, "risen": {CASE: 1.03}}), _approval("ba9876543210", "anchor")),
        (_report(held={**HELD, "counted": False}, next_anchor=NEXT), _approval("ba9876543210", "anchor")),
    ],
    ids=["one more call", "reasoned rise", "approved rise", "approved rise of the engine", "after an approved rise merged",
         "noise in a case that no anchor bounds", "look at a one-row table", "the walks of the base", "the pass of the base", "moved function",
         "noise on the small vault of the base", "unsteady at the base too", "new case", "approved unsteady count and walk", "approved pass",
         "approved removal", "approved return to Python", "new anchor without a rise", "approved anchor", "approved way out of a lost anchor"],
)
def test_a_pull_request_that_stays_within_the_rules_is_not_held_up(report: dict[str, Any], body: str) -> None:
    assert _failures(report, body) == []


@pytest.mark.parametrize(("step", "body"), [(1.019, ""), (1.05, REASON), (1.004, "")], ids=["silent", "with a reason", "within the count's noise"])
def test_sixty_small_rises_in_a_row_stop_at_the_limit_over_the_anchor(step: float, body: str) -> None:
    """Against a comparison that moves with each release, 60 rises of 1.9% end at three times the work and nobody hears of it."""
    main, refused = 1_000_000, 0
    for _ in range(60):
        head = round(main * step)
        if _failures(_report(base=(main, main), head=(head, head), anchor=(1_000_000, 1_000_000)), body):
            refused += 1
        else:
            main = head
    assert refused and main <= judge.CREEP * 1_000_000


def test_a_queue_run_asks_for_no_reason_and_still_meets_the_limits() -> None:
    """Three small rises were each stated in their own pull request, and together they must still not pass as one loud rise."""
    assert _failures(_report(head=(32550, 32550)), "", queue=True) == []
    assert _failures(_report(head=(35650, 35650)), f"{REASON}\n\n{REASON}", queue=True)
    assert _failures(_report(head=(40300, 40300)), f"Some prose.\n\n{_approval('1.35x')}", queue=True) == []


def test_the_public_part_of_a_run_holds_no_count() -> None:
    """The report is an artifact and the verdict is a log, and both are public."""
    counts = {"31000", "31800", "36900", "40300", "52700", "2040"}
    for report in (_report((31800, 31000), (36900, 40300), was=_steps(1), now=_steps(2)), _report(head=(None, 40300)), _report(base=(None, 31000))):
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
    report = gate.count(tmp_path, _arm("base", tmp_path), _arm("head", tmp_path), {}, tmp_path)
    assert report["counted_again"] == [[CASE]] * rounds
    assert bool(_failures({**report, "anchor": HELD, "next_anchor": None})) is fails


def test_a_recount_keeps_the_least_that_each_function_did() -> None:
    """One process can meet a cold cache. Its extra pass over the pages must not blame a pull request that has none."""
    once, again = _row(31000, places={"a.py:f": 900, "a.py:g": 40}), _row(31020, places={"a.py:f": 30, "a.py:g": 50})
    assert judge.lower(once, again) == {**once, "places": {"a.py:f": 30, "a.py:g": 40}}


def test_an_anchor_case_that_one_vault_lost_is_counted_again() -> None:
    """The engine can fail to answer once on a busy machine. The kept counts would then never compare that case."""
    whole = _case(*ONE)
    assert gate._unsettled({"anchor": {CASE: {"small": whole["small"]}, "other": whole}}) == [CASE]


def test_the_anchor_is_counted_once_and_a_failed_count_keeps_nothing(
        counting: type[_Counting], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Counting it in every run would double the job. An empty file kept from a failed count would switch the comparison off for good."""
    monkeypatch.setattr(counting, "counts", iter([31000]))
    kept, arm = tmp_path / "kept.json", _arm("anchor", tmp_path)
    first = gate.kept_counts(tmp_path, arm, kept, tmp_path)
    assert first[CASE] == {size: {"count": 31000, "refused": False} for size in judge.SIZES}
    assert gate.kept_counts(tmp_path, arm, kept, tmp_path) == first

    def fails(*_: Any) -> None:
        raise gate.GateError("no such module")

    monkeypatch.setattr(counting, "everywhere", fails)
    assert gate.kept_counts(tmp_path, arm, tmp_path / "none.json", tmp_path) == {}
    assert not (tmp_path / "none.json").exists()
    assert "could not be counted" in capsys.readouterr().out


def test_the_anchor_stays_while_releases_go_on_and_only_its_file_moves_it(tmp_path: Path) -> None:
    """An anchor that follows the newest release lets small rises add up, and one that sorts versions as text jumps at the tenth."""
    def git(*command: str) -> str:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false")
        return subprocess.run(["git", "-C", str(tmp_path), *who, *command], capture_output=True, text=True, check=True).stdout.strip()

    def release(tag: str, **files: str) -> str:
        for name, text in files.items():
            path = tmp_path / {"check": gate.CHECK, "anchor": gate.ANCHOR}[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git("add", "--all")
        git("commit", "--quiet", "--allow-empty", "--message", tag)
        git("tag", tag)
        return git("rev-parse", "HEAD")

    git("init", "--quiet")
    release("v0.1.0")
    assert gate.anchor(tmp_path, "HEAD") is None
    first = release("v0.2.0", check="# the check", anchor="# no commit yet\n")
    for tag in ("v0.3.0", "v0.10.0"):
        newest = release(tag)
        assert gate.anchor(tmp_path, "HEAD") == first
    release("v0.11.0", anchor=f"# moved\n{newest}\n")
    assert gate.anchor(tmp_path, "HEAD") == newest
    release("v0.12.0", anchor="main\n")
    with pytest.raises(gate.GateError, match="one full commit id"):
        gate.anchor(tmp_path, "HEAD")


def test_a_new_anchor_gives_no_case_more_room_unseen() -> None:
    """A free move of the anchor to a slower commit would start the count of small rises again."""
    old = {"same": _case(*ONE), "faster": _case(*ONE), "slower": _case(*ONE), "lost": _case(*ONE), "new": _case(*ONE, refused=True)}
    new = {"same": _case(31100, 31000), "faster": _case(20000, 20000), "slower": _case(31000, 31620), "new": _case(90000, 90000)}
    assert judge.risen(old, new) == {"slower": 1.02, "lost": None}


def test_an_anchor_that_refused_a_case_does_not_bound_it() -> None:
    """An older product answers a new argument with a short error. Each later pull request would then fail for work that it did not add."""
    counts = [{CASE: _case(31000, 31000)}, {CASE: _case(31000, 31000)}, {CASE: _case(500, 500, refused=True)}]
    row = judge.compare(*counts)[CASE]
    assert (row["over_anchor"]["head"], row["unanchored"]) == ({}, ["large", "small"])


def test_a_base_without_a_settled_count_is_counted_again_and_never_passes_in_silence() -> None:
    """The comparison with the base falls away for such a case, so more work could pass unseen."""
    base, head = {CASE: _case(31000, None)}, {CASE: _case(31000, 32300)}
    assert judge.doubtful(base, head, {}) == [CASE]
    verdict = judge.judge(_report(base=(31000, None), head=(31000, 32300)), "", TODAY)
    assert not verdict.failures
    assert any("does not repeat at the base, so no ratio compares the head with the base on the large vault" in note for note in verdict.notes)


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
        places, statements = counter.stop()
        return places.total(), Planner(counter.temporary).scans(statements), max(places, key=places.get)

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
        "own_thread": counted(lambda: on_new_thread(5000)),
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
    assert seen["own_thread"][0] > 10_000 > 1_000 > seen["background"]
    assert seen["own_thread"][2] == "<string>:visit"
    assert seen["slowed"] < 0.1
