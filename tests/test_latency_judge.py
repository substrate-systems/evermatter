"""The installed judge (`latency_watch.Judge`): each sub-second command, judged from its ledger rows."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from evermatter import (
    call_ledger,
    command_surface,
    commands,
    doctor,
    latency_watch,
    release_notes,
    server_runtime,
)
from evermatter.recall_canary import CANARY_CLIENT_NAME

FAST, SLOW = 100, 1500


class Ledger:
    """Rows written by the real row builder, one minute apart, as calls of a service long since started."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.sequence = 0
        self.at = time.time() - 9 * 86_400

    def call(self, ms: float, *, tool: str = "read_memory", step: float = 60.0,
             since_start: float = 86_400.0, client: str = "agent", deep: bool = False, **row) -> None:
        self.sequence += 1
        self.at += step
        self.monkeypatch.setattr(
            call_ledger, "WRITER_STARTED_AT", datetime.fromtimestamp(self.at - since_start, tz=UTC)
        )
        call_ledger.append_row(call_ledger.build_row(
            sequence=self.sequence, prev_hash="0" * 64, request_id=f"r{self.sequence}", tool=tool,
            outcome="ok", duration_ms=ms, total_ms=ms, client_name=client,
            arguments={"deep": True} if deep else {},
            timestamp=datetime.fromtimestamp(self.at, tz=UTC).isoformat(timespec="milliseconds"), **row,
        ))

    def calls(self, count: int, ms: float, **row) -> None:
        for _ in range(count):
            self.call(ms, **row)

    def block(self, *, slow: int, of: int, ms: float = SLOW, **row) -> None:
        """`of` calls with `slow` slow ones spread evenly through them."""
        for index in range(of):
            self.call(ms if index % (of // slow) == 0 and index // (of // slow) < slow else FAST, **row)


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    directory = tmp_path / "logs"
    directory.mkdir()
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


def _items(judge: latency_watch.Judge) -> list[dict]:
    return [row for row in judge.verdicts() if row["verdict"] == "miss"]


def _verdict(judge: latency_watch.Judge, command: str, public: str | None = None,
             *, deep: bool = False, implementation: str | None = None) -> str:
    [row] = [
        row for row in judge.verdicts()
        if row["command"] == command and row.get("public", command) == (public or command)
        and row.get("deep", False) is deep
        and (implementation is None or row.get("implementation") == implementation)
    ]
    return row["verdict"]


def test_a_command_that_held_its_bar_keeps_one_item_until_it_recovers(ledger, monkeypatch) -> None:
    """Failure: an item that never closes, or a second item for each further slow block."""
    _release(monkeypatch, "1.0.0")
    ledger.calls(180, FAST)
    judge = _replay()
    assert _verdict(judge, "read_memory") == "met"

    _release(monkeypatch, "1.1.0")
    spans = [
        {"name": "command.leaf", "count": 1, "ms": 1400, "fields": {"thread_cpu_us": 300_000}},
        {"name": "command.body", "count": 1, "ms": 1300},
        {"name": "read.page_parse", "count": 1, "ms": 900},
    ]
    ledger.block(slow=5, of=20, spans=spans)
    [item] = _items(_replay(judge))
    # Confirmed at the fifth slow call, the seventeenth of its block.
    assert (item["calls"], item["slow"], item["longest_stage"]) == (17, 5, "read.page_parse")
    assert (item["work_ms"], item["waiting_ms"], item["last_good_release"]) == (300, 1200, "1.0.0")
    assert item["says"] == (
        "read_memory is slow here: 5 of 17 calls took 1 s or more (served by Python, longest stage "
        "read.page_parse, slow calls average 0.3 s working and 1.2 s waiting). "
        "It last met the limit on release 1.0.0."
    )

    ledger.block(slow=5, of=20)
    assert len(_items(_replay(judge))) == 1

    ledger.calls(60, FAST)
    assert _items(_replay(judge)) == []
    assert _verdict(judge, "read_memory") == "met"


def test_a_command_that_never_met_its_bar_is_not_met_yet_and_opens_nothing(ledger) -> None:
    """Failure: every new installation starts with an alarm for a command it never held."""
    ledger.calls(60, SLOW)
    judge = _replay()

    assert _verdict(judge, "read_memory") == "not met yet"
    assert _items(judge) == []
    check = doctor._check_latency()
    assert check.status == "warn" and "Not met yet: read_memory (" in check.message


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


def test_commands_that_share_a_name_are_judged_apart(ledger) -> None:
    """Failure: a fast read hides a slow write, or a deep search's own limit hides an ordinary one."""
    for index in range(20):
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
    assert _verdict(judge, "plan_memory", "query_plan_items") == "met"
    assert _verdict(judge, "ask_memory", "search_memory", deep=True) == "met"
    assert _verdict(judge, "read_memory", "search_memory") == "met"


def test_calls_the_core_refused_are_counted_apart(ledger) -> None:
    """Failure: a slow Python fallback is blamed on the core, or diluted by the core's fast calls."""
    for index in range(40):
        ledger.call(FAST, implementation="core")
        ledger.call(SLOW if index % 4 == 0 else FAST, implementation="fallback")
    judge = _replay()

    [item] = _items(judge)
    assert item["implementation"] == "fallback"
    assert "served by Python after the core refused" in item["says"]
    assert _verdict(judge, "read_memory", implementation="core") == "met"


def test_a_burst_opens_nothing_and_names_no_good_release(ledger, monkeypatch) -> None:
    """Failure: one bad minute alarms; or the release of that minute is named as the one to return to."""
    _release(monkeypatch, "1.0.0")
    ledger.calls(180, FAST)
    _release(monkeypatch, "1.1.0")
    ledger.calls(20, SLOW, step=20)
    ledger.calls(40, FAST)
    judge = _replay()
    assert _items(judge) == []
    assert _verdict(judge, "read_memory") == "met"

    _release(monkeypatch, "1.2.0")
    ledger.block(slow=5, of=20)
    [item] = _items(_replay(judge))
    assert item["last_good_release"] == "1.0.0"


def test_too_few_calls_lately_is_unknown(ledger, monkeypatch) -> None:
    """Failure: a command without evidence reads as met, and nobody knows only the PR check guards it."""
    ledger.calls(19, FAST, implementation="core")
    judge = _replay()
    assert _verdict(judge, "read_memory") == "unknown"
    summary = latency_watch.core_summary(judge.verdicts())
    assert "0 met" in summary and "only the pull request check protects the unknown ones" in summary

    ledger.call(FAST, implementation="core")
    assert _verdict(_replay(judge), "read_memory") == "met"
    # A verdict expires with the block length.
    assert {row["verdict"] for row in judge.verdicts(now=ledger.at + 15 * 86_400)} == {"unknown"}

    monkeypatch.setenv("EVERMATTER_DISABLE_CALL_LEDGER", "1")
    assert {row["verdict"] for row in judge.verdicts()} == {"unknown"}
    assert latency_watch.core_summary(judge.verdicts()).startswith("The call ledger is off")


def test_calls_just_after_a_start_are_judged_apart(ledger) -> None:
    """Failure: slow cold starts are averaged away by warm calls, or a warm block closes their item."""
    for index in range(20):
        ledger.call(SLOW if index % 4 == 0 else FAST, implementation="core", since_start=60)
        ledger.call(FAST, implementation="core")
    ledger.calls(60, FAST, implementation="core")
    judge = _replay()

    [item] = _items(judge)
    assert item["says"].startswith("read_memory is slow here just after a start: 5 of 17 calls")


def test_probes_and_slower_classes_are_left_out(ledger, monkeypatch) -> None:
    """Failure: the service's own probe, or a command that may take minutes, opens an item."""
    ledger.calls(20, SLOW, tool="adopt_vault", implementation="core")
    ledger.calls(20, SLOW, client=CANARY_CLIENT_NAME, implementation="core")
    # Content-private logging hides the probe's name, so the row itself has to say it was one.
    monkeypatch.setenv("EVERMATTER_HOSTED_CELL", "1")
    ledger.calls(20, SLOW, client=CANARY_CLIENT_NAME, implementation="core")

    assert _replay().keys == {}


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
    judge.keys.clear()
    judge.catch_up()

    assert len(list(call_ledger.archive_dir().glob("*.jsonl"))) == 3
    [state] = judge.keys.values()
    assert state["blocks"]["steady"]["calls"] == 45


def test_the_doctor_fails_the_check_without_refusing_an_upgrade(ledger) -> None:
    """Failure: an open item stops the upgrade preflight, so the release that fixes it cannot start."""
    ledger.block(slow=5, of=20, implementation="core")

    check = doctor._check_latency()

    assert check.status == "fail"
    assert "read_memory is slow here: 5 of 17 calls" in check.message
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
    ledger.block(slow=5, of=20, tool="ask_memory", rendering="recall_context", implementation="core")
    stop = threading.Event()
    stop.set()  # one pass of the service's thread
    latency_watch.run_judge(stop)

    core = commands.op_bootstrap(vault)["latency"]
    (item,) = commands.op_bootstrap(vault, section="diagnostics_reading")["latency"]
    full = commands.op_bootstrap(vault, profile="diagnostics")["latency"]

    assert core == "slow: read_memory +1; section=diagnostics_reading"
    assert item["says"].startswith("read_memory is slow here: 5 of 17 calls took 1 s or more (served by the core")
    assert (item["others"], item["also_slow"]) == (1, ["recall_context"])
    assert [(row["command"], row["slow"], row["calls"]) for row in full] == [
        ("read_memory", 5, 17), ("recall_context", 5, 17),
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
