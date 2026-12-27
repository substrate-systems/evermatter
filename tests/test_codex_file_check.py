"""Codex rollout envelopes from the public 0.180.0 recorder and protocol."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from uuid import UUID

import pytest

from evermatter._hooks import evermatter_capture_nudge as capture

BEGAN = "2026-01-05T10:00:00.000Z"
STOPPED = "2026-01-05T12:00:00.000Z"
ROOT = str(UUID(int=1))


def line(kind: str, **payload: object) -> str:
    return json.dumps({"timestamp": STOPPED, "type": kind, "payload": payload}) + "\n"


def append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(text)


class Session:
    def __init__(self, base: Path, patch: pytest.MonkeyPatch, output: pytest.CaptureFixture[str]) -> None:
        self.patch, self.output = patch, output
        self.work = base / "work"
        self.day = base / "codex" / "sessions" / "2026" / "01" / "05"
        self.work.mkdir()
        self.day.mkdir(parents=True)
        self.root = self.rollout(ROOT)
        for name, value in {
            "EVERMATTER_HOOK_HOME": str(base / "state"),
            "EVERMATTER_CONFIG_PATH": str(base / "config.json"),
            "EVERMATTER_RETRIEVE_INJECT": "working-set",
            "EVERMATTER_PROMINENCE": "balanced",
            "EVERMATTER_EPISODE_ASK_TURNS": "0",
        }.items():
            patch.setenv(name, value)
        patch.setattr(capture.tempfile, "gettempdir", lambda: str(base / "scratch"), raising=False)
        patch.setattr(capture, "_created", lambda _path, info: info.st_mtime)
        patch.setattr(capture, "_LOOK_ENDS", 60)
        patch.setattr(capture, "_FILE_CHECK_ENDS", 61)

    def rollout(self, thread: str, *, root: str = ROOT) -> Path:
        path = self.day / f"rollout-2026-01-05T10-00-00-{thread}.jsonl"
        source = "cli" if thread == root else {"subagent": {"thread_spawn": {"parent_thread_id": root, "depth": 1}}}
        path.write_text(line("session_meta", id=thread, session_id=root, cli_version="0.180.0",
                             timestamp=BEGAN, cwd=str(self.work), source=source), encoding="utf-8")
        return path

    def file(self, name: str) -> Path:
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"Invented material for {path.name}.", encoding="utf-8")
        return path

    def helper(self, number: int) -> Path:
        path = self.rollout(str(UUID(int=number)))
        append(path, line("event_msg", type="task_started", turn_id="turn"))
        return path

    def finish(self, helper: Path, report: str) -> None:
        append(helper, line("event_msg", type="task_complete", turn_id="turn", last_agent_message=report))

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
        status = "upload-0123456789abcdef"
        append(helper, line("response_item", type="function_call", call_id="upload",
                            name="mcp__evermatter__save_source", arguments=json.dumps({"upload": {"path": kept.name}})))
        ticket = {"handoff_status": "handoff_prepared", "status": status, "send": {}}
        append(helper, line("response_item", type="function_call_output", call_id="upload",
                            output=[{"type": "input_text", "text": json.dumps(ticket)}]))
        written = datetime.fromisoformat("2026-01-05T11:00:00+00:00").timestamp()
        os.utime(kept, (written, written))
        proof = {"status": status, "ref": "stored.md"}
    append(session.root, line("response_item", type="custom_tool_call_output", call_id="send",
                              output=f"Output:\n{json.dumps(proof)}"))
    session.finish(helper, f"Reports: `{kept.name}` and `{missing.name}`.")

    reason = session.stop()
    assert missing.name in reason
    assert kept.name not in reason


def test_only_new_named_files_outside_excluded_folders_count(session: Session, tmp_path: Path) -> None:
    older = session.file("older.md")
    new = session.file("brief.md")
    hidden, code = session.file(".notes/notes.md"), session.file("project/code.py")
    (code.parent / ".git").mkdir()
    scratch = tmp_path / "scratch" / "scratch.md"
    scratch.parent.mkdir()
    scratch.write_text("Working text.", encoding="utf-8")
    session.patch.setattr(capture, "_created", lambda path, info: 1 if Path(path) == older else info.st_mtime)
    session.finish(session.helper(2), "\n".join(f"`{path}`" for path in (older, new, hidden, code, scratch)))

    reason = session.stop()
    assert new.name in reason
    assert all(path.name not in reason for path in (older, hidden, code, scratch))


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
