"""Grok Build's on-disk envelopes and Stop payload, with invented reports.

Every record has the fields of the struct that the client writes, at Grok Build 2bdd1d6a, under `crates/codegen/`:

- `summary.json`: `Summary`, xai-grok-shell/src/session/persistence.rs 1150-1273, with `Info`,
  xai-grok-shared/src/session/info.rs 4-8. The creation time stands beside `info`, which has the id and cwd only.
- `updates.jsonl`: `SessionUpdateEnvelope`, xai-grok-shell/src/session/storage/mod.rs 720-729.
- `subagents/<id>/meta.json`: `SubagentMeta`, xai-grok-shell/src/agent/subagent/mod.rs 2101-2160.
- `subagents/<id>/output.json`: `SubagentOutputFileRef`, the same file, 2293-2297.
- `rawOutput`: `BashOutput` and `MCPOutput`, xai-grok-tools/src/types/output.rs 384-414 and 1112-1134, each tagged by
  `ToolOutput`, 569-613. For a command in the background, `TaskOutputOutput`, crates/common/xai-tool-types/src/task.rs
  820-874: its variant's name stands beside the tag.

Times are written as `chrono` writes them: up to nanoseconds, with a `Z`.

The Stop payload has the keys of one that a released client sent, in both spellings, with invented values.
"""

import hashlib
import io
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import _upload_replies as replies
import pytest

from evermatter._hooks import evermatter_capture_nudge as capture

SESSION = "00000000-0000-4000-8000-000000000001"
STATUS = "upload-0123456789abcdef"
FILE_CHECK = "[Evermatter file check]"


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f") + "789Z"


class Session:
    def __init__(self, root: Path) -> None:
        self.work = root / "work"
        self.work.mkdir()
        self.transcript = root / "grok" / "sessions" / quote(str(self.work), safe="") / SESSION / "updates.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.began = datetime.now(UTC) - timedelta(minutes=1)
        self.list = self.transcript.with_name("evermatter-files.json")
        self.transcript.with_name("summary.json").write_text(json.dumps({
            "info": {"id": SESSION, "cwd": str(self.work)}, "session_summary": "Tides",
            "created_at": stamp(self.began), "updated_at": stamp(self.began), "num_messages": 1,
            "num_chat_messages": 1, "current_model_id": "example", "next_trace_turn": 1, "chat_format_version": 1,
        }), encoding="utf-8")
        self.row("user_message_chunk", content={"type": "text", "text": "Study the tides."})

    def row(self, kind: str, *, log: Path | None = None, xai: bool = False, **fields: object) -> None:
        log = log or self.transcript
        row = {
            "timestamp": int(time.time()),
            "method": "_x.ai/session/update" if xai else "session/update",
            "params": {"sessionId": log.parent.name, "update": {"sessionUpdate": kind, **fields}},
        }
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")

    def helper(self, name: str, *files: Path, cwd: Path | None = None) -> Path:
        cwd = cwd or self.work
        meta = self.transcript.parent / "subagents" / name
        meta.mkdir(parents=True)
        child = f"00000000-0000-4000-8000-{int(name):012}"
        text = "Report at " + " and ".join(f"`{file.relative_to(cwd) if file.is_relative_to(cwd) else file}`" for file in files)
        (meta / "meta.json").write_text(json.dumps({
            "subagent_id": name, "parent_session_id": SESSION, "child_session_id": child,
            "subagent_type": "general", "description": "Study the tides", "prompt": "Write a report.",
            "status": "completed", "started_at": stamp(self.began), "completed_at": stamp(datetime.now(UTC)),
            "duration_ms": 1, "tool_calls": 1, "turns": 1, "effective_context_source": "new", "child_cwd": str(cwd),
        }), encoding="utf-8")
        (meta / "output.json").write_text(json.dumps({"schema_version": 1, "output": text}), encoding="utf-8")
        helpers = self.transcript.parents[2] / quote(str(cwd), safe="")
        log = helpers / child / "updates.jsonl"
        log.parent.mkdir(parents=True)
        self.row("agent_message_chunk", log=log, content={"type": "text", "text": text})
        self.row("subagent_finished", xai=True, subagent_id=name, child_session_id=child,
                 status="completed", output=text, will_wake=False, tool_calls=0,
                 turns=1, duration_ms=1, tokens_used=0)
        return log

    def file(self, name: str) -> Path:
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"Private content of {name}.", encoding="utf-8")
        return path

    def bash(self, result: dict, *, log: Path | None = None, exit_code: int = 0) -> None:
        text = json.dumps(result)
        self.row("tool_call_update", log=log, toolCallId="send", status="completed", rawOutput={
            "type": "Bash", "output": [*text.encode()], "output_for_prompt": text, "exit_code": exit_code, "command": "send",
            "truncated": False, "signal": None, "timed_out": False, "description": None,
            "current_dir": str(self.work), "output_file": "", "total_bytes": len(text),
        })

    def stop(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
             **payload: object) -> str:
        moment = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "789+00:00"
        event = {
            "hookEventName": "stop", "sessionId": SESSION, "cwd": str(self.work), "workspaceRoot": str(self.work),
            "timestamp": moment, "transcriptPath": str(self.transcript), "promptId": "00000000-0000-4000-8000-0000000000aa",
            "permissionMode": "default", "reason": "end_turn", "stopHookActive": False, "lastAssistantMessage": "Done.",
            "backgroundTasks": [], "sessionCrons": [], **payload,
        }
        # A released client repeats these in the other spelling.
        event.update(hook_event_name="Stop", session_id=event["sessionId"], transcript_path=event["transcriptPath"],
                     permission_mode=event["permissionMode"], stop_hook_active=event["stopHookActive"],
                     last_assistant_message=event["lastAssistantMessage"])
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
        monkeypatch.setattr(capture, "_STARTED", time.monotonic())
        assert capture.main(["--client", "grok"]) == 0
        out, err = capsys.readouterr()
        assert err == ""
        if not out:
            return ""
        feedback = json.loads(out)["hookSpecificOutput"]
        assert feedback["hookEventName"] == "Stop"
        return feedback["additionalContext"]

    def files(self) -> dict:
        *rows, memory = json.loads(self.list.read_bytes())
        assert memory["read"]
        return {row["path"]: row for row in rows}


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Session:
    temp = tmp_path / "temporary"
    temp.mkdir()
    # The real one can hold the test's own folder.
    monkeypatch.setattr(capture, "_temporary_folders", lambda: [str(temp), str(tmp_path / "shared")])
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "balanced")
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    monkeypatch.setenv("EVERMATTER_EPISODE_ASK_TURNS", "0")
    return Session(tmp_path)


def test_an_unsaved_finished_report_is_named_twice(session, monkeypatch, capsys):
    report = session.file("tides.md")
    session.file("draft.md")
    session.helper("2", report)
    for _ in range(2):
        reason = session.stop(monkeypatch, capsys)
        assert FILE_CHECK in reason and report.name in reason
        assert "Skip scratch, program code, secrets and files the user already had." in reason
        assert "Private content" not in reason and "draft.md" not in reason
    assert session.stop(monkeypatch, capsys) == ""


@pytest.mark.parametrize("in_helper", [False, True])
def test_a_stored_digest_silences_a_report(session, monkeypatch, capsys, in_helper):
    report = session.file("tides.md")
    child = session.helper("2", report)
    session.bash({"stored_path": "kept", "hash": hashlib.sha256(report.read_bytes()).hexdigest()},
                 log=child if in_helper else None)
    assert session.stop(monkeypatch, capsys) == ""
    assert session.files()[str(report)]["kept"]


def test_a_ticket_and_its_receipt_are_paired(session, monkeypatch, capsys):
    report = session.file("tides.md")
    child = session.helper("2", report)
    session.row("tool_call_update", log=child, toolCallId="save", rawInput={
        "variant": "MCPTool", "tool_name": "evermatter__save_source", "tool_input": {"upload": {"path": str(report)}},
    })
    session.row("tool_call_update", log=child, toolCallId="save", status="completed", rawOutput={
        "type": "MCP", "tool_name": "save_source", "server_name": "evermatter",
        "output": {"OkayOutput": json.dumps(replies.ticket(STATUS))},
    })
    assert FILE_CHECK in session.stop(monkeypatch, capsys)
    session.bash(replies.saved(STATUS))
    assert session.stop(monkeypatch, capsys) == ""
    assert session.files()[str(report)]["kept"]


def test_an_older_file_and_excluded_folders_stay_out(session, monkeypatch, capsys):
    old = session.file("older.md")
    hidden = session.file(".private/hidden.md")
    code = session.file("code/program.py")
    (code.parent / ".git").touch()
    scratch = session.file("../temporary/scratch.md").resolve()
    shared = session.file("../shared/scratch.md").resolve()  # `/tmp`, while `TMPDIR` names the other
    fresh = session.file("tides.md")
    session.helper("2", old, hidden, code, scratch, shared, fresh)
    monkeypatch.setattr(capture, "_created", lambda path, _: (
        session.began.timestamp() - 0.1 if Path(path) == old else time.time()
    ))
    assert FILE_CHECK in session.stop(monkeypatch, capsys)
    assert set(session.files()) == {str(fresh)}


def test_a_file_created_during_the_session_can_predate_its_helper(session, monkeypatch, capsys):
    report = session.file("tides.md")
    session.helper("2", report)
    meta = session.transcript.parent / "subagents" / "2" / "meta.json"
    data = json.loads(meta.read_bytes())
    written = (session.began + timedelta(seconds=1)).timestamp()
    os.utime(report, (written, written))
    monkeypatch.setattr(capture, "_created", lambda path, info: written)
    data["started_at"] = stamp(session.began + timedelta(seconds=2))
    meta.write_text(json.dumps(data), encoding="utf-8")
    reason = session.stop(monkeypatch, capsys)
    assert FILE_CHECK in reason and report.name in reason


def test_a_torn_log_waits_for_the_complete_row(session, monkeypatch, capsys):
    report = session.file("tides.md")
    session.helper("2", report)
    with session.transcript.open("ab") as stream:
        stream.write(b'{"timestamp":')
    assert session.stop(monkeypatch, capsys) == ""
    with session.transcript.open("ab") as stream:
        stream.write(b'1,"method":"session/update","params":{"update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Done."}}}}\n')
    assert FILE_CHECK in session.stop(monkeypatch, capsys)


@pytest.mark.parametrize("in_helper", [False, True])
def test_a_row_above_the_size_limit_is_skipped_once_it_is_whole(session, monkeypatch, capsys, in_helper):
    report, kept = session.file("tides.md"), session.file("gauges.md")
    log = session.helper("2", report, kept)
    log = log if in_helper else session.transcript
    monkeypatch.setattr(capture, "_FILE_MAX_BYTES", 20_000)
    with log.open("ab") as stream:
        stream.write(b'{"timestamp":1,"method":"session/update","params":{"text":"' + b"a" * 50_000)
    assert session.stop(monkeypatch, capsys) == ""  # the client still writes it
    with log.open("ab") as stream:
        stream.write(b'"}}\n')
    session.bash({"stored_path": "kept", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()}, log=log)
    reason = session.stop(monkeypatch, capsys)
    assert FILE_CHECK in reason and report.name in reason and kept.name not in reason


@pytest.mark.parametrize("several", [False, True])
def test_a_receipt_that_a_command_printed_in_the_background_counts(session, monkeypatch, capsys, several):
    report = session.file("tides.md")
    session.helper("2", report)
    receipt = {"stored_path": "kept", "hash": hashlib.sha256(report.read_bytes()).hexdigest()}
    task = {"task_id": "send", "command": "send", "status": "completed", "exit_code": 0,
            "started": stamp(session.began), "ended": stamp(session.began), "duration_secs": 1.0,
            "output": json.dumps(receipt), "output_file": "", "truncated": False, "truncation_hint": "",
            "raw_output_bytes": 1}
    result = {"MultiResult": {"mode": "wait_all", "results": [task], "summary": ""}} if several else {"Result": task}
    session.row("tool_call_update", toolCallId="wait", status="completed", rawOutput={"type": "TaskOutput", **result})
    assert session.stop(monkeypatch, capsys) == ""


def test_a_receipt_counts_when_a_later_step_of_its_command_fails(session, monkeypatch, capsys):
    report = session.file("tides.md")
    session.helper("2", report)
    session.bash({"stored_path": "kept", "hash": hashlib.sha256(report.read_bytes()).hexdigest()}, exit_code=1)
    assert session.stop(monkeypatch, capsys) == ""


def test_a_whole_row_that_is_no_json_is_passed_over(session, monkeypatch, capsys):
    report = session.file("tides.md")
    session.helper("2", report)
    with session.transcript.open("ab") as stream:
        stream.write(b'{"timestamp":\n')
    assert report.name in session.stop(monkeypatch, capsys)


def test_a_long_log_resumes_at_the_last_complete_row(session, monkeypatch, capsys):
    report = session.file("tides.md")
    # Keep several megabytes of ACP chunks ahead of the final report.
    for _ in range(40):
        session.row("agent_message_chunk", content={"type": "text", "text": "a" * 100_000})
    session.helper("2", report)
    tick = capture._FileCheck._tick
    calls = 0

    def end_first_look(check):
        nonlocal calls
        calls += 1
        if calls == 12:
            raise capture._OutOfTime
        tick(check)

    monkeypatch.setattr(capture._FileCheck, "_tick", end_first_look)
    assert session.stop(monkeypatch, capsys) == ""
    memory = json.loads(session.list.read_bytes())[-1]
    assert 0 < memory["read"][SESSION] < session.transcript.stat().st_size
    assert FILE_CHECK in session.stop(monkeypatch, capsys)


def test_two_helpers_are_named_together_after_the_second_finishes(session, monkeypatch, capsys):
    first = session.file("tides.md")
    second = session.file("survey/gauges.md")
    session.helper("2", first)
    assert session.stop(monkeypatch, capsys, backgroundTasks=[
        {"id": "3", "type": "subagent", "status": "running"},
    ]) == ""
    session.helper("3", second, cwd=second.parent)
    reason = session.stop(monkeypatch, capsys)
    assert FILE_CHECK in reason and first.name in reason and second.name in reason


def test_a_held_turn_records_proof_without_naming_a_file(session, monkeypatch, capsys):
    report = session.file("tides.md")
    session.helper("2", report)
    assert FILE_CHECK in session.stop(monkeypatch, capsys)
    assert session.stop(monkeypatch, capsys, stopHookActive=True) == ""
    assert session.files()[str(report)]["named"] == 1
    session.bash({"stored_path": "kept", "hash": hashlib.sha256(report.read_bytes()).hexdigest()})
    assert session.stop(monkeypatch, capsys, stopHookActive=True) == ""
    assert session.files()[str(report)]["named"] == 1
    assert session.files()[str(report)]["kept"]


def passed_over(session) -> list[str]:
    """What the hook's log says that the file check gave up, a text for each Stop that did."""
    log = session.work.parent / "state" / "evermatter-capture-nudge.log"
    rows = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [row.split(" | ")[1] for row in rows if "file check gave up" in row]


@pytest.mark.parametrize("in_helper", [False, True])
def test_a_row_of_another_shape_hides_no_other_row(session, monkeypatch, capsys, in_helper):
    report, kept = session.file("tides.md"), session.file("gauges.md")
    log = session.helper("2", report, kept)
    log = log if in_helper else session.transcript
    with log.open("a", encoding="utf-8") as stream:  # an envelope without `method`, and one whose update is no object
        stream.write(json.dumps({"timestamp": 1, "params": {"update": {"sessionUpdate": "tool_call"}}}) + "\n")
        stream.write(json.dumps({"timestamp": 1, "method": "session/update", "params": {"update": "text"}}) + "\n")
    session.bash({"stored_path": "kept", "hash": hashlib.sha256(kept.read_bytes()).hexdigest()}, log=log)
    reason = session.stop(monkeypatch, capsys)
    assert FILE_CHECK in reason and report.name in reason and kept.name not in reason
    assert passed_over(session) == ["grok: unread row 2"]


def test_a_last_row_that_a_dead_helper_left_stops_the_check_only_for_a_time(session, monkeypatch, capsys):
    report = session.file("tides.md")
    child = session.helper("2", report)
    with child.open("ab") as stream:
        stream.write(b'{"timestamp":1,"method":"session/upd')
    assert session.stop(monkeypatch, capsys) == ""  # the client can still write it
    os.utime(child, (1, 1))
    assert report.name in session.stop(monkeypatch, capsys)
    session.stop(monkeypatch, capsys)
    assert passed_over(session) == ["grok: unfinished row 1"]
