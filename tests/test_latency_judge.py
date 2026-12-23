"""The installed judge (`latency_watch.Judge`): each sub-second command, judged from its ledger rows."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_log_process_files import (
    _restore_root_handlers,  # noqa: F401 - `main` adds the CLI's log handler, in a folder that goes with the test
)

from evermatter import (
    call_ledger,
    command_surface,
    commands,
    doctor,
    latency_watch,
    release_notes,
    server_runtime,
)
from evermatter.__main__ import main
from evermatter.recall_canary import CANARY_CLIENT_NAME

FAST, SLOW = 100, 1500


class Ledger:
    """Rows written by the real row builder, one minute apart, as calls of a service long since started."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.sequence = 0
        self.at = time.time() - 9 * 86_400

    def call(self, ms: float, *, tool: str = "read_memory", step: float = 60.0,
             since_start: float = 86_400.0, client: str = "agent", deep: bool = False, outcome: str = "ok", **row) -> None:
        if tool == "read_memory":
            row.setdefault("rendering", "read_page")
        self.sequence += 1
        self.at += step
        self.monkeypatch.setattr(
            call_ledger, "WRITER_STARTED_AT", datetime.fromtimestamp(self.at - since_start, tz=UTC)
        )
        call_ledger.append_row(call_ledger.build_row(
            sequence=self.sequence, prev_hash="0" * 64, request_id=f"r{self.sequence}", tool=tool,
            outcome=outcome, duration_ms=ms, total_ms=ms, client_name=client,
            arguments={"deep": True} if deep else {},
            timestamp=datetime.fromtimestamp(self.at, tz=UTC).isoformat(timespec="milliseconds"), **row,
        ))

    def calls(self, count: int, ms: float, **row) -> None:
        for _ in range(count):
            self.call(ms, **row)

    def mixed(self, count: int, ms: float, *, side: str, other: str, every: int, step: float = 60.0) -> None:
        """`count` calls of `ms` from `side`, while each `every`-th call is a fast one from `other`."""
        while count:
            theirs = (self.sequence + 1) % every == 0
            self.call(FAST if theirs else ms, implementation=other if theirs else side, step=step)
            count -= not theirs

    def block(self, *, slow: int, of: int, ms: float = SLOW, **row) -> None:
        """`of` calls with `slow` slow ones spread evenly through them."""
        for index in range(of):
            self.call(ms if index % (of // slow) == 0 and index // (of // slow) < slow else FAST, **row)


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    directory = tmp_path / "logs"
    directory.mkdir()
    (directory / "activations.jsonl").touch()  # without it the doctor warns of a source that it cannot read
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(directory))
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(directory))
    monkeypatch.delenv("EVERMATTER_DISABLE_CALL_LEDGER", raising=False)
    monkeypatch.setattr(latency_watch, "_JUDGE", None)
    monkeypatch.setattr(latency_watch, "_WATCH", latency_watch.Watch())
    monkeypatch.setattr(latency_watch, "_HOLDS", latency_watch.Watch())
    call_ledger.reset_chain_cache()
    yield Ledger(monkeypatch)
    call_ledger.reset_chain_cache()


def _release(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    monkeypatch.setattr(release_notes, "running_version", lambda: version)


def _replay(judge: latency_watch.Judge | None = None) -> latency_watch.Judge:
    judge = judge or latency_watch.Judge()
    judge.catch_up()
    return judge


def _replay_as_the_doctor() -> latency_watch.Judge:
    return latency_watch.judged(now=time.time())


def _serve() -> None:
    """One pass of the service's judge thread."""
    stop = threading.Event()
    stop.set()
    latency_watch.run_judge(stop)


def _items(judge: latency_watch.Judge) -> list[dict]:
    return [row for row in judge.verdicts() if row["open"]]


def _states(rows: list[dict], public: str = "read_page", *, deep: bool = False) -> list[tuple]:
    """The state, the slow calls and the calls of each row with this name."""
    return [(row["verdict"], row["slow"], row["calls"]) for row in rows if (row["public"], row["deep"]) == (public, deep)]


def test_met_needs_a_full_block_of_calls_that_passed(ledger, monkeypatch) -> None:
    """Failure: a command without evidence, or with a few fast calls, reads as met."""
    ledger.calls(59, FAST, implementation="core")
    judge = _replay()
    assert _states(judge.verdicts()) == [("not known yet", 0, 59)]
    assert "0 slow, 0 slow in bursts, 0 met, " in latency_watch.core_summary(judge.verdicts())

    ledger.call(SLOW, implementation="core")
    judge = _replay(judge)
    assert _states(judge.verdicts()) == [("met", 1, 60)]
    # Slow calls after the block that passed stand beside the state.
    ledger.calls(4, SLOW, step=1, implementation="core")
    judge = _replay(judge)
    assert _states(judge.verdicts()) == [("met", 1, 60)]
    summary = latency_watch.core_summary(judge.verdicts())
    assert "Slow calls in the last 14 days, all of them: read_page (5 of 64 calls)." in summary
    assert ", 1 met, " in summary

    # The evidence lasts 14 days.
    assert _states(judge.verdicts(now=ledger.at + 16 * 86_400)) == [("not known yet", 0, 0)]


def test_a_block_whose_own_p95_is_over_the_limit_does_not_read_met(ledger, monkeypatch) -> None:
    """Failure: a command with 4 to 7 slow calls of 60 reads as one that meets a limit at p95."""
    _release(monkeypatch, "1.0.0")
    ledger.block(slow=3, of=60, implementation="core")
    judge = _replay()
    assert _states(judge.verdicts()) == [("met", 3, 60)]

    _release(monkeypatch, "1.1.0")
    total = 3
    for slow in (4, 7):
        ledger.block(slow=slow, of=60, implementation="core")
        total += slow
        assert _states(_replay(judge).verdicts()) == [("just under the mark", slow, 60)]
    assert "read_page (14 of 180 calls)" in latency_watch.core_summary(judge.verdicts())

    ledger.block(slow=5, of=20, implementation="core")
    [item] = _items(_replay(judge))
    assert item["last_good_release"] == "1.0.0"


def test_a_served_name_without_calls_is_listed_beside_a_used_one(ledger) -> None:
    """Failure: a write that nobody made is missing from the list, because a read of its command was made."""
    ledger.calls(3, FAST, tool="plan_memory", rendering="query_plan_items", implementation="core")
    ledger.calls(3, FAST, tool="ask_memory", rendering="search_memory", implementation="core")
    rows = _replay().verdicts()

    assert _states(rows, "query_plan_items") == [("not known yet", 0, 3)]
    assert _states(rows, "add_plan_item") == [("not known yet", 0, 0)]
    # A deep search has a limit of its own, so it is a name of its own.
    assert _states(rows, "search_memory", deep=True) == [("not known yet", 0, 0)]
    names = [(row["command"], row["public"], row["deep"]) for row in rows]
    assert len(names) == len(set(names))


def test_not_known_yet_shows_the_slow_calls_so_far(ledger) -> None:
    """Failure: a command with few calls, all slow, looks like one that nobody measured."""
    ledger.calls(4, SLOW, step=1, implementation="core")
    judge = _replay()
    assert _states(judge.verdicts()) == [("not known yet", 4, 4)]
    assert "Not known yet, with slow calls so far: read_page (4 of 4 calls)." in latency_watch.core_summary(judge.verdicts())


def test_a_block_that_ends_for_its_age_keeps_its_counts_in_view(ledger) -> None:
    """Failure: the slow calls of a rarely used command vanish when its block turns 14 days old."""
    ledger.at = time.time() - 15.5 * 86_400
    judge = latency_watch.Judge()
    ledger.call(FAST, implementation="core")
    ledger.at += 13 * 86_400
    ledger.calls(4, SLOW, step=1, implementation="core")
    ledger.at += 1.2 * 86_400
    ledger.call(FAST, implementation="core")
    judge.catch_up(now=ledger.at - 86_400)
    # The first call is older than the 14 days that the counts cover.
    assert _states(judge.verdicts()) == [("not known yet", 4, 5)]


@pytest.mark.parametrize("implementation", ["core", "python"])
def test_a_command_that_is_slow_in_bursts_says_so(ledger, implementation: str) -> None:
    """Failure: sixty slow calls in eight minutes, day after day, read `met` or name no slow call."""
    for _ in range(5):
        ledger.calls(60, SLOW, step=8, implementation=implementation)
        ledger.at += 86_400
    judge = _replay()
    rows = judge.verdicts()

    assert (_items(judge), _states(rows)) == ([], [("slow in bursts", 60, 60)])
    summary = latency_watch.core_summary(rows)
    assert "Slow in bursts: read_page (60 of 60 calls)." in summary
    assert "Slow calls in the last 14 days, all of them: read_page (300 of 300 calls)." in summary
    assert "0 slow, 1 slow in bursts, 0 met" in summary
    check = doctor._check_latency()
    assert (check.status, "read_page (60 of 60 calls)" in check.message) == ("warn", True)

    ledger.calls(60, FAST, implementation=implementation)
    judge = _replay(judge)
    assert _states(judge.verdicts()) == [("met", 0, 60)]
    # The next burst shows while it lasts, not after its block is full.
    ledger.calls(5, SLOW, step=8, implementation=implementation)
    assert _states(_replay(judge).verdicts()) == [("slow in bursts", 5, 5)]


def test_a_command_that_held_its_bar_keeps_one_item_until_it_recovers(ledger, monkeypatch) -> None:
    """Failure: an item that never closes, or a second item for each further slow block."""
    _release(monkeypatch, "1.0.0")
    ledger.calls(180, FAST)
    judge = _replay()

    _release(monkeypatch, "1.1.0")
    spans = [
        {"name": "command.leaf", "count": 1, "ms": 1400, "fields": {"thread_cpu_us": 300_000}},
        {"name": "command.body", "count": 1, "ms": 1300},
        {"name": "read.page_parse", "count": 1, "ms": 900},
    ]
    ledger.block(slow=5, of=20, spans=spans)
    judge = _replay(judge)
    assert _states(judge.verdicts()) == [("slow", 5, 17)]
    [item] = _items(judge)
    # Confirmed at the fifth slow call, the seventeenth of its block.
    assert (item["calls"], item["slow"], item["longest_stage"]) == (17, 5, "read.page_parse")
    assert (item["work_ms"], item["waiting_ms"], item["last_good_release"]) == (300, 1200, "1.0.0")
    assert item["says"] == (
        "read_page is slow here: 5 of 17 calls took 1 s or more (served by Python, longest stage "
        "read.page_parse, average 0.3 s work and 1.2 s waiting). "
        f"Found on {item['since'][:10]}; 0 of 3 such calls counted since were slow. "
        "It last met the limit on release 1.0.0."
    )

    # A second slow block keeps the item, its date and the calls since then.
    ledger.block(slow=5, of=20)
    [again] = _items(_replay(judge))
    assert (again["since"], again["since_slow"], again["since_calls"]) == (item["since"], 5, 23)

    ledger.calls(60, FAST)
    assert _items(_replay(judge)) == []
    assert _states(judge.verdicts()) == [("met", 0, 60)]


def test_a_block_over_two_releases_names_neither_as_good(ledger, monkeypatch) -> None:
    """Failure: one call on a new release makes it the release to go back to."""
    _release(monkeypatch, "1.0.0")
    ledger.calls(59, FAST, implementation="core")
    _release(monkeypatch, "1.1.0")
    ledger.call(FAST, implementation="core")
    ledger.block(slow=5, of=20, implementation="core")

    [item] = _items(_replay())
    assert item["last_good_release"] is None
    assert item["says"].endswith("No release is known to have met the limit here.")


@pytest.mark.parametrize("phase", ["steady", "start"])
def test_only_a_full_block_with_few_slow_calls_closes_an_item(ledger, phase: str) -> None:
    """Failure: a command that people stop using, that fails at once or that has a slow burst closes its own item."""
    row = {"implementation": "core", "since_start": 60.0 if phase == "start" else 86_400.0}
    judge = latency_watch.Judge()

    def open_items() -> int:
        judge.catch_up(now=ledger.at)
        return len(_items(judge))

    ledger.at = time.time() - 60 * 86_400
    ledger.block(slow=5, of=17, **row)
    assert open_items() == 1
    # More calls than a verdict needs, and then a fortnight without any.
    ledger.calls(25, FAST, **row)
    assert open_items() == 1
    ledger.call(FAST, step=15 * 86_400, **row)
    ledger.calls(60, FAST, outcome="error", **row)
    assert open_items() == 1
    # The block goes on, so a command with few calls can still show that it recovered.
    ledger.calls(29, FAST, **row)
    assert open_items() == 1
    ledger.call(FAST, **row)
    assert open_items() == 0

    ledger.block(slow=5, of=17, **row)
    ledger.calls(20, SLOW, step=20, **row)
    ledger.calls(40, FAST, **row)
    assert open_items() == 1
    ledger.block(slow=4, of=60, **row)
    assert open_items() == 1
    ledger.block(slow=3, of=60, **row)
    assert open_items() == 0


@pytest.mark.parametrize("slow", [1, 3, 4, 6, 7])
def test_met_and_the_measured_p95_of_a_full_block_say_the_same(ledger, slow: int) -> None:
    """Failure: a block reads `met` although its own p95 is over the limit, or as if nobody had measured it."""
    ledger.block(slow=slow, of=60, implementation="core")
    p95 = sorted([SLOW] * slow + [FAST] * (60 - slow))[56]
    met = p95 < 1000

    judge = _replay()
    rows = judge.verdicts()
    assert (_items(judge), _states(rows)) == ([], [("met" if met else "just under the mark", slow, 60)])
    check = doctor._check_latency()
    listed = f"Just under the mark: read_page ({slow} of 60 calls)."
    assert (check.status, listed in check.message) == (("pass", False) if met else ("warn", True))
    assert f"{int(met)} met, {int(not met)} just under the mark, " in latency_watch.core_summary(rows)

    # Calls of the next block do not turn a full block's state into an unknown one.
    ledger.calls(5, FAST, implementation="core")
    assert _states(_replay(judge).verdicts()) == [("met" if met else "just under the mark", slow, 60)]


def test_a_block_with_a_burst_does_not_arm_an_alert(ledger) -> None:
    """Failure: three blocks that each held 20 slow calls count as a command that held its bar."""
    for _ in range(4):
        ledger.calls(20, SLOW, step=20)
        ledger.calls(40, FAST)
    ledger.block(slow=5, of=20)
    judge = _replay()
    assert (_items(judge), _states(judge.verdicts())) == ([], [("slow", 5, 17)])


@pytest.mark.parametrize("every", [6, 10, 20])
@pytest.mark.parametrize(("side", "other"), [("core", "python"), ("python", "core")])
def test_calls_from_the_other_side_neither_hide_an_item_nor_keep_it_open(ledger, side, other, every) -> None:
    """Failure: single calls from the other side restart the block, so a slow core reads `not known yet`
    after a thousand slow calls, and a repaired one never closes its item."""
    ledger.calls(180, FAST)  # so that a slow Python opens an item too
    ledger.mixed(5, SLOW, side=side, other=other, every=every, step=150)
    judge = _replay()
    [item] = _items(judge)
    assert (item["implementation"], item["slow"], item["calls"]) == (side, 5, 5)
    assert latency_watch._served_by(side) in item["says"]
    assert "met" not in {row["verdict"] for row in judge.verdicts()}

    # Repaired: only a full block of the same side closes it.
    ledger.calls(60, FAST, implementation=other)
    ledger.mixed(59, FAST, side=side, other=other, every=every)
    judge = _replay(judge)
    assert [row["implementation"] for row in _items(judge)] == [side]
    ledger.call(FAST, implementation=side)
    judge = _replay(judge)
    assert _items(judge) == []


@pytest.mark.parametrize("every", [6, 10, 20])
@pytest.mark.parametrize(("rare", "main"), [("core", "python"), ("fallback", "core"), ("python", "core")])
def test_the_slow_side_opens_an_item_when_it_serves_few_of_the_calls(ledger, rare, main, every) -> None:
    """Failure: a fast implementation passes its blocks, and the one that every sixth caller waits for shows nowhere."""
    ledger.calls(180, FAST)
    for index in range(10 * every):
        slow = index % every == 0
        ledger.call(SLOW if slow else FAST, implementation=rare if slow else main, step=120)
    judge = _replay()

    [item] = _items(judge)
    assert item["implementation"] == rare
    assert _states(judge.verdicts())[0][0] == "slow"


@pytest.mark.parametrize("side", ["core", "fallback"])
def test_an_item_of_a_core_that_is_switched_off_is_the_owners_to_close(ledger, capsys, side) -> None:
    """Failure: the switch goes back to off, and the core's item fails the doctor for good or claims to recover."""
    ledger.block(slow=5, of=17, implementation=side)
    ledger.calls(59, FAST)
    assert "close-item" not in _items(_replay())[0]["says"]
    assert main(["logs", "close-item", "read_page"]) == 1
    assert "Calls still decide about read_page." in capsys.readouterr().err

    ledger.calls(30, FAST)
    [item] = _items(_replay())
    assert (
        "It is no longer judged: the last 60 counted calls had no such call. "
        "The owner can run `evermatter logs close-item 'read_page'`." in item["says"]
    )
    assert main(["logs", "close-item", "read_page"]) == 0
    rows = _replay_as_the_doctor().verdicts()
    assert _states(rows) == [("met", 0, 60)]
    # The closing takes away the item, not the calls.
    assert "Slow calls in the last 14 days, all of them: read_page (5 of 106 calls)." in latency_watch.core_summary(rows)


def test_an_item_without_a_call_for_a_fortnight_says_so(ledger) -> None:
    """Failure: with few calls to a name, a core that is gone keeps its item until sixty calls came from Python."""
    ledger.block(slow=5, of=17, implementation="core")
    judge = _replay()
    ledger.call(FAST)
    [item] = [row for row in _replay(judge).verdicts(now=ledger.at + 15 * 86_400) if row["open"]]
    assert "It is no longer judged: no such call was counted for 14 days. " in item["says"]


def test_met_is_said_of_the_side_that_serves_most_calls(ledger) -> None:
    """Failure: the core's last good block reads `met` after a switch, or stands over the other side's burst."""
    ledger.calls(60, FAST, implementation="core")
    ledger.calls(30, FAST)
    judge = _replay()
    assert _states(judge.verdicts()) == [("not known yet", 0, 90)]
    ledger.calls(30, FAST)
    assert _states(_replay(judge).verdicts()) == [("met", 0, 60)]

    ledger.calls(5, SLOW, step=8, implementation="core")
    assert _states(_replay(judge).verdicts()) == [("slow in bursts", 5, 5)]


@pytest.mark.parametrize("step", [8, 60])
def test_a_slow_python_decides_nothing_once_the_core_serves_the_name(ledger, step) -> None:
    """Failure: the core takes over a slow command, answers fast, and the name reads slow for another fortnight."""
    ledger.calls(15, SLOW, step=step)
    ledger.calls(59, FAST, implementation="core")
    judge = _replay()
    assert _states(judge.verdicts()) == [("slow", 11, 11) if step == 60 else ("slow in bursts", 15, 15)]
    ledger.call(FAST, implementation="core")
    rows = _replay(judge).verdicts()
    assert _states(rows) == [("met", 0, 60)]
    assert "Slow calls in the last 14 days, all of them: read_page (15 of 75 calls)." in latency_watch.core_summary(rows)


def test_two_slow_sides_are_two_items_under_one_name(ledger, capsys, monkeypatch) -> None:
    """Failure: one item hides the other, in the doctor, in the bootstrap or when the owner closes one."""
    ledger.block(slow=5, of=17, implementation="core")
    ledger.block(slow=5, of=17, implementation="fallback")
    ledger.calls(60, FAST, implementation="fallback", outcome="refused")  # fails at once, so it is not counted
    judge = _replay()
    assert {item["implementation"] for item in _items(judge)} == {"core", "fallback"}
    assert "1 slow, " in latency_watch.core_summary(judge.verdicts())
    monkeypatch.setattr(latency_watch, "_JUDGE", judge)
    [told] = latency_watch.bootstrap_block("agent")
    assert (told["others"], told["also_slow"]) == (1, ["read_page, fallback"])

    ledger.calls(43, FAST, implementation="fallback")
    assert main(["logs", "close-item", "read_page"]) == 0
    said = capsys.readouterr().out
    assert said.startswith("Closed the item of read_page.") and "after the core refused" in said
    assert [item["implementation"] for item in _items(_replay_as_the_doctor())] == ["fallback"]


def test_a_refused_call_waits_for_the_core_too(ledger) -> None:
    """Failure: a call that the core held and then refused reads as fast, for its row starts after the refusal."""
    spans = [{"name": "door.pass.slots", "count": 1, "ms": 300}]
    ledger.calls(15, 900, implementation="fallback", spans=spans)
    [item] = _items(_replay())
    assert (item["implementation"], item["slow"]) == ("fallback", 11)


def test_many_refusals_show_even_when_each_call_is_fast(ledger) -> None:
    """Failure: the core refuses every sixth call, and nothing says so because Python answers in time."""
    for index in range(72):
        ledger.call(FAST, implementation="fallback" if index % 6 == 0 else "core")
    rows = _replay().verdicts()
    assert _states(rows) == [("met", 0, 60)]
    assert "Refused by the core in the last 14 days: read_page (12 of 72 calls)." in latency_watch.core_summary(rows)


def test_python_that_never_held_the_bar_reads_slow_and_opens_nothing(ledger) -> None:
    """Failure: every new installation starts with an alarm, or its slow command is not named."""
    ledger.calls(60, SLOW)
    judge = _replay()

    assert _items(judge) == []
    [(verdict, _, _)] = _states(judge.verdicts())
    assert verdict == "slow"
    check = doctor._check_latency()
    # Two blocks are not three: the text does not say that it was never fast.
    assert (
        check.status, "has not met the limit in 3 full blocks yet: read_page (11 of 11 calls)" in check.message
    ) == ("warn", True)


def test_a_restart_continues_the_block_and_reads_only_newer_rows(ledger, tmp_path: Path, monkeypatch) -> None:
    """Failure: a start counts old rows again, or reads the whole ledger to find where it was."""
    state = tmp_path / "judge.json"
    ledger.block(slow=4, of=10, implementation="core")
    before = _replay()
    before.save(state)
    assert _items(before) == []

    ledger.call(SLOW, implementation="core")
    read: list[float] = []
    judged_call = latency_watch._judged_call
    monkeypatch.setattr(
        latency_watch, "_judged_call", lambda row, *rest: read.append(row["sequence"]) or judged_call(row, *rest)
    )
    after = _replay(latency_watch.Judge.load(state))

    assert read == [11]
    [item] = _items(after)
    assert (item["calls"], item["slow"]) == (11, 5)


def test_an_armed_alert_outlives_the_rows_that_armed_it(ledger, tmp_path: Path) -> None:
    """Failure: after a quiet fortnight a restart forgets that the command held its bar, and stays silent."""
    state = tmp_path / "judge.json"
    ledger.at = time.time() - 30 * 86_400
    ledger.calls(180, FAST)
    before = latency_watch.Judge()
    before.catch_up(now=ledger.at)
    before.save(state)

    ledger.at = time.time() - 86_400
    ledger.block(slow=5, of=20)

    assert len(_items(_replay(latency_watch.Judge.load(state)))) == 1
    assert _items(_replay()) == []  # the ledger's last fortnight alone cannot arm it


@pytest.mark.parametrize("fault", ["missing", "unreadable", "older"])
def test_the_doctor_says_what_a_lost_state_took_with_it(ledger, fault) -> None:
    """Failure: old items and armed alerts vanish with the file, and the doctor reads as if all were well."""
    state = call_ledger.ledger_dir() / latency_watch.JUDGE_STATE_FILENAME
    ledger.at = time.time() - 40 * 86_400
    ledger.block(slow=5, of=17, implementation="core")
    judge = latency_watch.Judge()
    judge.catch_up(now=ledger.at)
    judge.save(state)
    ledger.at += 86_400
    ledger.call(FAST, tool="transfer_artifact", rendering="upload_files")  # no call that a judge counts
    ledger.at = time.time() - 86_400
    ledger.calls(60, FAST, implementation="core", tool="ask_memory", rendering="search_memory")
    assert doctor._check_latency().status == "fail"

    if fault == "missing":
        state.unlink()
    else:
        state.write_text("{" if fault == "unreadable" else '{"version": 1, "sequence": 9}')
    said = {"missing": "was missing", "unreadable": "could not be read", "older": "was of another version"}[fault]
    check = doctor._check_latency()
    if fault == "missing":  # nothing shows the doctor that there ever was a file
        assert (check.status, "No service judges calls here" in check.message) == ("pass", True)
    else:
        assert (check.status, f"state file {said}, so this check reads only" in check.message) == ("warn", True)
    # The service finds out at its first pass and stores it, and the doctor repeats that.
    _serve()
    for _ in range(2):
        check = doctor._check_latency()
        assert (check.status, f"state file {said}, so the judge began again on" in check.message) == ("warn", True)
        assert "Older items are gone" in check.message
        assert "Whether the call ledger was off before that day is no longer known." in check.message
    # It says so for as long as the evidence of the time before could have lasted.
    judge = latency_watch.judged(now=time.time())
    assert judge.restarted(time.time() + 15 * 86_400) is None


def test_a_first_start_and_a_complete_replay_lose_nothing(ledger, monkeypatch) -> None:
    """Failure: every upgrade to the first release with a judge says that its state was lost."""
    build_row = call_ledger.build_row
    with monkeypatch.context() as patch:
        patch.setattr(call_ledger, "build_row", lambda **row: {
            key: value for key, value in build_row(**row).items() if key != "implementation"
        })
        ledger.at = time.time() - 40 * 86_400
        ledger.calls(3, FAST)  # rows from before the judge
    ledger.at = time.time() - 86_400
    ledger.calls(3, FAST)
    _serve()
    judge = latency_watch.judged(now=time.time())
    assert (judge.restarted(time.time()), judge.coverage(time.time())) == (None, None)


@pytest.mark.parametrize("older", [
    {"transport": "stdio"}, {"tool": "transfer_artifact", "rendering": "upload_files"},
])
def test_an_installation_without_a_service_never_lost_a_state(ledger, older) -> None:
    """Failure: where only stdio servers run, every doctor run warns of a lost file that never existed."""
    ledger.at = time.time() - 20 * 86_400
    ledger.calls(3, FAST, **older)
    ledger.at = time.time() - 86_400
    ledger.calls(3, FAST, transport="stdio")
    for _ in range(2):
        check = doctor._check_latency()
        assert (check.status, "No service judges calls here" in check.message) == ("pass", True)
        assert "state file" not in check.message
    # Nor did the first service that starts here.
    _serve()
    check = doctor._check_latency()
    assert (check.status, "No service judges" in check.message, "state file" in check.message) == ("pass", False, False)


def test_a_state_file_deleted_beside_a_running_service_is_written_again(ledger) -> None:
    """Failure: the doctor says that no service judges calls here, until someone makes the next call."""
    state = call_ledger.ledger_dir() / latency_watch.JUDGE_STATE_FILENAME
    ledger.block(slow=5, of=17, implementation="core")

    class DeletedAfterTheFirstPass(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            if self.is_set():
                return True
            state.unlink()
            self.set()
            return False

    latency_watch.run_judge(DeletedAfterTheFirstPass())
    message = doctor._check_latency().message
    assert "read_page is slow here" in message and "No service judges calls here" not in message


def test_a_judge_that_was_away_for_long_counts_every_row_since(ledger, tmp_path: Path) -> None:
    """Failure: a service that was off for a month skips the calls that no pass had read, and an item with them."""
    ledger.at = time.time() - 40 * 86_400
    ledger.call(FAST, implementation="core")
    judge = latency_watch.Judge()
    judge.catch_up(now=ledger.at)
    ledger.block(slow=5, of=17, implementation="core")
    [item] = _items(_replay(judge))
    assert (item["slow"], item["calls"]) == (5, 14)


def test_commands_that_share_a_name_are_judged_apart(ledger) -> None:
    """Failure: a fast read hides a slow write, or a deep search's own limit hides an ordinary one."""
    for index in range(60):
        slow = 3000 if index % 4 == 0 else FAST
        # A write and a read of one internal command.
        ledger.call(slow, tool="plan_memory", rendering="add_plan_item", implementation="core")
        ledger.call(FAST, tool="plan_memory", rendering="query_plan_items", implementation="core")
        # One public name: an ordinary and a deep search, and another command that serves it.
        ledger.call(slow, tool="ask_memory", rendering="search_memory", implementation="core")
        ledger.call(slow, tool="ask_memory", rendering="search_memory", implementation="core", deep=True)
        ledger.call(FAST, tool="read_memory", rendering="search_memory", implementation="core")
    judge = _replay()

    assert {(item["command"], item["public"], item["deep"]) for item in _items(judge)} == {
        ("plan_memory", "add_plan_item", False),
        ("ask_memory", "search_memory", False),
    }
    rows = judge.verdicts()
    assert _states(rows, "query_plan_items") == [("met", 0, 60)]
    assert _states(rows, "search_memory", deep=True) == [("met", 0, 60)]
    assert ("met", 0, 60) in _states(rows, "search_memory")  # the read that another command serves


def test_the_item_of_refused_calls_closes_once_the_core_refuses_no_more(ledger) -> None:
    """Failure: a slow Python fallback is blamed on the core; or its item stays for ever after the refusals are fixed."""
    for index in range(70):
        ledger.call(FAST, implementation="core")
        ledger.call(SLOW if index % 4 == 0 else FAST, implementation="fallback")
    judge = _replay()

    [item] = _items(judge)
    assert item["implementation"] == "fallback"
    assert "served by Python after the core refused" in item["says"]
    # A full passed block of the core's own calls had refusals during it, and Python's calls say nothing of them.
    ledger.calls(60, FAST)
    ledger.calls(50, FAST, implementation="core")  # fills the block that saw refusals
    ledger.calls(59, FAST, implementation="core")
    assert len(_items(_replay(judge))) == 1
    ledger.call(FAST, implementation="core")
    assert _items(_replay(judge)) == []
    assert _states(judge.verdicts()) == [("met", 0, 60)]


def test_the_owner_closes_the_item_of_a_name_that_is_no_longer_served(ledger, monkeypatch, capsys) -> None:
    """Failure: a renamed command's item fails the doctor for good; or an item that its calls still decide is waved away."""
    ledger.block(slow=5, of=17, implementation="core", rendering="read_old_page")
    ledger.block(slow=5, of=17, implementation="core", tool="ask_memory", rendering="search_memory", ms=3000)
    judge = _replay()
    [renamed, served] = _items(judge)
    assert "It is no longer judged: no call can come under this name any more. " in renamed["says"]
    assert "The owner can run `evermatter logs close-item 'read_old_page (read_memory)'`." in renamed["says"]
    assert "close-item" not in served["says"]
    # Nor does it leave the list when the whole command leaves the class.
    with monkeypatch.context() as patch:
        patch.setattr(latency_watch, "sub_second_commands", lambda: frozenset({"ask_memory"}))
        assert [item["public"] for item in _items(judge)] == ["read_old_page", "search_memory"]

    assert main(["logs", "close-item", "search_memory"]) == 1
    assert "Calls still decide about search_memory." in capsys.readouterr().err
    assert main(["logs", "close-item", "read_older_page"]) == 1
    assert "Open items: read_old_page (read_memory), search_memory." in capsys.readouterr().err
    assert main(["logs", "close-item", "read_old_page (read_memory)"]) == 0

    # The doctor's view and the running service both drop it, and a restart keeps it dropped.
    message = doctor._check_latency().message
    assert "read_old_page (read_memory) is slow" not in message
    assert "with slow calls so far: read_old_page (read_memory) (5 of 17 calls)" in message
    monkeypatch.setattr(latency_watch.Judge, "load", classmethod(lambda cls, path: judge))
    _serve()
    assert [item["public"] for item in latency_watch.open_items()] == ["search_memory"]
    monkeypatch.undo()


@pytest.mark.parametrize("reader", ["doctor", "service"])
def test_a_miss_after_a_closing_opens_a_new_item(ledger, monkeypatch, reader) -> None:
    """Failure: each replay joins the new slow calls to the item that the owner closed, and drops them with it."""
    transport = {"transport": "stdio"} if reader == "doctor" else {}
    ledger.block(slow=5, of=17, implementation="core", **transport)
    ledger.calls(60, FAST, **transport)
    if reader == "service":
        _serve()
    closed_at = ledger.at + 60
    with monkeypatch.context() as then:
        then.setattr(time, "time", lambda: closed_at)
        assert latency_watch.close_item("read_page")[0]
    assert _items(_replay_as_the_doctor()) == []

    ledger.at = closed_at + 86_400
    ledger.block(slow=20, of=20, implementation="core", **transport)
    if reader == "service":
        _serve()
    [item] = _items(_replay_as_the_doctor())
    assert item["since"] > datetime.fromtimestamp(closed_at + 86_400, tz=UTC).isoformat()
    assert (item["slow"], item["calls"], item["since_calls"]) == (11, 15, 9)
    # Also when the service lost its state, and reads all of these calls again.
    [replayed] = _items(_replay())
    assert replayed["since"] == item["since"]


def test_every_name_has_its_own_line_and_its_own_close_item_target(ledger) -> None:
    """Failure: two commands share a public name, so one is missing from the lists, or `close-item` takes both."""
    state = call_ledger.ledger_dir() / latency_watch.JUDGE_STATE_FILENAME
    names = [latency_watch._name_key(row) for row in latency_watch.Judge().verdicts()]

    def slow_everywhere(implementation: str, days_ago: int) -> latency_watch.Judge:
        judge, start = latency_watch.Judge(), time.time() - days_ago * 86_400
        for name in names:
            for index in range(11):
                judge._count(latency_watch._Call(
                    start + 60 * index, *name, implementation, None, False, 9000, True
                ))
        return judge

    # The lists of the doctor: Python has not passed three blocks, so no name has an item.
    summary = latency_watch.core_summary(slow_everywhere("python", 1).verdicts())
    without_item, all_slow = summary.split(". Slow calls in the last 14 days, all of them: ")
    listed = [without_item.partition(": ")[2].split(", "), all_slow.partition(". ")[0].split(", ")]

    # The items, and the name by which the owner closes each of them.
    slow_everywhere("core", 20).save(state)
    items = _items(_replay_as_the_doctor())
    labels = [latency_watch._label(item) for item in items]
    assert [item["says"].partition(" is slow here")[0] for item in items if item["public"] != "chat start arrival"
            ] == [label for label in labels if label != "chat start arrival"]
    # The mark on prompts opens no item yet.
    assert len(set(labels)) == len(labels) == len(names) - 1 and "prompt arrival" not in labels
    # The marks on what the hook saw have sentences of their own.
    called = {f"{label} (11 of 11 calls)" for label in labels if label != "chat start arrival"}
    assert [set(entries) for entries in listed] == [called] * 2
    assert len(called) == len(names) - 2
    mark = "must arrive before the hook gives up in at least 95% of the cases"
    assert f"at the start of a chat {mark}: missed; 0 of 11 known ones arrived" in summary
    assert f"at a prompt {mark}: missed, which opens no item yet; 0 of 11 known ones arrived" in summary
    message = doctor._check_latency().message
    for closed, label in enumerate(labels, start=1):
        assert f"`evermatter logs close-item '{label}'`" in message
        assert latency_watch.close_item(label)[0]
        assert sum(row["open"] for row in _replay_as_the_doctor().called()) == len(labels) - closed


def test_two_commands_with_one_public_name_are_told_apart(ledger, capsys) -> None:
    """Failure: a write that is slow on every call stands behind another command with the same public name."""
    ledger.calls(60, SLOW, tool="edit_memory", rendering="edit_note", implementation="core")
    ledger.block(slow=5, of=17, tool="observe_memory", rendering="edit_note", implementation="core")
    _serve()

    message = doctor._check_latency().message
    assert "edit_note (edit_memory) is slow here: 11 of 11 calls" in message
    assert "edit_note (observe_memory) is slow here: 5 of 13 calls" in message
    assert (
        "all of them: edit_note (edit_memory) (60 of 60 calls), edit_note (observe_memory) (5 of 17 calls)." in message
    )
    [told] = latency_watch.bootstrap_block("agent")
    assert (told["command"], told["also_slow"]) == ("edit_note (edit_memory)", ["edit_note (observe_memory)"])
    assert latency_watch.core_line([told], "") == "slow: edit_memory +1; section=diagnostics_reading"
    assert main(["logs", "close-item", "edit_note"]) == 1
    assert "Open items: edit_note (edit_memory), edit_note (observe_memory)." in capsys.readouterr().err


def test_a_burst_opens_nothing_and_names_no_good_release(ledger, monkeypatch) -> None:
    """Failure: one bad minute alarms; or the release of that minute is named as the one to return to."""
    _release(monkeypatch, "1.0.0")
    ledger.calls(180, FAST)
    _release(monkeypatch, "1.1.0")
    ledger.calls(20, SLOW, step=20)
    ledger.calls(40, FAST)
    judge = _replay()
    assert (_items(judge), _states(judge.verdicts())) == ([], [("slow in bursts", 20, 60)])

    _release(monkeypatch, "1.2.0")
    ledger.block(slow=5, of=20)
    [item] = _items(_replay(judge))
    assert item["last_good_release"] == "1.0.0"


def test_without_the_ledger_only_open_items_are_known(ledger, monkeypatch) -> None:
    """Failure: a ledger that is off reads as zero slow calls, or closes an item."""
    ledger.calls(60, FAST, implementation="core")
    ledger.block(slow=5, of=20, implementation="core", tool="ask_memory", rendering="search_memory", ms=3000)
    judge = _replay()

    monkeypatch.setenv("EVERMATTER_DISABLE_CALL_LEDGER", "1")
    rows = judge.verdicts()
    assert _states(rows) == [("not known yet", None, None)]
    assert _states(rows, "search_memory") == [("slow", 5, 17)]
    assert latency_watch.core_summary(rows).startswith("The call ledger is off, so no new call is judged. search_memory is slow")


def test_calls_that_nobody_counts_do_not_read_as_no_calls(ledger, monkeypatch, capsys) -> None:
    """Failure: the ledger is off for a fortnight, so the owner can close the item of a command that is still slow."""
    off, state = "EVERMATTER_DISABLE_CALL_LEDGER", call_ledger.ledger_dir() / latency_watch.JUDGE_STATE_FILENAME
    ledger.at = time.time() - 16 * 86_400
    ledger.calls(11, SLOW, implementation="core")
    ledger.block(slow=5, of=17, implementation="core", rendering="read_old_page")
    judge = latency_watch.Judge()
    judge.serve(now=ledger.at)
    with monkeypatch.context() as service:
        service.setenv(off, "1")
        judge.serve(now=ledger.at + 3600)
    judge.save(state)

    # The doctor and the command line run without the service's setting, and still know of it.
    rows = _replay_as_the_doctor().verdicts()
    [served, gone] = [row for row in rows if row["open"]]
    assert served["says"].endswith("The call ledger is off, so new calls are not counted.")
    assert "no such call was counted since." in served["says"] and served["unjudged"] is None
    assert _states(rows, "search_memory") == [("not known yet", None, None)]
    assert main(["logs", "close-item", "read_page"]) == 1
    assert capsys.readouterr().err.startswith("The call ledger is off, so nothing shows whether read_page still gets")
    assert gone["unjudged"] == "no call can come under this name any more"
    assert main(["logs", "close-item", "read_old_page (read_memory)"]) == 0

    # On again: the fortnight without a call begins only now.
    judge.serve(now=time.time() - 3 * 86_400)
    judge.save(state)
    message = doctor._check_latency().message
    since = datetime.fromtimestamp(time.time() - 3 * 86_400, tz=UTC).date()
    assert f"Calls up to {since} can be missing from these counts" in message
    assert main(["logs", "close-item", "read_page"]) == 1
    assert "Calls still decide about read_page." in capsys.readouterr().err
    later = time.time() + 12 * 86_400
    assert judge.coverage(later) is None
    assert judge.called(now=later)[0]["unjudged"] == "no such call was counted for 14 days"


def test_a_reader_with_its_own_ledger_off_repeats_what_the_service_counts(ledger, monkeypatch, capsys) -> None:
    """Failure: the doctor runs with another environment, and says that the service counts no call."""
    ledger.block(slow=5, of=17, implementation="core")
    ledger.calls(60, FAST)
    ledger.block(slow=20, of=20, tool="ask_memory", rendering="search_memory", ms=3000)
    _serve()
    same = doctor._check_latency()
    monkeypatch.setenv("EVERMATTER_DISABLE_CALL_LEDGER", "1")

    assert doctor._check_latency().message == same.message
    assert "search_memory (11 of 11 calls)" in same.message
    assert main(["logs", "close-item", "read_page"]) == 0


def test_a_failed_ledger_write_is_no_proof_that_no_call_came(ledger) -> None:
    """Failure: a full disk stops the ledger, and a fortnight later the command seems to have no callers."""
    ledger.at = time.time() - 16 * 86_400
    ledger.block(slow=5, of=17, implementation="core")
    judge = latency_watch.Judge()
    judge.serve(now=ledger.at)
    judge.save(call_ledger.ledger_dir() / latency_watch.JUDGE_STATE_FILENAME)
    assert judge.called()[0]["unjudged"] == "no such call was counted for 14 days"

    call_ledger.note_lost_row()
    assert judge.called()[0]["unjudged"] is None
    assert "can be missing from these counts" in doctor._check_latency().message


def test_evidence_without_an_item_ages_out_over_an_uncounted_time_too(ledger) -> None:
    """Failure: a write to the ledger fails now and then, and a command reads slow for a miss of last month."""
    ledger.at = time.time() - 16 * 86_400
    ledger.block(slow=5, of=17)
    judge = latency_watch.Judge()
    judge.serve(now=ledger.at)
    assert _states(judge.verdicts(now=ledger.at)) == [("slow", 5, 13)]

    call_ledger.note_lost_row()
    assert _states(judge.verdicts()) == [("not known yet", 0, 0)]


def test_a_block_over_an_uncounted_time_does_not_end_the_refusals(ledger, monkeypatch) -> None:
    """Failure: the core refused calls while the ledger was off, and the block around that time says it refused none."""
    ledger.block(slow=5, of=20, implementation="fallback")
    ledger.calls(30, FAST, implementation="core")
    judge = latency_watch.Judge()
    judge.serve(now=ledger.at)
    with monkeypatch.context() as service:
        service.setenv("EVERMATTER_DISABLE_CALL_LEDGER", "1")
        judge.serve(now=ledger.at + 60)
    judge.serve(now=ledger.at + 3600)
    ledger.at += 3600

    ledger.calls(30, FAST, implementation="core")
    judge.serve(now=ledger.at)
    assert [item["implementation"] for item in _items(judge)] == ["fallback"]
    ledger.calls(60, FAST, implementation="core")
    judge.serve(now=ledger.at)
    assert _items(judge) == []


def test_calls_just_after_a_start_are_judged_apart(ledger) -> None:
    """Failure: slow cold starts are averaged away by warm calls, or a warm block closes their item."""
    for index in range(20):
        ledger.call(SLOW if index % 4 == 0 else FAST, implementation="core", since_start=60)
        ledger.call(FAST, implementation="core")
    ledger.calls(60, FAST, implementation="core")
    judge = _replay()

    [item] = _items(judge)
    assert item["says"].startswith("read_page is slow here just after a start: 5 of 17 calls")


def test_probes_and_slower_classes_are_left_out(ledger, monkeypatch) -> None:
    """Failure: the service's own probe, or a command that may take minutes, opens an item."""
    ledger.calls(20, SLOW, tool="adopt_vault", implementation="core")
    ledger.calls(20, SLOW, client=CANARY_CLIENT_NAME, implementation="core")
    # Content-private logging hides the probe's name, so the row itself has to say it was one.
    monkeypatch.setenv("EVERMATTER_HOSTED_CELL", "1")
    ledger.calls(20, SLOW, client=CANARY_CLIENT_NAME, implementation="core")

    assert _replay().names == {}


def test_rows_that_a_rotation_moved_are_counted_once(ledger, monkeypatch) -> None:
    """Failure: a rotation, between two passes or during one, drops rows from the block or counts them twice."""
    def rotate() -> None:
        call_ledger._rotate_if_needed(call_ledger.ledger_path(), rotate_bytes=4000, keep_rows=2)

    judge = latency_watch.Judge()
    for _ in range(2):
        ledger.calls(15, FAST, implementation="core")
        rotate()
        judge.catch_up()

    ledger.calls(15, FAST, implementation="core")
    listed = latency_watch.archive_generations_newest_first

    def rotate_then_list(directory):
        rotate()  # the pass has read the live file and has not yet listed the archives
        return listed(directory)

    monkeypatch.setattr(latency_watch, "archive_generations_newest_first", rotate_then_list)
    judge.sequence = 0  # read back through the archives, past the rows the rotation has just moved
    judge.names.clear()
    judge.catch_up()

    assert len(list(call_ledger.archive_dir().glob("*.jsonl"))) == 3
    [name] = judge.names.values()
    assert name["sides"]["core"]["blocks"]["steady"]["calls"] == 45


def test_the_doctor_fails_the_check_without_refusing_an_upgrade(ledger) -> None:
    """Failure: an open item stops the upgrade preflight, so the release that fixes it cannot start."""
    ledger.block(slow=5, of=20, implementation="core")

    check = doctor._check_latency()

    assert check.status == "fail"
    assert "read_page is slow here: 5 of 17 calls" in check.message
    assert "a full block of 60 calls with at most 3 slow ones" in check.remediation
    report = doctor.DoctorReport(profile="personal", checks=[check])
    assert report.success
    assert "(does not block an upgrade or restart)" in doctor.render_human(report)
    assert report.as_dict()["checks"][0]["blocks_start"] is False
    # The doctor reads the service's state and never writes it.
    assert not (call_ledger.ledger_dir() / latency_watch.JUDGE_STATE_FILENAME).exists()


def test_a_client_that_starts_while_items_are_open_is_told(ledger, vault: Path, monkeypatch) -> None:
    """Failure: the item exists and no agent ever hears of it."""
    monkeypatch.setattr(command_surface, "mcp_caller_identity", lambda: {"client_name": "another"})
    ledger.block(slow=5, of=20, implementation="core")
    ledger.block(slow=5, of=20, tool="review_memory", rendering="inspect_memory", implementation="core")
    ledger.block(slow=5, of=20, tool="schema_memory", rendering="inspect_memory", implementation="core")
    _serve()

    core = commands.op_bootstrap(vault)["latency"]
    (item,) = commands.op_bootstrap(vault, section="diagnostics_reading")["latency"]
    full = commands.op_bootstrap(vault, profile="diagnostics")["latency"]

    assert core == "slow: read_page +2; section=diagnostics_reading"
    behind_a_door = {"command": "inspect_memory (review_memory)", "deep": False, "says": "", "others": 0}
    assert latency_watch.core_line([behind_a_door], "") == "slow: review_memory; section=diagnostics_reading"
    assert item["says"].startswith("read_page is slow here: 5 of 17 calls took 1 s or more (served by the core")
    assert (item["others"], item["also_slow"]) == (
        2, ["inspect_memory (review_memory)", "inspect_memory (schema_memory)"],
    )
    assert [(row["command"], row["slow"], row["calls"]) for row in full] == [
        ("read_page", 5, 17), ("inspect_memory (review_memory)", 5, 17), ("inspect_memory (schema_memory)", 5, 17),
    ]
    assert (call_ledger.ledger_dir() / latency_watch.JUDGE_STATE_FILENAME).exists()


def test_the_serving_runtime_runs_the_judge_and_can_stop_it(ledger, tmp_path: Path, monkeypatch) -> None:
    """Failure: no thread in production, or a shutdown that waits out the judge's pause."""
    activation = server_runtime.LocalRuntimeActivation(tmp_path)
    activation.serves_upload_sessions = True
    start = activation._start_component
    monkeypatch.setattr(
        activation, "_start_component",
        lambda label, starter: start(label, starter) if label == "latency judge" else None,
    )
    for name in ("_wait_for_recall_seed", "_wait_for_required_admission", "_downgrade_recall_runtime"):
        monkeypatch.setattr(activation, name, lambda: None)

    activation._activate()
    assert activation.latency_judge is not None and activation.latency_judge.is_alive()

    activation._shutdown.set()
    activation._join_native_workers()
    assert not activation.latency_judge.is_alive()


# --- the fetches of the retrieve hook ---------------------------------------------------------------------


def _fetch(ledger: Ledger, number: int, *told: dict, kind: str = "start", ms: float = FAST, **row) -> None:
    """One recall over REST as the hook makes it, with what it tells of earlier ones."""
    ledger.call(ms, tool="activate_context", rendering="recall_context", transport="rest", hook_fetch={
        "for": kind, "id": f"{number:016x}", **({"told": list(told)} if told else {})}, **row)


def _end(number: int, outcome: str = "arrived", *, kind: str = "start", ago_s: int = 60) -> dict:
    return {"for": kind, "id": f"{number:016x}", "outcome": outcome, "ms": 400, "ago_s": ago_s}


def _chats(ledger: Ledger, count: int, *, first: int = 1, missed=(), untold=(), kind: str = "start", **row) -> None:
    """`count` chats that start one after the other, or prompts. Each but the first tells the end of the one before it."""
    for number in range(first, first + count):
        before, told = number - 1, []
        if before and before not in untold:
            told = [_end(before, "gave_up" if before in missed else "arrived", kind=kind)]
        _fetch(ledger, number, *told, kind=kind, **row)


def _arrival(judge: latency_watch.Judge, name: str = "chat start arrival") -> dict:
    [row] = [row for row in judge.verdicts() if row["public"] == name]
    return row


@pytest.mark.parametrize(("kind", "arrival", "served", "when"), [
    ("start", "chat start arrival", "chat start fetch", "at the start of a chat"),
    ("prompt", "prompt arrival", "prompt fetch", "at a prompt"),
])
@pytest.mark.parametrize(("missed", "verdict", "line", "service"), [
    ((), "met", "met; 60 of 60 known ones arrived in the last 14 days, and the end of 1 more is unknown.", "met"),
    ((10, 30, 50), "met", "met; 57 of 60 known ones", "met"),
    ((10, 20, 30, 50), "just under the mark", "just under the mark; 56 of 60 known ones", "late at the hook"),
    ((1, 5, 9, 13, 17), "slow", "missed", "late at the hook"),
])
def test_the_mark_is_95_of_100_fetches_that_the_hook_saw_arrive(
    ledger, kind, arrival, served, when, missed, verdict, line, service
) -> None:
    """Failure: a fetch that the service answered in time for its own limit reads `met`, although the hook had given up."""
    _chats(ledger, 61, missed=missed, kind=kind)
    judge = _replay()

    row = _arrival(judge, arrival)
    assert (row["verdict"], row["recent_slow"], row["recent_calls"], row["not_told_yet"]) == (
        verdict, len(missed), 60, 1)
    said, check = f"The context {when} must arrive before the hook gives up in at least 95% of the cases: {line}", doctor._check_latency()
    assert said in latency_watch.core_summary(judge.verdicts()) and said in check.message
    assert check.status == ("pass" if verdict == "met" else "warn")
    # The time in the service has a name of its own. All of these were fast there, and that alone is not `met`.
    assert _states(judge.verdicts(), served) == [(service, 0, 60)]


@pytest.mark.parametrize("outcome", ["gave_up", "failed", "no_context", "paused"])
def test_a_prompt_without_its_context_counts_against_the_mark_whatever_the_reason(ledger, outcome) -> None:
    """Failure: 6 of 60 prompts got nothing, and the mark reads `met` with 57 of 60."""
    for number in range(1, 62):
        ends = [_end(number - 1, "arrived" if number % 10 else outcome, kind="prompt")] if number > 1 else []
        _fetch(ledger, number, *ends, kind="prompt")
    row = _arrival(_replay(), "prompt arrival")
    assert (row["verdict"], row["recent_slow"], row["recent_calls"]) == ("just under the mark", 6, 60)
    assert "54 of 60 known ones arrived" in latency_watch.core_summary(_replay().verdicts())


def test_prompts_that_got_no_context_show_and_open_no_item(ledger) -> None:
    """Failure: the engine answers prompts inside its own limit and after the hook gave up, and the check reads well."""
    _chats(ledger, 241, kind="prompt", implementation="core", missed=range(181, 241, 4), ms=850)
    judge = _replay()

    assert (_items(judge), _arrival(judge, "prompt arrival")["verdict"]) == ([], "slow")
    summary = latency_watch.core_summary(judge.verdicts())
    assert "of the cases: missed, which opens no item yet; 225 of 240 known ones arrived" in summary
    assert "0 met, 0 just under the mark, 1 late at the hook" in summary
    assert _arrival(judge)["verdict"] == "not known yet", "prompts say nothing of the start of a chat"


def test_a_mark_that_holds_again_stands_beside_the_share_of_the_fortnight(ledger) -> None:
    """Failure: one good block reads `met` beside a share that is still under 95 of 100."""
    _chats(ledger, 121, missed=range(1, 61, 4))
    judge = _replay()
    assert _arrival(judge)["verdict"] == "recovering"
    assert "of the cases: recovering; 105 of 120 known ones arrived" in latency_watch.core_summary(judge.verdicts())
    assert _states(judge.verdicts(), "chat start fetch") == [("recovering", 0, 60)]
    assert doctor._check_latency().status == "pass"

    _chats(ledger, 180, first=122)
    assert (_arrival(_replay(judge))["verdict"], _states(judge.verdicts(), "chat start fetch")) == ("met", [("met", 0, 60)])


@pytest.mark.parametrize(("untold", "verdict"), [((10, 20), "met"), ((10, 20, 30), "not known yet")])
def test_a_fetch_that_nobody_told_of_stays_unknown_and_never_arrived(ledger, untold, verdict) -> None:
    """Failure: a hook that was killed, or one that an older release wrote, counts as one that was in time."""
    _chats(ledger, 60, untold=untold)
    row = _arrival(_replay())
    assert (row["verdict"], row["recent_calls"], row["not_told_yet"]) == ("not known yet", 59 - len(untold), 1 + len(untold))

    # Word of them can come for a day. After two, nobody waits for it.
    ledger.at += 2 * 86_400
    _fetch(ledger, 99, kind="prompt")
    judge = _replay()
    row = _arrival(judge)
    assert (row["verdict"], row["recent_slow"], row["recent_unknown"], row["not_told_yet"]) == (
        verdict, 0, 1 + len(untold), 0)
    known = 59 - len(untold)
    assert (f"{known} of {known} known ones arrived in the last 14 days, and the end of {1 + len(untold)} more is unknown."
            in latency_watch.core_summary(judge.verdicts()))


def test_without_a_word_from_any_hook_the_mark_is_not_known(ledger) -> None:
    """Failure: hooks of an older release, whose rows name no fetch, read as chats that all got their context."""
    for _ in range(60):
        ledger.call(FAST, tool="activate_context", rendering="recall_context", transport="rest", hook_fetch={"for": "unknown"})
    judge = _replay()

    assert (_arrival(judge)["verdict"], _arrival(judge)["recent_calls"]) == ("not known yet", 0)
    assert "not known yet; no end of such a fetch is known in the last 14 days." in latency_watch.core_summary(judge.verdicts())


def test_late_context_at_the_start_of_chats_opens_an_item_that_closes_when_it_arrives_again(ledger, capsys) -> None:
    """Failure: chats start without their context for days, and nobody hears of it."""
    late = (185, 188, 191, 194, 197)
    _chats(ledger, 198, missed=late)
    judge = _replay()
    [item] = _items(judge)
    assert item["says"].startswith(
        "The context at the start of a chat is missing here: 5 of 17 times it did not arrive before the hook gave up "
        "(served by Python)."
    )
    assert (item["command"], item["public"], item["longest_stage"]) == ("activate_context", "chat start arrival", None)
    message = doctor._check_latency().message
    assert (doctor._check_latency().status, item["says"] in message) == ("fail", True)

    # Prompts that all get theirs say nothing of the start of a chat.
    for number in range(500, 560):
        _fetch(ledger, number, _end(number - 1, kind="prompt"), kind="prompt")
    assert len(_items(_replay(judge))) == 1
    _chats(ledger, 60, first=199, missed=())
    assert _items(_replay(judge)) == []


def test_a_fetch_that_reached_no_service_counts_and_each_end_counts_once(ledger, tmp_path: Path) -> None:
    """Failure: a service that is down leaves no row, so its chats are missing; or an end told twice counts twice."""
    state = tmp_path / "judge.json"
    _fetch(ledger, 7, _end(1, "failed", ago_s=300), _end(2, "failed"), kind="prompt")
    # The hook gave up and told so before the service had finished with the fetch and written its row.
    _fetch(ledger, 8, _end(3, "gave_up"), kind="prompt")
    _fetch(ledger, 3, ms=8000)
    _fetch(ledger, 4)
    before = _replay()
    before.save(state)
    row = _arrival(before)
    assert (row["recent_slow"], row["recent_calls"], row["not_told_yet"]) == (3, 3, 1)

    # A telling whose answer was lost comes again, also after a restart of the service.
    _fetch(ledger, 9, _end(1, "failed", ago_s=600), _end(3, "gave_up"), _end(4), kind="prompt")
    row = _arrival(_replay(latency_watch.Judge.load(state)))
    assert (row["recent_slow"], row["recent_calls"], row["not_told_yet"]) == (3, 4, 0)


def test_one_fetch_with_a_time_from_the_future_does_not_hold_back_the_others(ledger) -> None:
    """Failure: a clock ran ahead for one row, and no fetch is ever counted as unknown again."""
    ledger.at += 40 * 86_400
    _fetch(ledger, 1)
    ledger.at -= 40 * 86_400
    for number in (2, 3):
        _fetch(ledger, number)
    judge = _replay()
    assert _arrival(judge)["not_told_yet"] == 3
    ledger.at += 3 * 86_400
    _fetch(ledger, 4)
    row = _arrival(_replay(judge))
    assert (row["recent_unknown"], row["not_told_yet"]) == (3, 1), "its two days began when the clock was right again"


def test_the_stored_state_does_not_grow_with_the_prompts_of_two_days(ledger, tmp_path: Path) -> None:
    """Failure: the service writes each prompt of the last two days again every minute."""
    judge = latency_watch.Judge()
    sizes = []
    for part in range(3):
        _chats(ledger, 300, first=1 + 300 * part, kind="prompt")
        _replay(judge).save(tmp_path / "judge.json")
        sizes.append((tmp_path / "judge.json").stat().st_size)
    assert (len(judge.fetches), _arrival(judge, "prompt arrival")["recent_calls"]) == (1, 899)
    assert len(judge.told) <= 62, "those of the last hour, which another chat's late row can still tell again"
    assert sizes[2] < sizes[0] * 1.05


def test_an_end_that_the_hook_tells_again_after_a_night_counts_once(ledger, tmp_path: Path) -> None:
    """Failure: the hook gave up on the request that told an end, tells it again hours later, and it counts twice."""
    _fetch(ledger, 1)
    _fetch(ledger, 2, _end(1))
    _replay().save(tmp_path / "judge.json")
    judge = latency_watch.Judge.load(tmp_path / "judge.json")
    ledger.at += 9 * 3600
    _fetch(ledger, 3, _end(1, ago_s=9 * 3600), _end(2, "gave_up", ago_s=9 * 3600))
    row = _arrival(_replay(judge))
    assert (row["recent_slow"], row["recent_calls"]) == (1, 2)

    # Two chats asked at the same time and told the same end. The row of the slower one comes after the hook's next word.
    _fetch(ledger, 5, _end(3), _end(4))
    _fetch(ledger, 6, _end(3))
    row = _arrival(_replay(judge))
    assert (row["recent_slow"], row["recent_calls"]) == (1, 4)
    for number in (7, 8):
        ledger.at += 2 * 3600
        _fetch(ledger, number, *([_end(5), _end(6)] if number == 7 else [_end(7)]))
    assert _arrival(_replay(judge))["recent_calls"] == 7
    assert sorted(judge.told) == [f"{number:016x}" for number in (5, 6, 7)], "the others can come no more"


def test_the_hooks_fetches_and_an_agents_recalls_are_names_of_their_own(ledger) -> None:
    """Failure: many short fetches of the hook hide an agent's slow recalls, or the other way round."""
    for number in range(60):
        ledger.call(SLOW if number % 15 == 0 else FAST, tool="activate_context", rendering="recall_context")
        _fetch(ledger, number, ms=SLOW if number % 20 == 0 else FAST)
        _fetch(ledger, number, kind="prompt")
        _fetch(ledger, number, kind="switch", ms=SLOW)
        _fetch(ledger, number, kind="level", ms=SLOW)
        ledger.call(SLOW, tool="activate_context", rendering="recall_context", transport="rest")
    rows = _replay().verdicts()

    assert _states(rows, "recall_context") == [("just under the mark", 4, 60)]
    # No hook told how these ended, so their time in the service does not show that they were in time.
    assert _states(rows, "chat start fetch") == [("not known yet", 3, 60)]
    assert _states(rows, "prompt fetch") == [("not known yet", 0, 60)]
    assert sum(row["recent_calls"] for row in rows) == 180


def test_a_slow_fetch_at_the_start_of_a_chat_is_named_as_one(ledger) -> None:
    """Failure: the item says `recall_context`, so the reader looks for the slow call at an agent."""
    for number in range(17):
        _fetch(ledger, number, ms=SLOW if number % 4 == 0 else FAST, implementation="core")

    [item] = _items(_replay())
    assert item["says"].startswith("chat start fetch is slow here: 5 of 17 calls took 1 s or more (served by the core")
