"""A slow command's ledger row names the threads that used CPU while it ran.

Real threads and the real /proc, so the claim is about what Linux reports. A fake task directory
stands in only where the real one cannot be made to reuse a thread id or refuse a read.
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import call_ledger, call_spans, thread_cpu, thread_dump, thread_roles
from evermatter import server as server_module

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self/task"), reason="needs Linux /proc")

TICK_MS = 1000 // os.sysconf("SC_CLK_TCK")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "logs"))
    for name in ("EVERMATTER_DISABLE_CALL_LEDGER", "EVERMATTER_HOSTED_CELL", "EVERMATTER_CLOUD_CELL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(thread_cpu, "_shared", None)
    monkeypatch.setattr(thread_cpu, "SLOW_COMMAND_SECONDS", 0.0)
    # The exit record and the exit hook are process-wide: a test starts with an empty record and puts the hook back after.
    monkeypatch.setattr(thread_cpu, "_exits", collections.deque())
    monkeypatch.setattr(thread_dump, "_on_exit", None)
    assert thread_cpu.install()
    call_ledger.reset_chain_cache()
    yield
    call_ledger.reset_chain_cache()


def run_here(body):
    """Run `body` as one MCP command on the calling thread; return its value and its call facts."""
    outcome: dict = {}
    token = f"call-{threading.get_native_id()}"
    handle = call_spans.MCP_CALL_TOKEN.set(token)
    try:
        outcome["value"] = thread_cpu.sampled(body)()
    except BaseException as error:  # noqa: BLE001 - the test asserts on what the command raised
        outcome["error"] = error
    finally:
        call_spans.MCP_CALL_TOKEN.reset(handle)
    outcome["sample"] = call_ledger.pop_call_facts(token)["cpu_sample"]
    return outcome


def run_command(body):
    """Run `body` as one MCP command on its own worker thread; return its value and its call facts."""
    outcome: dict = {}
    worker = threading.Thread(target=lambda: outcome.update(run_here(body)), name="command-under-test")
    worker.start()
    worker.join(30)
    return outcome


def burn(cpu_seconds: float) -> None:
    # The thread's own CPU, not wall time, decides when it stops, so a busy runner cannot starve the proof.
    until = time.thread_time() + cpu_seconds
    while time.thread_time() < until:
        sum(range(1000))


def spin(stop: threading.Event, shared: bool = False) -> None:
    if shared:
        thread_roles.mark_shared()
    while not stop.is_set():
        sum(range(1000))


def test_another_busy_thread_is_named_apart_from_the_command_thread():
    stop = threading.Event()
    busy = threading.Thread(target=spin, args=(stop,), name="rerank-scorer-42_7")
    sharing = threading.Thread(target=spin, args=(stop, True), name="store-reader-9")
    busy.start()
    sharing.start()
    try:
        outcome = run_command(lambda: stop.wait(0.8) or "answer")
    finally:
        stop.set()
        busy.join()
        sharing.join()

    sample = outcome["sample"]
    assert sample["coverage"] == "complete"
    by_label = {entry["label"]: entry for entry in sample["threads"]}
    assert by_label["rerank-scorer"]["cpu_ms"] >= 100
    assert "shared" not in by_label["rerank-scorer"]
    assert by_label["store-reader"]["shared"] is True
    # The command waited; the busy threads are not its CPU.
    assert sample["command_cpu_ms"] < by_label["rerank-scorer"]["cpu_ms"]
    assert sample["process_cpu_ms"] >= sample["command_cpu_ms"]
    assert not any(char.isdigit() for entry in sample["threads"] for char in entry["label"])


def test_a_helper_that_starts_and_ends_inside_the_command_is_named_not_left_in_the_residual():
    """A matrix catch-up or a respawned warm slot that starts and ends inside a call read as unknown CPU."""
    def body():
        helper = threading.Thread(target=burn, args=(0.3,), name="catch-up-helper-7")
        helper.start()
        helper.join()  # gone before the exit snapshot
        return "answer"

    outcome = run_command(body)

    sample = outcome["sample"]
    assert outcome["value"] == "answer"
    by_label = {entry["label"]: entry for entry in sample["threads"]}
    assert 250 <= by_label["catch-up-helper"]["cpu_ms"] < 700
    assert sample["residual_cpu_ms"] < 100
    assert "shared" not in by_label["catch-up-helper"]


def test_a_thread_born_inside_the_command_and_still_running_counts_from_its_start():
    """The matching used to need a thread at both snapshots, so a thread that began in the window read as residual."""
    stop = threading.Event()
    helper = threading.Thread(target=spin, args=(stop,), name="warm-slot-3")

    def body():
        helper.start()
        stop.wait(0.5)
        return "answer"

    try:
        outcome = run_command(body)
    finally:
        stop.set()
        helper.join()

    by_label = {entry["label"]: entry for entry in outcome["sample"]["threads"]}
    assert by_label["warm-slot"]["cpu_ms"] >= 150
    assert outcome["sample"]["residual_cpu_ms"] < 100


def test_a_long_lived_thread_that_ends_inside_the_command_is_not_charged_its_earlier_life():
    """The tally holds a thread's whole CPU; without the start snapshot's share taken off, one respawn showed its lifetime."""
    release, burned = threading.Event(), threading.Event()

    def long_life() -> None:
        burn(0.4)  # before any command: not inside the sampled window
        burned.set()
        release.wait(30)
        burn(0.1)

    helper = threading.Thread(target=long_life, name="warm-respawn-5")
    helper.start()
    assert burned.wait(30)

    def body():
        release.set()
        helper.join()
        return "answer"

    sample = run_command(body)["sample"]

    by_label = {entry["label"]: entry for entry in sample["threads"]}
    assert 50 <= by_label["warm-respawn"]["cpu_ms"] < 300
    assert sample["residual_cpu_ms"] < 100


def test_an_exited_thread_that_served_many_requests_keeps_the_shared_mark():
    def serve() -> None:
        thread_roles.mark_shared()
        burn(0.2)

    def body():
        helper = threading.Thread(target=serve, name="store-reader-2")
        helper.start()
        helper.join()

    sample = run_command(body)["sample"]

    by_label = {entry["label"]: entry for entry in sample["threads"]}
    assert by_label["store-reader"]["shared"] is True


def test_the_exit_record_keeps_a_fixed_number_of_exits_and_says_partial_when_one_dropped(monkeypatch):
    """A server that churns threads would otherwise grow the record without bound, or report a window it lost as whole."""
    monkeypatch.setattr(thread_cpu, "MAX_EXITS", 2)

    def body():
        for name in ("helper-a", "helper-b", "helper-c", "helper-d"):
            thread = threading.Thread(target=burn, args=(0.1,), name=name)
            thread.start()
            thread.join()

    sample = run_command(body)["sample"]

    # A server thread that an earlier test left running is counted too, and says nothing about the exit record.
    helpers = {entry["label"] for entry in sample["threads"] if entry["label"].startswith("helper-")}
    assert helpers == {"helper-c", "helper-d"}
    assert sample["coverage"] == "partial"


def hold_exits_after_they_are_recorded(monkeypatch):
    """Make each ending thread stay alive, listed in /proc, once its exit is recorded; return (recorded, release)."""
    recorded, release = threading.Event(), threading.Event()

    def record_then_wait(thread):
        thread_cpu._note_exit(thread)
        recorded.set()
        assert release.wait(30)

    monkeypatch.setattr(thread_dump, "_on_exit", record_then_wait)
    return recorded, release


def test_a_thread_whose_exit_is_recorded_but_still_listed_is_counted_once(monkeypatch):
    """A thread writes its exit record and leaves /proc a moment later; a snapshot between read it as two threads."""
    recorded, release = hold_exits_after_they_are_recorded(monkeypatch)
    helper = threading.Thread(target=burn, args=(0.3,), name="warm-respawn-5")

    def body():
        helper.start()
        assert recorded.wait(30)  # the end snapshot comes next, with the thread recorded and still listed
        return "answer"

    try:
        sample = run_command(body)["sample"]
    finally:
        release.set()
        helper.join()

    entries = [entry for entry in sample["threads"] if entry["label"] == "warm-respawn"]
    assert len(entries) == 1 and 250 <= entries[0]["cpu_ms"] < 500
    # No tick is charged to two entries: what the threads were given cannot exceed what the process spent.
    assert sum(entry["cpu_ms"] for entry in sample["threads"]) <= sample["process_cpu_ms"] + 3 * TICK_MS


def test_a_thread_recorded_before_the_window_and_still_listed_does_not_take_a_later_thread_s_cpu(monkeypatch):
    """A thread already recorded when the window opens left a start-time share that was taken off a later same-named thread."""
    recorded, release = hold_exits_after_they_are_recorded(monkeypatch)
    earlier = threading.Thread(target=burn, args=(0.3,), name="warm-respawn-5")
    earlier.start()
    assert recorded.wait(30)  # recorded and listed: the start snapshot will list it, its CPU already counted

    def body():
        monkeypatch.setattr(thread_dump, "_on_exit", thread_cpu._note_exit)
        release.set()
        earlier.join()
        later = threading.Thread(target=burn, args=(0.2,), name="warm-respawn-6")
        later.start()
        later.join()
        return "answer"

    sample = run_command(body)["sample"]

    entries = [entry for entry in sample["threads"] if entry["label"] == "warm-respawn"]
    assert len(entries) == 1 and 150 <= entries[0]["cpu_ms"] < 400


@pytest.mark.parametrize("command_thread", ["took-the-snapshot", "born-after-the-snapshot"])
def test_cpu_the_command_thread_spent_before_its_command_began_is_not_residual(monkeypatch, command_thread):
    """One start snapshot serves every command for a second, so a worker's CPU between that snapshot and its
    command's start read as residual: unexplained CPU on an idle command."""
    monkeypatch.setattr(thread_cpu, "SHARE_SECONDS", 3600.0)
    outcome: dict = {}

    def worker() -> None:
        if command_thread == "took-the-snapshot":
            run_here(lambda: None)  # an earlier command on this pool thread took the shared snapshot
        burn(0.3)
        outcome.update(run_here(lambda: "answer"))

    if command_thread == "born-after-the-snapshot":
        run_here(lambda: None)
    pool_thread = threading.Thread(target=worker, name="command-under-test")
    pool_thread.start()
    pool_thread.join(30)

    sample = outcome["sample"]
    assert outcome["value"] == "answer"
    assert sample["window_ms"] >= 300, "the command did not reuse the earlier snapshot"
    assert sample["command_cpu_ms"] < 100
    assert sample["residual_cpu_ms"] < 100


def test_a_fast_command_leaves_no_sample(monkeypatch):
    monkeypatch.setattr(thread_cpu, "SLOW_COMMAND_SECONDS", 60.0)

    outcome = run_command(lambda: "answer")

    assert outcome["value"] == "answer"
    assert outcome["sample"] is None


def test_fast_commands_across_threads_share_one_snapshot_a_second(monkeypatch):
    monkeypatch.setattr(thread_cpu, "SLOW_COMMAND_SECONDS", 60.0)
    reads = []
    real_listdir = os.listdir

    def counting_listdir(path="."):
        if str(path) == "/proc/self/task":
            reads.append(path)
        return real_listdir(path)

    monkeypatch.setattr(thread_cpu.os, "listdir", counting_listdir)

    callers = [threading.Thread(target=run_command, args=(lambda: None,)) for _ in range(8)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()
    assert len(reads) == 1

    monkeypatch.setattr(thread_cpu, "SHARE_SECONDS", 0.05)
    time.sleep(0.1)
    run_command(lambda: None)
    assert len(reads) == 2


# A fake task directory: one `stat` file per thread id, in the layout Linux writes.
def write_task(root: Path, native_id: int, *, started: int, ticks: int, name: str = "worker") -> None:
    fields = ["S"] + ["0"] * 50
    fields[11], fields[12], fields[19] = str(ticks), "0", str(started)
    directory = root / str(native_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "stat").write_text(f"{native_id} ({name}) " + " ".join(fields), encoding="utf-8")


def test_a_thread_that_reuses_a_shared_threads_id_is_not_shared():
    """Linux gives an exited thread's native id to a new thread, which then read as serving many requests."""
    marked: dict = {}

    def serve() -> None:
        thread_roles.mark_shared()
        marked["id"] = threading.get_native_id()
        marked["started"] = thread_roles.parse_task_stat(
            Path(f"/proc/self/task/{marked['id']}/stat").read_text(encoding="utf-8")
        ).started_ticks

    server = threading.Thread(target=serve)
    server.start()
    server.join()

    assert thread_roles.is_shared(marked["id"], marked["started"])
    assert not thread_roles.is_shared(marked["id"], marked["started"] + 1)


def test_a_reused_native_id_with_a_new_start_time_counts_from_its_own_start(tmp_path, monkeypatch):
    tasks = tmp_path / "task"
    write_task(tasks, 111, started=100, ticks=10, name="old-thread")
    write_task(tasks, 222, started=100, ticks=10, name="steady-thread")
    monkeypatch.setattr(thread_cpu, "_TASK_DIR", str(tasks))

    def body():
        write_task(tasks, 111, started=900, ticks=5000, name="new-thread")  # a different thread, same id
        write_task(tasks, 222, started=100, ticks=60, name="steady-thread")
        return "answer"

    sample = run_command(body)["sample"]

    # The new thread is a thread born in the window: all 5000 ticks are its own, none are set against the old thread's 10.
    assert [(entry["label"], entry["cpu_ms"]) for entry in sample["threads"]] == [
        ("new-thread", 5000 * TICK_MS),
        ("steady-thread", 50 * TICK_MS),
    ]


def test_the_tail_beyond_six_threads_is_counted(tmp_path, monkeypatch):
    tasks = tmp_path / "task"
    for native_id in range(1, 10):
        write_task(tasks, native_id, started=100, ticks=0, name=f"worker-{native_id}")
    monkeypatch.setattr(thread_cpu, "_TASK_DIR", str(tasks))

    def body():
        for native_id in range(1, 10):
            write_task(tasks, native_id, started=100, ticks=native_id * 10, name=f"worker-{native_id}")

    sample = run_command(body)["sample"]

    assert len(sample["threads"]) == 6
    assert sample["omitted_threads"] == 3
    assert sample["threads"][0]["cpu_ms"] == 90 * TICK_MS


def test_unreadable_counters_say_unavailable_and_leave_the_result_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(thread_cpu, "_TASK_DIR", str(tmp_path / "missing"))

    outcome = run_command(lambda: "answer")

    assert outcome["value"] == "answer"
    assert outcome["sample"]["coverage"] == "unavailable"
    assert "threads" not in outcome["sample"]


def test_one_unreadable_task_makes_coverage_partial(tmp_path, monkeypatch):
    tasks = tmp_path / "task"
    write_task(tasks, 111, started=100, ticks=1)
    (tasks / "333").mkdir()
    (tasks / "333" / "stat").write_text("garbage", encoding="utf-8")
    monkeypatch.setattr(thread_cpu, "_TASK_DIR", str(tasks))

    sample = run_command(lambda: "answer")["sample"]

    assert sample["coverage"] == "partial"


def test_a_failing_command_still_raises_its_own_error(tmp_path, monkeypatch):
    monkeypatch.setattr(thread_cpu, "_TASK_DIR", str(tmp_path / "missing"))

    def body():
        raise KeyError("the command's own failure")

    outcome = run_command(body)

    assert isinstance(outcome["error"], KeyError)
    assert outcome["sample"]["coverage"] == "unavailable"


@pytest.mark.parametrize("flag", ["EVERMATTER_HOSTED_CELL", "EVERMATTER_CLOUD_CELL"])
def test_content_private_logging_records_no_sample(monkeypatch, flag):
    monkeypatch.setenv(flag, "1")
    reads = []
    monkeypatch.setattr(thread_cpu, "_snapshot", lambda: reads.append(1))

    outcome = run_command(lambda: "answer")

    assert outcome["value"] == "answer"
    assert outcome["sample"] is None
    assert reads == []
    row = call_ledger.build_row(
        sequence=1, prev_hash="", request_id="r", tool="t", outcome="ok", duration_ms=1.0,
        cpu_sample={"source": "proc_task", "coverage": "complete", "threads": [{"label": "x", "cpu_ms": 1}]},
    )
    assert "cpu_sample" not in row


def test_labels_hold_no_per_run_id_and_stay_short():
    assert thread_cpu.label("rerank-scorer-42") == "rerank-scorer"
    assert thread_cpu.label("ThreadPoolExecutor-0_1") == "ThreadPoolExecutor"
    # A job hash's letters before its first digit are the id too.
    assert thread_cpu.label("maintenance-job-ab12cd") == "maintenance-job"
    assert thread_cpu.label("9") == "thread"
    assert len(thread_cpu.label("x" * 80)) == 32


def test_a_slow_command_row_carries_the_sample_and_the_chain_still_verifies(tmp_path):
    async def slow(_context):
        await asyncio.to_thread(run_inside_the_call)
        return {"ok": True}

    def run_inside_the_call():
        thread_cpu.sampled(lambda: time.sleep(0.3))()

    async def fast(_context):
        return {"ok": True}

    def drive(call_next):
        context = SimpleNamespace(message={"params": {"name": "ask_memory", "arguments": {}}})
        return asyncio.run(server_module.CallTraceMiddleware().on_call_tool(context, call_next))

    drive(slow)
    drive(fast)

    rows = [
        json.loads(line)
        for line in (tmp_path / "logs" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert rows[0]["cpu_sample"]["coverage"] == "complete"
    assert rows[0]["cpu_sample"]["window_ms"] >= 300
    assert "cpu_sample" not in rows[1]
    assert call_ledger.verify() == []
