"""Grok Build's on-disk envelopes and Stop payload, with invented reports."""

import hashlib
import io
import json
import os
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest

from evermatter._hooks import evermatter_capture_nudge as capture

SESSION = "00000000-0000-4000-8000-000000000001"
STATUS = "upload-0123456789abcdef"
FILE_CHECK = "[Evermatter file check]"


class Session:
    def __init__(self, root: Path) -> None:
        self.work = root / "work"
        self.work.mkdir()
        self.transcript = root / "grok" / "sessions" / quote(str(self.work), safe="") / SESSION / "updates.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.began = datetime.now(UTC) - timedelta(minutes=1)
        self.list = self.transcript.with_name("evermatter-files.json")
        self.transcript.with_name("summary.json").write_text(json.dumps({
            "info": {"id": SESSION, "cwd": str(self.work), "created_at": self.began.isoformat()},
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
            "child_cwd": str(cwd), "status": "completed", "started_at": self.began.isoformat(),
            "completed_at": datetime.now(UTC).isoformat(),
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

    def bash(self, result: dict, *, log: Path | None = None) -> None:
        self.row("tool_call_update", log=log, toolCallId="send", status="completed", rawOutput={
            "type": "Bash", "exit_code": 0, "output_for_prompt": json.dumps(result),
        })

    def stop(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
             **payload: object) -> str:
        event = {
            "hookEventName": "stop", "hook_event_name": "Stop", "sessionId": SESSION,
            "cwd": str(self.work), "transcriptPath": str(self.transcript),
            "reason": "end_turn", "stopHookActive": False, "lastAssistantMessage": "Done.",
            "backgroundTasks": [], **payload,
        }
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
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setenv("TMPDIR", str(temp))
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
        "type": "MCP", "server_name": "evermatter", "tool_name": "save_source",
        "output": {"OkayOutput": json.dumps({"handoff_status": "handoff_prepared", "status": STATUS})},
    })
    assert FILE_CHECK in session.stop(monkeypatch, capsys)
    session.bash({"status": STATUS, "ref": "kept"})
    assert session.stop(monkeypatch, capsys) == ""
    assert session.files()[str(report)]["kept"]


def test_an_older_file_and_excluded_folders_stay_out(session, monkeypatch, capsys):
    old = session.file("older.md")
    hidden = session.file(".private/hidden.md")
    code = session.file("code/program.py")
    (code.parent / ".git").touch()
    scratch = session.file("../temporary/scratch.md").resolve()
    fresh = session.file("tides.md")
    session.helper("2", old, hidden, code, scratch, fresh)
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
    data["started_at"] = (session.began + timedelta(seconds=2)).isoformat()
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
