"""Codex rollout rows, with invented reports.

Each row has the fields that the client always writes, at rust-v0.180.0, under `codex-rs/`:

- the envelope: `RolloutLineRef`, rollout/src/recorder.rs 2319-2325. `ordinal` stands beside `type` and `payload`.
- `session_meta`: `SessionMeta`, protocol/src/protocol.rs 3640-3720, with `SubAgentSource::ThreadSpawn`, 3420-3429.
- `task_started` and `task_complete`: `TurnStartedEvent`, 2552-2579, and `TurnCompleteEvent`, 2518-2549.
- `item_completed`: `ItemCompletedEvent`, 2269-2286, with `McpToolCallItem`, protocol/src/items.rs 537-592, or
  `CommandExecutionItem`, 329-374. A `paginated` log has these rows and a `legacy` one does not, and
  `mcp_tool_call_end`, `McpToolCallEndEvent`, protocol.rs 3197-3232, only stands in a `legacy` one: rollout/src/policy.rs
  139-360.
- `response_item`: `FunctionCall`, `CustomToolCall` and their outputs, protocol/src/models.rs 1227-1345.
- the first text of a cell's output: core/src/tools/code_mode/mod.rs 325-338.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import UUID

import _upload_replies as replies
import pytest
from _upload_replies import URL

from evermatter._hooks import evermatter_capture_nudge as capture

BEGAN = "2026-01-05T10:00:00.000Z"
STOPPED = "2026-01-05T12:00:00.000Z"
ROOT = str(UUID(int=1))
FIRST, SECOND = "upload-0123456789abcdef", "upload-fedcba9876543210"
#: The time limits that ship. Each session below sets longer ones, for a loaded test machine.
LOOK_ENDS, FILE_CHECK_ENDS = capture._LOOK_ENDS, capture._FILE_CHECK_ENDS


def seconds(moment: str) -> int:
    return int(datetime.fromisoformat(moment.replace("Z", "+00:00")).timestamp())


def line(kind: str, *, ordinal: int | None = None, **payload: object) -> str:
    place = {} if ordinal is None else {"ordinal": ordinal}
    return json.dumps({"timestamp": STOPPED, **place, "type": kind, "payload": payload}) + "\n"


def item(**fields: object) -> str:
    return line("event_msg", type="item_completed", thread_id=ROOT, turn_id="turn", completed_at_ms=seconds(STOPPED) * 1000,
                item={"id": "item", **fields})


def ticket(name: str) -> dict:
    """What a save that names a file answers, as the client wraps the server's reply. The file is not sent yet."""
    return {"content": [{"type": "text", "text": json.dumps(replies.ticket(name, credential="secret"))}]}


def saved(name: str) -> str:
    """What the upload block prints after the file is kept."""
    return json.dumps(replies.saved(name))


def append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(text)


class Session:
    def __init__(self, base: Path, patch: pytest.MonkeyPatch, output: pytest.CaptureFixture[str]) -> None:
        self.patch, self.output = patch, output
        self.work, self.log = base / "work", base / "state" / "evermatter-capture-nudge.log"
        self.day = base / "codex" / "sessions" / "2026" / "01" / "05"
        self.work.mkdir()
        self.day.mkdir(parents=True)
        self.mode = "legacy"
        self.root = self.rollout(ROOT)
        for name, value in {
            "EVERMATTER_HOOK_HOME": str(base / "state"),
            "EVERMATTER_CONFIG_PATH": str(base / "config.json"),
            "EVERMATTER_RETRIEVE_INJECT": "working-set",
            "EVERMATTER_PROMINENCE": "balanced",
            "EVERMATTER_EPISODE_ASK_TURNS": "0",
        }.items():
            patch.setenv(name, value)
        # The real one can hold the test's own folder.
        patch.setattr(capture, "_temporary_folders", lambda: [str(base / "scratch"), str(base / "shared")])
        patch.setattr(capture, "_created", lambda _path, info: info.st_mtime)
        patch.setattr(capture, "_LOOK_ENDS", 60)
        patch.setattr(capture, "_FILE_CHECK_ENDS", 61)

    def rollout(self, thread: str, *, root: str = ROOT, **meta: object) -> Path:
        path = self.day / f"rollout-2026-01-05T10-00-00-{thread}.jsonl"
        spawn = {"parent_thread_id": root, "depth": 1, "agent_path": None, "agent_nickname": None, "agent_role": None}
        path.write_text(line("session_meta", **{
            "session_id": root, "id": thread, "timestamp": BEGAN, "cwd": str(self.work), "originator": "codex_cli_rs",
            "cli_version": "0.180.0", "source": "cli" if thread == root else {"subagent": {"thread_spawn": spawn}},
            "model_provider": None, "base_instructions": None, "history_mode": self.mode, **meta,
        }), encoding="utf-8")
        return path

    def file(self, name: str) -> Path:
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"Invented material for {path.name}.", encoding="utf-8")
        written = seconds(STOPPED) - 3600
        os.utime(path, (written, written))
        return path

    def helper(self, number: int, **meta: object) -> Path:
        path = self.rollout(str(UUID(int=number)), **meta)
        append(path, line("event_msg", type="task_started", turn_id="turn", started_at=seconds(STOPPED),
                          model_context_window=None, collaboration_mode_kind="default"))
        return path

    def finish(self, helper: Path, report: str) -> None:
        append(helper, line("event_msg", type="task_complete", turn_id="turn", last_agent_message=report,
                            started_at=seconds(STOPPED), completed_at=seconds(STOPPED)))

    def paginated(self) -> None:
        """Give the root the log that the client writes today, with a row for each call inside a cell."""
        self.mode = "paginated"
        self.root = self.rollout(ROOT)

    def upload(self, path: Path, name: str) -> None:
        """A save that names a file and gets a ticket, inside a cell."""
        given = {"server": "evermatter", "tool": "save_source", "arguments": {"upload": {"path": path.name}}}
        if self.mode == "paginated":
            append(self.root, item(type="McpToolCall", status="completed", result=ticket(name), **given))
        else:
            append(self.root, line("event_msg", type="mcp_tool_call_end", call_id="save", turn_id="turn", invocation=given,
                                   duration="1s", result={"Ok": ticket(name)}))

    def command(self, command: str, printed: str, code: int = 0) -> None:
        """A shell command inside a cell, as a `paginated` log holds it."""
        append(self.root, item(type="CommandExecution", command=["bash", "-lc", command], cwd=f"file://{self.work}", parsed_cmd=[],
                               source="agent", status="failed" if code else "completed", aggregated_output=printed, exit_code=code))

    def cell(self, script: str, *shown: str, inside: Callable[[], None] = lambda: None) -> None:
        """An `exec` cell. `inside` writes the rows of its calls. The log shows of their answers what the script prints."""
        append(self.root, line("response_item", type="custom_tool_call", call_id="cell", name="exec", input=script))
        inside()
        append(self.root, line("response_item", type="custom_tool_call_output", call_id="cell", output=[
            {"type": "input_text", "text": text} for text in ("Script completed\nWall time 1.0 seconds\nOutput:\n", *shown)]))

    def passed_over(self) -> list[str]:
        """What the hook's log says that the file check gave up, a text for each Stop that did."""
        rows = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return [row.split(" | ")[1] for row in rows if "file check gave up" in row]

    def stop(self, *, active: bool = False) -> str:
        data = {"hook_event_name": "Stop", "session_id": ROOT, "turn_id": "root-turn",
                "transcript_path": str(self.root), "cwd": str(self.work), "stop_hook_active": active,
                "last_assistant_message": "The results agree.", "model": "example", "permission_mode": "default"}
        self.patch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
        self.patch.setattr(capture, "_STARTED", time.monotonic())
        assert capture.main(["--client", "codex"]) == 0
        captured = self.output.readouterr()
        assert not captured.err
        if not captured.out:
            return ""
        reply = json.loads(captured.out)
        assert reply["decision"] == "block"
        return reply["reason"]


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Session:
    return Session(tmp_path, monkeypatch, capsys)


def test_finished_helper_report_is_named_at_most_twice(session: Session) -> None:
    path = session.file("tidal report.md")
    session.file("working draft.md")
    session.finish(session.helper(2), f"I wrote `{path.name}`.")
    for _ in range(2):
        reason = session.stop()
        assert "[Evermatter file check]" in reason and path.name in reason
        assert "working draft.md" not in reason
        assert path.read_text(encoding="utf-8") not in reason
    assert session.stop() == ""


@pytest.mark.parametrize("receipt", ["digest", "ticket"])
def test_a_save_receipt_suppresses_only_its_report(session: Session, receipt: str) -> None:
    kept, missing = session.file("tides.md"), session.file("gauges.md")
    helper = session.helper(2)
    if receipt == "digest":
        proof = {"stored_path": "stored.md", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()}
    else:
        append(helper, line("response_item", type="function_call", call_id="upload",
                            name="mcp__evermatter__save_source", arguments=json.dumps({"upload": {"path": kept.name}})))
        append(helper, line("response_item", type="function_call_output", call_id="upload",
                            output=[{"type": "input_text", "text": json.dumps(replies.ticket(FIRST))}]))
        written = datetime.fromisoformat("2026-01-05T11:00:00+00:00").timestamp()
        os.utime(kept, (written, written))
        proof = replies.saved(FIRST)
    append(session.root, line("response_item", type="custom_tool_call_output", call_id="send",
                              output=f"Output:\n{json.dumps(proof)}"))
    session.finish(helper, f"Reports: `{kept.name}` and `{missing.name}`.")

    reason = session.stop()
    assert missing.name in reason
    assert kept.name not in reason


def test_a_scripted_run_is_held_for_no_file(session: Session) -> None:
    """`codex exec` hands its last message to a script. A held turn would put the answer to a reminder there."""
    session.root = session.rollout(ROOT, source="exec")
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    assert session.stop() == ""
    session.root = session.rollout(ROOT)
    assert report.name in session.stop()


def test_only_new_named_files_outside_excluded_folders_count(session: Session, tmp_path: Path) -> None:
    older = session.file("older.md")
    new = session.file("brief.md")
    hidden, code = session.file(".notes/notes.md"), session.file("project/code.py")
    (code.parent / ".git").mkdir()
    scratch = tmp_path / "scratch" / "scratch.md"
    shared = tmp_path / "shared" / "scratch.md"  # `/tmp`, while `TMPDIR` names the other
    for path in (scratch, shared):
        path.parent.mkdir()
        path.write_text("Working text.", encoding="utf-8")
    session.patch.setattr(capture, "_created", lambda path, info: 1 if Path(path) == older else info.st_mtime)
    session.finish(session.helper(2), "\n".join(f"`{path}`" for path in (older, new, hidden, code, scratch, shared)))

    reason = session.stop()
    assert new.name in reason
    assert all(path.name not in reason for path in (older, hidden, code, scratch, shared))


def test_a_partial_terminal_row_waits_until_it_is_complete(session: Session) -> None:
    report = session.file("tides.md")
    helper = session.helper(2)
    terminal = line("event_msg", type="task_complete", turn_id="turn", last_agent_message=report.name)
    append(helper, terminal[:-3])
    assert session.stop() == ""
    append(helper, terminal[-3:])
    assert report.name in session.stop()


def test_save_proof_before_a_long_rollout_tail_is_seen(session: Session) -> None:
    kept, missing = session.file("tides.md"), session.file("gauges.md")
    proof = {"stored_path": "stored.md", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()}
    append(session.root, line("response_item", type="function_call_output", call_id="save",
                              output="Output:\n" + json.dumps(proof)))
    message = line("response_item", type="message", role="user", content=[{"type": "input_text", "text": "x" * 4096}])
    append(session.root, message * 300)
    session.finish(session.helper(2), f"`{kept.name}` and `{missing.name}`")

    tick = capture._FileCheck._tick
    calls = 0

    def stop_after_some_rows(check: capture._FileCheck) -> None:
        nonlocal calls
        calls += 1
        if calls == 100:
            raise capture._OutOfTime
        tick(check)

    with session.patch.context() as patch:
        patch.setattr(capture._FileCheck, "_tick", stop_after_some_rows)
        assert session.stop() == ""
    state = session.root.with_suffix("") / "evermatter-files.json"
    assert 0 < next(iter(json.loads(state.read_text("utf-8"))[-1]["read"].values())) < session.root.stat().st_size
    reason = session.stop()
    assert missing.name in reason and kept.name not in reason


def test_parallel_helpers_share_one_reminder_and_unrelated_rollouts_stay_out(session: Session) -> None:
    first, second, unrelated = (session.file(name) for name in ("tides.md", "gauges.md", "other.md"))
    left, right = session.helper(2), session.helper(3)
    foreign = session.rollout(str(UUID(int=4)), root=str(UUID(int=5)))
    session.finish(foreign, unrelated.name)
    session.finish(left, first.name)
    append(right, line("response_item", type="message", role="assistant", phase="final_answer",
                       content=[{"type": "output_text", "text": unrelated.name}]))
    assert session.stop() == ""
    session.finish(right, second.name)

    reason = session.stop()
    assert first.name in reason and second.name in reason
    assert unrelated.name not in reason


def test_a_continued_stop_records_proof_without_naming_any_file(session: Session) -> None:
    kept, missing = session.file("tides.md"), session.file("gauges.md")
    session.finish(session.helper(2), f"`{kept.name}` and `{missing.name}`")
    result = {"stored_path": "stored.md", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()}
    append(session.root, line("response_item", type="function_call_output", call_id="save",
                              output="Output:\n" + json.dumps(result)))
    assert session.stop(active=True) == ""
    state = session.root.with_suffix("") / "evermatter-files.json"
    assert state.is_file()
    reason = session.stop()
    assert missing.name in reason and kept.name not in reason


def test_a_call_that_is_no_json_does_not_stop_the_check(session: Session) -> None:
    report = session.file("tides.md")
    append(session.root, line("response_item", type="function_call", call_id="cut", name="shell", arguments='{"command": '))
    session.finish(session.helper(2), report.name)
    assert report.name in session.stop()


def test_an_abandoned_empty_log_does_not_stop_the_check(session: Session) -> None:
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    empty = session.rollout(str(UUID(int=6)))
    empty.write_text("", encoding="utf-8")
    assert session.stop() == ""  # it can be a helper that just started
    os.utime(empty, (1, 1))
    assert report.name in session.stop()


def send(path: Path) -> str:
    """The run command of the upload block, as a cell holds it."""
    return f"""( f="$HOME/.evermatter/upload-block-0.sh"; T='secret' sh -c "$s" evermatter '{URL}' '{path}' )"""


def script(path: Path, shown: str = "") -> str:
    """A cell that asks for a ticket and sends the file, and prints `shown`."""
    return (f"const r = await tools.mcp__evermatter__save_source({{upload: {{path: {json.dumps(path.name)}}}}});\n"
            f"const s = await tools.exec_command({{cmd: {json.dumps(send(path))}}});\n{shown}")


def test_a_save_inside_a_cell_counts_by_the_rows_of_its_calls(session: Session) -> None:
    session.paginated()
    kept, missing = session.file("tides.md"), session.file("gauges.md")
    session.finish(session.helper(2), f"`{kept.name}` and `{missing.name}`")

    def calls() -> None:
        session.upload(kept, FIRST)
        session.command(send(kept), saved(FIRST))

    session.cell(script(kept), inside=calls)
    reason = session.stop()
    assert missing.name in reason and kept.name not in reason


def test_a_save_inside_a_cell_counts_when_an_older_log_shows_its_answer(session: Session) -> None:
    kept, missing = session.file("tides.md"), session.file("gauges.md")
    session.finish(session.helper(2), f"`{kept.name}` and `{missing.name}`")
    session.cell(script(kept, "text(s);"), saved(FIRST), inside=lambda: session.upload(kept, FIRST))
    reason = session.stop()
    assert missing.name in reason and kept.name not in reason


def test_a_cell_whose_answer_an_older_log_lacks_leaves_its_file_out(session: Session) -> None:
    perhaps, missing = session.file("tides and gauges.md"), session.file("winds.md")
    session.finish(session.helper(2), f"`{perhaps.name}` and `{missing.name}`")
    session.cell(script(perhaps), inside=lambda: session.upload(perhaps, FIRST))
    for _ in range(2):
        reason = session.stop()
        assert missing.name in reason and perhaps.name not in reason
    perhaps.write_text("The next version.", encoding="utf-8")
    assert perhaps.name in session.stop()


def test_a_cell_that_names_no_file_can_have_sent_each(session: Session) -> None:
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    session.cell("await sendAll(load('files'), tools.exec_command, 'upload');", inside=lambda: session.upload(report, FIRST))
    assert session.stop() == ""


@pytest.mark.parametrize("mode", ["legacy", "paginated"])
def test_a_ticket_that_no_command_used_keeps_no_file(session: Session, mode: str) -> None:
    if mode == "paginated":
        session.paginated()
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    session.cell(script(report).splitlines()[0], inside=lambda: session.upload(report, FIRST))
    assert report.name in session.stop()


@pytest.mark.parametrize("cell", [False, True])
def test_an_answer_that_keeps_no_file_is_no_doubt_in_an_older_log(session: Session, cell: bool) -> None:
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    held = json.dumps({"outcome": "Not kept yet.", "diagnostics": {"status": FIRST, "state": "held"}})
    if cell:
        session.cell(script(report, "text(s);"), held, inside=lambda: session.upload(report, FIRST))
    else:
        session.upload(report, FIRST)
        append(session.root, line("response_item", type="function_call", call_id="send", name="shell_command",
                                  arguments=json.dumps({"command": send(report)})))
        append(session.root, line("response_item", type="function_call_output", call_id="send",
                                  output=f"Exit code: 1\nWall time: 1 seconds\nOutput:\n{held}"))
    assert report.name in session.stop()


@pytest.mark.parametrize(("printed", "code", "named"), [
    ("", 0, False),  # the command wrote the answer elsewhere
    ("Could not reach the server.", 3, True),
    (json.dumps({"outcome": "Not kept yet.", "diagnostics": {"status": FIRST, "state": "held"}}), 0, True),
    (saved(FIRST) + "\nThe next file is missing.", 2, False),
])
def test_what_a_command_inside_a_cell_answers_decides(session: Session, printed: str, code: int, named: bool) -> None:
    session.paginated()
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)

    def calls() -> None:
        session.upload(report, FIRST)
        session.command(send(report), printed, code)

    session.cell(script(report), inside=calls)
    assert (report.name in session.stop()) is named


@pytest.mark.parametrize("receipt", [{}, {"receipt": {"stored_path": "stored.md", "hash": "0" * 64}}])
def test_one_answer_for_two_files_leaves_both_out(session: Session, receipt: dict) -> None:
    session.paginated()
    first, second = session.file("tides.md"), session.file("gauges.md")
    session.finish(session.helper(2), f"`{first.name}` and `{second.name}`")
    session.upload(first, FIRST)
    session.upload(second, SECOND)
    session.command(f"{send(first)}; {send(second)}", json.dumps({**json.loads(saved(FIRST)), **receipt}))
    assert session.stop() == ""


def test_a_cell_that_shows_a_failure_can_have_sent_its_file_all_the_same(session: Session) -> None:
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    session.cell(script(report, "text(other);"), json.dumps({"exit_code": 1, "output": "No such folder."}),
                 inside=lambda: session.upload(report, FIRST))
    assert session.stop() == ""


def test_a_command_that_gives_its_file_in_a_variable_names_it(session: Session) -> None:
    session.paginated()
    perhaps, missing = session.file("tides.md"), session.file("gauges.md")
    session.finish(session.helper(2), f"`{perhaps.name}` and `{missing.name}`")
    session.upload(perhaps, FIRST)
    session.command(f"F={perhaps}; {send(Path('$F'))} > answer.json", "")
    reason = session.stop()
    assert missing.name in reason and perhaps.name not in reason


def test_a_command_with_the_address_of_another_service_is_no_send(session: Session) -> None:
    session.paginated()
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    other = "https://other.example/items"
    session.command("list-items", json.dumps({"stored_path": "none", "send": {"url": other}}))
    session.command(f"add-item {other}", "")
    assert report.name in session.stop()


@pytest.mark.parametrize("in_helper", [False, True])
@pytest.mark.parametrize("broken", [
    line("response_item", type="message", role="user", content=[{"type": "input_text", "text": "x" * 5000}]),
    '{"timestamp": \n',
])
def test_a_finished_row_that_cannot_be_read_is_skipped(session: Session, in_helper: bool, broken: str) -> None:
    kept, missing = session.file("tides.md"), session.file("gauges.md")
    session.patch.setattr(capture, "_REPORT_BYTES", 2000)
    helper = session.helper(2)
    append(helper if in_helper else session.root, broken)
    append(session.root, line("response_item", type="custom_tool_call_output", call_id="save", output=json.dumps(
        {"stored_path": "stored.md", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()})))
    session.finish(helper, f"`{kept.name}` and `{missing.name}`")
    reason = session.stop()
    assert missing.name in reason and kept.name not in reason


def test_a_long_row_that_the_client_still_writes_is_waited_for(session: Session) -> None:
    report = session.file("tides.md")
    session.patch.setattr(capture, "_REPORT_BYTES", 2000)
    session.finish(session.helper(2), report.name)
    row = line("response_item", type="message", role="user", content=[{"type": "input_text", "text": "x" * 5000}])
    append(session.root, row[:-9])
    assert session.stop() == ""
    append(session.root, row[-9:])
    assert report.name in session.stop()


def test_a_long_first_row_is_read(session: Session) -> None:
    report = session.file("tides.md")
    session.patch.setattr(capture, "_REPORT_BYTES", 2000)
    session.root = session.rollout(ROOT, base_instructions={"text": "x" * 5000})
    session.finish(session.helper(2, base_instructions={"text": "x" * 5000}), report.name)
    assert report.name in session.stop()


@pytest.mark.parametrize("marked", [True, False])
def test_what_a_forked_helper_inherits_is_no_report_of_its_own(session: Session, marked: bool) -> None:
    before, own = session.file("tides.md"), session.file("gauges.md")
    said = {"type": "task_complete", "turn_id": "earlier", "last_agent_message": f"I wrote `{before.name}`."}
    began = "2026-01-05T11:30:00.000Z"
    if marked:
        session.paginated()
        meta = {"subagent_history_start_ordinal": 3}
        inherited = [line("event_msg", ordinal=1, **said, started_at=seconds(BEGAN), completed_at=seconds(BEGAN)),
                     line("event_msg", ordinal=2, type="task_started", turn_id="parent", started_at=seconds(BEGAN))]
    else:  # an older client. A row without a time can be anybody's.
        meta = {}
        inherited = [line("event_msg", **said, completed_at=seconds(BEGAN)), line("event_msg", **said)]
    helper = session.rollout(str(UUID(int=2)), forked_from_id=ROOT, timestamp=began, **meta)
    append(helper, "".join(inherited))
    assert session.stop() == ""
    times = {"started_at": seconds(STOPPED), "completed_at": seconds(STOPPED)}
    append(helper, line("event_msg", ordinal=3, type="task_started", turn_id="turn", started_at=seconds(STOPPED)))
    append(helper, line("event_msg", ordinal=4, type="task_complete", turn_id="turn", last_agent_message=own.name, **times))
    reason = session.stop()
    assert own.name in reason and before.name not in reason


def test_a_row_that_a_marked_fork_inherits_proves_nothing(session: Session) -> None:
    """Its time is that of the copy, so a file that changed after its save would pass for kept."""
    session.paginated()
    report = session.file("tides.md")
    session.upload(report, FIRST)
    row = json.loads(item(type="CommandExecution", command=["bash", "-lc", send(report)], cwd=f"file://{session.work}", parsed_cmd=[],
                          source="agent", status="completed", aggregated_output=saved(FIRST), exit_code=0))
    helper = session.helper(2, forked_from_id=ROOT, subagent_history_start_ordinal=2)
    text = helper.read_text(encoding="utf-8").splitlines(keepends=True)
    own = [json.dumps({**json.loads(each), "ordinal": 2}) + "\n" for each in text[1:]]
    helper.write_text("".join([text[0], json.dumps({**row, "ordinal": 1}) + "\n", *own]), encoding="utf-8")
    append(helper, line("event_msg", ordinal=3, type="task_complete", turn_id="turn", last_agent_message=report.name,
                        completed_at=seconds(STOPPED)))
    assert report.name in session.stop()


def test_a_log_that_is_no_helper_is_opened_once(session: Session) -> None:
    for number in range(10, 16):
        session.rollout(str(UUID(int=number)), root=str(UUID(int=9)))
    opened: list[Path] = []
    read = capture._CodexFileCheck._metadata

    def counted(path: Path) -> dict:
        opened.append(path)
        if len(opened) == 5:
            raise capture._OutOfTime
        return read(path)

    session.patch.setattr(capture._CodexFileCheck, "_metadata", staticmethod(counted))
    assert session.stop() == ""  # the look ends among them
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    assert report.name in session.stop()
    others = [path for path in opened if path != session.root and str(UUID(int=2)) not in path.name]
    assert len(others) == 7 and len({*others}) == 6  # the one at which the look ended is asked again


def test_a_helper_log_that_is_gone_does_not_stop_the_check(session: Session) -> None:
    gone, report = session.helper(2), session.file("tides.md")
    assert session.stop() == ""
    gone.unlink()  # the client moves what a person archives
    session.finish(session.helper(3), report.name)
    assert report.name in session.stop()


def test_known_helpers_are_read_before_the_search_for_new_ones(session: Session) -> None:
    kept = session.file("tides.md")
    helper = session.helper(2)
    assert session.stop() == ""
    proof = {"stored_path": "stored.md", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()}
    append(helper, line("response_item", type="custom_tool_call_output", call_id="save", output=json.dumps(proof)))

    def ends(*_given: object) -> None:
        raise capture._OutOfTime

    with session.patch.context() as patch:
        patch.setattr(capture._CodexFileCheck, "_rollouts", ends)
        assert session.stop() == ""
    memory = json.loads((session.root.with_suffix("") / "evermatter-files.json").read_bytes())[-1]
    assert proof["hash"] in memory["proofs"]


def test_a_helper_that_died_in_its_turn_stops_the_check_only_for_a_time(session: Session) -> None:
    report = session.file("tides.md")
    dead = session.helper(2)
    session.finish(session.helper(3), report.name)
    assert session.stop() == ""  # it can still run
    os.utime(dead, (1, 1))
    assert report.name in session.stop()
    session.stop()
    assert session.passed_over() == ["codex: stalled helper 1"]  # once, and with no name of a file or a folder


def test_a_last_row_that_nobody_finishes_stops_the_check_only_for_a_time(session: Session) -> None:
    report = session.file("tides.md")
    helper = session.helper(2)
    session.finish(helper, report.name)
    append(helper, line("event_msg", type="task_started", turn_id="next")[:-9])
    assert session.stop() == ""  # the client can still write it
    os.utime(helper, (1, 1))
    assert report.name in session.stop()
    assert session.passed_over() == ["codex: unfinished row 1"]


@pytest.mark.parametrize("in_helper", [False, True])
def test_a_finished_row_of_another_shape_hides_no_other_row(session: Session, in_helper: bool) -> None:
    kept, missing = session.file("tides.md"), session.file("gauges.md")
    helper = session.helper(2)
    unknown = [json.dumps(row) + "\n" for row in (
        {"timestamp": STOPPED, "type": "event_msg"},
        {"timestamp": STOPPED, "type": "response_item", "payload": "text"},
        {"timestamp": STOPPED, "type": "event_msg", "payload": {"type": "item_completed", "item": None}},
        ["a", "list"],
    )]
    append(helper if in_helper else session.root, "".join(unknown))
    session.day.joinpath(f"rollout-2026-01-05T10-00-00-{UUID(int=7)}.jsonl").write_text('{"type": "other"}\n', encoding="utf-8")
    append(session.root, line("response_item", type="custom_tool_call_output", call_id="save", output=json.dumps(
        {"stored_path": "stored.md", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()})))
    session.finish(helper, f"`{kept.name}` and `{missing.name}`")
    reason = session.stop()
    assert missing.name in reason and kept.name not in reason
    assert session.passed_over() == ["codex: unread first row 1, unread row 4"]


def test_a_check_that_ends_on_a_fault_leaves_one_row_without_a_name(session: Session) -> None:
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    session.root = session.rollout(ROOT, id=str(UUID(int=8)))  # the log of another thread
    assert session.stop() == ""
    assert session.passed_over() == ["codex: fault ValueError 1"]
    text = session.log.read_text(encoding="utf-8")
    assert report.name not in text and str(session.work) not in text and session.root.name not in text


def test_a_search_among_slow_logs_ends_at_the_limit_that_ships_and_goes_on(session: Session) -> None:
    session.patch.setattr(capture, "_LOOK_ENDS", LOOK_ENDS)
    session.patch.setattr(capture, "_FILE_CHECK_ENDS", FILE_CHECK_ENDS)
    report = session.file("tides.md")
    session.finish(session.helper(2), report.name)
    for number in range(10, 16):
        session.rollout(str(UUID(int=number)), root=str(UUID(int=9)))
    read = capture._CodexFileCheck._metadata

    def slow(path: Path) -> dict:  # a disk that holds none of the logs in memory
        time.sleep(LOOK_ENDS / 5)
        return read(path)

    session.patch.setattr(capture._CodexFileCheck, "_metadata", staticmethod(slow))
    began = time.monotonic()
    assert session.stop() == ""
    assert time.monotonic() - began < 2 * FILE_CHECK_ENDS  # eight first rows take longer than one look
    memory = json.loads((session.root.with_suffix("") / "evermatter-files.json").read_bytes())[-1]
    assert 0 < len(memory["others"]) < 6
    stops = 1
    while not (reason := session.stop()):
        stops += 1
        assert stops < 30
    assert report.name in reason
